#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2024-2025 DLmaster361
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
import asyncio
import re
import shlex
import shutil
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Literal, Optional, Protocol

from app.config import ConfigCollection
from app.core import Config, History, Notify, Publisher
from app.core.config.universal_plan import plan_directory, save_plan_config
from app.core.history import HistorySaveError, aggregate_data
from app.core.notify.localization import read_notification_text
from app.core.notify.task_content import (
    build_script_statistics_payload as build_script_statistics_payload,
)
from app.core.ws import protocol
from app.models.config import GeneralConfig, GeneralUserConfig
from app.models.emulator import DeviceBase
from app.models.notification import LocalNotice
from app.models.schema import (
    HistoryAggregationItem,
    HistoryAttachmentInput,
    HistoryWrite,
    WSTaskNoticeData,
)
from app.models.task import LogRecord, ScriptItem
from app.task.base import ScriptAutoProxyBase
from app.task.client import client_executable_path
from app.task.game import game_device_id
from app.task.history_core import record_resource_failure
from app.task.proxy_helpers import (
    CONFIG_BASE_NATIVE,
    push_dispatch_log,
    read_config_base,
)
from app.task.run_flow import begin_attempt, operation, point
from app.utils import (
    LOG_TYPE_NORMAL,
    UTC4,
    LogMonitor,
    ProcessInfo,
    ProcessManager,
    apply_patterns,
    compile_log_signs,
    flush_patterns,
    get_logger,
    load_patterns,
    process,
    strptime,
)
from app.utils import io as _utils_io
from app.utils.common.log.hooks import make_line_hook
from app.utils.common.log.patterns import match_log_signs
from app.utils.common.process.manager import (
    has_process_window,
    wait_process_window_ready,
)
from app.utils.common.process.operations import iter_scoped_process_info

from .launch import launch_script, stop_previous_script
from .log_locator import LogLocator
from .log_protocol import parse_marker

logger = get_logger("通用脚本自动代理")

# 进程启动宽限期（秒）：首次日志回调触发时可能处于「启动器拉起工作进程的延迟」
# 或「残留进程收尾日志」窗口，宽限期内不据此判定任务结束，等进程被观测到。
# 取值依据：LogMonitor 轮询周期 1s，叠加启动器拉起工作进程的常见延迟与多次
# 重试留出的缓冲，取 90s 作为上限（从 log_start_time 起算，每次重试重置）。
_PROCESS_START_GRACE_SECONDS = 90


class _Replay(Protocol):
    @property
    def path(self) -> Path: ...

    @property
    def archive_mode(self) -> Literal["copy", "move"]: ...


async def _failure_replay() -> HistoryAttachmentInput | None:
    """在停止进程前取当前服务，故障只影响本次视频。"""
    try:
        from app.core import Plugin

        save = Plugin.services.get("obs.save_replay")
        if save is None:
            return None
        async with asyncio.timeout(120):
            replay: _Replay | None = await save()
        if replay is not None:
            return HistoryAttachmentInput(
                path=replay.path,
                kind="video",
                role="failure_replay",
                display_name="失败回放",
                archive_mode=replay.archive_mode,
            )
    except Exception as error:
        logger.warning(f"失败回放不可用，继续保存历史（{type(error).__name__}）")
    return None


class AutoProxyTask(ScriptAutoProxyBase[GeneralConfig, GeneralUserConfig]):
    """自动代理模式"""

    def __init__(
        self,
        script_info: ScriptItem,
        script_config: GeneralConfig,
        user_config: ConfigCollection[GeneralUserConfig],
        game_manager: ProcessManager | DeviceBase | None,
    ):
        super().__init__()

        if script_info.task_info is None:
            raise RuntimeError("ScriptItem 未绑定到 TaskItem")

        self.task_info = script_info.task_info
        self._attempt_started = False
        self._replay: asyncio.Task[HistoryAttachmentInput | None] | None = None
        self.script_info = script_info
        self.script_config = script_config
        self.user_config = user_config
        self.game_manager = game_manager
        # 收尾可能早于 prepare：URL 收尾目标按进程名确认，这里先给空值。
        self.game_process_name = ""
        # 已经确认并关闭过游戏后，最终收尾不再重新认领同名进程，避免误关用户重开的实例。
        self._game_closed = False
        self.cur_user_item = self.script_info.user_list[self.script_info.current_index]
        self.cur_user_uid = uuid.UUID(self.cur_user_item.user_id)
        self.cur_user_config = self.user_config[self.cur_user_uid]
        script_config_path = self.script_config.Script.ConfigPath
        if script_config_path is None:
            raise ValueError("ConfigPath未配置，请检查路径设置")
        self.script_config_path = script_config_path

        script_id = self.script_info.script_id
        plan_id = self.cur_user_config.Info.PlanMode
        self.plan_template_dir: Path | None = None
        if plan_id == "Fixed":
            self.mas_config_dir = (
                Config.data_path / script_id / str(self.cur_user_uid) / "ConfigFile"
            )
        else:
            plan = Config.PlanConfig[plan_id]
            self.plan_template_dir = plan_directory(
                data_path=Config.data_path, plan=plan, script_id=script_id
            )
            # 重试跨过换日时间也要使用本账号开始时选中的模板与副本。
            self.mas_config_dir = plan_directory(
                data_path=Config.data_path,
                plan=plan,
                script_id=script_id,
                day=self.plan_template_dir.parent.name,
                user_id=str(self.cur_user_uid),
                runtime=True,
            )
        self.use_mas_config = (
            self.plan_template_dir is not None
            or read_config_base(self.cur_user_config) != CONFIG_BASE_NATIVE
        )
        self.check_result = "-"
        # 这几项同样在 prepare 后段才建立。准备阶段中途失败时收尾照样会读它们：
        # 少了 push_log 这组，收尾会在回写推送日志那一步再抛一次 AttributeError，
        # 把原始错误顶掉、后面的历史保存与统计通知也一并跳过。
        self.general_log_monitor: LogMonitor | None = None
        self.run_book = False
        self.push_log_enabled = False
        self.push_log_patterns_compiled = []
        self.push_log_buffer = []
        self._push_log_processed = 0
        self._process_seen = False

    async def check(self) -> str:
        if self.plan_template_dir is not None:
            ready = (
                (self.plan_template_dir / self.script_config_path.name).is_file()
                if self.script_config.Script.ConfigPathMode == "File"
                else self.plan_template_dir.is_dir()
            )
            if not ready:
                await self.cur_user_item.set_state(status="跳过")
                return "当天的通用脚本计划表尚未配置，跳过本次运行"

        # 单独运行脚本是用户主动指定的一次性运行，不受单日代理次数上限约束
        if (
            self.task_info.is_queue_task
            and self.script_config.Run.ProxyTimesLimit != 0
            and (
                self.cur_user_config.Data.ProxyTimes
                >= self.script_config.Run.ProxyTimesLimit
            )
        ):
            await self.cur_user_item.set_state(status="跳过")
            return "今日代理次数已达上限, 跳过该账号"

        # 只有实际要运行的账号才依赖设备，保留无计划和达限时的跳过原因。
        binding = self.cur_user_config.game
        if binding.game_id == "@parent":
            binding = self.script_config.game
        if (
            self.script_config.Game.Enabled
            and binding.game_id != "-"
            and binding.device_id != "-"
            and self.device is None
        ):
            reason = "账号绑定的设备已失效，请恢复设备或重新选择"
            await self.cur_user_item.set_state(status="异常")
            await self.cur_user_item.add_log_record(
                datetime.now().astimezone(),
                LogRecord(status=reason, content=[reason]),
            )
            return reason

        if (
            self.plan_template_dir is None
            and self.use_mas_config
            and not self.mas_config_dir.is_dir()
        ):
            # MAS 侧还没为该账号存过配置（新建账号后直接跑自动代理）：不判异常、
            # 不阻断任务，只提示。下发环节会跳过、让脚本用它自己已有的配置，与
            # ScriptConfig.set_general 同口径 —— 这里一旦 return，跳过逻辑就永远
            # 走不到，用户看到的仍是「未找到配置文件」的死结。
            logger.warning(
                "MAS 中尚未保存该账号的通用脚本配置，本次将使用脚本自身已有配置；"
                "如需由 MAS 下发配置，请先在账号配置页完成 「通用配置」 步骤"
            )
        return "Pass"

    async def prepare(self):

        self.general_process_manager = ProcessManager()
        self.wait_event = asyncio.Event()
        self.user_start_time = datetime.now()
        self.log_start_time = datetime.now().astimezone()
        self.log_start_at = time.monotonic()

        script_path = self.script_config.Script.ScriptPath
        if script_path is None:
            raise ValueError("ScriptPath未配置，请检查路径设置")
        self.script_path = script_path

        arguments_list = []
        path_list = []

        for argument in [
            part.strip()
            for part in str(self.script_config.Script.Arguments).split("|")
            if part.strip()
        ]:
            arg_parts = [
                part.strip() for part in argument.split("%", 1) if part.strip()
            ]

            path_list.append(
                (
                    self.script_path / arg_parts[0]
                    if len(arg_parts) > 1
                    else self.script_path
                ).resolve()
            )
            arguments_list.append(shlex.split(arg_parts[-1]))

        self.script_exe_path = path_list[0] if len(path_list) > 0 else self.script_path
        self.script_arguments = arguments_list[0] if len(arguments_list) > 0 else []

        self.script_target_process_info = (
            ProcessInfo(
                name=self.script_config.Script.TrackProcessName or None,
                exe=self.script_config.Script.TrackProcessExe or None,
                cmdline=shlex.split(
                    self.script_config.Script.TrackProcessCmdline,
                    posix=sys.platform == "darwin",
                )
                or None,
            )
            if self.script_config.Script.IfTrackProcess
            else None
        )

        script_log_path = self.script_config.Script.LogPath
        if script_log_path is None:
            raise ValueError("LogPath未配置，请检查路径设置")
        self.script_log_path = script_log_path
        fmt = self.script_config.Script.LogPathFormat
        self.locator = LogLocator(script_log_path, fmt)
        if self.locator.prefix and not self.locator.prefix.match(script_log_path.stem):
            logger.warning(
                f"LogPathFormat 与 LogPath 不匹配: {fmt} vs {script_log_path}"
            )

        self.game_path = client_executable_path(self.script_config)
        self.game_url = self.script_config.Game.URL
        self.game_process_name = self.script_config.Game.ProcessName
        self.log_time_range = (
            self.script_config.Script.LogTimeStart - 1,
            self.script_config.Script.LogTimeEnd,
        )
        # 成功/失败标志：按显式模式编译，Split 为存量「|」分隔关键字子串包含，
        # Regex 为整条正则；非法正则视为已配置但永不命中，不中断任务执行
        script = self.script_config.Script
        self.log_signs = {
            "success": compile_log_signs(script.SuccessLog, script.SuccessLogMode),
            "failure": compile_log_signs(script.ErrorLog, script.ErrorLogMode),
        }
        for key, name in (("success", "成功"), ("failure", "失败")):
            if self.log_signs[key].invalid:
                logger.warning(f"通用脚本{name}日志正则语法错误，该标志将不会命中")
        # 日志预处理：受 LogHookEnabled 总开关控制，关闭时保留规则但不挂接
        self.log_line_hook = (
            make_line_hook(self.script_config.Script.LogHookRules)
            if self.script_config.Script.LogHookEnabled
            else None
        )
        # 推送日志采集：受 PushLogEnabled 总开关控制，关闭时保留配置但不采集；
        # 仅使用高级模式（PushLogPatterns，JSON）进行采集，供任务结束后追加到推送报告
        self.push_log_enabled = bool(self.script_config.Script.PushLogEnabled)
        self.push_log_patterns_compiled = (
            load_patterns(self.script_config.Script.PushLogPatterns)
            if self.push_log_enabled
            else []
        )
        self.push_log_buffer: list[tuple[str, str]] = []
        self._push_log_processed = 0
        # 进程防抖：是否曾观测到跟踪进程在运行；启动宽限期内进程未出现不判定结束，
        # 避免残留进程收尾日志触发回调时误判成功
        self._process_seen = False
        self.general_log_monitor = LogMonitor(
            self.log_time_range,
            self.script_config.Script.LogTimeFormat,
            self.check_log,
            line_hook=self.log_line_hook,
        )

        self.run_complete = False
        if self.plan_template_dir is not None:
            save_plan_config(
                source=self.plan_template_dir,
                destination=self.mas_config_dir,
                mode="Folder",
            )

    def _resolve_log_file_path(self) -> Path:
        return self.script_log_path

    def _note_launch_arguments_skipped(self) -> None:
        """游戏已在运行时不会重复启动，配了启动参数的用户要知道这轮没生效。"""

        arguments = str(self.script_config.Game.Arguments or "").strip()
        if arguments:
            logger.info(f"检测到游戏已在运行，本轮不会应用启动参数（{arguments}）")

    async def main_task(self):
        """自动代理模式主逻辑"""

        # 初始化每日代理状态
        self.curdate = datetime.now(tz=UTC4).strftime("%Y-%m-%d")
        if self.cur_user_config.Data.LastProxyDate.strftime("%Y-%m-%d") != self.curdate:
            self.cur_user_config.Data.LastProxyDate = datetime.now(tz=UTC4)
            await self.cur_user_config.commit()
            self.cur_user_config.Data.ProxyTimes = 0
            await self.cur_user_config.commit()

        self.check_result = await self.check()
        if self.check_result != "Pass":
            if self.cur_user_item.status == "异常":
                # 设备失效在账号预检时才确认，未进入执行的账号不会走常规历史收尾。
                await record_resource_failure(
                    self.script_info,
                    self.cur_user_item,
                    stage="账号",
                    error=ValueError(self.check_result),
                )
                await Publisher.send(
                    id=self.task_info.task_id,
                    type=protocol.TASK_NOTICE,
                    data=WSTaskNoticeData(
                        level="error",
                        message=f"账号 {self.cur_user_item.name} 检查未通过: {self.check_result}",
                    ),
                )
            elif self.cur_user_item.status == "跳过":
                reason = self.check_result
                await self.cur_user_item.add_log_record(
                    datetime.now().astimezone(),
                    LogRecord(status=reason, content=[reason]),
                )
                line = f"{self.script_info.name} - {self.cur_user_item.name}: {reason}"
                await push_dispatch_log(self.script_info, line)
                await self.send_notice(level="info", message=line)
            return

        await self.prepare()
        # 任务前脚本每账号一次，先于全部重试；后置脚本由收尾阶段成对执行
        await self.run_user_scripts_before()

        logger.info(f"开始代理账号: {self.cur_user_uid}")
        await self.cur_user_item.set_state(status="运行")

        for i in range(self.script_config.Run.RunTimesLimit):
            if self.run_complete:
                break
            self._attempt_started = False
            begin_attempt(self, i + 1)
            logger.info(
                f"账号 {self.cur_user_item.name} - 尝试次数: {i + 1}/{self.script_config.Run.RunTimesLimit}"
            )
            self.log_start_time = datetime.now().astimezone()
            self.log_start_at = time.monotonic()
            self.cur_user_log = LogRecord()
            self.cur_user_log = await self.cur_user_item.add_log_record(
                self.log_start_time, self.cur_user_log
            )
            # 重置推送日志采集状态：每次重试只保留当次尝试采集的进程信息
            self.push_log_buffer.clear()
            self._push_log_processed = 0
            self._process_seen = False
            # 多行匹配器跨尝试复用，清空残留窗口状态，避免上一次未闭合窗口吞并本次日志
            for _matcher in self.push_log_patterns_compiled:
                _reset = getattr(_matcher, "reset", None)
                if _reset is not None:
                    _reset()

            # 启动游戏/模拟器（关闭游戏由 Game.CloseOnFinish 独立控制）
            if self.game_manager is not None and self.script_config.Game.Enabled:
                await self.script_info.set_log("正在启动游戏 / 模拟器")
                try:
                    if isinstance(self.game_manager, ProcessManager):
                        if self.script_config.Game.Type == "URL":
                            if self.game_process_name and await has_process_window(
                                self.game_process_name
                            ):
                                logger.info(
                                    f"检测到游戏进程已在运行，跳过由 MAS 重复启动游戏: {self.game_process_name}"
                                )
                                self._note_launch_arguments_skipped()
                            else:
                                logger.info(
                                    f"启动游戏: {self.game_process_name}, 参数{self.game_url}"
                                )
                                with operation(self, "start_game"):
                                    await self.game_manager.open_protocol(
                                        self.game_url,
                                        ProcessInfo(name=self.game_process_name),
                                    )
                            await self._wait_game_window_ready(
                                ProcessInfo(name=self.game_process_name)
                            )
                        else:
                            if self.game_path is None:
                                raise ValueError("游戏路径未配置，请检查路径设置")
                            game_process_name = self.game_path.name
                            if game_process_name and await has_process_window(
                                game_process_name
                            ):
                                logger.info(
                                    f"检测到游戏进程已在运行，跳过由 MAS 重复启动游戏: {game_process_name}"
                                )
                                self._note_launch_arguments_skipped()
                            else:
                                logger.info(
                                    f"启动游戏: {self.game_path}, 参数: {self.script_config.Game.Arguments}"
                                )
                                with operation(self, "start_game"):
                                    await self.game_manager.open_process(
                                        self.game_path,
                                        *str(self.script_config.Game.Arguments).split(
                                            " "
                                        ),
                                        breakaway=True,
                                    )
                                await self.script_info.set_log(
                                    f"正在等待游戏完成启动\n"
                                    f"最多等待{self.script_config.Game.WaitTime or 60}秒"
                                )
                            await self._wait_game_window_ready(
                                ProcessInfo(name=game_process_name)
                            )
                    elif isinstance(self.game_manager, DeviceBase):
                        device_id = game_device_id(
                            self.script_config, device=self.device
                        )
                        logger.info(f"启动模拟器: {device_id}")
                        with operation(self, "start_game"):
                            await self.game_manager.open(device_id)
                except Exception as e:
                    await self.handle_pre_script_error("游戏/模拟器启动失败", e)
                    continue

            await self.set_general()
            logger.info(
                f"运行脚本任务: {self.script_exe_path}, 参数: {self.script_arguments}"
            )

            self.wait_event.clear()
            t = datetime.now()
            with operation(self, "start_script"):
                await launch_script(
                    self.general_process_manager,
                    self.script_exe_path,
                    self.script_arguments,
                    self.script_target_process_info,
                )

            self._attempt_started = True
            # 等待日志文件生成
            await self.script_info.set_log("正在等待脚本日志文件生成")
            target_suffix: int | None = None  # None = 未锁定
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                candidate = self.locator.running_candidate(t)
                if self.locator.prefix:
                    current_suffix = candidate.number if candidate else 0
                    if target_suffix is None:
                        # 首轮锁定：空目录就是 0+1=1（等 -1），有 N 就是 N+1
                        target_suffix = current_suffix + 1

                    if current_suffix >= target_suffix and candidate is not None:
                        self.script_log_path = candidate.path
                        logger.success(
                            f"成功定位到日志文件（按日期前缀）: {self.script_log_path} "
                            f"(suffix={current_suffix})"
                        )
                        break

                    await self.script_info.set_log(
                        f"正在等待脚本日志文件生成（按日期前缀，"
                        f"目标后缀 -{target_suffix}）"
                    )
                    await asyncio.sleep(1)
                elif candidate:
                    self.script_log_path = candidate.path
                    logger.success(f"成功定位到日志文件: {self.script_log_path}")
                    break
                else:
                    await asyncio.sleep(1)
            else:
                # 日志路径是确定性配置错误, 重试只会重复「起游戏 → 等 60 秒 → 杀进程」
                await self.handle_pre_script_error("未找到日志文件")
                break

            point(self, "run")
            await self.general_log_monitor.start_monitor_file(
                self._resolve_log_file_path, self.log_start_time
            )
            await self.wait_event.wait()
            await self.general_log_monitor.stop()

            if self.cur_user_log.status == "Success!":
                self.run_complete = True
                point(self, "run", state="succeeded", key=self._log_result_key)
                logger.info(f"账号: {self.cur_user_uid} - 通用脚本进程完成代理任务")
                await self.script_info.set_log(
                    "检测到通用脚本进程完成代理任务\n正在等待相关程序结束"
                )

                # 成功日志可能先于脚本自己的退出游戏、保存配置等动作。
                # 将原有的 10 秒等待留给脚本收尾；已退出则立即清理。
                if self._log_result_key == "success":
                    for _ in range(10):
                        if not await self.general_process_manager.is_running():
                            break
                        await asyncio.sleep(1)
                await self.kill_managed_process(
                    close_game=self.script_config.Game.Enabled
                )

                # 回写 MAS 配置副本
                if self.script_config.Script.UpdateConfigMode in ("Success", "Always"):
                    await self.update_config()

            else:
                point(self, "run", state="failed", key=self._log_result_key)
                logger.warning(
                    f"账号: {self.cur_user_uid} - 代理任务异常: {self.cur_user_log.status}"
                )
                await self.script_info.set_log(
                    f"{self.cur_user_log.status}\n正在中止相关程序"
                )

                async with asyncio.TaskGroup() as tasks:
                    if i + 1 == self.script_config.Run.RunTimesLimit:
                        await self._request_replay(tasks)
                    # 旧自动启动模式每轮都关闭游戏；仅关闭模式留到任务真正结束再关，
                    # 否则下一轮不会重新启动游戏。
                    await self.kill_managed_process(
                        close_game=self.script_config.Game.Enabled
                    )

                await Notify.send_notice(
                    LocalNotice(
                        title="账号自动代理出现异常！",
                        message=f"账号 {self.cur_user_item.name} 的自动代理出现一次异常",
                        ticker=f"{self.cur_user_item.name}的自动代理出现异常",
                        duration_seconds=3,
                    )
                )

                await asyncio.sleep(10)
                # 回写 MAS 配置副本
                if self.script_config.Script.UpdateConfigMode in ("Failure", "Always"):
                    await self.update_config()

            await asyncio.sleep(3)

    async def handle_pre_script_error(
        self, error_message: str, e: Exception | None = None
    ):

        if e is None:
            logger.warning(f"账号: {self.cur_user_uid} - {error_message}")
            await Publisher.send(
                id=self.task_info.task_id,
                type=protocol.TASK_NOTICE,
                data=WSTaskNoticeData(level="error", message=error_message),
            )
        else:
            logger.opt(exception=True).warning(
                f"账号: {self.cur_user_uid} - {error_message}: {e}"
            )
            await Publisher.send(
                id=self.task_info.task_id,
                type=protocol.TASK_NOTICE,
                data=WSTaskNoticeData(level="error", message=f"{error_message}: {e}"),
            )
        await self.cur_user_log.set_state(content=[f"{error_message}, 无日志记录"])
        await self.cur_user_log.set_state(status=error_message)

        async with asyncio.TaskGroup() as tasks:
            # 日志缺失时脚本已经启动，游戏或模拟器启动失败时不采集。
            await self._request_replay(tasks)
            await self.kill_managed_process(close_game=self.script_config.Game.Enabled)

        await Notify.send_notice(
            LocalNotice(
                title="账号自动代理出现异常！",
                message=f"账号 {self.cur_user_item.name} 自动代理时{error_message}",
                ticker=f"{self.cur_user_item.name}的自动代理出现异常",
                duration_seconds=3,
            )
        )

    async def update_config(self):

        if not self.use_mas_config:
            logger.info("脚本原生配置：跳过回写独立配置")
            return
        if self.plan_template_dir is not None:
            logger.info("通用计划模式：运行结果不回写计划配置")
            return

        config_path_mode = self.script_config.Script.ConfigPathMode
        mas_config_dir = self.mas_config_dir

        # 回写的源是脚本跑完后的现场，只可能有两种真实情况：脚本按自己的逻辑写
        # 出了配置（存在且类型正确），或压根没写（不存在）。类型与模式不符已被
        # GeneralManager.check() 在任务开始前拦掉；运行期间脚本若把这个路径换
        # 成另一种类型，那是不属于受支持契约的现场，跳过并如实记一条警告即可。
        if config_path_mode == "Folder":
            if not self.script_config_path.is_dir():
                logger.warning(
                    f"跳过配置回写: {self.script_config_path} 不是目录, "
                    "无法按 「目录」 模式复制"
                )
                return
            _utils_io.replace_dir(self.script_config_path, mas_config_dir)
        elif config_path_mode == "File":
            if not self.script_config_path.is_file():
                logger.warning(
                    f"跳过配置回写: {self.script_config_path} 不是文件, "
                    "无法按 「文件」 模式复制"
                )
                return
            # Folder 分支靠 copytree 自建目标目录，File 分支的 copy 不会，补上
            mas_config_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy(
                self.script_config_path,
                mas_config_dir / self.script_config_path.name,
            )
        logger.success("通用脚本配置文件已更新")

    async def kill_managed_process(self, *, close_game: bool = True):
        """中止关联进程

        close_game 为 False 时只清理本轮脚本进程，游戏/模拟器留到任务真正结束再关。
        """

        try:
            logger.info(f"中止通用脚本进程: {self.script_exe_path}")
            point(self, "stop_script")
            await self.general_process_manager.kill()
            await stop_previous_script(self.script_exe_path)
        except Exception as e:
            logger.opt(exception=True).warning(f"中止通用脚本进程失败: {e}")
        if (
            close_game
            and self.game_manager is not None
            and self.script_config.Game.CloseOnFinish
        ):
            logger.info("中止游戏/模拟器进程")
            point(self, "stop_game")
            try:
                if isinstance(self.game_manager, ProcessManager):
                    # 仅关闭模式不会经过协议启动，ProcessManager 里没有跟踪到进程；
                    # 直接 kill 是空操作，先按当前会话唯一的同名目标补上绑定。
                    if (
                        self.script_config.Game.Type == "URL"
                        and self.game_manager.target_process is None
                        and not self._game_closed
                    ):
                        await self._adopt_running_url_target()
                    if (
                        self.script_config.Game.Type == "URL"
                        and self.game_manager.target_process is not None
                    ):
                        # 已经确认并关闭过游戏，最终收尾不再重新认领同名进程。
                        self._game_closed = True
                    await self.game_manager.kill()
                    if (
                        self.script_config.Game.Type == "Client"
                        and self.script_config.Game.IfForceClose
                    ):
                        if self.game_path is not None:
                            await process.kill_process(self.game_path)
                elif isinstance(self.game_manager, DeviceBase):
                    await self.game_manager.close(
                        game_device_id(self.script_config, device=self.device)
                    )
            except Exception as e:
                logger.opt(exception=True).warning(f"关闭游戏/模拟器失败: {e}")

    async def _adopt_running_url_target(self) -> None:
        """收尾前绑定已在运行的同名 URL 目标进程。

        仅关闭模式不会经过协议启动，ProcessManager 里没有跟踪到任何进程，直接 kill
        是空操作。这里只认当前执行会话里唯一的同名进程；同名歧义时不猜、不强杀。
        """

        process_name = self.game_process_name
        if not process_name:
            logger.info("未配置游戏进程名称，跳过关闭已有 URL 游戏进程")
            return

        def _scan() -> list[tuple[int, float]]:
            candidates: list[tuple[int, float]] = []
            for proc, info in iter_scoped_process_info(
                ["name", "create_time"], current_session_only=True
            ):
                if info.get("name") != process_name:
                    continue
                create_time = info.get("create_time")
                if create_time is None:
                    continue
                candidates.append((proc.pid, create_time))
            return candidates

        candidates = await asyncio.to_thread(_scan)
        if not candidates:
            logger.info(f"未找到正在运行的游戏进程: {process_name}")
            return
        if len(candidates) > 1:
            logger.warning(
                f"当前会话内发现多个同名游戏进程: {process_name}，无法确认应关闭的目标，跳过关闭"
            )
            return
        pid, create_time = candidates[0]
        await self.game_manager.search_process(
            ProcessInfo(pid=pid, name=process_name),
            timeout_seconds=1,
            min_create_time=create_time,
            owned=False,
        )

    async def _wait_game_window_ready(self, target: ProcessInfo) -> None:
        """等游戏窗口真正画出客户区再交给脚本。

        固定等待秒数同样会踩到「窗口已可见、引擎还在初始化」的启动阶段，那时
        脚本的截图是空图；这里改成等窗口就绪，就绪即继续，到上限才报错。
        目标为空（通用脚本允许不填进程名）时没有可等的东西，按原样等一小会儿。
        """

        if not (target.name or target.exe):
            await asyncio.sleep(2)
            return
        await wait_process_window_ready(target, self.script_config.Game.WaitTime)

    async def set_general(self) -> None:
        """配置通用脚本运行参数"""
        logger.info("开始配置脚本运行参数: 自动代理")

        # 配置前关闭可能未正常退出的脚本进程
        await stop_previous_script(self.script_exe_path)

        if not self.use_mas_config:
            logger.info("脚本原生来源配置：跳过写入脚本配置")
            return

        mas_config_dir = self.mas_config_dir
        # 只有固定配置可能被运行回写；计划运行副本由当天模板重新生成。
        if self.plan_template_dir is None:
            from .tools.backup_archive import archive_mas_runtime_backup

            archive_mas_runtime_backup(
                self.script_info.script_id, str(self.cur_user_uid), mas_config_dir
            )

        config_path_mode = self.script_config.Script.ConfigPathMode

        # MAS 侧还没为这个账号存过配置时（新建账号后直接跑自动代理）跳过下发、
        # 让脚本用它自己的配置 —— 与 ScriptConfig.set_general 同口径。路径模式
        # 与目标类型的匹配已由 GeneralManager.check() 在任务开始前断言过。
        if config_path_mode == "Folder":
            if not mas_config_dir.is_dir():
                logger.warning("MAS 中尚无该账号的配置, 跳过配置下发")
                return
            _utils_io.swap_in_dir(
                mas_config_dir,
                self.script_config_path,
            )
            _utils_io.mark_native_config_injected(
                Config.data_path / self.script_info.script_id / "Temp",
                self.script_config_path,
                script_id=self.script_info.script_id,
            )
        elif config_path_mode == "File":
            mas_config_file = mas_config_dir / self.script_config_path.name
            if not mas_config_file.is_file():
                logger.warning("MAS 中尚无该账号的配置文件, 跳过配置下发")
                return
            shutil.copy(
                mas_config_file,
                self.script_config_path,
            )

        logger.info("脚本运行参数配置完成: 自动代理")

    def _format_push_log(
        self,
        line: str,
        latest_time: datetime,
        content_override: Optional[str] = None,
    ) -> str:
        """从单行日志中提取时间戳并剥离时间前缀，生成推送用日志片段。

        时间戳按 LogTimeStart/LogTimeEnd 与 LogTimeFormat 解析，展示为「HH:MM」；
        解析失败时降级为整行日志内容。
        当 content_override 不为 None 时，直接作为展示内容（用于高级模式提取后的文本），
        跳过时间戳剥离与 OneDragon 前缀清理。
        """
        time_text = ""
        try:
            parsed = strptime(
                line[self.log_time_range[0] : self.log_time_range[1]],
                self.script_config.Script.LogTimeFormat,
                latest_time,
            )
            time_text = parsed.strftime("%H:%M")
        except (IndexError, ValueError):
            pass

        if content_override is not None:
            content = content_override
        else:
            content = (
                line[: self.log_time_range[0]] + line[self.log_time_range[1] :]
            ).strip()
            content = content or line.strip()

            # 剥离 OneDragon 风格的日志元数据前缀（如 `[] [operation.py 429] [INFO]: `），
            # 仅保留指令、节点与返回状态等有效信息
            content = re.sub(r"^(?:\[\]\s*)?\[[^\]]+\]\s*\[\w+\]:\s*", "", content)

        return f"{time_text} - {content}" if time_text else content

    async def check_log(self, log_content: list[str], latest_time: datetime) -> None:
        """日志回调"""

        log = "".join(log_content)
        await self.cur_user_log.set_state(content=log_content)
        await self.script_info.set_log(log)

        # 采集推送日志：先嗅探脚本宿主 @@LOGBOX@@ 回传标记，再按高级模式规则采集
        # 日志轮转/截断时监控器会把 log_contents 重置为更短/全新的列表，
        # 此前累计的 _push_log_processed 落后于新列表长度，切片会跳过恢复后的
        # 前段日志；检测到长度变小即归零游标，从新列表头部重新采集
        if len(log_content) < self._push_log_processed:
            self._push_log_processed = 0
        for line in log_content[self._push_log_processed :]:
            # 脚本宿主回传通道：push 收结果入缓冲、flush 结束回传，均跳过该行
            marker = parse_marker(line)
            if marker is not None:
                op = marker.get("op")
                if op == "push":
                    self.push_log_buffer.append(
                        (
                            marker.get("type") or LOG_TYPE_NORMAL,
                            str(marker.get("text") or ""),
                        )
                    )
                # flush 标记仅表示回传通道结束，无需记录状态；
                # 结果统一在 final_task 写回 push_log
                continue
            # 按推送日志高级模式采集任务进程信息（受总开关控制）
            # 命中规则时以 (日志类型, 提取文本) 形式采集，类型供推送策略过滤
            if self.push_log_enabled and self.push_log_patterns_compiled:
                extracted = apply_patterns(
                    line, matchers=self.push_log_patterns_compiled
                )
                if extracted is not None:
                    log_type, text = extracted
                    self.push_log_buffer.append(
                        (
                            log_type,
                            self._format_push_log(
                                line, latest_time, content_override=text
                            ),
                        )
                    )
        self._push_log_processed = len(log_content)

        # 成功/失败标志按配置模式（子串包含 / 正则）在日志全文中查找
        if hit := match_log_signs(log, self.log_signs, key="success"):
            status, key = "Success!", hit.key
        elif self.is_log_stalled(
            latest_time, minutes=self.script_config.Run.RunTimeLimit
        ):
            status, key = "脚本进程超时", "log_timeout"
        elif hit := match_log_signs(log, self.log_signs, key="failure"):
            status, key = f"异常日志: {hit.text}", hit.key
        elif await self.general_process_manager.is_running():
            self._process_seen = True
            status, key = "通用脚本正常运行中", ""
        elif (
            not self._process_seen
            and time.monotonic() - self.log_start_at < _PROCESS_START_GRACE_SECONDS
        ):
            # 启动器拉起工作进程和残留进程收尾期间，不据此判定任务结束。
            status, key = "通用脚本正常运行中", ""
        elif self.log_signs["success"].configured:
            status, key = "脚本在完成任务前退出", "process_exit"
        else:
            # 未配置成功标记时，仅以进程退出为准；快速脚本可能从未被轮询到。
            status, key = "Success!", "process_exit"
        await self.cur_user_log.set_state(status=status)
        self._log_result_key = key

        logger.debug(f"通用脚本日志分析结果: {self.cur_user_log.status}")
        if self.cur_user_log.status != "通用脚本正常运行中":
            logger.info(f"通用脚本任务结果: {self.cur_user_log.status}, 日志锁已释放")
            self.wait_event.set()

    async def _request_replay(self, tasks: asyncio.TaskGroup) -> None:
        """正常失败在关进程前采集，异常中止在收尾补发。"""
        if self._attempt_started and self._replay is None and not self.stopped_manually:
            self._replay = tasks.create_task(_failure_replay())
            await asyncio.sleep(0)

    async def final_task(self):

        if self.check_result != "Pass":
            return

        async with asyncio.TaskGroup() as tasks:
            if not self.run_complete:
                await self._request_replay(tasks)
            await self._finish_account(self._replay)

    async def _finish_account(
        self, capture: asyncio.Task[HistoryAttachmentInput | None] | None
    ) -> None:
        # 结束各子任务。准备阶段可能在监控器建立之前就失败，这里只停确实建起来的那一个，
        # 否则 AttributeError 会顶掉最初那个真正的错误，后面的进程清理也一并被吃掉。
        if self.general_log_monitor is not None:
            await self.general_log_monitor.stop()
        await self.kill_managed_process()
        del self.general_process_manager
        self.general_log_monitor = None

        if self.run_complete:
            if (
                self.cur_user_config.Data.ProxyTimes == 0
                and self.cur_user_config.Info.RemainedDay != -1
            ):
                self.cur_user_config.Info.RemainedDay = (
                    self.cur_user_config.Info.RemainedDay - 1
                )
                await self.cur_user_config.commit()
            self.cur_user_config.Data.ProxyTimes = (
                self.cur_user_config.Data.ProxyTimes + 1
            )
            await self.cur_user_config.commit()
            await self.cur_user_item.set_state(status="完成")
            logger.success(f"账号 {self.cur_user_uid} 的自动代理任务已完成")
        else:
            logger.warning(f"账号 {self.cur_user_uid} 的自动代理任务未完成")
            await self.cur_user_item.set_state(status="异常")

        await self.run_user_scripts_after()

        history_records = []
        for t, log_item in self.cur_user_item.iter_history_logs():
            if log_item.status == "通用脚本正常运行中" or (
                self.stopped_manually
                and log_item is self.cur_user_log
                and log_item.status == "未开始监看日志"
            ):
                await log_item.set_state(status="任务被用户手动中止")

            was_cancelled = (
                self.stopped_manually
                and log_item is self.cur_user_log
                and log_item.status == "任务被用户手动中止"
            )
            if len(log_item.content) == 0:
                await log_item.set_state(content=["未捕获到任何日志内容"])
                if not was_cancelled:
                    await log_item.set_state(status="未捕获到日志")

            history_records.append(
                HistoryWrite(
                    time=t.astimezone(UTC4),
                    username=self.cur_user_item.name,
                    script_name=self.script_info.name,
                    status=(
                        "success"
                        if log_item.status == "Success!"
                        else "cancelled"
                        if was_cancelled
                        else "error"
                    ),
                    message=log_item.status,
                    logs="".join(log_item.content),
                )
            )

        # 日志处理结束：强制关闭多行聚合等有状态匹配器的残留窗口，逐条追加
        if self.push_log_enabled and self.push_log_patterns_compiled:
            for log_type, text in flush_patterns(
                matchers=self.push_log_patterns_compiled
            ):
                self.push_log_buffer.append(
                    (
                        log_type,
                        self._format_push_log(
                            "", datetime.now(), content_override=text
                        ),
                    )
                )

        # 将本次采集的推送日志回写到账号项，供调度器聚合到推送报告
        self.user_state(self.cur_user_item).push_log = list(self.push_log_buffer)

        if capture is not None and history_records:
            # 回放被取消时仍要写历史。只等待任务结束，让收尾自身的取消正常传播。
            if not capture.done():
                await asyncio.wait((capture,))
            attachment = None if capture.cancelled() else capture.result()
            if attachment is not None and history_records[-1].status == "error":
                history_records[-1].attachments.append(attachment)
        for record in history_records:
            try:
                await History.record(record)
            except HistorySaveError as error:
                state = (
                    "记录已保存，部分内容归档失败"
                    if error.record_saved
                    else "记录未保存"
                )
                logger.warning(f"历史{state}：{error}")
            except Exception as error:
                logger.warning(f"历史保存失败：{error}")

        if self.run_complete:
            await Notify.send_notice(
                LocalNotice(
                    title="成功完成一个自动代理任务！",
                    message=f"已完成账号 {self.cur_user_item.name} 的自动代理任务",
                    ticker=f"已完成 {self.cur_user_item.name} 的自动代理任务",
                    duration_seconds=3,
                )
            )

        aggregate = aggregate_data(
            [
                HistoryAggregationItem(time=record.time, data=record.data)
                for record in history_records
            ]
        )
        statistics = {key: value.value for key, value in aggregate.data.items()}
        statistics["user_info"] = self.cur_user_item.name
        statistics["start_time"] = self.user_start_time.strftime("%Y-%m-%d %H:%M:%S")
        statistics["end_time"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        statistics["user_result"] = (
            "代理任务全部完成" if self.run_complete else self.cur_user_item.result
        )

        # 判断是否成功
        success_symbol = "√" if self.run_complete else "X"

        try:
            text = await asyncio.to_thread(read_notification_text)
            timestamp = datetime.now().strftime("%m-%d")
            title = text.stats_title.format(account=self.cur_user_item.name)
            await Notify.push_statistics_report(
                payload=build_script_statistics_payload(
                    title=f"{timestamp} |{success_symbol}|  {title}",
                    message=statistics,
                    result_label=text.stats_result,
                    text=text,
                    text_result=text.stats_done if self.run_complete else None,
                ),
                user_config=self.cur_user_config,
                task_info=self.task_info,
            )
        except Exception as e:
            logger.opt(exception=True).warning(f"推送通知时出现异常: {e}")
            await Publisher.send(
                id=self.task_info.task_id,
                type=protocol.TASK_NOTICE,
                data=WSTaskNoticeData(
                    level="error", message=f"推送通知时出现异常: {e}"
                ),
            )

    async def on_crash(self, e: Exception):
        await self.cur_user_item.set_state(status="异常")
        logger.opt(exception=True).warning(f"自动代理任务出现异常: {e}")
        await Publisher.send(
            id=self.task_info.task_id,
            type=protocol.TASK_NOTICE,
            data=WSTaskNoticeData(level="error", message=f"自动代理任务出现异常: {e}"),
        )
