#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team

#   This file is part of AUTO-MAS.

#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of
#   the License, or (at your option) any later version.

#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty
#   of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See
#   the GNU Affero General Public License for more details.

#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.

#   Contact: DLmaster_361@163.com


import json
from pathlib import Path
from typing import Any

from maa.context import Context

# from maa.define import LoggingLevelEnum
from maa.controller import (
    AdbController,
    Job,
    JobWithResult,
    MaaAdbInputMethodEnum,
    MaaAdbScreencapMethodEnum,
)
from maa.custom_action import CustomAction
from maa.resource import Resource
from maa.tasker import Tasker
from maa.toolkit import AdbDevice, Toolkit

from app.core import Config
from app.models.emulator import DeviceInfo
from app.utils import get_logger

logger = get_logger("MaaFW管理")


class _MaaFWManager:
    def __init__(self):

        self.resource = Resource()

        option_root = Config.cache_path / "maa"
        (option_root / "config").mkdir(parents=True, exist_ok=True)
        (option_root / "config/maa_option.json").write_text(
            json.dumps(
                {
                    "logging": False,
                    "save_draw": False,
                    "stdout_level": 2,
                    "save_on_error": False,
                    "draw_quality": 85,
                },
                ensure_ascii=False,
                indent=4,
            ),
            encoding="utf-8",
        )
        Toolkit.init_option(option_root)
        self.resource.post_bundle(Config.resource_path / "MaaFW").wait()

    @staticmethod
    async def do_job(job: Job | JobWithResult) -> Any:
        """
        等待任务完成并检查结果

        Args:
            job(Job | JobWithResult): 需要执行的 MaaFW 任务对象

        Raises:
            RuntimeError: 如果任务执行失败，则抛出异常，异常信息包含任务执行失败的相关信息
        """

        result = await Config.loop.run_in_executor(None, job.wait)

        if job.failed:
            if isinstance(result, JobWithResult):
                raise RuntimeError(f"任务执行失败, 执行信息: {result.get()}")
            elif isinstance(result, Job):
                raise RuntimeError("任务执行失败")

    @staticmethod
    async def convert_adb(raw_info: DeviceInfo) -> AdbDevice:
        """
        将设备信息转换为ADB连接所需的地址格式

        Args:
            raw_info(DeviceInfo): 包含设备信息的对象

        Returns:
            AdbDevice: 表示 ADB 设备的对象

        Raises:
            RuntimeError: 如果无法找到指定设备，则抛出异常，异常信息包含相关的错误信息
        """

        def get_emulator_adb_port(address: str) -> int | None:
            offset = 0
            if address.startswith("127.0.0.1:"):
                raw_port = address.removeprefix("127.0.0.1:")
            elif address.startswith("emulator-"):
                raw_port = address.removeprefix("emulator-")
                offset = 1
            else:
                return None

            try:
                return int(raw_port) + offset
            except ValueError:
                return None

        devices = Toolkit.find_adb_devices()
        for device in devices:
            if device.address == raw_info.adb_address:
                return device

        target_port = get_emulator_adb_port(raw_info.adb_address)
        if target_port is not None:
            for device in devices:
                device_port = get_emulator_adb_port(device.address)
                if device_port is not None and target_port == device_port:
                    return device

        raise RuntimeError("无法找到指定设备")

    async def get_adb_tasker(
        self,
        device_info: DeviceInfo,
        screencap_methods: int = MaaAdbScreencapMethodEnum.Default,
        input_methods: int = MaaAdbInputMethodEnum.Default,
        config: dict[str, Any] = {},
        *,
        resource_bundle: Path | None = None,
    ) -> Tasker:
        """
        创建一个连接 ADB 的 MaaFW 任务管理器

        Args:
            device_info(DeviceInfo): 包含设备信息的对象
            screencap_methods(int): 屏幕捕获方法，默认为 MaaAdbScreencapMethodEnum.Default
            input_methods(int): 输入方法，默认为 MaaAdbInputMethodEnum.Default
            config(dict[str, Any]): 其他配置项，默认为空字典
        Returns:
            Tasker: 已连接的 MaaFW 任务管理器实例
        Raises:
            RuntimeError: 如果无法连接到指定设备或初始化 MaaFW 失败，则抛出异常，异常信息包含相关的错误信息
        """

        adb_device = await self.convert_adb(device_info)

        logger.info(
            f"正在连接设备: {device_info.title}, ADB 路径: {adb_device.adb_path}, 设备地址: {adb_device.address}, 屏幕捕获方法: {screencap_methods}, 输入方法: {input_methods}"
        )

        controller = AdbController(
            adb_device.adb_path,
            adb_device.address,
            screencap_methods,
            input_methods,
            config,
        )
        await self.do_job(controller.post_connection())

        tasker = Tasker()
        resource = self.resource
        if resource_bundle is not None:
            resource = Resource()
            resource.register_custom_action("DisableLog", DisableLog())
            resource.register_custom_action("EnableLog", EnableLog())
            await self.do_job(resource.post_bundle(Config.resource_path / "MaaFW"))
            await self.do_job(resource.post_bundle(resource_bundle))
        tasker.bind(resource, controller)
        if not tasker.inited:
            raise RuntimeError("无法初始化 MaaFW tasker")

        return tasker


MaaFWManager = _MaaFWManager()


@MaaFWManager.resource.custom_action("DisableLog")
class DisableLog(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        """
        自定义动作: 临时禁用日志输出

        Args:
            context(Context): 任务上下文对象，可以用于执行其他操作
            argv(CustomAction.RunArg): 包含任务详情、节点名、自定义动作名、自定义动作参数、前序识别详情和前序识别位置的参数对象

        Returns:
            bool: 动作是否执行成功
        """
        # 临时关闭日志输出
        # Tasker.set_log_dir("")
        # Tasker.set_stdout_level(LoggingLevelEnum.Off)
        return True


@MaaFWManager.resource.custom_action("EnableLog")
class EnableLog(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        """
        自定义动作: 启用日志输出

        Args:
            context(Context): 任务上下文对象，可以用于执行其他操作
            argv(CustomAction.RunArg): 包含任务详情、节点名、自定义动作名、自定义动作参数、前序识别详情和前序识别位置的参数对象

        Returns:
            bool: 动作是否执行成功
        """
        # 恢复日志输出
        # Tasker.set_log_dir("./debug")
        # Tasker.set_stdout_level(LoggingLevelEnum.Error)
        return True


__all__ = ["MaaFWManager"]
