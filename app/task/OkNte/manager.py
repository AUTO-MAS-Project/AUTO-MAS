#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team
#
#   This file is part of AUTO-MAS.
#
#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of
#   the License, or (at your option) any later version.
#
#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty
#   of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See
#   the GNU Affero General Public License for more details.
#
#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.
import shutil
import uuid
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from tempfile import mkdtemp

import app.core.notify.report as _node_report
from app.config import ConfigCollection, config_manager
from app.core import Config, Notify, Publisher
from app.core.ws import protocol
from app.models.config import OkNteConfig, OkNteUserConfig
from app.models.notification.report import TaskResultReport, UserReportText
from app.models.schema import WSTaskNoticeData
from app.models.task import ScriptItem, UserItem
from app.task.client import ClientProcess
from app.task.manager_base import ScriptManagerBase
from app.task.proxy_helpers import user_uses_native_base, user_uses_quick_config
from app.utils import LOG_TYPE_ERROR, TASK_MODE_ZH, get_logger, log_box
from app.utils import io as _utils_io

from .AutoProxy import AutoProxyTask
from .ScriptConfig import ScriptConfigTask
from .tools.backup_archive import archive_native_backup
from .tools.native_config import (
    collect_safe_native_json_names,
    config_file_fingerprint,
    record_snapshot_safe_names,
)
from .tools.runtime import OkNteProcessManager

logger = get_logger("OK-NTE 调度器")

METHOD_BOOK: dict[str, type[AutoProxyTask | ScriptConfigTask]] = {
    "AutoProxy": AutoProxyTask,
    "ScriptConfig": ScriptConfigTask,
}


class OkNteManager(ScriptManagerBase):
    """OK-NTE 控制器（ok-script 线）"""

    maintenance_message = "异环正在维护"
    # 公告数据尚未接入，沿用 AutoProxy 的游戏画面检测。

    def __init__(self, script_info: ScriptItem):
        super().__init__()

        if script_info.task_info is None:
            raise RuntimeError("ScriptItem 未绑定到 TaskItem")

        self.task_info = script_info.task_info
        self.script_info = script_info
        self.check_result = "-"
        self.temp_path: Path | None = None
        self.script_config_path: Path | None = None
        self.script_config: OkNteConfig | None = None
        self.user_config: ConfigCollection[OkNteUserConfig] | None = None
        self.game_manager: ClientProcess | None = None
        self.had_original_script_config = False
        self._snapshot_prepared = False
        self._config_handoff_blocked = False
        self.crashed = False
        self.plan_locks = []

    async def check(self) -> str:
        if self.execution_mode not in METHOD_BOOK:
            return "不支持的任务模式, 请检查任务配置！"

        script_uid = uuid.UUID(self.script_info.script_id)
        script_config = Config.ScriptConfig[script_uid]
        if not isinstance(script_config, OkNteConfig):
            return "托管配置类型错误, 不是 OK-NTE 类型"

        if self.execution_mode == "ScriptConfig":
            if (
                not script_config.Info.RootPath
                or not script_config.Info.RootPath.is_dir()
            ):
                return "请设置 OK-NTE 脚本路径"
            if (
                not script_config.Script.ScriptPath
                or not script_config.Script.ScriptPath.is_file()
            ):
                return "请设置 OK-NTE 脚本路径"
            if not str(script_config.Script.ConfigPath or "").strip():
                return "请设置 OK-NTE 配置路径"
            if self.task_info.user_id and self.task_info.user_id != "Default":
                try:
                    user_uid = uuid.UUID(self.task_info.user_id)
                except ValueError:
                    return "OK-NTE 账号不存在，请刷新后重试"
                if user_uid not in script_config.UserData:
                    return "OK-NTE 账号不存在，请刷新后重试"

        # AutoProxy 模式只做账号列表可用性校验；逐账号配置文件检查放到 AutoProxyTask.check()
        if self.execution_mode == "AutoProxy":
            if not self.script_info.user_list:
                await self.script_info.set_users(
                    self.build_proxy_user_list(
                        Config.ScriptConfig[script_uid].UserData.items()
                    )
                )
            if not self.script_info.user_list:
                return "当前没有可执行的账号，请先添加并启用账号"

        return "Pass"

    async def prepare(self):
        self.begin_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        script_uid = uuid.UUID(self.script_info.script_id)
        self.config_locks[
            Config.ScriptConfig[script_uid].uid
        ] = await self.lock_script_config(Config.ScriptConfig[script_uid])
        script_config = Config.ScriptConfig[script_uid]
        if not isinstance(script_config, OkNteConfig):
            raise TypeError("托管配置类型错误")

        self.script_config = script_config
        from app.models.config import OkNtePlanConfig

        if self.execution_mode == "AutoProxy":
            ids = {
                user.Info.PlanMode
                for _, user in self.selected_user_configs(
                    script_config.UserData.items()
                )
                if user.Info.PlanMode != "Fixed"
            }
            for plan_id in ids:
                plan = Config.PlanConfig[plan_id]
                if not isinstance(plan, OkNtePlanConfig):
                    raise ValueError("所选计划不是 OkNte 计划表")
                self.plan_locks.append((plan, await plan.lock_s()))

        # X 锁覆盖账号集合，运行时直接修改原配置。
        self.user_config = self.script_config.UserData
        logger.success(f"{self.script_info.script_id} 已锁定，OK-NTE 账号配置已提取")

        if self.execution_mode == "ScriptConfig":
            target_user_id = self.task_info.user_id or "Default"
            target_user_name = ""
            with suppress(ValueError):
                target_user_uid = uuid.UUID(target_user_id)
                if target_user_uid in self.user_config:
                    target_user_name = self.user_config[target_user_uid].Info.Name
            await self.script_info.set_users(
                [UserItem(user_id=target_user_id, name=target_user_name, status="等待")]
            )
        else:
            # 构建账号列表：遍历脚本账号，筛选启用且剩余天数不为 0 的；
            # 单独运行指定了用户时只保留该账号
            await self.script_info.set_users(
                self.build_proxy_user_list(self.user_config.items())
            )

        # 进程管理器承接启动与收尾；CloseOnFinish 独立生效，无管理器时也按进程名关闭。
        self.game_manager = None
        if self.script_config.Game.Enabled and (
            self.script_config.Game.LaunchBeforeTask
            or self.script_config.Game.CloseOnFinish
        ):
            self.game_manager = ClientProcess()

        if self.execution_mode in ("AutoProxy", "ScriptConfig"):
            script_config_path = self.script_config.Script.ConfigPath
            if script_config_path is None:
                raise ValueError("ConfigPath未配置，请检查路径设置")
            self.script_config_path = script_config_path
            self.temp_path = Path.cwd() / f"data/{self.script_info.script_id}/Temp"
            await self._recover_previous_run()
            if self.script_config_path.exists():
                self.had_original_script_config = True
                if self.script_config.Script.ConfigPathMode == "Folder":
                    safe_names = collect_safe_native_json_names(self.script_config_path)
                    _utils_io.commit_native_config_snapshot(
                        self.temp_path,
                        self.script_config_path,
                        script_id=self.script_info.script_id,
                    )
                    record_snapshot_safe_names(
                        self.temp_path,
                        script_id=self.script_info.script_id,
                        safe_names=safe_names,
                    )
                elif self.script_config.Script.ConfigPathMode == "File":
                    self.temp_path.mkdir(parents=True, exist_ok=True)
                    backup_file = self.temp_path / "config.temp"
                    shutil.copy(self.script_config_path, backup_file)
                    _utils_io.write_native_config_snapshot(
                        self.temp_path,
                        script_id=self.script_info.script_id,
                        original_exists=True,
                        baseline=config_file_fingerprint(backup_file),
                    )
            else:
                # 即使原配置不存在，也在任何下发前记录基线；延后收尾时留下退出复核凭据。
                self.temp_path.mkdir(parents=True, exist_ok=True)
                _utils_io.write_native_config_snapshot(
                    self.temp_path,
                    script_id=self.script_info.script_id,
                    original_exists=False,
                    baseline="",
                )
            self._snapshot_prepared = True

            # 任务级一次性归档 ok-nte 原生配置（项目级池，指纹去重，失败不
            # 阻断任务）：原生配置物理上跨账号共享，只代表「本轮任务动手前」
            # 的脚本原生状态——set_oknte 里按账号/重试归档会把上一轮下发的
            # MAS 配置误当原生内容挤进保留池，必须在任何下发前归档这一次
            with suppress(Exception):
                archive_native_backup(
                    self.script_config_path, self.script_config.Script.ConfigPathMode
                )

    async def _confirm_script_stopped(self, config: OkNteConfig) -> bool:
        """配置目录可能由不同桌面会话共用，复核所有会话中的脚本进程。"""
        try:
            return await OkNteProcessManager(config).confirm_stopped(all_sessions=True)
        except (OSError, ValueError) as e:
            logger.opt(exception=True).warning(f"无法复核 OK-NTE 进程状态: {e}")
            return False

    async def _recover_previous_run(self) -> None:
        """进程退出后处置上次遗留的原生配置快照。"""
        if self.temp_path is None or not self.temp_path.exists():
            return
        config = self.script_config
        if config is None or self.script_config_path is None:
            raise RuntimeError("OK-NTE 配置快照路径未初始化")
        if not await self._confirm_script_stopped(config):
            raise RuntimeError("无法确认旧 OK-NTE 进程已退出，已保留原配置快照")

        self._recover_config_snapshot(
            self.temp_path,
            self.script_config_path,
            file_mode=config.Script.ConfigPathMode == "File",
        )

    def _recover_config_snapshot(
        self, snapshot_path: Path, live_path: Path, *, file_mode: bool
    ) -> None:
        if file_mode:
            file_snapshot = snapshot_path / "config.temp"
            snapshot = _utils_io.read_native_config_snapshot(
                snapshot_path, expected_script_id=self.script_info.script_id
            )
            if (
                snapshot is not None
                and snapshot.fingerprint_version
                == _utils_io.NATIVE_CONFIG_FINGERPRINT_VERSION
                and (not snapshot.original_exists or file_snapshot.is_file())
            ):
                fingerprint = (
                    config_file_fingerprint(live_path) if live_path.is_file() else None
                )
                if not live_path.exists() or (
                    fingerprint is not None and snapshot.matches_injected(fingerprint)
                ):
                    if snapshot.original_exists:
                        _utils_io.atomic_write(live_path, file_snapshot.read_bytes())
                    elif fingerprint is not None:
                        live_path.unlink()
                    _utils_io.clear_native_config_snapshot(snapshot_path)
                    return
                if fingerprint == snapshot.baseline:
                    _utils_io.clear_native_config_snapshot(snapshot_path)
                    return
            if file_snapshot.is_file():
                # 旧快照或现场来源不明时保留原文件，避免覆盖外部修改。
                backup_dir = Path(
                    mkdtemp(prefix="Temp.unresolved.", dir=snapshot_path.parent)
                )
                shutil.copy2(file_snapshot, backup_dir / file_snapshot.name)
                logger.warning(f"已保留 OK-NTE 原配置文件备份供手动恢复: {backup_dir}")
            _utils_io.clear_native_config_snapshot(snapshot_path)
            return

        result = _utils_io.recover_native_config(
            snapshot_path,
            live_path,
            expected_script_id=self.script_info.script_id,
            preserve_on_mismatch=True,
        )
        if result == "restored":
            logger.info("已恢复上次中断前的 OK-NTE 原始配置")
        elif result == "legacy":
            logger.warning(
                "检测到上次中断残留的 OK-NTE 原生配置快照由旧版本生成, 已改名保留以便手动恢复"
            )
        elif result == "skipped":
            logger.warning(
                "检测到 OK-NTE 原生配置在中断后被改动，已保留当前配置和旧快照"
            )

    async def _restore_script_config_from_temp(self) -> None:
        if not (
            self._snapshot_prepared
            and self.temp_path
            and self.temp_path.exists()
            and self.script_config_path
            and self.script_config
        ):
            return
        if not await self._confirm_script_stopped(self.script_config):
            self._config_handoff_blocked = True
            message = "无法确认旧 OK-NTE 进程已退出，已保留原配置快照"
            logger.warning(message)
            await self.script_info.append_log(f"\n{message}")
            return
        # 复原属于收尾清理, 失败不应掩盖任务本身的异常, 也不应中断后续解锁与回写
        try:
            if self.execution_mode == "ScriptConfig" and not self.task_info.view_only:
                user_id = self.task_info.user_id
                if user_id and user_id != "Default":
                    cfg = self.user_config[uuid.UUID(user_id)]
                    if user_uses_native_base(cfg) and not user_uses_quick_config(cfg):
                        _utils_io.clear_native_config_snapshot(self.temp_path)
                        return
            file_mode = self.script_config.Script.ConfigPathMode == "File"
            if not self.had_original_script_config:
                # 原配置不存在时，只移除能确认为 MAS 注入的内容。
                self._recover_config_snapshot(
                    self.temp_path, self.script_config_path, file_mode=file_mode
                )
                return
            if file_mode:
                file_snapshot = self.temp_path / "config.temp"
                logger.info(f"复原 OK-NTE 脚本配置文件: {file_snapshot}")
                shutil.copy(file_snapshot, self.script_config_path)
            else:
                logger.info(f"复原 OK-NTE 脚本配置文件: {self.temp_path}")
                _utils_io.swap_in_dir(self.temp_path, self.script_config_path)
        except Exception as e:
            logger.opt(exception=True).warning(f"复原 OK-NTE 脚本配置失败: {e}")
            await self.script_info.append_log(
                "\n恢复 OK-NTE 原配置失败，已保留配置快照"
            )
            self._config_handoff_blocked = True
        else:
            _utils_io.clear_native_config_snapshot(self.temp_path)

    async def main_task(self):
        self.check_result = await self.check()
        if self.check_result != "Pass":
            await self.script_info.set_state(status="异常")
            await Publisher.send(
                id=self.task_info.task_id,
                type=protocol.TASK_NOTICE,
                data=WSTaskNoticeData(level="error", message=self.check_result),
            )
            return

        await self.prepare()
        if self.script_config is None or self.user_config is None:
            raise RuntimeError("OK-NTE 账号配置未完成初始化")

        method_cls = METHOD_BOOK[self.execution_mode]
        for _runtime_user_index in range(len(self.script_info.user_list)):
            # 查看会话（view_only）仅 ScriptConfig 模式支持：只读打开原生 GUI
            await self.script_info.set_current_index(_runtime_user_index)
            current_user = self.script_info.user_list[self.script_info.current_index]
            if (
                self.execution_mode == "AutoProxy"
                and not await self.check_user_before_run(
                    current_user, self.user_config[uuid.UUID(current_user.user_id)]
                )
            ):
                continue
            kwargs: dict = dict(
                script_info=self.script_info,
                script_config=self.script_config,  # type: ignore[arg-type]
                user_config=self.user_config,  # type: ignore[arg-type]
                game_manager=self.game_manager,
            )
            if self.execution_mode == "ScriptConfig":
                kwargs["view_only"] = self.task_info.view_only
            method = method_cls(**kwargs)

            sub_check = await method.check()
            if sub_check != "Pass":
                self.check_result = sub_check
                current_user = self.script_info.user_list[
                    self.script_info.current_index
                ]
                await self.notify_user_check_failure(current_user, sub_check)
                continue

            await self.run_user_task(current_user, method)
            if (
                self.execution_mode == "AutoProxy"
                and not await self._confirm_script_stopped(self.script_config)
            ):
                self._config_handoff_blocked = True
                message = "无法确认旧 OK-NTE 进程已退出，已停止处理后续账号"
                logger.warning(message)
                await self.script_info.append_log(f"\n{message}")
                break

    async def final_task(self):
        if self.maintenance_only:
            return

        try:
            await self._restore_script_config_from_temp()

            if self.execution_mode == "AutoProxy" and self.user_config is not None:
                await config_manager.flush()

            if self.crashed:
                await self.script_info.set_state(status="异常")
                return

            if self.check_result != "Pass" and not any(
                user.status == "完成" for user in self.script_info.user_list
            ):
                await self.script_info.set_state(status="异常")
                return

            if self._config_handoff_blocked or any(
                user.status == "异常" for user in self.script_info.user_list
            ):
                await self.script_info.set_state(status="异常")
            elif self.all_users_maintenance_skipped:
                # 画面检测把全部用户判为维护跳过时（公告通道未覆盖的场景），
                # 整体状态记「跳过」而非「完成」
                await self.script_info.set_state(status="跳过")
            else:
                await self.script_info.set_state(status="完成")

            if self.execution_mode == "AutoProxy":
                summary = self.collect_user_results()

                title = f"{datetime.now().strftime('%m-%d')} | {self.script_info.name or '空白'}的{TASK_MODE_ZH[self.execution_mode]}任务报告"
                # 按账号交错组装「账号结果行 + 该账号节点详情」：
                # 多账号任务时各账号节点归属清晰，不再全部平铺。
                # 「失败」类型仅在本次任务存在未完成账号时纳入报告，
                # 与 SendTaskResultTime 的「仅失败时」推送策略自然配合（对齐 ok-ww/通用脚本）。
                # 关闭「是否采集节点详情」的用户在 AutoProxy 侧未启 log_box，push_log
                # 为空，自然只有结果行。
                has_uncompleted = summary.uncompleted_count > 0
                user_result_text = self._render_user_results(
                    has_uncompleted=has_uncompleted
                )
                # 报告正文整块镜像进调度台，未配置推送的用户也能看到节点详情
                if user_result_text:
                    await self.script_info.set_log(
                        f"{self.script_info.log}\n{user_result_text}"
                        if self.script_info.log
                        else user_result_text
                    )
                result = self.build_proxy_report(result_text=user_result_text)

                try:
                    if self.all_users_maintenance_skipped:
                        # 全员维护跳过：推维护通知而非常规代理报告（对齐 MaaEnd）
                        await self.notify_maintenance()
                    else:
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
                            level="error",
                            message=f"推送代理结果时出现异常: {e}",
                        ),
                    )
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
        self.crashed = True
        await self.script_info.set_state(status="异常")
        logger.opt(exception=True).warning(f"OK-NTE任务出现异常: {e}")

        await self._restore_script_config_from_temp()

        try:
            if self.execution_mode == "AutoProxy" and self.user_config is not None:
                await config_manager.flush()
        except Exception:
            logger.opt(exception=True).warning("on_crash 保存账号配置失败")
        await Publisher.send(
            id=self.task_info.task_id,
            type=protocol.TASK_NOTICE,
            data=WSTaskNoticeData(level="error", message=f"OK-NTE任务出现异常: {e}"),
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
