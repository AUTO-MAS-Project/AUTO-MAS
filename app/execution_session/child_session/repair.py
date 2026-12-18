"""管理员权限下的桌面分身配置事务。"""

import os
import socket
import subprocess
import sys
import time
import winreg
from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from queue import Full, Queue
from threading import Thread
from typing import Literal
from uuid import uuid4

import psutil
import pywintypes
import win32api
import win32con
import win32event
import win32process
import win32security
import win32service
import winerror
from win32com.shell import shell, shellcon

from app.utils.windows.host import IS_ELEVATED

from . import credssp, pending_reboot
from ._repair_setting import apply_setting
from .credentials import current_identity
from .environment import RDP_DENY, TERM_SERVER, probe, repair_plan
from .native import (
    child_sessions_enabled,
    handle_scope,
    precise_utc_us,
    set_child_sessions_enabled,
)

READY_TIMEOUT_MS = 45_000
READY_WAIT_SECONDS = 15
DECISION_TIMEOUT_MS = 45_000
ROLLBACK_FAILED = 2
ROLLED_BACK = 3
NO_CHANGES = 4
PRESERVED_PENDING_REBOOT = 5
UNDO_FAILED = 6
CREDSSP_CHANGES = frozenset({"credssp_loopback"})
RepairOutcome = Literal["committed", "rolled_back", "preserved"]


_LOG_EXIT_OUTCOMES = {
    0: "succeeded",
    ROLLBACK_FAILED: "rollback_failed",
    ROLLED_BACK: "rolled_back",
    NO_CHANGES: "no_changes",
    PRESERVED_PENDING_REBOOT: "preserved",
    UNDO_FAILED: "undo_failed",
}


def _trace(log: Callable[..., None] | None, event: str, **fields) -> None:
    if log is not None:
        try:
            log(event, **fields)
        except Exception:
            pass


class RepairLog:
    """提交和回滚只排队，不能为了写日志耽误提权进程的确认期限。"""

    def __init__(self, sink: Callable[..., None]) -> None:
        self._sink = sink
        self._pending: Queue[tuple[str, dict[str, object]]] = Queue(maxsize=32)
        self._enabled = False
        try:
            Thread(target=self._write, name="desktop-repair-log", daemon=True).start()
        except RuntimeError:
            # 无法启动诊断线程时不要回退到同步写入。
            return
        self._enabled = True

    def __call__(self, event: str, **fields: object) -> None:
        if self._enabled:
            try:
                self._pending.put_nowait((event, fields))
            except Full:
                pass

    def _write(self) -> None:
        while True:
            event, fields = self._pending.get()
            _trace(self._sink, event, **fields)
            self._pending.task_done()


class RepairError(RuntimeError):
    pass


class EnvironmentRepair:
    """让提权进程持有原设置，复查或安全保留确认后才提交更改。"""

    def __init__(self, log: Callable[..., None] | None = None) -> None:
        self._handles = ExitStack()
        self._log = log

    def _trace_error(self, phase: str, exc: Exception) -> None:
        code = getattr(exc, "winerror", None)
        _trace(
            self._log,
            "repair_helper_error",
            phase=phase,
            nativeCode=code if type(code) is int else None,
        )

    def start(
        self,
        changes: frozenset[str],
        *,
        allow_preserve: bool = False,
        resolved_id: str | None = None,
    ) -> None:
        prefix = ["--allow-preserve"] if allow_preserve else []
        if resolved_id is not None:
            if not pending_reboot.valid_record_id(resolved_id):
                raise RepairError("environment_changed")
            prefix.append(f"--resolved-record={resolved_id}")
        self._launch([*prefix, *sorted(changes)], allow_preserve=allow_preserve)

    def undo(self, record_id: str) -> None:
        try:
            self._launch(["--undo", record_id])
            self._finish(commit=True, undo=True)
        except RepairError as exc:
            if str(exc) == "environment_repair_cancelled":
                raise
            raise RepairError("environment_undo_failed") from exc
        except pywintypes.error as exc:
            self._trace_error("undo", exc)
            raise RepairError("environment_undo_failed") from exc

    def _launch(self, arguments: list[str], *, allow_preserve: bool = False) -> None:
        try:
            self._start(arguments, allow_preserve=allow_preserve)
        except pywintypes.error as exc:
            self._trace_error("launch", exc)
            self._handles.close()
            code = (
                "environment_repair_cancelled"
                if exc.winerror == 1223
                else "environment_repair_failed"
            )
            raise RepairError(code) from exc
        except BaseException:
            self._handles.close()
            raise

    def _start(self, arguments: list[str], *, allow_preserve: bool) -> None:
        _, sid = current_identity()
        security = pywintypes.SECURITY_ATTRIBUTES()
        security.SECURITY_DESCRIPTOR = (
            win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
                f"D:P(A;;GA;;;BA)(A;;GA;;;{sid})", 1
            )
        )
        name = rf"Local\AUTO-MAS-desktop-repair-{uuid4().hex}"
        ready, self._commit, self._cancel = (
            self._handles.enter_context(
                handle_scope(
                    win32event.CreateEvent(security, True, False, name + suffix)
                )
            )
            for suffix in ("-ready", "-commit", "-cancel")
        )
        self._preserve = (
            self._handles.enter_context(
                handle_scope(
                    win32event.CreateEvent(security, True, False, name + "-preserve")
                )
            )
            if allow_preserve
            else None
        )
        args = [
            "-E",
            "-s",
            "-m",
            "app.execution_session.child_session.repair",
            str(os.getpid()),
            name,
            *arguments,
        ]
        launched = shell.ShellExecuteEx(
            fMask=shellcon.SEE_MASK_NOCLOSEPROCESS | shellcon.SEE_MASK_FLAG_DDEWAIT,
            lpVerb="open" if IS_ELEVATED else "runas",
            lpFile=sys.executable,
            lpParameters=subprocess.list2cmdline(args),
            lpDirectory=os.getcwd(),
            nShow=win32con.SW_HIDE,
        )
        self._process = self._handles.enter_context(handle_scope(launched["hProcess"]))
        started = time.monotonic()
        try:
            wait = win32event.WaitForMultipleObjects(
                (self._process, ready), False, READY_TIMEOUT_MS
            )
        except BaseException:
            self.finish(commit=False)
            raise
        _trace(
            self._log,
            "repair_helper_ready",
            outcome=(
                "ready"
                if wait == win32event.WAIT_OBJECT_0 + 1
                else "exited_before_ready"
                if wait == win32event.WAIT_OBJECT_0
                else "timeout"
                if wait == win32event.WAIT_TIMEOUT
                else "unexpected_wait"
            ),
            durationMs=round((time.monotonic() - started) * 1000),
        )
        if wait != win32event.WAIT_OBJECT_0 + 1:
            self.finish(commit=False)
            raise RepairError("environment_repair_failed")

    def finish(self, *, commit: bool, preserve: bool = False) -> RepairOutcome:
        try:
            return self._finish(commit=commit, preserve=preserve)
        except pywintypes.error as exc:
            self._trace_error("finish", exc)
            raise RepairError("environment_restore_failed") from exc

    def _finish(
        self, *, commit: bool, preserve: bool = False, undo: bool = False
    ) -> RepairOutcome:
        with self._handles:
            if preserve and (commit or self._preserve is None):
                raise RepairError("environment_repair_failed")
            decision = (
                "undo"
                if undo
                else "commit"
                if commit
                else "preserve"
                if preserve
                else "rollback"
            )
            started = time.monotonic()
            if (
                win32event.WaitForSingleObject(self._process, 0)
                == win32event.WAIT_TIMEOUT
            ):
                win32event.SetEvent(
                    self._commit
                    if commit
                    else self._preserve
                    if preserve
                    else self._cancel
                )
            if (
                win32event.WaitForSingleObject(self._process, 25_000)
                == win32event.WAIT_TIMEOUT
            ):
                _trace(
                    self._log,
                    "repair_helper_finished",
                    decision=decision,
                    outcome="timeout",
                    durationMs=round((time.monotonic() - started) * 1000),
                )
                raise RepairError(
                    "environment_undo_failed" if undo else "environment_restore_failed"
                )
            status = win32process.GetExitCodeProcess(self._process)
            _trace(
                self._log,
                "repair_helper_finished",
                decision=decision,
                outcome=_LOG_EXIT_OUTCOMES.get(status, "unexpected_exit"),
                exitCode=status,
                durationMs=round((time.monotonic() - started) * 1000),
            )
            if (commit or preserve) and status == 0:
                return "committed"
            if preserve and status == PRESERVED_PENDING_REBOOT:
                return "preserved"
            if undo:
                raise RepairError("environment_undo_failed")
            if status not in {ROLLED_BACK, NO_CHANGES}:
                raise RepairError("environment_restore_failed")
            if commit:
                raise RepairError("environment_repair_failed")
            return "rolled_back"


def _set_start_type(service, start_type: int) -> None:
    no_change = win32service.SERVICE_NO_CHANGE
    win32service.ChangeServiceConfig(
        service,
        no_change,
        start_type,
        no_change,
        None,
        None,
        0,
        None,
        None,
        None,
        None,
    )


def _process_identity(pid: int) -> dict[str, int] | None:
    try:
        if pid > 0:
            created = psutil.Process(pid).create_time()
            return {"servicePid": pid, "serviceCreatedUs": int(created * 1_000_000)}
    except (psutil.Error, OSError):
        pass
    return None


def _service_instance(service) -> dict[str, int] | None:
    # SCM does not guarantee a valid PID in *_PENDING. A shared svchost can
    # outlive a service restart, and a PID alone can be reused.
    try:
        status = win32service.QueryServiceStatusEx(service)
        pid = status["ProcessId"]
        if (
            status["ServiceType"] != win32service.SERVICE_WIN32_OWN_PROCESS
            or status["CurrentState"] != win32service.SERVICE_RUNNING
            or pid <= 0
        ):
            return None
        return _process_identity(pid)
    except (pywintypes.error, OSError):
        return None


def _clock_sample() -> tuple[int, int]:
    return precise_utc_us(), time.monotonic_ns() // 1000


def _same_clock(before: tuple[int, int], after: tuple[int, int]) -> bool:
    wall, elapsed = after[0] - before[0], after[1] - before[1]
    # Wall time is only a supporting check; abandon it if the clocks diverge.
    return wall >= 0 and elapsed >= 0 and abs(wall - elapsed) <= 5000


@dataclass(slots=True)
class _ServiceStart:
    service: object
    before: tuple[int, int]
    returned: tuple[int, int]
    checkpoint: int | None = None
    candidate: dict[str, int] | None = None
    instance: dict[str, int] | None = None
    finished: bool = False

    def _created_during_call(self, identity: dict[str, int]) -> bool:
        # Exclude both boundaries; psutil exposes FILETIME as floating point.
        return self.before[0] + 1 < identity["serviceCreatedUs"] < self.returned[0] - 1

    def observe(self) -> None:
        """Only the existing readiness wait may corroborate this successful start."""
        if self.finished:
            return
        self.finished = True
        try:
            if not _same_clock(self.before, self.returned) or not _same_clock(
                self.returned, _clock_sample()
            ):
                return
            status = win32service.QueryServiceStatusEx(self.service)
            if status["ServiceType"] != win32service.SERVICE_WIN32_OWN_PROCESS:
                return
            state, pid = status["CurrentState"], status["ProcessId"]
            if state == win32service.SERVICE_START_PENDING:
                checkpoint = status["CheckPoint"]
                if self.checkpoint is not None and checkpoint < self.checkpoint:
                    return
                identity = _process_identity(pid)
                if self.candidate is not None and identity != self.candidate:
                    return
                # SCM does not guarantee a valid pending PID. This is only a
                # hint; it cannot authorize any service action or journal entry.
                if identity is not None and self._created_during_call(identity):
                    self.candidate = identity
                self.checkpoint = checkpoint
                self.finished = False
            elif state == win32service.SERVICE_RUNNING:
                identity = _service_instance(self.service)
                if (
                    identity is not None
                    and self._created_during_call(identity)
                    and identity["servicePid"] == pid
                    and (self.checkpoint is None or identity == self.candidate)
                ):
                    # Require the same live PID even across the identity query.
                    self.instance = identity
        except (pywintypes.error, OSError):
            return


def _restore_stopped_service(
    service,
    *,
    evidence: dict[str, str | int] | None = None,
    expected_type: int | None = None,
) -> None:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        state = win32service.QueryServiceStatus(service)[1]
        if state == win32service.SERVICE_STOPPED:
            return
        if state not in (
            win32service.SERVICE_START_PENDING,
            win32service.SERVICE_STOP_PENDING,
        ):
            if (
                expected_type is not None
                and win32service.QueryServiceConfig(service)[1] != expected_type
            ):
                raise RepairError("environment_restore_failed")
            if evidence is not None:
                instance = _service_instance(service)
                if not instance or not instance.items() <= evidence.items():
                    raise RepairError("environment_restore_failed")
            try:
                win32service.ControlService(service, win32service.SERVICE_CONTROL_STOP)
            except pywintypes.error as exc:
                if exc.winerror not in (
                    winerror.ERROR_SERVICE_CANNOT_ACCEPT_CTRL,
                    winerror.ERROR_SERVICE_NOT_ACTIVE,
                ):
                    raise
        time.sleep(0.1)
    raise RepairError("environment_restore_failed")


@dataclass
class _RepairJournal:
    changes: frozenset[str]
    persistent: bool
    writes: list[pending_reboot.Change] = field(default_factory=list)
    prepared: pending_reboot.Record | None = None
    start: _ServiceStart | None = None

    def before(self, row: pending_reboot.Change) -> None:
        """只预记即将执行的那一步。落盘失败时绝不执行对应的修改。"""
        self.writes.append(row)
        if not self.persistent:
            return
        rows = tuple(self.writes)
        if self.prepared is None:
            self.prepared = pending_reboot.save(
                "repair_interrupted", self.changes, rows, {}
            )
        else:
            self.prepared = replace(self.prepared, items=rows)
            pending_reboot.update(self.prepared)


def _apply(
    journal: _RepairJournal,
    handles: ExitStack,
    rollback: ExitStack,
    checkpoint: Callable[[], None],
) -> None:
    changes = journal.changes
    rdp = None
    service = None
    if "rdp_local_disabled" in changes:
        rdp = handles.enter_context(
            winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                TERM_SERVER,
                0,
                winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY,
            )
        )
        original = winreg.QueryValueEx(rdp, RDP_DENY)
        if original != (1, winreg.REG_DWORD):
            raise RepairError("RDP configuration changed")
    service_disabled = "term_service_disabled" in changes
    if service_disabled or "term_service_stopped" in changes:
        scm = win32service.OpenSCManager(None, None, win32service.SC_MANAGER_CONNECT)
        handles.callback(win32service.CloseServiceHandle, scm)
        access = (
            win32service.SERVICE_QUERY_CONFIG
            | win32service.SERVICE_QUERY_STATUS
            | win32service.SERVICE_START
            | win32service.SERVICE_STOP
        )
        if service_disabled:
            access |= win32service.SERVICE_CHANGE_CONFIG
        service = win32service.OpenService(
            scm,
            "TermService",
            access,
        )
        handles.callback(win32service.CloseServiceHandle, service)
        start_type = win32service.QueryServiceConfig(service)[1]
        if service_disabled != (start_type == win32service.SERVICE_DISABLED):
            raise RepairError("TermService configuration changed")
    child_off = "child_enabled" in changes
    if child_off and child_sessions_enabled():
        raise RepairError("Child Session configuration changed")

    # 先允许连接再启动服务，服务一起来就建监听，不用等它再发现设置变化。
    if rdp is not None:
        checkpoint()
        journal.before(pending_reboot.Change("rdp_local_disabled", 1, 0))
        apply_setting(
            rollback,
            lambda: winreg.QueryValueEx(rdp, RDP_DENY),
            lambda pair: winreg.SetValueEx(rdp, RDP_DENY, 0, pair[1], pair[0]),
            original,
            (0, winreg.REG_DWORD),
        )
    if service is not None:
        if service_disabled:
            checkpoint()
            journal.before(
                pending_reboot.Change(
                    "term_service_disabled",
                    start_type,
                    win32service.SERVICE_DEMAND_START,
                )
            )
            apply_setting(
                rollback,
                lambda: win32service.QueryServiceConfig(service)[1],
                lambda value: _set_start_type(service, value),
                start_type,
                win32service.SERVICE_DEMAND_START,
            )
        if win32service.QueryServiceStatus(service)[1] == win32service.SERVICE_STOPPED:
            checkpoint()
            journal.before(
                pending_reboot.Change(
                    "term_service_started",
                    win32service.SERVICE_STOPPED,
                    win32service.SERVICE_RUNNING,
                    win32service.SERVICE_DEMAND_START
                    if service_disabled
                    else start_type,
                )
            )
            expected_type = (
                win32service.SERVICE_DEMAND_START if service_disabled else start_type
            )

            def restore_started() -> None:
                if (
                    win32service.QueryServiceStatus(service)[1]
                    == win32service.SERVICE_STOPPED
                ):
                    return
                if journal.start is None or journal.start.instance is None:
                    raise RepairError("environment_restore_failed")
                _restore_stopped_service(
                    service,
                    evidence=journal.start.instance,
                    expected_type=expected_type,
                )

            launch = _clock_sample()
            try:
                win32service.StartService(service, None)
            except pywintypes.error as exc:
                if exc.winerror != winerror.ERROR_SERVICE_ALREADY_RUNNING:
                    # 未确认启动成功时只核对原状，不认领或停止正在运行的实例。
                    rollback.callback(restore_started)
                    raise
                journal.writes.pop()  # Another caller started it; we do not own it.
            else:
                rollback.callback(restore_started)
                journal.start = _ServiceStart(service, launch, _clock_sample())
                journal.start.observe()
    if child_off:
        checkpoint()
        journal.before(pending_reboot.Change("child_enabled", False, True))
        apply_setting(
            rollback,
            child_sessions_enabled,
            lambda value: set_child_sessions_enabled(enabled=value),
            False,
            True,
        )


@contextmanager
def _machine_lock():
    with handle_scope(
        win32event.CreateMutex(None, False, r"Global\AUTO-MAS-desktop-repair")
    ) as mutex:
        acquired = win32event.WaitForSingleObject(mutex, 0) in (
            win32event.WAIT_OBJECT_0,
            win32event.WAIT_ABANDONED_0,
        )
        try:
            yield acquired
        finally:
            if acquired:
                win32event.ReleaseMutex(mutex)


def pending_status(
    root: Path, checks: list[dict[str, object]], log: Callable[..., None] | None = None
) -> dict | None:
    """本次开机必须等待重启，历史验收记录不阻塞后续环境修复。"""
    try:
        record = pending_reboot.load_record()
        if record is None:
            return None
        same = pending_reboot.same_boot(record)
        if same or record.interrupted:
            status = record.public(same_boot=same)
            if same and _undo_may_leave_service_running(record):
                status["undoNeedsServiceStop"] = True
                if record.interrupted:
                    checks.append(
                        {
                            "code": "term_service_not_restored",
                            "ok": False,
                            "required": False,
                            "value": None,
                        }
                    )
            return status
        if pending_reboot.failed_required(checks):
            return (
                None
                if pending_reboot.is_resolved(root, record)
                else record.public(same_boot=False)
            )
        if IS_ELEVATED:
            with _machine_lock() as acquired:
                if not acquired:
                    raise RepairError("environment_changed")
                current = pending_reboot.load_record()
                if current is not None:
                    if current != record or pending_reboot.same_boot(current):
                        raise RepairError("environment_changed")
                    pending_reboot.clear(record)
                    _trace(log, "repair_reboot_verified", acceptance="registry_cleared")
        elif not pending_reboot.remember_resolved(
            root,
            record,
            on_recorded=lambda: _trace(
                log, "repair_reboot_verified", acceptance="receipt_written"
            ),
        ):
            checks.append(
                {
                    "code": "reboot_receipt_failed",
                    "ok": False,
                    "required": False,
                    "value": None,
                }
            )
        return None
    except (OSError, pywintypes.error, pending_reboot.PendingStateError) as exc:
        raise RepairError("environment_restore_failed") from exc


def accepted_reboot_record(root: Path) -> str | None:
    """只把已跨开机并验收的记录 ID 传给提权进程，不传用户目录。"""
    try:
        record = pending_reboot.load_record()
        if (
            record is not None
            and not record.interrupted
            and not pending_reboot.same_boot(record)
            and pending_reboot.is_resolved(root, record)
        ):
            return record.recordId
        return None
    except (OSError, pywintypes.error, pending_reboot.PendingStateError) as exc:
        raise RepairError("environment_restore_failed") from exc


def _service_config_state(service) -> tuple[int, int]:
    return win32service.QueryServiceConfig(service)[1], win32service.QueryServiceStatus(
        service
    )[1]


def _open_term_service(handles: ExitStack, access: int):
    scm = win32service.OpenSCManager(None, None, win32service.SC_MANAGER_CONNECT)
    handles.callback(win32service.CloseServiceHandle, scm)
    service = win32service.OpenService(
        scm,
        "TermService",
        access | win32service.SERVICE_QUERY_CONFIG | win32service.SERVICE_QUERY_STATUS,
    )
    handles.callback(win32service.CloseServiceHandle, service)
    return service


def _undo_may_leave_service_running(record: pending_reboot.Record) -> bool:
    """同次开机的只读提示；真正撤销时仍须重新验证。"""
    started = next(
        (row for row in record.items if row.kind == "term_service_started"), None
    )
    if started is None:
        return False
    try:
        with ExitStack() as handles:
            service = _open_term_service(handles, 0)
            start_type, state = _service_config_state(service)
            if state == win32service.SERVICE_STOPPED:
                return False
            if start_type != started.start_type or "servicePid" not in record.evidence:
                return True
            instance = _service_instance(service)
            return instance is None or not instance.items() <= record.evidence.items()
    except (OSError, pywintypes.error):
        return True


def _try_preserve(
    journal: _RepairJournal,
    checks: list[dict[str, object]],
    baseline: int | None,
    started: datetime,
) -> bool:
    """必须由持锁且提权的进程独立回读；ready 不是修复成功。"""
    changes, writes = journal.changes, journal.writes
    if not writes or journal.prepared is None:
        return False
    with ExitStack() as handles:
        service = _open_term_service(handles, 0)
        start_type, state = _service_config_state(service)
        rdp = None
        if "rdp_local_disabled" in changes:
            rdp = handles.enter_context(
                winreg.OpenKey(
                    winreg.HKEY_LOCAL_MACHINE,
                    TERM_SERVER,
                    0,
                    winreg.KEY_QUERY_VALUE | winreg.KEY_WOW64_64KEY,
                )
            )
            if winreg.QueryValueEx(rdp, RDP_DENY) != (0, winreg.REG_DWORD):
                return False
        if (
            "child_enabled" in changes
            and child_sessions_enabled() is not True
            or "term_service_disabled" in changes
            and start_type != win32service.SERVICE_DEMAND_START
        ):
            return False
        for row in writes:
            if row.kind == "term_service_started" and (
                row.start_type != start_type
                or state
                not in {
                    win32service.SERVICE_RUNNING,
                    win32service.SERVICE_START_PENDING,
                    win32service.SERVICE_STOP_PENDING,
                }
            ):
                return False
        failed = pending_reboot.failed_required(checks)
        lsm = update = None
        if state == win32service.SERVICE_RUNNING and failed == {"rdp_listener"}:
            if "rdp_local_disabled" in changes:
                lsm = pending_reboot.recent_lsm_access_denied(baseline, started)
            if lsm is None:
                update = pending_reboot.windows_update_pending()
        reason = pending_reboot.classify(
            approved=True,
            changes=changes,
            readback_ok=True,
            checks=checks,
            service_state=state,
            lsm_record=lsm,
            update_marker=update,
        )
        if reason is None:
            return False
        evidence: dict[str, str | int] = {"serviceState": state}
        if (
            journal.start is not None
            and journal.start.instance is not None
            and journal.start.instance == _service_instance(service)
        ):
            evidence.update(journal.start.instance)
        if lsm is not None:
            evidence["eventRecordId"] = lsm
        if update is not None:
            evidence["updateMarker"] = update
        if rdp is not None:
            winreg.FlushKey(rdp)
        pending_reboot.update(
            replace(
                journal.prepared,
                reason=reason,
                items=tuple(
                    replace(row, applied=state)
                    if row.kind == "term_service_started"
                    else row
                    for row in writes
                ),
                evidence=evidence,
            )
        )
        journal.prepared = None  # The same durable value is now committed.
        return True


def _undo_record(record: pending_reboot.Record) -> bool:
    """只比较注册表中固定白名单的设置；不采信调用方传入的恢复值。"""
    same = pending_reboot.same_boot(record)
    start_type_restored = None
    safe_to_stop = True

    def restore(row: pending_reboot.Change) -> pending_reboot.Change | None:
        nonlocal start_type_restored, safe_to_stop
        try:
            if row.kind == "child_enabled":
                if child_sessions_enabled() is row.applied:
                    set_child_sessions_enabled(enabled=bool(row.previous))
                    if child_sessions_enabled() is not row.previous:
                        raise OSError("child setting was not restored")
            elif row.kind == "rdp_local_disabled":
                with winreg.OpenKey(
                    winreg.HKEY_LOCAL_MACHINE,
                    TERM_SERVER,
                    0,
                    winreg.KEY_QUERY_VALUE
                    | winreg.KEY_SET_VALUE
                    | winreg.KEY_WOW64_64KEY,
                ) as key:
                    if winreg.QueryValueEx(key, RDP_DENY) == (
                        row.applied,
                        winreg.REG_DWORD,
                    ):
                        winreg.SetValueEx(
                            key, RDP_DENY, 0, winreg.REG_DWORD, row.previous
                        )
                        winreg.FlushKey(key)
            elif row.kind == "term_service_disabled":
                with ExitStack() as handles:
                    service = _open_term_service(
                        handles, win32service.SERVICE_CHANGE_CONFIG
                    )
                    current, _ = _service_config_state(service)
                    if current == row.applied:
                        _set_start_type(service, int(row.previous))
                        start_type_restored = int(row.previous)
                        if win32service.QueryServiceConfig(service)[1] != row.previous:
                            raise OSError("service configuration was not restored")
                    else:
                        safe_to_stop = False
            elif row.kind == "term_service_started" and same:
                with ExitStack() as handles:
                    service = _open_term_service(handles, win32service.SERVICE_STOP)
                    current, state = _service_config_state(service)
                    expected_type = (
                        row.start_type
                        if start_type_restored is None
                        else start_type_restored
                    )
                    if state == win32service.SERVICE_STOPPED:
                        return None
                    retry = replace(row, start_type=expected_type)
                    if (
                        not safe_to_stop
                        or current != expected_type
                        or not record.evidence.get("servicePid")
                    ):
                        return retry
                    try:
                        _restore_stopped_service(service, evidence=record.evidence)
                    except (OSError, pywintypes.error, RepairError):
                        if (
                            win32service.QueryServiceStatus(service)[1]
                            != win32service.SERVICE_STOPPED
                        ):
                            # 只更新本轮已恢复的启动类型，不把新的实例认作自己的。
                            return retry
        except (pywintypes.error, RepairError) as exc:
            raise OSError("setting was not restored") from exc
        return None

    return pending_reboot.undo(record, restore)


def _run(
    parent_pid: int,
    name: str,
    changes: frozenset[str],
    *,
    allow_preserve: bool = False,
    undo_id: str | None = None,
    resolved_id: str | None = None,
) -> int:
    if not IS_ELEVATED:
        return NO_CHANGES
    with _machine_lock() as acquired, ExitStack() as handles:
        if not acquired:
            return NO_CHANGES
        parent = handles.enter_context(
            handle_scope(win32api.OpenProcess(win32con.SYNCHRONIZE, False, parent_pid))
        )
        ready, commit, cancel = (
            handles.enter_context(
                handle_scope(
                    win32event.OpenEvent(
                        win32con.SYNCHRONIZE | win32event.EVENT_MODIFY_STATE,
                        False,
                        name + suffix,
                    )
                )
            )
            for suffix in ("-ready", "-commit", "-cancel")
        )
        preserve = (
            handles.enter_context(
                handle_scope(
                    win32event.OpenEvent(
                        win32con.SYNCHRONIZE, False, name + "-preserve"
                    )
                )
            )
            if allow_preserve
            else None
        )
        if undo_id is not None:
            record = pending_reboot.load_record()
            if (
                record is None
                or record.recordId != undo_id
                or changes
                or allow_preserve
                or resolved_id is not None
            ):
                return UNDO_FAILED
            win32event.SetEvent(ready)
            action = win32event.WaitForMultipleObjects(
                (cancel, parent, commit), False, DECISION_TIMEOUT_MS
            )
            if action != win32event.WAIT_OBJECT_0 + 2:
                return ROLLED_BACK
            try:
                return 0 if _undo_record(record) else UNDO_FAILED
            except (OSError, pywintypes.error, pending_reboot.PendingStateError):
                return UNDO_FAILED
        if changes == CREDSSP_CHANGES:
            if allow_preserve or resolved_id is not None:
                return NO_CHANGES
            if (
                win32event.WaitForMultipleObjects((parent, cancel), False, 0)
                != win32event.WAIT_TIMEOUT
            ):
                return NO_CHANGES
            try:
                with credssp.configure():
                    win32event.SetEvent(ready)
                    action = win32event.WaitForMultipleObjects(
                        (cancel, commit, parent), False, DECISION_TIMEOUT_MS
                    )
                    if action != win32event.WAIT_OBJECT_0 + 1:
                        raise RepairError("credssp_policy_cancelled")
                return 0
            except RepairError:
                return ROLLED_BACK
        checks, port = probe(include_account=False)
        if not changes or repair_plan(checks) != changes:
            return NO_CHANGES
        if (
            win32event.WaitForMultipleObjects((parent, cancel), False, 0)
            != win32event.WAIT_TIMEOUT
        ):
            return NO_CHANGES
        if record := pending_reboot.load_record():
            # A user-supplied ID can only select a retired HKLM record. It
            # cannot confirm a reboot or replace the live repair plan above.
            if (
                record.interrupted
                or pending_reboot.same_boot(record)
                or record.recordId != resolved_id
            ):
                return NO_CHANGES
            pending_reboot.clear(record)
        elif allow_preserve:
            pending_reboot.clear_unwritten_keys()
        rollback = ExitStack()
        journal = _RepairJournal(changes, persistent=allow_preserve)
        try:
            baseline = pending_reboot.lsm_baseline() if allow_preserve else None
            started = datetime.now(UTC)

            def checkpoint() -> None:
                # 当前同步步骤先结束；收到取消或父进程退出后不再开始下一次写入。
                if (
                    win32event.WaitForMultipleObjects((parent, cancel), False, 0)
                    != win32event.WAIT_TIMEOUT
                ):
                    raise RepairError("environment_repair_cancelled")

            _apply(journal, handles, rollback, checkpoint)
            # 服务进入 RUNNING 后端口还要一会儿才监听，等到了再让主进程复检。
            # 家庭版也等：部分家庭版其实有监听，没有的最多等到超时。
            deadline = time.monotonic() + READY_WAIT_SECONDS
            while time.monotonic() < deadline:
                environment_ready = (
                    _remote_desktop_service_running() and _rdp_listening(port)
                )
                if journal.start is not None and time.monotonic() < deadline:
                    journal.start.observe()
                if environment_ready:
                    break
                if (
                    win32event.WaitForMultipleObjects((parent, cancel), False, 250)
                    != win32event.WAIT_TIMEOUT
                ):
                    return ROLLED_BACK
            win32event.SetEvent(ready)
            decisions = (cancel, parent, commit)
            if preserve is not None:
                decisions += (preserve,)
            action = win32event.WaitForMultipleObjects(
                decisions, False, DECISION_TIMEOUT_MS
            )
            if action not in (
                win32event.WAIT_OBJECT_0 + 2,
                win32event.WAIT_OBJECT_0 + 3,
            ):
                return ROLLED_BACK
            refreshed, verified_port = probe(include_account=False)
            if not pending_reboot.failed_required(refreshed):
                rollback.pop_all()
                return 0
            if (
                preserve is not None
                and action == win32event.WAIT_OBJECT_0 + 3
                and port == verified_port
                and _try_preserve(journal, refreshed, baseline, started)
            ):
                rollback.pop_all()
                return PRESERVED_PENDING_REBOOT
            return ROLLED_BACK
        except pending_reboot.PendingCleanupError:
            return ROLLBACK_FAILED
        except (
            OSError,
            pywintypes.error,
            RepairError,
            pending_reboot.PendingStateError,
        ):
            return ROLLED_BACK
        finally:
            try:
                try:
                    rollback.close()
                finally:
                    # 本进程已收尾；未完全恢复也不遗留“意外中断”标记。
                    # 已成功保留等待重启的记录在 _try_preserve 中交接，不在此清理。
                    if journal.prepared is not None:
                        pending_reboot.clear(journal.prepared)
            except (OSError, pywintypes.error) as exc:
                raise RepairError("environment_restore_failed") from exc


def _rdp_listening(port: int) -> bool:
    try:
        with socket.create_connection(("localhost", port), timeout=1):
            return True
    except OSError:
        return False


def _remote_desktop_service_running() -> bool:
    with ExitStack() as handles:
        scm = win32service.OpenSCManager(None, None, win32service.SC_MANAGER_CONNECT)
        handles.callback(win32service.CloseServiceHandle, scm)
        service = win32service.OpenService(
            scm, "TermService", win32service.SERVICE_QUERY_STATUS
        )
        handles.callback(win32service.CloseServiceHandle, service)
        return (
            win32service.QueryServiceStatus(service)[1] == win32service.SERVICE_RUNNING
        )


if __name__ == "__main__":
    try:
        options = sys.argv[3:]
        undo_id = options[1] if len(options) == 2 and options[0] == "--undo" else None
        allow_preserve = bool(options and options[0] == "--allow-preserve")
        options = options[int(allow_preserve) :]
        resolved_id = None
        if options and options[0].startswith("--resolved-record="):
            resolved_id = options.pop(0).split("=", 1)[1]
            if not pending_reboot.valid_record_id(resolved_id):
                raise RepairError("environment_changed")
        changes = frozenset() if undo_id is not None else frozenset(options)
        sys.exit(
            _run(
                int(sys.argv[1]),
                sys.argv[2],
                changes,
                allow_preserve=allow_preserve,
                undo_id=undo_id,
                resolved_id=resolved_id,
            )
        )
    except RepairError as exc:
        sys.exit(ROLLBACK_FAILED if str(exc) == "environment_restore_failed" else 1)
    except (
        OSError,
        pywintypes.error,
        credssp.PolicyError,
        pending_reboot.PendingStateError,
    ):
        sys.exit(1)
