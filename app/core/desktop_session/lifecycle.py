"""主 MAS 的桌面分身调度和进程范围。"""

import asyncio
import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from hmac import compare_digest, digest
from time import monotonic, time
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from app.core.change_drain import ChangeGate, TaskAdmissionClosed
from app.models.task import TaskTriggerReason

if TYPE_CHECKING:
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


def _reason_probe(
    config: object, *, defer_io: bool = False
) -> "DesktopSessionReason | None | Callable[[], DesktopSessionReason | None]":
    """同步读取能力参数，按需构造只读取上游资源的检查。"""
    from app.models.config import (
        GeneralConfig,
        ScriptEntry,
    )
    from app.utils import IS_ELEVATED

    if isinstance(config, ScriptEntry):
        from app.core.plugin import Plugin

        if defer_io:
            return Plugin.desktop_session_reason(
                config, elevated=IS_ELEVATED, defer_io=True
            )
        return Plugin.desktop_session_reason(config, IS_ELEVATED)
    if isinstance(config, GeneralConfig):
        if config.Game.Enabled and config.Game.Type == "Emulator":
            return "unsupported_config"
        return None
    return "unsupported_config"


def task_unavailable_reason(config):
    probe = _reason_probe(config)
    return probe() if callable(probe) else probe


def require_task_support(config: object) -> None:
    """在受理或持锁执行前核验分身能力，向请求或任务日志保留原因。"""
    from app.core.task_manager import UnsupportedDesktopTask

    if reason := task_unavailable_reason(config):
        raise UnsupportedDesktopTask(f"当前托管无法在桌面分身执行（{reason}）", reason)


async def query_task_reason(config: object):
    """给详情查询复用同一能力判断，把资源 I/O 放在工作线程。"""
    probe = _reason_probe(config, defer_io=True)
    return await asyncio.to_thread(probe) if callable(probe) else probe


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


def require_desktop_mode() -> None:
    from app.core import Config

    try:
        settings = json.loads(
            (Config.work_path / "config" / "local-rdp.json").read_text(encoding="utf-8")
        )
    except FileNotFoundError:
        return
    except (OSError, ValueError) as exc:
        raise DesktopSessionDisconnected("无法读取会话模式") from exc
    if not isinstance(settings, dict) or settings.get("mode") != "desktop-session":
        raise DesktopSessionDisconnected("当前未启用桌面分身模式")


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
                    require_desktop_mode()
                    return parent_session if child_session() is not None else None
                except (OSError, DesktopSessionDisconnected):
                    # 多用户连接及配置暂不可读时只操作本会话的进程。
                    return parent_session

            configure_parent_scope(parent_scope)

    def set_process_scope(self, *, session_id: int | None, connecting: bool) -> None:
        if session_id is not None or connecting:
            require_desktop_mode()
        if session_id != self.scope_state[0]:
            self.admitted = 0
            self._close_reservation = None
        self.scope_state = (session_id, connecting)

    def prune_and_list_tasks(self) -> tuple[UUID, ...]:
        """丢弃已结束的分身任务登记，返回仍在运行的任务。"""

        from app.core import TaskManager

        self.task_ids.intersection_update(TaskManager.task_info)
        return tuple(self.task_ids)

    async def execution_state(self) -> tuple[bool, int]:
        async with self.lock:
            return not self.prune_and_list_tasks(), self.admitted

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
                mode == "idle" and not has_tasks and unmanaged is False
            )
            if reserved and attempt_id is not None:
                self._close_reservation = _CloseReservation(
                    session_id, attempt_id, now + _CLOSE_RESERVATION_SECONDS
                )
            return has_tasks, unmanaged, reserved

    async def stop_tasks(self) -> bool:
        from app.core import TaskManager

        async with self.lock:
            await asyncio.gather(
                *(TaskManager.stop(uid) for uid in self.prune_and_list_tasks())
            )
            return not self.prune_and_list_tasks()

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
        require_desktop_mode()

        from app.core import Config
        from app.utils.common.process.session import DesktopProcessTarget
        from app.utils.windows.desktop_session.native import (
            child_session,
            session_state,
        )

        if child_session() != session_id or session_state(session_id) != 0:
            raise DesktopSessionDisconnected("桌面分身连接已断开")
        return DesktopProcessTarget(session_id, Config.source_path, Config.work_path)

    async def start_configured_task(
        self,
        node: "TaskSelectionNode",
        *,
        trigger: TaskTriggerReason = TaskTriggerReason.MANUAL,
        require_desktop: bool = False,
    ) -> UUID:
        """队列按自身设置派发；单独启动一个托管时才读取其执行会话。"""
        from app.core import Config, TaskManager
        from app.models.task import TaskMode
        from app.utils.common.process.session import desktop_process_target

        ChangeGate.check_accepting()
        async with self.lock:
            ChangeGate.check_accepting()
            use_desktop = False
            if node.uid != "-":
                queue = Config.QueueConfig.get(node.uid)
                use_desktop = (
                    queue is not None and queue.Info.ExecutionSession == "desktop"
                )
            elif len(node.children) == 1:
                uid = str(node.children[0].uid).lower()
                if uid in Config.setting.DesktopSession.Targets:
                    script = Config.ScriptConfig.get(uid)
                    if script is not None:
                        require_task_support(script)
                        use_desktop = True
            if use_desktop:
                target = self._connected_target()
                self.prune_and_list_tasks()
                token = desktop_process_target.set(target)
                try:
                    task_id = await TaskManager.start(
                        TaskMode.AUTO_PROXY, {0: node}, trigger=trigger
                    )
                finally:
                    desktop_process_target.reset(token)
                self.task_ids.add(task_id)
                self.admitted += 1
                return task_id

        if require_desktop:
            raise DesktopSessionConflict("本次任务已不再配置为在桌面分身执行")
        return await TaskManager.start(TaskMode.AUTO_PROXY, {0: node}, trigger=trigger)

    async def dispatch_queues(
        self,
        queue_ids: list[UUID],
        *,
        preview_only: bool,
        main_session_queue_ids: set[UUID],
    ) -> list[dict[str, str]]:
        """预览运行位置，或按确认的会话派发所选队列和托管。"""
        from app.core import Config, TaskManager
        from app.core.task_manager import UnsupportedDesktopTask, script_config_name
        from app.models.task import TaskMode
        from app.utils import get_logger
        from app.utils.common.process.session import desktop_process_target
        from app.utils.contracts.power import PowerSignal

        logger = get_logger("桌面分身")
        results = []
        async with self.lock:
            desktop = (
                self._connected_target()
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
                    and queue.Info.AfterAccomplish != PowerSignal.NO_ACTION
                ):
                    item["code"] = "power_action"
                    continue
                try:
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
                        else:
                            for entry in entries:
                                if reason := await query_task_reason(entry):
                                    item.update(
                                        code="unsupported_target", reason=reason
                                    )
                                    break
                        continue
                    node = (
                        {"uid": str(uid)}
                        if queue is not None
                        else {"uid": "-", "children": {0: {"uid": str(uid)}}}
                    )
                    in_main_session = uid in main_session_queue_ids
                    scope = desktop_process_target.set(
                        None if in_main_session else desktop
                    )
                    try:
                        task_id = await TaskManager.start(
                            TaskMode.AUTO_PROXY, {0: node}
                        )
                    finally:
                        desktop_process_target.reset(scope)
                    if not in_main_session:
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
