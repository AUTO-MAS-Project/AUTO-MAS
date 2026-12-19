#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team
#   SPDX-License-Identifier: AGPL-3.0-or-later

"""模拟器游戏更新任务，与代理状态、账号前后置脚本分开执行。"""

import asyncio
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from app.models.emulator import DeviceStatus
from app.models.task import ScriptItem, TaskExecuteBase
from app.task.emulator_core import (
    close_emulator,
    mod_avd_open_kwargs,
    resolve_host_adb,
)
from app.task.game import BoundEmulator
from app.task.run_flow import game_update_result, operation, point
from app.utils import ProcessRunner, get_logger
from app.utils import game_apk as _utils_game_apk
from app.utils import game_update as _utils_game_update

logger = get_logger("游戏更新任务")


class EmulatorGameUpdateTask(TaskExecuteBase):
    def __init__(
        self,
        *,
        script_info: ScriptItem,
        script_config: Any,
        emulator_manager: BoundEmulator,
        server: str,
        package_name: str,
        checker: Callable[..., Awaitable[_utils_game_update.GameUpdateResult]],
        allow_mod_avd: bool = False,
    ) -> None:
        """``allow_mod_avd``：调用方的脚本能用 ModAVD（目前是 MAA）；不能时设备是 ModAVD 就不开机。"""
        super().__init__()
        self.script_info = script_info
        self.script_config = script_config
        # 更新可能早于代理配置锁；清理必须始终指向本次实际启动的设备。
        self.emulator_index = emulator_manager.device_uid
        if hasattr(script_config, "run"):
            self.time_limit = script_config.run.game_update_time_limit
            self.if_auto_install = script_config.run.if_auto_install_game_apk
        else:
            # 即将移除：存量专项迁完小写配置字段后删除。
            self.time_limit = script_config.Run.GameUpdateTimeLimit
            self.if_auto_install = script_config.Run.IfAutoInstallGameApk
        self._bound_emulator = emulator_manager
        self.server = server
        self.package_name = package_name
        self.checker = checker
        self.allow_mod_avd = allow_mod_avd
        self.result: _utils_game_update.GameUpdateResult | None = None
        self.owns_emulator = False

    @property
    def emulator(self) -> BoundEmulator:
        return self._bound_emulator

    async def _report(self, message: str) -> None:
        await self.script_info.set_log(message)
        logger.info(message)

    async def main_task(self) -> None:
        async with asyncio.timeout(self.time_limit * 60):
            self.owns_emulator = (
                await self.emulator.getStatus(self.emulator_index)
                == DeviceStatus.OFFLINE
            )
            # 不传游戏包名，只启动设备供版本检查和 APK 安装使用。
            # 更新检查可能先于账号代理启动设备，必须在真正开启之前提交可见提示。
            await self._report("正在启动模拟器\n")
            with operation(self, "start_game"):
                info = await self.emulator.open(
                    self.emulator_index,
                    **mod_avd_open_kwargs(self.emulator, allowed=self.allow_mod_avd),
                )
            # ModAVD 实例：宿主的 adb 走 ``modavd adb``（ModAVD 的私有 server），不落到 5037；其余模拟器不接管
            host_adb = await resolve_host_adb(self, index=self.emulator_index)
            adb_path = self.emulator.get_adb_path()
            if (
                self.owns_emulator
                and host_adb is None
                and adb_path is not None
                and re.fullmatch(r"emulator-[0-9]+", info.adb_address)
                and self.emulator.resolve_device(self.emulator_index).emulator_type
                == "ldplayer"
            ):
                # 雷电报告开机时，刚启动的实例可能还没有出现在 ADB 上。
                try:
                    await ProcessRunner.run_process(
                        adb_path, "-s", info.adb_address, "wait-for-device", timeout=30
                    )
                except OSError as error:
                    logger.warning(f"等待雷电 ADB 就绪失败，继续尝试版本检查：{error}")
            with _utils_game_apk.adb_runner_scope(host_adb):
                point(self, "game_update")
                self.result = await self.checker(
                    adb_path=adb_path,
                    adb_address=info.adb_address,
                    server=self.server,
                    package_name=self.package_name,
                    apk_dir=Path.cwd() / "data/GameApk",
                    if_auto_install=self.if_auto_install,
                    time_limit=self.time_limit,
                    progress=self._report,
                )
            game_update_result(self, self.result)
            await self._report(self.result.message)

    async def close_owned_emulator(self) -> None:
        if self.owns_emulator:
            if await close_emulator(self, index=self.emulator_index):
                self.owns_emulator = False

    async def final_task(self) -> None:
        # 正常完成后留给代理复用设备；维护跳过由 manager 关闭本次启动的设备。
        if self.stopped_manually or self.result is None:
            await self.close_owned_emulator()

    async def on_crash(self, exc: BaseException) -> None:
        logger.opt(exception=True).warning(f"游戏更新检查异常，沿用原代理流程: {exc}")
        await self.script_info.set_log(f"游戏更新检查异常: {exc}")
