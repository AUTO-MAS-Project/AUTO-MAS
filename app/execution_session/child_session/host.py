"""后端持有的父会话进程，负责预览和凭据。"""

import asyncio
import ctypes as C
import json
import os
import platform
import queue
import sys
import threading
import time
import traceback
from ctypes import wintypes as W
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import comtypes.client
from winerror import ERROR_LOGON_FAILURE

from app.execution_session.child_session import audio, credentials, credssp
from app.execution_session.child_session.diagnostics import DesktopLog, error_fields
from app.execution_session.child_session.environment import (
    is_home_edition,
    probe,
    repair_plan,
    version_details,
)
from app.execution_session.child_session.logon_events import recent_failure
from app.execution_session.child_session.native import (
    SYSTEM32,
    bind,
    child_session,
    primary_size,
    process_session,
    set_dpi_awareness,
    user32,
)
from app.execution_session.child_session.pending_reboot import failed_required
from app.execution_session.child_session.repair import (
    CREDSSP_CHANGES,
    EnvironmentRepair,
    RepairError,
    RepairLog,
    accepted_reboot_record,
    pending_status,
)
from app.execution_session.child_session.session_identity import (
    identity,
    logoff_ready_session,
)
from app.execution_session.child_session.startup_guard import StartupAppsLogonGuard
from app.execution_session.child_session.system_diagnostics import SystemDiagnostics
from app.execution_session.child_session.target import DesktopProcessTarget
from app.execution_session.child_session.viewer import (
    WM_HOST_COMMAND,
    PreviewReparentUnconfirmed,
    RdpViewer,
)
from app.execution_session.errors import SessionUnavailable
from app.execution_session.lifecycle_log import (
    LifecycleFile,
    post_lifecycle_log,
    start_lifecycle_logging,
)
from app.execution_session.types import AuthMode, ExecutionSessionSpec, ReadySession
from app.utils.windows.host import IS_ELEVATED


def connection_failure(
    code: str, native_codes: tuple[int, ...], logon_error: int | None, *, home: bool
) -> str:
    if logon_error == -1073741260:  # STATUS_ACCOUNT_LOCKED_OUT
        return "account_locked"
    if code == "rdp_disconnected":
        reason, extended = native_codes
        if reason == 3335:  # SSL_ERR_ACCOUNT_LOCKED_OUT
            return "account_locked"
        if reason in {
            2055,
            2567,
            2823,
            3079,
            3591,
            3847,
            4615,
            6151,
            7175,
            8455,
            8711,
        } or extended in {9, 10, 768}:
            return "rdp_authentication_failed"
        if logon_error is None and (reason in {1, 2} or extended in {1, 2, 11, 12}):
            return code
    if logon_error is not None:
        return "rdp_authentication_failed"
    if code in {"rdp_disconnected", "rdp_fatal", "connect_timeout"}:
        return "rdp_home_compatibility" if home else "rdp_connection_failed"
    return code


def authentication_failure(
    status: str,
    substatus: str,
    *,
    mode: AuthMode,
    local_account: bool,
    limit_blank_password: bool,
) -> str:
    codes = {status, substatus}
    if "0xC0000234" in codes:
        return "account_locked"
    if (
        "0xC000006E" in codes
        and mode == "passwordless"
        and local_account
        and limit_blank_password
    ):
        return "blank_password_restricted"
    return "credssp_login_failed" if mode == "credssp" else "rdp_authentication_failed"


def prepare_credssp(approved: bool) -> None:
    if credssp.ready():
        return
    if not approved:
        raise credentials.CredentialError("credssp_policy_required")
    try:
        if IS_ELEVATED:
            with credssp.configure():
                pass
        else:
            repair = EnvironmentRepair()
            repair.start(CREDSSP_CHANGES)
            repair.finish(commit=True)
        if not credssp.ready():
            raise credssp.PolicyError("credssp_policy_blocked")
    except (RepairError, credssp.PolicyError, OSError) as exc:
        code = (
            "credssp_policy_cancelled"
            if str(exc) == "environment_repair_cancelled"
            else "credssp_policy_blocked"
        )
        raise credentials.CredentialError(code) from None


class Host:
    startup_guard = None
    _request_id = None

    def __init__(self, root: Path) -> None:
        self._request_id = None
        self.root = root
        self.commands: queue.SimpleQueue[dict] = queue.SimpleQueue()
        self.viewer: RdpViewer | None = None
        self.session_id: int | None = None
        self._owned_login: ReadySession | None = None
        self._unverified_login = False
        self.next_sample = 0.0
        self.next_audio = 0.0
        self.volume = 0
        self.audio_state = None
        self.home_edition = False
        self.auth_mode: AuthMode = "passwordless"
        self.local_account = False
        self.limit_blank_password = False
        self.rdp_logon: tuple[datetime, str, str] | None = None
        self.dead = False
        self.correlation = uuid4().hex
        path = root / "debug" / "desktop-session" / "host.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        self.log = DesktopLog(path, correlation=self.correlation, role="host")
        self.lifecycle_log = LifecycleFile(
            path.with_name("host-lifecycle.log"),
            correlation=self.correlation,
            role="host",
            hostPid=os.getpid(),
        )
        start_lifecycle_logging()
        self._repair_log = RepairLog(self.log)
        self.system = SystemDiagnostics(self.log)
        self.next_diagnostics = 0.0

    def report(self, event: str, **fields) -> None:
        if event == "state" and self._request_id is None and fields.get("code"):
            fields["credsspReady"] = credssp.ready()
        row = {
            "requestId": self._request_id,
            "event": event,
            "correlation": self.correlation,
            **fields,
        }
        logged = fields
        if isinstance(pending := fields.get("pendingReboot"), dict):
            # The undo record ID is needed over IPC, not in the exportable log.
            logged = {
                **fields,
                "pendingReboot": {
                    key: pending[key]
                    for key in ("status", "reason", "changes", "undoNeedsServiceStop")
                    if key in pending
                },
            }
        if event == "repair_recheck_failed":
            # 诊断仍走原 IPC；提权进程等确认时不得同步写 host.log。
            self._repair_log(event, **logged)
        else:
            self.log(event, **logged)
        try:
            print(json.dumps(row), flush=True)
        except OSError:
            self.dead = True

    def read_commands(self) -> None:
        post = bind(
            user32, "PostThreadMessageW", W.BOOL, W.DWORD, W.UINT, W.WPARAM, W.LPARAM
        )

        def enqueue(command: dict) -> None:
            self.commands.put(command)
            if self.viewer is not None:
                # 只唤醒 STA，命令仍由消息循环按入队顺序处理。队列尚未就绪时由定时器兜底。
                post(self._pump_thread_id, WM_HOST_COMMAND, 0, 0)

        for line in sys.stdin.buffer:
            try:
                enqueue(json.loads(line))
            except ValueError:
                enqueue({"action": "invalid"})
        enqueue({"action": "eof"})

    def report_environment(self, action: str) -> None:
        self.log.environment()
        windows = sys.getwindowsversion()
        architecture = platform.machine().upper()
        self.report(
            "startup_environment",
            action=action,
            windowsClientRelease=(
                ("Windows 11" if windows.build >= 22000 else "Windows 10")
                if windows.product_type == 1 and windows.major == 10
                else None
            ),
            windowsVersion=[windows.major, windows.minor, windows.build],
            windowsProductType=windows.product_type,
            architecture=architecture
            if architecture in {"AMD64", "ARM64", "X86"}
            else "unknown",
            pythonVersion=list(sys.version_info[:3]),
            pythonBits=C.sizeof(C.c_void_p) * 8,
            elevated=IS_ELEVATED,
            **version_details(),
        )

    def start(self, command: dict) -> None:
        password = command.pop("password", None)
        auth_mode = command.pop("authMode", None)
        if not IS_ELEVATED:
            self.report("state", state="idle", code="child_admin_required")
            return
        self.report_environment("connect")
        if self.viewer is not None:
            raise RuntimeError("already_started")
        checks, port = probe()
        pending = pending_status(self.root, checks, self._repair_log)
        self.report_diagnostics(checks, pending)
        if pending is not None:
            self.report("state", state="idle", code=self.pending_code(pending))
            return
        if self.environment_blocked(checks):
            self.report("state", state="idle", code="environment_blocked")
            return

        self.home_edition = any(
            row["code"] == "home_edition" and is_home_edition(row["value"])
            for row in checks
        )
        self.local_account = any(
            row["code"] == "account_source_local" for row in checks
        )
        self.limit_blank_password = any(
            row["code"] == "limit_blank_password" and row["value"] is True
            for row in checks
        )
        try:
            self.connect(command, password, port, auth_mode=auth_mode)
        except BaseException:
            if self.viewer is not None:
                self.close_session()
            raise

    @staticmethod
    def environment_blocked(checks: list[dict[str, object]]) -> bool:
        return any(row["required"] and not row["ok"] for row in checks)

    @staticmethod
    def pending_code(pending: dict) -> str:
        if pending["status"] == "repair_interrupted":
            return "environment_repair_interrupted"
        return (
            "environment_reboot_required"
            if pending["status"] == "pending_reboot"
            else "environment_reboot_recheck_failed"
        )

    def report_diagnostics(
        self, checks: list[dict[str, object]], pending: dict | None = None
    ) -> None:
        self.report(
            "diagnostics",
            checks=checks,
            repairs=[] if pending is not None else sorted(repair_plan(checks)),
            **({"pendingReboot": pending} if pending is not None else {}),
        )

    def report_viewer(self, event: str, **fields) -> None:
        if event in {
            "viewer_step",
            "viewer_input",
            "viewer_focus_failed",
            "viewer_input_order",
        }:
            self.log(event, **fields)
            return
        if event == "state":
            if fields["state"] == "disconnected":
                self.restore_startup()
            self.log("viewer_state", state=fields["state"], code=fields.get("code"))
            self.system.request("viewer_state", self.session_id)
            self.next_diagnostics = time.monotonic() + 5
        if (
            event == "state"
            and fields["state"] == "disconnected"
            and self.session_id is None
        ):
            fields["code"] = connection_failure(
                fields["code"],
                fields.get("nativeCodes", ()),
                fields.get("logonError"),
                home=self.home_edition,
            )
            if self.rdp_logon is not None:
                failure = recent_failure(
                    *self.rdp_logon,
                    remote=True,
                    child_blank_password=self.local_account
                    and self.limit_blank_password
                    and self.auth_mode == "passwordless",
                )
                if failure:
                    self.report("authentication_failure", **failure)
                    fields["code"] = authentication_failure(
                        failure["status"],
                        failure["substatus"],
                        mode=self.auth_mode,
                        local_account=self.local_account,
                        limit_blank_password=self.limit_blank_password,
                    )
            if self.auth_mode == "credssp" and fields["code"] in {
                "rdp_authentication_failed",
                "rdp_connection_failed",
                "rdp_home_compatibility",
                "rdp_disconnected",
            }:
                fields["code"] = "credssp_login_failed"
        self.report(event, **fields)

    def repair_environment(
        self,
        checks: list[dict[str, object]],
        changes: frozenset[str],
        *,
        allow_preserve: bool = False,
    ) -> dict | None:
        repair = EnvironmentRepair(self._repair_log)
        self._repair_log(
            "repair_start",
            changes=sorted(changes),
            failedRequired=sorted(str(code) for code in failed_required(checks)),
            allowPreserve=allow_preserve,
        )
        resolved_id = accepted_reboot_record(self.root)
        if resolved_id is not None:
            repair.start(
                changes, allow_preserve=allow_preserve, resolved_id=resolved_id
            )
        elif allow_preserve:
            repair.start(changes, allow_preserve=True)
        else:
            repair.start(changes)
        self._repair_log("repair_recheck")
        try:
            refreshed = self._repair_probe("after_apply")
        except BaseException:
            self._repair_log("repair_rollback_requested", reason="probe_error")
            repair.finish(commit=False)
            raise
        if self.environment_blocked(refreshed):
            self.report("repair_recheck_failed", checks=refreshed)
            outcome = None
            try:
                if allow_preserve:
                    outcome = repair.finish(commit=False, preserve=True)
                else:
                    self._repair_log("repair_rollback_requested", reason="blocked")
                    repair.finish(commit=False)
            finally:
                if outcome not in {"preserved", "committed"}:
                    failures = [row for row in refreshed if not row["ok"]]
                    failed_codes = {row["code"] for row in failures}
                    visible_checks = failures + [
                        row for row in checks if row["code"] not in failed_codes
                    ]
                    self.report("diagnostics", checks=visible_checks, repairs=[])
            if outcome == "preserved":
                pending = pending_status(self.root, refreshed, self._repair_log)
                if pending is None:
                    raise RepairError("environment_restore_failed")
                self._repair_log("repair_preserved", reason=pending["reason"])
                self.report_diagnostics(refreshed, pending)
                return pending
            if outcome != "committed":
                raise RepairError("environment_recheck_failed")
            # The elevated helper's second probe can finish after the listener comes up.
            refreshed = self._repair_probe("after_late_commit")
            if self.environment_blocked(refreshed):
                raise RepairError("environment_changed")
        else:
            repair.finish(commit=True)
        self._repair_log("repair_committed")
        self.report_diagnostics(
            refreshed
            + [
                row
                for row in checks
                if str(row["code"]).startswith(
                    ("account_source_", "microsoft_internet_")
                )
                or row["code"] in {"hello_only", "credssp_ready"}
            ]
        )
        return None

    def _repair_probe(self, stage: str) -> list[dict[str, object]]:
        started = time.monotonic()
        try:
            checks, _ = probe(include_account=False)
        except Exception as exc:
            self._repair_log(
                "repair_probe_finished",
                stage=stage,
                outcome="error",
                durationMs=round((time.monotonic() - started) * 1000),
                **error_fields(exc),
            )
            raise
        failures = sorted(str(code) for code in failed_required(checks))
        self._repair_log(
            "repair_probe_finished",
            stage=stage,
            outcome="blocked" if failures else "passed",
            failedRequired=failures,
            durationMs=round((time.monotonic() - started) * 1000),
        )
        return checks

    def repair(self, approved: frozenset[str], *, allow_preserve: bool = False) -> None:
        checks, _ = probe()
        if (pending := pending_status(self.root, checks, self._repair_log)) is not None:
            self.report_diagnostics(checks, pending)
            self.report(
                "repair_finished",
                code=self.pending_code(pending),
                pendingReboot=pending,
            )
            return
        changes = repair_plan(checks)
        if not changes or changes != approved:
            self.report_diagnostics(checks)
            self.report("repair_finished", code="environment_changed")
            return
        pending = self.repair_environment(
            checks, changes, allow_preserve=allow_preserve
        )
        self.report(
            "repair_finished",
            **({"pendingReboot": pending} if pending is not None else {}),
        )

    def undo_repair(self, record_id: str) -> None:
        checks = self._repair_probe("before_undo")
        pending = pending_status(self.root, checks, self._repair_log)
        if pending is None or pending["recordId"] != record_id:
            raise RepairError("environment_changed")
        EnvironmentRepair(self._repair_log).undo(record_id)
        self.report("undo_repair_finished")

    def _matches_child(self, approved: int | None) -> bool:
        current = child_session()
        self.log(
            "session_check",
            existing=current,
            adopt=approved is not None,
            matches=current == approved,
        )
        if current != approved:
            self.report(
                "state",
                state="idle",
                code="existing_child_session"
                if approved is None
                else "session_changed",
                existingSessionId=current,
            )
            return False
        return True

    def connect(
        self,
        command: dict,
        password: str | None,
        port: int,
        *,
        auth_mode: AuthMode | None = None,
    ) -> None:
        # 先询问是否接管，再请求登录方式。验证凭据后仍须复查目标。
        approved = command.get("adoptSessionId")
        if not self._matches_child(approved):
            return
        account, sid = credentials.current_identity()
        explicit = auth_mode is not None or password is not None
        credential = None

        if explicit:
            choice = credentials.LoginChoice(
                auth_mode or ("password" if password else "passwordless"), password
            )
        elif not isinstance(saved := command.pop("savedLogin", {}), dict):
            raise credentials.CredentialError("credential_unreadable")
        elif account in saved:
            choice = credentials.decode(saved[account])
        elif command.get("interactive") or command.get("passwordRequired") or saved:
            raise credentials.CredentialError("password_required")
        else:
            choice = credentials.LoginChoice("passwordless")

        self.auth_mode = choice.mode
        if choice.mode == "password":
            credential = credentials.Credential(account, choice.password or "")
            started = datetime.now(UTC)
            try:
                credentials.validate(credential)
            except credentials.CredentialError as exc:
                if (
                    not explicit
                    and not command.get("interactive")
                    and exc.native_code == ERROR_LOGON_FAILURE
                ):
                    # 兼容无交互的调用方，继续尝试当前账户已清除密码的情况。
                    choice = credentials.LoginChoice("passwordless")
                    self.auth_mode = choice.mode
                    credential = None
                else:
                    if exc.native_code is not None:
                        failure = recent_failure(started, account, sid, remote=False)
                        if failure:
                            self.report("authentication_failure", **failure)
                    raise

        if not self._matches_child(approved):
            return

        if choice.mode == "credssp":
            prepare_credssp(explicit and command.get("approveCredssp") is True)

        # 只回报验证结果，主后端持有本次输入并负责更新配置。
        if explicit and choice.mode == "password":
            self.report("credential_verified")

        def connected() -> None:
            if self.startup_guard:
                self.startup_guard.on_connected()
            if explicit and choice.mode != "password":
                self.report("credential_verified")
            assert self.viewer is not None
            self.session_id = self.viewer.session_id
            if approved is None and self.session_id is not None:
                try:
                    self._owned_login = identity(
                        ExecutionSessionSpec(kind="child_session"), self.session_id
                    )
                except (OSError, SessionUnavailable):
                    # 父端仍独立核对此次登录；取消时不能仅凭会话号注销。
                    self.log("logon_identity_unverified")

        self.log("viewer_create", useCredential=credential is not None, port=port)
        sizes = {"1080p": (1920, 1080), "1440p": (2560, 1440)}
        self.viewer = RdpViewer(
            auth_mode=choice.mode,
            port=port,
            size=sizes.get(command["resolution"]) or primary_size(),
            owner=int(command["owner"]) if command.get("owner") else None,
            bounds=tuple(command["bounds"]),
            report=self.report_viewer,
            tick=self.tick,
            on_connected=connected,
            adopt_session_id=approved,
            input_enabled=approved is not None
            or command.get("controlMode") == "manual",
        )
        self.report(
            "state",
            state="connecting",
            pid=os.getpid(),
            parentSessionId=self.viewer.parent_session,
        )
        self.rdp_logon = (datetime.now(UTC), account, sid)
        if approved is None and command.get("suppressStartup") is True:
            self.startup_guard = StartupAppsLogonGuard(self.startup_warning)
            if command.get("suppressSharedStartup") is True:
                self.startup_guard.shared = True
            self.startup_guard.begin()
        self.log("viewer_open")
        try:
            self.viewer.open(credential)
        except BaseException as exc:
            self.restore_startup()
            if isinstance(exc, comtypes.COMError) and choice.mode == "credssp":
                raise credentials.CredentialError(
                    "credssp_login_failed", native_code=exc.hresult
                ) from None
            raise
        self.log("viewer_opened")

    def dismiss_cross_device_error(self, session_id: int) -> None:
        from app.execution_session.child_session.process_runner import (
            run_desktop_action,
        )

        desktop = DesktopProcessTarget(
            session_id, Path(__file__).resolve().parents[3], self.root
        )
        try:
            asyncio.run(run_desktop_action(desktop, "dismiss_cross_device_error", {}))
        except Exception as exc:
            self.log("cross_device_logon_dialog_failed", **error_fields(exc))

    def close(self) -> None:
        self.close_session()
        self._owned_login = None
        self._unverified_login = False
        self.report("state", state="idle")

    def startup_warning(self, event: str, *, level: str, reason: str) -> None:
        self.log(event, level=level, reason=reason)
        self.report(event, reason=reason)

    def restore_startup(self) -> None:
        if self.startup_guard and self.startup_guard.restore_pending():
            self.startup_guard = None

    def close_session(self) -> None:
        self.restore_startup()
        self.log("session_close", sessionId=self.session_id)
        viewer = self.viewer
        if viewer is not None:
            try:
                viewer.close()
            except comtypes.COMError as exc:
                self.report("viewer_close_error", nativeCode=exc.hresult)
        self.viewer = None
        self.rdp_logon = None
        self.session_id = None

    def abort(self, *, logoff: bool) -> None:
        viewer = self.viewer
        if viewer is not None and viewer.adopt_session_id is None:
            self._unverified_login |= bool(viewer.connect_started)
        self.close_session()
        if logoff:
            if self._owned_login is not None:
                result = logoff_ready_session(self._owned_login)
                if not result.closed:
                    raise SessionUnavailable(result.reason)
            elif self._unverified_login and child_session() is not None:
                # 登录尚未核对便中止，不能把随后看到的另一会话认作本次创建。
                raise SessionUnavailable("close_unverified")
        self._owned_login = None
        self._unverified_login = False
        self.report("state", state="idle")

    def command(self, command: dict) -> None:
        action = command["action"]
        if action == "check":
            self.report_environment("check")
            checks, _ = probe()
            try:
                pending = pending_status(self.root, checks, self._repair_log)
            except RepairError as exc:
                self.report("diagnostics", checks=checks, repairs=[], code=str(exc))
            else:
                self.report_diagnostics(checks, pending)
        elif action == "connect":
            self.start(command)
        elif action == "repair":
            self.repair(
                frozenset(command["approvedRepairs"]),
                allow_preserve=command.get("allowPreservePendingReboot") is True,
            )
        elif action == "undo_repair":
            self.undo_repair(command["recordId"])
        elif action == "abort":
            self.abort(logoff=command.get("logoff") is True)
        elif action == "close":
            self.close()
        elif action == "park_for_prompt":
            if self.viewer is not None:
                self.viewer.reconcile_attachment()
                self.viewer.set_window_state("hidden")
            self.report("prompt_parked", promptId=command.get("promptId"))
        elif action == "eof":
            self.dead = True
        elif self.viewer is not None:
            # A stale ACK authorizes HWND destruction. Prove the committed parent first.
            self.viewer.reconcile_attachment()
            # Renderer operations are scoped to an attachment; an old client
            # without an id can affect only an unbound legacy attachment.
            if action in {
                "detach",
                "window",
                "volume",
                "bounds",
            } and self.viewer.attachment_id != command.get("attachmentId"):
                self.report("view_ok", applied=False)
                return
            if action == "attach":
                self.viewer.attach(int(command["owner"]), tuple(command["bounds"]))
                self.viewer.attachment_id = command.get("attachmentId")

            elif action == "detach":
                self.viewer.detach()
                self.viewer.attachment_id = None

            elif action == "bounds":
                self.viewer.position(tuple(command["bounds"]))
            elif action == "window":
                self.viewer.set_window_state(command["state"])
            elif action == "control_mode":
                mode = command.get("controlMode")
                if mode not in {"mas", "manual"}:
                    self.report("command_error", action=action, code="invalid_request")
                    return
                self.viewer.set_input_enabled(mode == "manual")
            elif action == "volume":
                self.volume = command["volume"]
                self.next_audio = 0
            self.report("view_ok")
        elif action in {
            "attach",
            "detach",
            "bounds",
            "window",
            "volume",
            "control_mode",
        }:
            self.report("command_error", action=action, code="session_closed")

    def tick(self) -> None:
        while not self.commands.empty():
            command = self.commands.get_nowait()
            self._request_id = command.get("requestId")
            action = command.get("action")
            snapshot = action in ("check", "connect", "repair", "undo_repair", "close")
            supplemental_trace = action in ("abort", "detach")
            fields = {}
            request_id = self._request_id
            if (
                action in ("abort", "close", "detach")
                and isinstance(request_id, str)
                and len(request_id) == 32
                and all(c in "0123456789abcdef" for c in request_id)
            ):
                fields["requestId"] = request_id
            if snapshot:
                self.log("command_start", action=action, **fields)
            elif supplemental_trace:
                post_lifecycle_log(
                    self.lifecycle_log, "command_start", action=action, **fields
                )
            try:
                self.command(command)
            except credentials.CredentialError as exc:
                self.report(
                    "state", state="idle", code=exc.code, nativeCode=exc.native_code
                )
            except RepairError as exc:
                self.report("repair_error", code=str(exc))
                if action == "repair":
                    self.report("repair_finished", code=str(exc))
                elif action == "undo_repair":
                    self.report("undo_repair_finished", code=str(exc))
                elif action != "connect":
                    self.report("command_error", action=action, code=str(exc))
                else:
                    self.report("state", state="idle", code=str(exc))
            except Exception as exc:
                info = getattr(exc, "excepinfo", None)
                self.report(
                    "command_error",
                    action=action,
                    **(
                        {"promptId": command.get("promptId")}
                        if action == "park_for_prompt"
                        else {}
                    ),
                    code="session_unverified"
                    if isinstance(exc, PreviewReparentUnconfirmed)
                    else "connection_failed"
                    if action == "connect"
                    else "logoff_failed"
                    if action in ("abort", "close")
                    else "command_failed",
                    errorType=type(exc).__name__,
                    location=[
                        f"{frame.name}:{frame.lineno}"
                        for frame in traceback.extract_tb(exc.__traceback__)[-5:]
                    ],
                    nativeCode=info[5]
                    if info
                    else getattr(exc, "hresult", getattr(exc, "winerror", None)),
                )
                if action == "connect":
                    self.report("state", state="idle", code="connection_failed")
                elif action == "close":
                    self.report("state", state="disconnected", code="logoff_failed")
            finally:
                self._request_id = None
                if snapshot:
                    self.log("command_end", action=action, **fields)
                    self.system.request(action, self.session_id)
                elif supplemental_trace:
                    post_lifecycle_log(
                        self.lifecycle_log, "command_end", action=action, **fields
                    )
        if self.startup_guard:
            self.startup_guard.tick()
        if self.viewer is not None and self.viewer.owner_exited():
            # run() releases the RDP viewer only; never call abort(logoff=True).
            self.dead = True
        if self.dead:
            bind(user32, "PostQuitMessage", None, C.c_int)(0)
            return
        if self.viewer is None:
            return
        now = time.monotonic()
        if now >= self.next_diagnostics and self.viewer.phase in (
            "connecting",
            "connected",
        ):
            self.next_diagnostics = now + 30
            self.system.request("sample", self.session_id)
        if now >= self.next_sample:
            self.next_sample = now + 1
            self.viewer.sample()
        if self.viewer.phase == "connected" and now >= self.next_audio:
            self.next_audio = now + 2
            try:
                current = (self.volume, audio.apply(os.getpid(), self.volume))
            except (OSError, comtypes.COMError):
                current = (self.volume, 0)
            if current != self.audio_state:
                self.audio_state = current
                self.report("audio", volume=current[0], sessions=current[1])

    def run(self) -> None:
        try:
            self._run()
        finally:
            self.restore_startup()

    def _run(self) -> None:
        self._pump_thread_id = threading.get_native_id()
        threading.Thread(target=self.read_commands, daemon=True).start()
        self.report("ready", pid=os.getpid())
        while not self.dead:
            self.tick()
            viewer = self.viewer
            if viewer is None:
                time.sleep(0.05)
                continue
            viewer.pump_until(lambda: self.viewer is not viewer)
        if self.viewer is not None or self.session_id is not None:
            self.close()


def main() -> None:
    root = Path(sys.argv[1]).resolve(strict=True)
    # 非交互会话无法设置进程 DPI，仍须返回环境诊断中的 interactive 失败原因。
    if process_session(os.getpid()) != 0:
        set_dpi_awareness()
    comtypes.client.gen_dir = None
    ole = C.WinDLL("ole32", winmode=SYSTEM32)
    bind(ole, "OleInitialize", C.HRESULT, W.LPVOID)(None)
    try:
        Host(root).run()
    finally:
        bind(ole, "OleUninitialize", None)()


if __name__ == "__main__":
    main()
