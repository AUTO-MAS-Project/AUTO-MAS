"""主 MAS 的桌面分身调度和进程范围。"""

import asyncio
import os
from dataclasses import dataclass, replace
from datetime import datetime
from hmac import compare_digest, digest
from time import monotonic, time
from typing import TYPE_CHECKING, Literal, cast
from uuid import UUID

from app.core.change_drain import ChangeGate, TaskAdmissionClosed
from app.models.task import TaskTriggerReason

if TYPE_CHECKING:
    from app.models.config import ScriptConfigType
    from app.models.schema import TaskSelectionNode
    from app.plugin.base.script import DesktopSessionReason
    from app.utils.common.process.session import DesktopProcessTarget


CONTROL_TOKEN = "AUTO_MAS_DESKTOP_CONTROL_TOKEN"
PARENT_CHILD_SESSION = "AUTO_MAS_DESKTOP_PARENT_CHILD_SESSION"

_control_token = os.environ.pop(CONTROL_TOKEN, "")
_parent_child_session = os.environ.pop(PARENT_CHILD_SESSION, "")
CONTROL_HEADER = "x-mas-desktop-session"
# 覆盖停止任务、恢复宿主和注销等待；控制端失联后允许会话重新派发。
_CLOSE_RESERVATION_SECONDS = 180


def task_unavailable_reason(config: object) -> "DesktopSessionReason | None":
    """详情展示是否有可进分身的游戏；实际执行仍按当前账号重新判定。"""
    from app.models.config import ScriptEntry
    from app.models.config.game_binding import GameBindingOwner
    from app.models.script_access import script_users
    from app.models.task import TaskMode
    from app.task.game import game_supports_desktop

    if isinstance(config, ScriptEntry):
        from app.core import Plugin

        declaration = Plugin.script_decl(config)
        if (
            declaration is None
            or TaskMode.AUTO_PROXY not in declaration.supported_modes
        ):
            return "unsupported_config"
    if isinstance(config, GameBindingOwner):
        if game_supports_desktop(config):
            return None
        try:
            if any(
                game_supports_desktop(config, user)
                for user in script_users(cast("ScriptConfigType", config)).values()
            ):
                return None
        except Exception:
            pass
    return "unsupported_config"


async def query_task_reason(config: object):
    """能力只读取宿主游戏实例，不再探测专项私有配置或上游资源。"""
    return task_unavailable_reason(config)


def _selected_account_supports_desktop(
    config: "ScriptConfigType | None", selection: "TaskSelectionNode | None"
) -> bool:
    """登录前排除本轮只会走主桌面的账号，执行时仍按锁内配置复核。"""
    from app.models.config import UserEntry
    from app.models.script_access import script_users
    from app.task.game import game_supports_desktop

    if config is None:
        return False
    try:
        users = script_users(config)
        entries = (
            (users.get(child.uid) for child in selection.children.values())
            if selection is not None and selection.children
            else users.values()
        )
        return any(
            entry is not None
            and (
                entry.info.enabled
                if isinstance(entry, UserEntry)
                else entry.Info.Status and entry.Info.RemainedDay != 0
            )
            and game_supports_desktop(config, entry)
            for entry in entries
        )
    except Exception:
        # 绑定信息无法生成时让主桌面的后续检查器报告实际问题。
        return False


def desktop_selection(
    node: "TaskSelectionNode", day: str | None = None
) -> tuple[bool, frozenset[str] | None]:
    """快照执行意图，只为本轮存在可进分身账号的请求连接分身。"""
    from app.core import Config
    from app.utils.contracts.power import PowerSignal

    all_desktop = False
    if node.uid != "-":
        queue = Config.QueueConfig.get(node.uid)
        if queue is None or queue.Info.ExecutionSession == "main":
            return False, None
        all_desktop = queue.Info.ExecutionSession == "desktop"
        if queue.Info.AfterAccomplish != PowerSignal.NO_ACTION:
            # 显式分身队列继续交给受理入口拒绝不支持的电源操作。
            return all_desktop, None
        items = (
            (
                (queue.QueueItem.get(child.uid), child)
                for child in node.children.values()
            )
            if node.children
            else ((row, None) for row in queue.QueueItem.values())
        )
        today = day or datetime.now().astimezone().strftime("%A")
        selected = [
            (str(item.Info.ScriptId).lower(), child)
            for item, child in items
            if item is not None and today in item.Schedule.Days
        ]
    else:
        selected = [(child.uid.lower(), child) for child in node.children.values()]
    requested = (
        None
        if all_desktop
        else frozenset(
            uid for uid, _ in selected if uid in Config.setting.DesktopSession.Targets
        )
    )
    use_desktop = any(
        (requested is None or uid in requested)
        and _selected_account_supports_desktop(Config.ScriptConfig.get(uid), child)
        for uid, child in selected
    )
    return use_desktop, requested


def authenticated(value: str | None) -> bool:
    return bool(
        _control_token
        and value
        and value.isascii()
        and compare_digest(_control_token, value)
    )


def authenticated_local_tool(
    plugin: str, activation: str, page: str, proof: str
) -> bool:
    """校验 Electron 签发给本机当前工具面板的短期凭据。"""
    issued, _, signature = proof.partition(".")
    if (
        not _control_token
        or len(issued) > 12
        or not issued.isascii()
        or not issued.isdecimal()
    ):
        return False
    if not 0 <= int(time()) - int(issued) <= 10 or not signature.isascii():
        return False
    payload = "\n".join(("local-tool-v1", plugin, activation, page, issued)).encode()
    expected = digest(_control_token.encode(), payload, "sha256").hex()
    return compare_digest(expected, signature)


class DesktopSessionConflict(RuntimeError):
    """当前调度状态不允许该桌面分身操作。"""


class DesktopSessionDisconnected(DesktopSessionConflict):
    """连接桌面分身后可以重试本次任务。"""


@dataclass(frozen=True)
class _CloseReservation:
    session_id: int
    attempt_id: UUID
    expires_at: float


class _DesktopSessionLifecycle:
    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.task_ids: set[UUID] = set()
        self.admitted = 0
        self._scope_generation = 0
        self._close_reservation: _CloseReservation | None = None
        self._released_close_attempts: dict[tuple[int, UUID], float] = {}
        self.scope_state: tuple[int | None, bool] = (None, False)

    def configure_process_scope(self) -> None:
        from app.utils.common.process.session import configure_parent_scope

        if _control_token:
            from app.utils.windows.desktop_session.native import (
                child_session,
                process_session,
            )

            parent_session = process_session(os.getpid())
            self.scope_state = (
                int(_parent_child_session) if _parent_child_session else None,
                False,
            )

            def parent_scope() -> int | None:
                # 断开预览后，Windows 仍可保留子会话和其中运行的程序。
                try:
                    return parent_session if child_session() is not None else None
                except OSError:
                    return parent_session

            configure_parent_scope(parent_scope)

    def set_process_scope(self, *, session_id: int | None, connecting: bool) -> None:
        if session_id != self.scope_state[0]:
            from app.core import TaskManager

            self._scope_generation += 1
            TaskManager.detach_desktop(self.task_ids)
            self.admitted = 0
            self._close_reservation = None
        self.scope_state = (session_id, connecting)

    def prune_and_list_tasks(self) -> tuple[UUID, ...]:
        """保留请求登记以便撤回后续意图，只返回正在使用分身的任务。"""

        from app.core import TaskManager

        self.task_ids.intersection_update(TaskManager.task_info)
        return TaskManager.desktop_task_ids(self.task_ids)

    async def execution_state(self) -> tuple[bool, int, bool]:
        from app.core import TaskManager

        async with self.lock:
            idle = not self.prune_and_list_tasks()
            return idle, self.admitted, TaskManager.has_pending_desktop(self.task_ids)

    def _current_close_reservation(self, now: float) -> _CloseReservation | None:
        reservation = self._close_reservation
        if reservation is not None and reservation.expires_at <= now:
            self._close_reservation = None
        return self._close_reservation

    async def close_status(
        self,
        session_id: int,
        mode: Literal["inspect", "idle", "confirmed", "release"],
        *,
        attempt_id: UUID | None = None,
    ) -> tuple[bool, bool | None, bool]:
        """检查关闭条件，允许关闭时锁住该会话的新任务入口。"""
        from app.core import TaskManager
        from app.utils.windows.desktop_session.inventory import has_unmanaged_processes
        from app.utils.windows.desktop_session.native import child_session

        async with self.lock:
            has_tasks = bool(self.prune_and_list_tasks())
            now = monotonic()
            reservation = self._current_close_reservation(now)
            self._released_close_attempts = {
                key: deadline
                for key, deadline in self._released_close_attempts.items()
                if deadline > now
            }
            if mode != "inspect":
                if attempt_id is None:
                    raise ValueError("关闭请求缺少操作标识")
                attempt = (session_id, attempt_id)
                owned = reservation is not None and attempt == (
                    reservation.session_id,
                    reservation.attempt_id,
                )
                if mode == "release":
                    # 释放可能比超时的请求更早到达，阻止迟到的同一次请求重新加锁。
                    self._released_close_attempts[attempt] = (
                        now + _CLOSE_RESERVATION_SECONDS
                    )
                    if owned:
                        self._close_reservation = None
                    return has_tasks, None, False
                if attempt in self._released_close_attempts or (
                    reservation is not None and not owned
                ):
                    return has_tasks, None, False
            try:
                matches = child_session() == session_id
            except OSError:
                return has_tasks, None, False
            # 已消失或已替换的会话仍需收尾旧预览，宿主会再次核对注销目标。
            if not matches and mode != "confirmed":
                return has_tasks, None, False
            unmanaged = (
                None if mode == "confirmed" else has_unmanaged_processes(session_id)
            )
            reserved = mode == "confirmed" or (
                mode == "idle"
                and not has_tasks
                and not TaskManager.has_pending_desktop(self.task_ids)
                and unmanaged is False
            )
            if reserved and attempt_id is not None:
                self._close_reservation = _CloseReservation(
                    session_id, attempt_id, now + _CLOSE_RESERVATION_SECONDS
                )
            return has_tasks, unmanaged, reserved

    async def stop_tasks(self) -> bool:
        from app.core import TaskManager

        async with self.lock:
            active = self.prune_and_list_tasks()
            if self._current_close_reservation(monotonic()) is None:
                TaskManager.detach_desktop(self.task_ids)
            await asyncio.gather(*(TaskManager.stop(uid) for uid in active))
            return not self.prune_and_list_tasks()

    def _routing_target(self) -> "DesktopProcessTarget":
        target = self._connected_target()
        generation = self._scope_generation

        def can_enter() -> bool:
            # 同一会话的关闭预约可释放；已断开的会话即使复用 ID 也不可恢复。
            reservation = self._current_close_reservation(monotonic())
            return (
                generation == self._scope_generation
                and (reservation is None or reservation.session_id != target.session_id)
                and target.can_enter()
            )

        return replace(target, can_enter=can_enter)

    def preview_target(self, session_id: int) -> "DesktopProcessTarget":
        target = self._connected_target()
        if target.session_id != session_id:
            raise DesktopSessionDisconnected("桌面分身连接已变更")
        return target

    def _connected_target(self) -> "DesktopProcessTarget":
        session_id, connecting = self.scope_state
        reservation = self._current_close_reservation(monotonic())
        if reservation is not None and reservation.session_id == session_id:
            raise DesktopSessionConflict("桌面分身正在关闭")
        if session_id is None or connecting:
            raise DesktopSessionDisconnected("桌面分身连接已断开")

        from app.core import Config
        from app.utils.common.process.session import DesktopProcessTarget
        from app.utils.windows.desktop_session.native import (
            child_session,
            session_state,
        )

        def native_session_active() -> bool:
            # 原生关闭可能已完成，但宿主清空 process-scope 的通知未送达。
            try:
                return child_session() == session_id and session_state(session_id) == 0
            except (OSError, RuntimeError):
                return False

        if not native_session_active():
            raise DesktopSessionDisconnected("桌面分身连接已断开")
        return DesktopProcessTarget(
            session_id,
            Config.source_path,
            Config.work_path,
            can_enter=native_session_active,
        )

    async def start_configured_task(
        self,
        node: "TaskSelectionNode",
        *,
        trigger: TaskTriggerReason = TaskTriggerReason.MANUAL,
        require_desktop: bool = False,
    ) -> UUID:
        """按队列策略快照分身意图，实际桌面由执行中的账号游戏决定。"""
        from app.core import Config, TaskManager
        from app.models.task import TaskMode
        from app.utils.common.process.session import (
            desktop_process_target,
            desktop_script_ids,
        )

        ChangeGate.check_accepting()
        async with self.lock:
            ChangeGate.check_accepting()
            day = datetime.now().astimezone().strftime("%A")
            use_desktop, script_ids = desktop_selection(node, day)
            if require_desktop and not use_desktop:
                queue = Config.QueueConfig.get(node.uid)
                configured = bool(script_ids) or (
                    queue is not None and queue.Info.ExecutionSession == "desktop"
                )
                # 等待登录期间绑定可能变化；仍保留分身设置时允许按新资格回主桌面。
                if not configured:
                    raise DesktopSessionConflict("本次任务已不再配置为在桌面分身执行")
            generation = self._scope_generation
            target = self._routing_target() if use_desktop else None
            token = desktop_process_target.set(target)
            selection_token = desktop_script_ids.set(script_ids)
            try:
                task_id = await TaskManager.start(
                    TaskMode.AUTO_PROXY, {0: node}, trigger=trigger, schedule_day=day
                )
            finally:
                desktop_script_ids.reset(selection_token)
                desktop_process_target.reset(token)
            if target is not None and generation == self._scope_generation:
                self.prune_and_list_tasks()
                self.task_ids.add(task_id)
                self.admitted += 1
            return task_id

    async def dispatch_queues(
        self,
        queue_ids: list[UUID],
        *,
        preview_only: bool,
        main_session_queue_ids: set[UUID],
        account_scopes: dict[UUID, dict[UUID, list[UUID]]] | None = None,
    ) -> list[dict[str, str]]:
        """预览运行位置，或按确认的会话派发所选队列和托管。"""
        from app.core import Config, TaskManager
        from app.core.task_manager import UnsupportedDesktopTask, script_config_name
        from app.models.schema import TaskSelectionNode
        from app.models.task import TaskMode
        from app.utils import get_logger
        from app.utils.common.process.session import (
            desktop_process_target,
            desktop_script_ids,
        )
        from app.utils.contracts.power import PowerSignal

        logger = get_logger("桌面分身")
        results = []
        async with self.lock:
            generation = self._scope_generation
            desktop = (
                self._routing_target()
                if preview_only or not ChangeGate.active
                else None
            )
            if not preview_only:
                self.prune_and_list_tasks()
            for uid in dict.fromkeys(queue_ids):
                queue = Config.QueueConfig.get(uid)
                script = Config.ScriptConfig.get(uid) if queue is None else None
                target = queue if queue is not None else script
                item = {
                    "queueId": str(uid),
                    "taskId": "",
                    "targetKind": "queue"
                    if queue is not None
                    else "script"
                    if script is not None
                    else "unknown",
                    "code": "",
                    "label": queue.Info.Name
                    if queue is not None
                    else script_config_name(script)
                    if script is not None
                    else str(uid),
                }
                results.append(item)
                if not preview_only and ChangeGate.active:
                    item.update(
                        code="dispatch_failed", reason="environment_change_pending"
                    )
                    continue
                if target is None:
                    item["code"] = "target_missing"
                    continue
                if (
                    queue is not None
                    and queue.Info.ExecutionSession == "desktop"
                    and queue.Info.AfterAccomplish != PowerSignal.NO_ACTION
                ):
                    item["code"] = "power_action"
                    continue
                try:
                    node = (
                        {"uid": str(uid)}
                        if queue is not None
                        else {"uid": "-", "children": {0: {"uid": str(uid)}}}
                    )
                    entries_scope = (account_scopes or {}).get(uid)
                    if entries_scope is not None:
                        if not entries_scope or (
                            queue is None and set(entries_scope) != {uid}
                        ):
                            raise ValueError("本次账号选择与启动目标不匹配")
                        node["children"] = {
                            index: {
                                "uid": str(entry),
                                "children": {
                                    n: {"uid": str(user)}
                                    for n, user in enumerate(users)
                                },
                            }
                            for index, (entry, users) in enumerate(
                                entries_scope.items()
                            )
                        }
                    day = datetime.now().astimezone().strftime("%A")
                    use_desktop, script_ids = (
                        desktop_selection(TaskSelectionNode.model_validate(node), day)
                        if queue is not None
                        else (True, None)
                    )
                    in_main_session = uid in main_session_queue_ids or not use_desktop
                    if in_main_session:
                        item["executionSession"] = "main"
                    if preview_only:
                        entries = (
                            [
                                Config.ScriptConfig.get(row.Info.ScriptId)
                                for row in queue.QueueItem.values()
                                if row.Info.ScriptId != "-"
                            ]
                            if queue is not None
                            else [script]
                        )
                        if any(entry is None for entry in entries):
                            item["code"] = "dispatch_failed"
                        continue
                    scope = desktop_process_target.set(
                        None if in_main_session else desktop
                    )
                    selection_scope = desktop_script_ids.set(script_ids)
                    try:
                        task_id = await TaskManager.start(
                            TaskMode.AUTO_PROXY, {0: node}, schedule_day=day
                        )
                    finally:
                        desktop_script_ids.reset(selection_scope)
                        desktop_process_target.reset(scope)
                    if not in_main_session and generation == self._scope_generation:
                        self.task_ids.add(task_id)
                        self.admitted += 1
                    item["taskId"] = str(task_id)
                except TaskAdmissionClosed as exc:
                    item.update(code="dispatch_failed", reason=exc.reason)
                except UnsupportedDesktopTask as exc:
                    item.update(code="unsupported_target", reason=exc.reason)
                except (RuntimeError, ValueError) as exc:
                    logger.warning(f"任务 {uid} 派发失败: {exc}")
                    item["code"] = "dispatch_failed"
        return results


DesktopSessionLifecycle = _DesktopSessionLifecycle()
