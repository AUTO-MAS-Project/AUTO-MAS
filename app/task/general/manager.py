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
import shutil
import uuid
from contextlib import suppress
from datetime import datetime

import app.core.notify.report as _node_report
from app.config import LockTicket, config_manager
from app.core import Config, GameManager, Notify, Publisher
from app.core.ws import protocol
from app.models.config import GeneralConfig, PlanConfigType
from app.models.emulator import DeviceProvider
from app.models.notification.report import TaskResultReport, UserReportText
from app.models.schema import WSTaskNoticeData
from app.models.task import ScriptItem, UserItem
from app.task.client import ClientProcess, client_executable_path
from app.task.game import game_device_id, game_target_id
from app.task.manager_base import ScriptManagerBase
from app.utils import LOG_TYPE_ERROR, TASK_MODE_ZH, get_logger, log_box
from app.utils import io as _utils_io

from .AutoProxy import AutoProxyTask
from .ScriptConfig import ScriptConfigTask

logger = get_logger("通用调度器")

METHOD_BOOK: dict[str, type[AutoProxyTask | ScriptConfigTask]] = {
    "AutoProxy": AutoProxyTask,
    "ScriptConfig": ScriptConfigTask,
}


class GeneralManager(ScriptManagerBase):
    """通用脚本控制器"""

    def __init__(
        self,
        script_info: ScriptItem,
        *,
        device_provider: DeviceProvider | None = None,
    ):
        super().__init__()

        if script_info.task_info is None:
            raise RuntimeError("ScriptItem 未绑定到 TaskItem")

        self.task_info = script_info.task_info
        self.script_info = script_info
        self.check_result = "-"
        self.plan_locks: list[tuple[PlanConfigType, LockTicket]] = []
        self.external_config_exists = False
        self.external_config_snapshot_ready = False
        self._device_provider = device_provider

    def _needs_game(self, config: GeneralConfig) -> bool:
        # 编辑配置与只读查看均走 ScriptConfig，不启动或关闭游戏。
        return self.execution_mode == "AutoProxy" and (
            config.Game.Enabled or config.Game.CloseOnFinish
        )

    async def check(self) -> str:
        """校验通用脚本配置是否可用"""
        # TODO(插件迁移，#1845)：dev 新增的通用计划日期编辑会话暂不接入；
        # 编辑参数、指定日期校验及模板换入后的保存结果待统一讨论。
        # 同步时不能直接带入依赖 task_info.plan_id/plan_day 的旧执行分支。
        if self.execution_mode not in METHOD_BOOK:
            return "不支持的任务模式, 请检查任务配置！"
        config = Config.ScriptConfig[uuid.UUID(self.script_info.script_id)]
        if not isinstance(config, GeneralConfig):
            return "托管配置类型错误, 不是通用托管类型"
        script, game = config.Script, config.Game
        if not script.ScriptPath:
            return "未填写脚本路径, 请检查托管配置中的脚本路径设置！"
        if script.IfTrackProcess and not (
            script.TrackProcessName
            or script.TrackProcessExe
            or script.TrackProcessCmdline
        ):
            return "开启追踪子进程后, 需至少填写一项追踪进程信息！"
        # 配置路径为空时 Path("") 等价于 Path(".")，后续的快照与清理会落到
        # 程序自身的工作目录上，必须在任务开始前拦下
        if not script.ConfigPath:
            return "未填写配置路径, 请检查托管配置中的配置路径设置！"
        # 路径类型与模式不符属于确定性配置错误，在这里一次性判掉；运行期只再问
        # 「该路径此刻是否存在」（那是脚本进程的领地，只能就地判断，不能预判）。
        if script.ConfigPath.exists():
            mismatch = (
                script.ConfigPathMode == "Folder" and not script.ConfigPath.is_dir()
            ) or (script.ConfigPathMode == "File" and not script.ConfigPath.is_file())
            if mismatch:
                return (
                    f"配置路径与模式不符: 当前为{script.ConfigPathMode}, "
                    f"但 {script.ConfigPath} 不是对应的类型, "
                    "请检查托管配置中的配置路径设置！"
                )
        # 日志路径未填时每轮尝试都会白等 60 秒日志文件再失败, 属于确定性配置错误,
        # 在任务开始前拦下; 目录不存在不在这里拦, 有的脚本首次运行才创建日志目录
        if not script.LogPath:
            return "未填写日志路径, 请检查托管配置中的日志路径设置！"
        if self._needs_game(config):
            if game.Type == "Emulator" and (
                game_target_id(config) == "-" or game_device_id(config) in ["", "-"]
            ):
                return "未完成模拟器配置, 请检查托管配置中的模拟器设置！"
            elif game.Type == "Client":
                game_path = client_executable_path(config)
                target = Config.GameConfig.get(game_target_id(config))
                if (
                    game_path is None
                    and target is not None
                    and target.info.type != "client"
                ):
                    return (
                        "所绑定的游戏目标不是本地游戏客户端，请在托管配置中更换游戏目标"
                    )
                if game_path is None or not game_path.exists():
                    return "未完成游戏配置, 请检查托管配置中的游戏设置！"
            elif game.Type == "URL":
                if not game.ProcessName.strip():
                    return "未填写游戏进程名称, 请检查托管配置中的进程名称设置！"
                if game.Enabled and not game.URL.strip():
                    return "未填写启动 URL, 请检查托管配置中的 URL 设置！"

        return "Pass"

    def _remove_script_config(self) -> bool:
        """清理脚本当前配置路径，避免不同来源的目录文件互相残留。

        Returns:
            bool: 配置路径是否已被清空。目录被脚本进程占用时 rmtree 会在遍历
                途中抛出 PermissionError 并留下半删的目录，这里只忽略残留并如实
                返回结果，由调用方决定后续处理。
        """
        if self.script_config_path.is_dir():
            shutil.rmtree(self.script_config_path, ignore_errors=True)
        elif self.script_config_path.exists():
            try:
                self.script_config_path.unlink()
            except OSError as e:
                logger.opt(exception=True).warning(f"清理脚本原生配置失败: {e}")
        return not self.script_config_path.exists()

    def _recover_previous_run(self) -> None:
        """处置上次崩溃残留的原始配置快照。"""

        result = _utils_io.recover_native_config(
            self.temp_path,
            self.script_config_path,
            expected_script_id=self.script_info.script_id,
        )
        if result == "restored":
            logger.info("已恢复上次中断前的通用脚本原始配置")
        elif result == "legacy":
            logger.warning(
                "检测到上次中断残留的 通用脚本 原生配置快照由旧版本生成, 已改名保留以便手动恢复"
            )
        elif result == "skipped":
            logger.warning(
                "检测到通用脚本原生配置在中断后被改动, 已保留当前配置并丢弃旧快照"
            )

    def _snapshot_external_config(self) -> None:
        """保存脚本原生来源配置，作为账号切换和任务结束时的恢复基线。"""
        self.external_config_exists = self.script_config_path.exists()

        if self.external_config_exists:
            if self.script_config.Script.ConfigPathMode == "Folder":
                _utils_io.commit_native_config_snapshot(
                    self.temp_path,
                    self.script_config_path,
                    script_id=self.script_info.script_id,
                )
            elif self.script_config.Script.ConfigPathMode == "File":
                self.temp_path.mkdir(parents=True, exist_ok=True)
                shutil.copy(self.script_config_path, self.temp_path / "config.temp")

        self.external_config_snapshot_ready = True

    def _restore_external_config(self) -> None:
        """恢复脚本原生来源配置，隔离 MAS 账号配置的运行结果。"""
        if not self.external_config_snapshot_ready:
            return

        if not self.external_config_exists:
            # 任务前原生配置不存在: 现场内容只可能是本任务注入的 MAS 配置
            # (查看会话恢复的备份 / 非原生来源账号的下发), 删除即恢复「不存在」
            # 原状——混合账号时原生来源账号也因此拿到干净的原始现场
            self._remove_script_config()
            logger.info("脚本任务前原生配置不存在, 已清理任务注入的配置")
            return

        if self.script_config.Script.ConfigPathMode == "Folder":
            # 原子换入: 原生目录要么原样要么完整就位, 不出现半删中间态
            _utils_io.swap_in_dir(self.temp_path, self.script_config_path)
        elif self.script_config.Script.ConfigPathMode == "File":
            # 配置路径被脚本进程占用时只能清掉一部分, 此时仍要把快照覆盖回去,
            # 否则用户目录会停在半删状态
            if not self._remove_script_config():
                logger.warning(
                    f"脚本原生来源配置未清理干净, 直接覆盖恢复: {self.script_config_path}"
                )
            self.script_config_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(self.temp_path / "config.temp", self.script_config_path)

    def _cleanup_external_config_snapshot(self) -> None:
        if not self.external_config_snapshot_ready:
            return
        _utils_io.clear_native_config_snapshot(self.temp_path)
        self.external_config_snapshot_ready = False

    async def prepare(self) -> GeneralConfig:
        """运行前准备"""

        # 锁定脚本配置并加载账号配置
        config = Config.ScriptConfig[uuid.UUID(self.script_info.script_id)]
        if not isinstance(config, GeneralConfig):
            raise RuntimeError("托管配置类型错误, 不是通用托管类型")
        self.config_locks[config.uid] = await self.lock_script_config(config)
        self.script_config = config
        self.user_config = self.script_config.UserData
        logger.success(f"{self.script_info.script_id}已锁定, 通用托管配置提取完成")

        script_config_path = self.script_config.Script.ConfigPath
        if script_config_path is None:
            raise ValueError("ConfigPath未配置，请检查路径设置")
        self.script_config_path = script_config_path
        # 原生配置快照与同级 Temp.ready.json 必须一起保留到下次恢复。
        self.temp_path = Config.data_path / self.script_info.script_id / "Temp"

        if self._needs_game(self.script_config):
            if self.script_config.Game.Type == "Emulator":
                if self._device_provider is not None:
                    self.emulator_manager = await self._device_provider(
                        game_target_id(self.script_config)
                    )
                else:
                    self.emulator_manager = await GameManager.get_emulator_instance(
                        game_target_id(self.script_config), device=self.device
                    )
            elif self.script_config.Game.Type in ["Client", "URL"]:
                self.game_process_manager = ClientProcess(self.device)

        # 构建账号列表
        if self.execution_mode == "ScriptConfig":
            await self.script_info.set_users(
                [
                    UserItem(
                        user_id=self.task_info.user_id or "Default",
                        name="",
                        status="等待",
                    )
                ]
            )
        else:
            await self.script_info.set_users(
                self.build_proxy_user_list(self.user_config.items())
            )
            plan_ids = {
                self.user_config[uuid.UUID(user.user_id)].Info.PlanMode
                for user in self.script_info.user_list
            }
            for plan_id in plan_ids - {"Fixed"}:
                plan = Config.PlanConfig[plan_id]
                self.plan_locks.append((plan, await plan.lock_s()))
        logger.info(
            f"账号列表加载完成, 已筛选账号数: {len(self.script_info.user_list)}"
        )

        logger.info(f"记录脚本原生来源配置: {self.script_config_path}")
        self._recover_previous_run()
        self._snapshot_external_config()

        # 任务级一次性归档脚本原生配置（托管级池，指纹去重，失败不阻断
        # 任务）：此刻 ConfigPath 仍是任务动手前的完整现场，必须在任何
        # 换入/写入前归档
        from .tools.backup_archive import archive_native_backup

        with suppress(Exception):
            archive_native_backup(
                self.script_info.script_id,
                self.script_config_path,
                self.script_config.Script.ConfigPathMode,
            )
        return self.script_config

    async def main_task(self):

        self.check_result = await self.check()
        if self.check_result != "Pass":
            logger.warning(f"未通过配置检查: {self.check_result}")
            await Publisher.send(
                id=self.task_info.task_id,
                type=protocol.TASK_NOTICE,
                data=WSTaskNoticeData(level="error", message=self.check_result),
            )
            return

        self.begin_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        script_config = await self.prepare()

        for _runtime_user_index in range(len(self.script_info.user_list)):
            await self.script_info.set_current_index(_runtime_user_index)
            current_user = self.script_info.user_list[self.script_info.current_index]
            if (
                self.execution_mode == "AutoProxy"
                and not await self.check_user_before_run(
                    current_user, self.user_config[uuid.UUID(current_user.user_id)]
                )
            ):
                continue
            task = METHOD_BOOK[self.execution_mode](
                self.script_info,
                script_config,
                self.user_config,
                (
                    self.emulator_manager
                    if script_config.Game.Type == "Emulator"
                    else self.game_process_manager
                )
                if self._needs_game(script_config)
                else None,
            )
            logger.info(
                f"账号 {current_user.user_id} 配置来源: "
                f"{'MAS 配置' if task.use_mas_config else '脚本原生来源配置'}"
            )
            # 没有独立配置的账号也从原生配置起步，不能继承前一账号的运行副本。
            if _runtime_user_index > 0:
                self._restore_external_config()
            try:
                await self.run_user_task(current_user, task)
            finally:
                # 查看会话（viewOnly）不重拍快照：账号级查看会把该账号
                # ConfigFile 下发进原生配置（GUI 所见即备份），重拍会把被
                # 污染的原生存成新快照、覆盖 prepare 时的真实原状，收尾
                # 还原时原生就被固定成备份内容
                if not task.use_mas_config and not self.task_info.view_only:
                    self._snapshot_external_config()

    async def final_task(self):
        """运行结束后的收尾工作"""
        try:
            if self.check_result != "Pass":
                await self.script_info.set_state(status="异常")
                return self.check_result

            logger.info("通用脚本任务已结束, 开始执行后续操作")

            self._restore_external_config()
            self._cleanup_external_config_snapshot()

            if self.execution_mode == "AutoProxy":
                await config_manager.flush()

                summary = self.collect_user_results()

                title = f"{datetime.now().strftime('%m-%d')} | {self.script_info.name or '空白'}的{TASK_MODE_ZH[self.execution_mode]}任务报告"
                # 按账号交错组装「账号结果行 + 该账号进程信息」：
                # 多账号任务时各账号信息归属清晰，不再全部平铺。
                # 「失败」类型条目仅在本次任务存在未完成账号时纳入报告，
                # 与 SendTaskResultTime 的「仅失败时」推送策略自然配合
                has_uncompleted = summary.uncompleted_count > 0
                user_result_text = self._render_user_results(
                    has_uncompleted=has_uncompleted
                )
                result = self.build_proxy_report(result_text=user_result_text)

                try:
                    await Notify.push_proxy_result(
                        title=title,
                        report=TaskResultReport.from_message(result),
                        task_info=self.task_info,
                    )
                except Exception as e:
                    logger.opt(exception=True).warning(f"推送代理结果时出现异常: {e}")
                    await Publisher.send(
                        id=self.task_info.task_id,
                        type=protocol.TASK_NOTICE,
                        data=WSTaskNoticeData(
                            level="error", message=f"推送代理结果时出现异常: {e}"
                        ),
                    )

            await self.script_info.set_state(status="完成")
        finally:
            for plan, ticket in reversed(self.plan_locks):
                await plan.unlock(ticket)
            self.plan_locks.clear()
            script_config = getattr(self, "script_config", None)
            if script_config is not None:
                ticket = self.config_locks.pop(script_config.uid, None)
                if ticket is not None:
                    await script_config.unlock(ticket)

    async def on_crash(self, e: Exception):

        await self.script_info.set_state(status="异常")
        logger.opt(exception=True).warning(f"通用脚本任务出现异常: {e}")
        try:
            self._restore_external_config()
            self._cleanup_external_config_snapshot()
        except Exception as restore_error:
            logger.opt(exception=True).warning(
                f"恢复脚本原生来源配置失败: {restore_error}"
            )
        await Publisher.send(
            id=self.task_info.task_id,
            type=protocol.TASK_NOTICE,
            data=WSTaskNoticeData(level="error", message=f"通用脚本任务出现异常: {e}"),
        )

    def _render_user_results(self, *, has_uncompleted: bool) -> str:
        """本专项选择报告条目和展示模式，公共服务只负责排版。"""
        _report_rows = []
        for _report_user in self.script_info.user_list:
            _entries = [
                item
                if isinstance(item, log_box.LogEntry)
                else log_box.LogEntry.from_legacy(item)
                for item in self.user_state(_report_user).push_log
                if (item.log_type if isinstance(item, log_box.LogEntry) else item[0])
                != LOG_TYPE_ERROR
                or has_uncompleted
            ]
            _mode = self.user_state(_report_user).push_log_mode
            if _mode == "关闭":
                _details = []
            elif _mode == "汇总":
                _details = _node_report.render_aggregate_push_log(_entries)
            else:
                _details = _node_report.render_scatter_push_log(_entries)
            _report_rows.append(
                UserReportText(
                    name=_report_user.name,
                    result=_report_user.result,
                    detail_lines=tuple(_details),
                )
            )
        return _node_report.render_user_result_text(_report_rows)
