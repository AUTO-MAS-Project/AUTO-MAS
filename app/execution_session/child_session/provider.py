"""由后端维持的 Windows 桌面分身。预览窗仅改变画面的停靠位置。"""

import asyncio
import json
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import replace
from typing import Any, ClassVar, Literal, TypedDict
from uuid import uuid4

from ..errors import SessionCleanupUnconfirmed, SessionUnavailable
from ..lifecycle_log import lifecycle_event, lifecycle_scope
from ..provider import OpeningCancellation, WorkerHandle
from ..types import (
    AuthMode,
    CloseMode,
    CloseResult,
    EnvironmentProbeResult,
    ExecutionSessionOption,
    ExecutionSessionTarget,
    ReadySession,
    SessionControlMode,
    WorkerLaunchSpec,
)
from .session_identity import (
    identity,
    login_ended,
    logoff_ready_session,
    no_child_session,
)


class LoginReply(TypedDict):
    authMode: AuthMode
    password: str | None
    approveCredssp: bool


_AUTH_RETRY_CODES = frozenset(
    {
        "password_required",
        "password_invalid",
        "credential_unreadable",
        "account_mismatch",
        "rdp_authentication_failed",
        "blank_password_restricted",
        "credssp_policy_required",
        "credssp_policy_cancelled",
        "credssp_policy_blocked",
        "credssp_login_failed",
    }
)
_CLOSE_COMMANDS = frozenset({"abort", "close", "detach"})


class ChildSessionProvider:
    kind: ClassVar[str] = "child_session"

    startup_notice = ""

    def __init__(self) -> None:
        self.baseline: dict[int, float] = {}
        self.size: tuple[int, int] | None = None
        self._preview: ContextVar[dict[str, Any]] = ContextVar("preview", default={})
        self._view_lock = asyncio.Lock()
        self.host: asyncio.subprocess.Process | None = None
        self.reader: asyncio.Task[None] | None = None
        self.events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._pending: dict[str, tuple[str, asyncio.Future[dict[str, Any]]]] = {}
        self._dismiss_task: asyncio.Task[None] | None = None
        self._observer: asyncio.Task[None] | None = None
        self.session: ReadySession | None = None
        self.adopted = False
        self.control_mode: SessionControlMode | None = None
        self.prompt: dict[str, Any] | None = None
        self._answer: asyncio.Future[LoginReply | str | None] | None = None
        self._auth_details: dict[str, str | bool] = {}
        self._may_have_new_login = False

    def list_targets(self) -> list[ExecutionSessionOption]:
        return [ExecutionSessionOption(self.kind, "桌面分身")]

    def probe_environment(self) -> EnvironmentProbeResult:
        return EnvironmentProbeResult(
            sys.platform == "win32",
            "仅 Windows 支持桌面分身" if sys.platform != "win32" else "",
        )

    def conflicts_with(self) -> tuple[str, ...]:
        return ("local_user",)

    def is_active(self) -> bool:
        return self.host is not None and self.host.returncode is None

    @contextmanager
    def prepare_preview(self, resolution: str) -> Iterator[None]:
        # 仅首位创建连接的调用方传递本次输入，冲突或复用不得污染下一次连接。
        token = self._preview.set({"resolution": resolution})
        try:
            yield
        finally:
            self._preview.reset(token)

    async def preview_command(
        self, action: str, *, expected: ReadySession | None = None, **options: Any
    ) -> bool:
        async with self._view_lock:
            async with asyncio.timeout(5):
                if expected is not None and self.session is not expected:
                    return False
                if self.session is None:
                    raise SessionUnavailable("session_closed")
                result = await self._command(action, "view_ok", **options)
                return result.get("applied") is not False

    async def set_control_mode(self, mode: SessionControlMode) -> None:
        await self.preview_command("control_mode", controlMode=mode)
        self.control_mode = mode
        if mode == "manual":
            await self._stop_observer()

    async def _command(self, action: str, event: str, **options: Any) -> dict[str, Any]:
        request_id = uuid4().hex
        future: asyncio.Future[dict[str, Any]] = (
            asyncio.get_running_loop().create_future()
        )
        self._pending[request_id] = (event, future)
        with (
            lifecycle_scope("preview_host")
            if action in _CLOSE_COMMANDS
            else nullcontext()
        ) as trace:
            if trace:
                trace.emit(
                    "host_close_command_begin",
                    action=action,
                    requestId=request_id,
                    hostPid=getattr(self.host, "pid", None),
                )
            replied = False
            try:
                await self.send(action, requestId=request_id, **options)
                response = await future
                replied = True
                return response
            finally:
                self._pending.pop(request_id, None)
                if trace:
                    trace.emit(
                        "host_close_command_end",
                        action=action,
                        requestId=request_id,
                        outcome="reply_received" if replied else "no_expected_reply",
                    )

    def _fail_pending(self, code: str = "host_unavailable") -> None:
        pending = list(self._pending.values())
        self._pending.clear()
        for _, future in pending:
            if not future.done():
                future.set_exception(SessionUnavailable(code))

    def _dispatch_event(self, event: dict[str, Any]) -> None:
        if event.get("event") == "startup_guard":
            self.startup_notice = (
                "grace" if event.get("reason") == "primary_logon_grace" else "partial"
            )
            return
        if (
            event.get("state") == "disconnected"
            and event.get("code") != "logoff_failed"
        ):
            self._lost()
        request_id = event.get("requestId")
        if request_id is not None:
            pending = self._pending.get(request_id)
            if pending is None:
                # 历史超时命令（如 bounds/window/volume）的迟到响应直接丢弃，不污染后续命令。
                return
            expected, future = pending
            if event["event"] == "command_error":
                self._pending.pop(request_id, None)
                if not future.done():
                    future.set_exception(
                        SessionUnavailable(event.get("code", "host_unavailable"))
                    )
            elif event["event"] == expected and event.get("state") != "connecting":
                self._pending.pop(request_id, None)
                if not future.done():
                    future.set_result(event)
            return
        if event["event"] in (
            "diagnostics",
            "credential_verified",
            "repair_finished",
            "ready",
            "state",
            "command_error",
            "view_ok",
        ):
            self.events.put_nowait(event)

    def _lost(self) -> None:
        from app.execution_session import sessions

        if self.session:
            sessions.preview_transport_lost(self.session.target)

    async def _read(self, stream: asyncio.StreamReader) -> None:
        try:
            while line := await stream.readline():
                self._dispatch_event(json.loads(line))
        finally:
            self._fail_pending("host_unavailable")
            self._lost()
            self.events.put_nowait({"event": "eof"})
            if self._answer and not self._answer.done():
                self._answer.set_exception(SessionUnavailable("host_unavailable"))

    async def _open(self) -> None:
        from subprocess import CREATE_NO_WINDOW

        from app.core import Config

        self._fail_pending("host_unavailable")
        self.events = asyncio.Queue()
        self._auth_details.clear()
        self.host = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "app.execution_session.child_session.host",
            str(Config.work_path),
            cwd=Config.source_path,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            creationflags=CREATE_NO_WINDOW,
        )
        assert self.host.stdout is not None
        self.reader = asyncio.create_task(self._read(self.host.stdout))
        await self._event("ready")

    async def _event(
        self, name: str, *, login: LoginReply | None = None
    ) -> dict[str, Any]:
        while True:
            event = await self.events.get()
            if event["event"] in ("eof", "command_error"):
                raise SessionUnavailable(event.get("code", "host_unavailable"))
            if event["event"] == "credential_verified" and login is not None:
                from . import credentials

                try:
                    await credentials.save(
                        credentials.LoginChoice(login["authMode"], login["password"])
                    )
                except Exception:
                    from app.utils import get_logger

                    get_logger("桌面分身").warning(
                        "无法保存 Windows 登录凭据，下次连接需重新输入"
                    )
                login = None
                continue
            if event["event"] == "diagnostics":
                checks = {row["code"]: row for row in event["checks"]}
                source = next(
                    (
                        code.removeprefix("account_source_")
                        for code in checks
                        if code.startswith("account_source_")
                    ),
                    "unknown",
                )
                self._auth_details = {
                    "accountSource": source,
                    "helloOnly": "hello_only" in checks,
                    "limitBlankPassword": checks.get("limit_blank_password", {}).get(
                        "value"
                    )
                    is True,
                    "credsspReady": checks.get("credssp_ready", {}).get("ok") is True,
                }
            if event["event"] == name and event.get("state") != "connecting":
                ready = event.get("credsspReady")
                if isinstance(ready, bool):
                    self._auth_details["credsspReady"] = ready
                return event

    async def send(self, action: str, **kwargs: Any) -> None:
        if not self.host or not self.host.stdin or self.host.returncode is not None:
            raise SessionUnavailable("session_closed")
        if (
            action == "connect"
            and "authMode" not in kwargs
            and "password" not in kwargs
        ):
            from .credentials import saved_login

            kwargs.update(saved_login())
        self.host.stdin.write(json.dumps({"action": action, **kwargs}).encode() + b"\n")
        await self.host.stdin.drain()

    async def _observe_startup(self, session: ReadySession) -> None:
        from app.core import Config
        from app.utils import get_logger

        from .process_runner import run_desktop_action
        from .target import DesktopProcessTarget

        loop = asyncio.get_running_loop()
        log = get_logger("桌面分身")

        def record(kind: str) -> None:
            if self.session is not session or self.control_mode != "mas":
                return
            if kind in ("dialog", "overlap", "focus"):
                log.info("分身登录期间窗口事件：{}", kind)
                if kind != "focus" and not self.startup_notice:
                    self.startup_notice = "interference"

        try:
            if (
                await asyncio.to_thread(identity, session.target, session.session_id)
                != session
            ):
                return
            desktop = DesktopProcessTarget(
                session.session_id, Config.source_path, Config.work_path
            )
            async with asyncio.timeout(135):
                await run_desktop_action(
                    desktop,
                    "observe_startup",
                    {
                        "session": session.session_id,
                        "sid": session.user_sid,
                        "logon": session.logon_id,
                    },
                    on_log=lambda kind: loop.call_soon_threadsafe(record, kind),
                )
        except Exception as exc:
            log.warning("分身窗口观察已停止：{}", type(exc).__name__)

    async def _stop_observer(self) -> None:
        task, self._observer = self._observer, None
        if task and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _stop_dismiss_task(self) -> None:
        await self._stop_observer()
        task = self._dismiss_task
        self._dismiss_task = None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _dismiss_cross_device_error(self, session_id: int) -> None:
        from app.core import Config
        from app.utils import get_logger

        from .process_runner import run_desktop_action
        from .target import DesktopProcessTarget

        desktop = DesktopProcessTarget(session_id, Config.source_path, Config.work_path)
        try:
            await run_desktop_action(desktop, "dismiss_cross_device_error", {})
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            get_logger("桌面分身").debug("忽略跨设备登录弹窗检查异常：{}", exc)

    async def _shutdown(self) -> None:
        await self._stop_dismiss_task()
        self._fail_pending("session_closed")
        host = self.host
        if host is None:
            self.session = None
            self.adopted = False
            self.control_mode = None
            self.baseline = {}
            self.size = None
            return
        if host.stdin:
            host.stdin.close()
        try:
            async with asyncio.timeout(8):
                await host.wait()
        except TimeoutError:
            lifecycle_event(
                "preview_host_wait_timeout", hostPid=getattr(host, "pid", None)
            )
            host.kill()
            await host.wait()
        lifecycle_event(
            "preview_host_ended",
            hostPid=getattr(host, "pid", None),
            exitCode=getattr(host, "returncode", None),
        )
        if self.reader:
            await asyncio.gather(self.reader, return_exceptions=True)
        self.reader = None
        self.host = None
        self.session = None
        self.adopted = False
        self.control_mode = None
        self.baseline = {}
        self.size = None

    def cancel_prompt(self) -> None:
        if self.prompt and self._answer and not self._answer.done():
            self._answer.set_result(None)

    def respond(self, prompt_id: str, value: LoginReply | str | None) -> None:
        if (
            not self.prompt
            or self.prompt["id"] != prompt_id
            or not self._answer
            or self._answer.done()
        ):
            raise SessionUnavailable("该连接请求已结束")
        self._answer.set_result(value)

    async def _ask(
        self,
        state: Literal["waiting_auth", "waiting_takeover"],
        deadline: float,
        reason: str,
    ) -> LoginReply | str:
        from app.core import Publisher
        from app.core.ws import protocol

        self._answer = asyncio.get_running_loop().create_future()
        self.prompt = {
            "id": uuid4().hex,
            "state": state,
            "expiresAt": int(deadline * 1000),
            "reason": reason,
        }
        if state == "waiting_auth":
            self.prompt.update(
                {
                    "accountSource": "unknown",
                    "helloOnly": False,
                    "limitBlankPassword": False,
                    "credsspReady": False,
                    **self._auth_details,
                }
            )
        try:
            await Publisher.send(
                id=self.kind, type=protocol.EXECUTION_SESSION_PROMPT, data=self.prompt
            )
            response = await self._answer
            if response is None:
                raise SessionUnavailable(
                    "takeover_cancelled"
                    if state == "waiting_takeover"
                    else "login_cancelled"
                )
            return response
        finally:
            self.prompt = None
            self._answer = None
            await Publisher.send(
                id=self.kind,
                type=protocol.EXECUTION_SESSION_PROMPT,
                data={"state": "idle"},
            )

    async def _connect(
        self, target: ExecutionSessionTarget, deadline: float, mode: SessionControlMode
    ) -> ReadySession:
        from app.core import Config
        from app.utils.windows.host import is_admin

        from .inventory import login_baseline

        if not is_admin():
            raise SessionUnavailable("child_admin_required")
        self.startup_notice = ""

        preview = self._preview.get()
        self._preview.set({})
        await self._open()
        command: dict[str, Any] = {
            "bounds": [0, 0, 960, 540],
            "resolution": "1080p",
            "interactive": True,
            "controlMode": mode,
            **preview,
            "suppressStartup": Config.setting.DesktopSession.SuppressStartupApps,
            "suppressSharedStartup": Config.setting.DesktopSession.SuppressSharedStartup,
        }
        login: LoginReply | None = None
        while True:
            self._may_have_new_login = "adoptSessionId" not in command
            await self.send("connect", **command)
            event = await self._event("state", login=login)
            code = event.get("code", "")
            if event["state"] == "connected":
                self.size = tuple(event["size"])
                self.adopted = bool(event.get("adopted"))
                self.control_mode = "manual" if self.adopted else mode
                ready = await asyncio.to_thread(identity, target, event["sessionId"])
                self.baseline = (
                    {}
                    if self.adopted
                    else await asyncio.to_thread(login_baseline, ready.session_id)
                )
                self.session = replace(ready, adopted=self.adopted)
                if not self.adopted:
                    self._dismiss_task = asyncio.create_task(
                        self._dismiss_cross_device_error(ready.session_id)
                    )
                    if mode == "mas" and command["suppressStartup"]:
                        self._observer = asyncio.create_task(
                            self._observe_startup(self.session)
                        )
                return self.session
            if event["state"] == "disconnected" or event.get("viewerStarted") is True:
                # 登录失败也可能留下本次新建的分身，重试前回收它。
                await self._abort_opening(mode)
            else:
                self._may_have_new_login = False
            if code == "existing_child_session":
                await self._ask("waiting_takeover", deadline, code)
                command["adoptSessionId"] = event["existingSessionId"]
            elif code in _AUTH_RETRY_CODES:
                response = await self._ask("waiting_auth", deadline, code)
                assert isinstance(response, dict)
                login = response
                command.update(response)
            else:
                raise SessionUnavailable(code or "connection_failed")

    async def _abort_opening(self, mode: SessionControlMode) -> None:
        event = await self._command("abort", "state", logoff=mode == "mas")
        if event["state"] != "idle":
            raise SessionUnavailable("close_unverified")
        self._may_have_new_login = False

    async def ensure_ready(
        self,
        target: ExecutionSessionTarget,
        *,
        timeout: float | None = None,
        control_mode: SessionControlMode = "mas",
        cancel_event: asyncio.Event | None = None,
    ) -> ReadySession:
        seconds = 120 if timeout is None else timeout
        self._may_have_new_login = False
        opening = asyncio.create_task(
            self._connect(target, time.time() + seconds, control_mode)
        )
        stop = asyncio.create_task(cancel_event.wait()) if cancel_event else None
        try:
            async with asyncio.timeout(seconds):
                if stop:
                    done, _ = await asyncio.wait(
                        [opening, stop], return_when=asyncio.FIRST_COMPLETED
                    )
                    if stop in done:
                        raise asyncio.CancelledError
                return await opening
        except BaseException as opening_error:
            # A view disappearing is not a request to remove a login that may
            # already have been established before the readiness ACK.
            cleanup_mode = (
                "manual"
                if OpeningCancellation.preserves_login(cancel_event, opening_error)
                else control_mode
            )
            opening.cancel()
            await asyncio.gather(opening, return_exceptions=True)
            try:
                if self.is_active():
                    async with asyncio.timeout(45):
                        await self._abort_opening(cleanup_mode)
            except (TimeoutError, OSError, SessionUnavailable):
                from app.utils import get_logger

                get_logger("桌面分身").warning("连接取消后未能确认分身清理结果")
            finally:
                try:
                    await self._shutdown()
                except (TimeoutError, OSError, RuntimeError) as shutdown_error:

                    def opening_gone() -> bool:
                        return not self.is_active() and (
                            cleanup_mode == "manual"
                            or not self._may_have_new_login
                            or no_child_session()
                        )

                    raise SessionCleanupUnconfirmed(
                        "close_unverified", is_gone=opening_gone
                    ) from shutdown_error
            if (
                cleanup_mode == "mas"
                and self._may_have_new_login
                and not await asyncio.to_thread(no_child_session)
            ):
                raise SessionCleanupUnconfirmed(
                    "close_unverified", is_gone=no_child_session
                ) from opening_error
            raise
        finally:
            if stop:
                stop.cancel()

    async def spawn_worker(
        self, session: ReadySession, *, worker_spec: WorkerLaunchSpec
    ) -> WorkerHandle:
        from .worker import spawn

        if session != self.session or not self.is_active():
            raise SessionUnavailable("session_closed")
        return await spawn(session, worker_spec)

    async def unmanaged(self) -> tuple[str, ...] | None:
        from .inventory import unmanaged_processes

        current = self.session
        if not current:
            return ()
        names = await asyncio.to_thread(
            unmanaged_processes, current.session_id, self.baseline
        )
        if names:
            from app.utils import get_logger

            get_logger("桌面分身").warning("分身中存在未托管程序：{}", "、".join(names))
        return names

    async def verify_closed(self, session: ReadySession) -> bool:
        if self.session is not None and self.session != session:
            return False
        if self.is_active():
            return False
        return await asyncio.to_thread(login_ended, session)

    async def request_close(
        self, session: ReadySession, *, mode: CloseMode = "logoff", force: bool = False
    ) -> CloseResult:
        from .preview import stop_previews

        async with self._view_lock:
            if self.session is not None and self.session != session:
                return CloseResult(False, "session_changed")
            if mode == "logoff" and not force:
                names = await self.unmanaged()
                if names is None or names:
                    return CloseResult(
                        False,
                        "close_unverified" if names is None else "close_blocked",
                        names or (),
                    )
            await self._stop_dismiss_task()
            await stop_previews()
            if self.is_active():
                try:
                    async with asyncio.timeout(45):
                        event = await self._command("close", "state")
                        if event["state"] != "idle":
                            raise SessionUnavailable(
                                event.get("code", "host_unavailable")
                            )
                        lifecycle_event("host_preview_release", confirmed=True)
                except (TimeoutError, SessionUnavailable, OSError) as error:
                    from app.utils import get_logger

                    lifecycle_event("host_preview_release", confirmed=False)
                    get_logger("桌面分身").warning(
                        "分身宿主未确认断开，释放受本进程托管的预览：{}",
                        type(error).__name__,
                    )
            await self._shutdown()
            # 仅释放预览不等于注销，包括宿主已死、客户端断开、没有窗口等路径。
            if mode == "logoff":
                return await asyncio.to_thread(logoff_ready_session, session)
            lifecycle_event(
                "session_logoff_not_requested", sessionId=session.session_id
            )
            return CloseResult(True)
