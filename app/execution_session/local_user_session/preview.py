"""本机 FreeRDP 预览。宿主持有进程，窗口只负责展示。"""

import asyncio
import json
import os
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from ..errors import (
    SessionCleanupUnconfirmed,
    SessionConflict,
    SessionOpeningCleanupRequired,
    SessionUnavailable,
)
from ..manager import ExecutionSessionManager
from ..preview_requests import RetiredPreviewRequests
from ..provider import OpeningCancellation
from ..types import (
    CloseMode,
    CloseResult,
    EnvironmentProbeResult,
    ExecutionSessionTarget,
    ReadySession,
    SessionControlMode,
)
from .settings import LocalChannel

VIEW_ACK_TIMEOUT = 4.0
SESSION_CONFIRM_TIMEOUT = 10.0
NEW_LOGIN_CONFIRM_TIMEOUT = 120.0
SESSION_POLL_INTERVAL = 0.2
DEFAULT_SIZE = (1920, 1080)
RESOLUTION_SIZES = {"1080p": DEFAULT_SIZE, "1440p": (2560, 1440)}


def _primary_size() -> tuple[int, int]:
    from ..windows_session import primary_size

    return primary_size()


def resolution_size(resolution: str) -> tuple[int, int]:
    """把连接分辨率档位映射为 RDP 桌面尺寸；primary 读取本机主屏分辨率。"""
    if resolution in RESOLUTION_SIZES:
        return RESOLUTION_SIZES[resolution]
    return _primary_size()


@dataclass(frozen=True)
class PreviewWindow:
    hwnd: str
    parent_pid: int
    width: int
    height: int


@dataclass(frozen=True)
class _OpeningPreview:
    request_id: UUID
    stop: asyncio.Event
    finished: asyncio.Event
    size: tuple[int, int]


@dataclass(frozen=True)
class AccountSession:
    active: bool
    rdp: bool
    connected_at: int
    logged_on_at: int


def _account_sessions(
    username: str, *, include_inactive: bool = False
) -> dict[int, AccountSession]:
    import pywintypes
    import win32api
    import win32ts

    from ..windows_session import session_times

    server = win32ts.WTS_CURRENT_SERVER_HANDLE
    machine = win32api.GetComputerName().casefold()
    found: dict[int, AccountSession] = {}
    states = (win32ts.WTSActive, win32ts.WTSDisconnected)
    try:
        for row in win32ts.WTSEnumerateSessions(server, 1, 0):
            session_id = row["SessionId"]
            if (
                not session_id
                or row["State"] == win32ts.WTSListen
                or (not include_inactive and row["State"] not in states)
            ):
                continue
            name = win32ts.WTSQuerySessionInformation(
                server, session_id, win32ts.WTSUserName
            )
            if name.casefold() != username.casefold():
                continue
            domain = win32ts.WTSQuerySessionInformation(
                server, session_id, win32ts.WTSDomainName
            )
            if domain.casefold() != machine:
                continue
            protocol = win32ts.WTSQuerySessionInformation(
                server, session_id, win32ts.WTSClientProtocolType
            )
            state, connected, logged_on = session_times(session_id)
            if include_inactive and not logged_on:
                raise SessionUnavailable("local_session_identity_unverified")
            if logged_on and (include_inactive or state in states):
                found[session_id] = AccountSession(
                    state == win32ts.WTSActive, protocol == 2, connected, logged_on
                )
    except pywintypes.error as error:
        raise OSError(None, "Windows 会话查询失败", None, error.winerror) from error
    return found


def _parameters(
    channel: LocalChannel, window: PreviewWindow | None, startup_size: tuple[int, int]
) -> tuple[bytes, dict[int, AccountSession]]:
    from app.utils.windows.local_rdp.accounts import credential

    from ..windows_session import process_session

    if window is not None and process_session(window.parent_pid) != process_session(
        os.getpid()
    ):
        raise SessionUnavailable("local_preview_window_invalid")
    saved = credential({"username": channel.username, "sid": channel.sid})
    payload = json.dumps(
        {
            **saved,
            "host": "127.0.0.2",
            "hwnd": window.hwnd if window else "0",
            "parentPid": window.parent_pid if window else 0,
            "width": window.width if window else startup_size[0],
            "height": window.height if window else startup_size[1],
        },
        ensure_ascii=False,
    ).encode("utf-8")
    # A transitional pre-existing login remains adopted, even if its connection
    # only becomes active after the preview handshake.
    return payload + b"\n", _account_sessions(channel.username, include_inactive=True)


def _identify(
    target: ExecutionSessionTarget,
    sid: str,
    previous: dict[int, AccountSession],
    current: dict[int, AccountSession],
) -> ReadySession | None:
    # 同名账户已处于活跃状态时，要求 Windows 提供本次新连接的证据。
    matches = [
        (session_id, session)
        for session_id, session in current.items()
        if session.active and session.rdp and previous.get(session_id) != session
    ]
    if len(matches) != 1:
        return None
    session_id, session = matches[0]
    before = previous.get(session_id)
    return ReadySession(
        target,
        session_id,
        sid,
        session.logged_on_at,
        before is not None and before.logged_on_at == session.logged_on_at,
    )


class LocalPreview:
    def __init__(
        self,
        channel: LocalChannel,
        window: PreviewWindow | None,
        request_id: UUID,
        executable: Path,
        stopped: Callable[["LocalPreview"], None],
        stop: asyncio.Event,
        *,
        startup_size: tuple[int, int] = DEFAULT_SIZE,
    ):
        self._startup_size = startup_size
        self.channel = channel
        self.window = window
        self.request_id = request_id
        self.executable = executable
        self.target = ExecutionSessionTarget(kind="local_user", channel_id=channel.id)
        self.stop = stop
        self.attached = False
        self.last_detached: UUID | None = None
        self.error: str | None = None
        from .preview_diagnostics import PreviewDiagnostics

        self._diagnostics = PreviewDiagnostics()
        self._stopped = stopped
        self._process: asyncio.subprocess.Process | None = None
        self._reader: asyncio.Task[None] | None = None
        self._ready: asyncio.Future[str | None] = (
            asyncio.get_running_loop().create_future()
        )
        self._control: asyncio.Future[str] | None = None
        self._view: asyncio.Future[str] | None = None
        self._write_lock = asyncio.Lock()

    @property
    def is_live(self) -> bool:
        return self._process is not None and self._process.returncode is None

    def probe_environment(self) -> EnvironmentProbeResult:
        return EnvironmentProbeResult(
            self.executable.is_file(), "local_preview_host_missing"
        )

    async def ensure_ready(
        self,
        target: ExecutionSessionTarget,
        *,
        timeout: float | None = None,
        control_mode: SessionControlMode = "manual",
        cancel_event: asyncio.Event | None = None,
    ) -> ReadySession:
        previous: dict[int, AccountSession] = {}
        verified: ReadySession | None = None
        submitted = False
        stop = asyncio.create_task((cancel_event or self.stop).wait())
        try:
            payload, previous = await asyncio.to_thread(
                _parameters, self.channel, self.window, self._startup_size
            )
            if stop.done() or self.stop.is_set():
                raise asyncio.CancelledError
            self._process = await asyncio.create_subprocess_exec(
                str(self.executable),
                cwd=self.executable.parent,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self._reader = asyncio.create_task(self._read(self._process))
            pipe = self._process.stdin
            assert pipe is not None
            started = datetime.now(UTC)
            pipe.write(payload)
            submitted = True
            del payload
            await pipe.drain()
            done, _ = await asyncio.wait(
                [self._ready, stop],
                timeout=timeout or 45,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if stop in done:
                raise asyncio.CancelledError
            if self._ready not in done:
                raise SessionUnavailable("local_preview_connect_timeout")
            if error := self._ready.result():
                raise SessionUnavailable(error)
            ready = await self._confirm_session(
                target, previous, stop, self._reader, started
            )
            from ..windows_session import verify_local_login

            await asyncio.to_thread(verify_local_login, ready, self.channel.sid)
            verified = ready
            if control_mode == "mas" and not ready.adopted:
                await self.set_control_mode("mas")
            return ready
        except BaseException as opening_error:
            managed_cleanup = (
                control_mode == "mas"
                and not OpeningCancellation.preserves_login(cancel_event, opening_error)
            )

            def opening_gone() -> bool:
                if self.is_live:
                    return False
                if not submitted or not managed_cleanup:
                    return True
                # 没有确认身份时绝不操作登录。仅以 Windows 报告的登录代次作
                # 消极核对；看不清或出现新代次时，保留宿主占位等待下次复核。
                try:
                    current = _account_sessions(
                        self.channel.username, include_inactive=True
                    )
                    return all(
                        number in previous
                        and previous[number].logged_on_at == login.logged_on_at
                        for number, login in current.items()
                    )
                except (OSError, SessionUnavailable):
                    return False

            try:
                closed = await self._disconnect()
            except (OSError, RuntimeError, asyncio.CancelledError):
                closed = False
            if verified and managed_cleanup and not verified.adopted:
                raise SessionOpeningCleanupRequired(
                    "local_preview_control_unconfirmed", verified
                ) from opening_error
            if not closed or not await asyncio.to_thread(opening_gone):
                raise SessionCleanupUnconfirmed(
                    "local_preview_close_unverified", is_gone=opening_gone
                ) from opening_error
            raise
        finally:
            stop.cancel()

    async def _confirm_session(
        self,
        target: ExecutionSessionTarget,
        previous: dict[int, AccountSession],
        stop: asyncio.Task[bool],
        reader: asyncio.Task[None],
        started: datetime,
    ) -> ReadySession:
        from app.utils import get_logger

        # FreeRDP PostConnect 早于 Windows 发布登录或重连状态。没有已有登录时，
        # Windows 还可能在初始化用户配置文件，重连则沿用较短的确认时限。
        loop = asyncio.get_running_loop()
        timeout = SESSION_CONFIRM_TIMEOUT if previous else NEW_LOGIN_CONFIRM_TIMEOUT
        deadline = loop.time() + timeout
        query_error = None
        current = {}
        while True:
            session = None
            try:
                current = await asyncio.to_thread(
                    _account_sessions, self.channel.username
                )
                query_error = None
                session = _identify(target, self.channel.sid, previous, current)
            except (OSError, SessionUnavailable) as error:
                query_error = getattr(error, "winerror", None) or type(error).__name__
            if stop.done() or self.stop.is_set():
                raise asyncio.CancelledError
            if reader.done() or (
                self._process and self._process.returncode is not None
            ):
                raise SessionUnavailable(self.error or "local_preview_disconnected")
            if session is not None:
                return session
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            await asyncio.wait(
                [stop, reader],
                timeout=min(SESSION_POLL_INTERVAL, remaining),
                return_when=asyncio.FIRST_COMPLETED,
            )
        from .preview_diagnostics import login_diagnostics

        # Windows 事件服务无响应时也要及时释放预览进程。
        try:
            async with asyncio.timeout(1):
                diagnostics = await asyncio.to_thread(
                    login_diagnostics, started, self.channel.username, self.channel.sid
                )
        except TimeoutError:
            diagnostics = {"timeout": True}
        get_logger("本地多用户").warning(
            "FreeRDP 握手后未确认 Windows 会话，申请={}，确认时限={}秒，连接前={}，最后查询={}，查询错误={}，登录诊断={}",
            self.request_id,
            timeout,
            previous,
            current,
            query_error,
            diagnostics,
        )
        raise SessionUnavailable("local_preview_session_unverified")

    async def _read(self, process: asyncio.subprocess.Process) -> None:
        assert process.stdout is not None
        try:
            while line := await process.stdout.readline():
                event = json.loads(line)
                match event.get("state"):
                    case "connected" if not self._ready.done():
                        self._ready.set_result(None)
                    case "control" if self._control and not self._control.done():
                        self._control.set_result(event.get("detail", ""))
                    case "view" if self._view and not self._view.done():
                        self._view.set_result(event.get("detail", ""))
                    case "diagnostics" if isinstance(event.get("detail"), str):
                        self._diagnostics.observe(event["detail"])
                    case "error":
                        detail = event.get("detail")
                        code = (
                            re.search(r"\b0x[0-9A-Fa-f]{8}\b", detail)
                            if isinstance(detail, str)
                            else None
                        )
                        self.error = (
                            f"FreeRDP {code[0]}"
                            if code
                            else "local_preview_connect_failed"
                        )
        except (AttributeError, OSError, ValueError):
            self.error = "local_preview_protocol_invalid"
            if process.stdin is not None:
                process.stdin.close()
        finally:
            await process.wait()
            self._diagnostics.finish()
            if not self._ready.done():
                self._ready.set_result(self.error or "local_preview_disconnected")
            if self._control and not self._control.done():
                self._control.set_result("")
            if self._view and not self._view.done():
                self._view.set_result("")
            self._stopped(self)

    async def set_control_mode(self, mode: SessionControlMode) -> None:
        async with self._write_lock:
            await self._set_control_mode(mode)

    async def _set_control_mode(self, mode: SessionControlMode) -> None:
        if self._process is None or self._process.stdin is None or self.stop.is_set():
            raise SessionUnavailable("local_preview_disconnected")
        self._control = asyncio.get_running_loop().create_future()
        try:
            self._process.stdin.write(b"M" if mode == "manual" else b"R")
            await self._process.stdin.drain()
            if await asyncio.wait_for(self._control, 4) != mode:
                raise SessionUnavailable("local_preview_control_unconfirmed")
        except (OSError, TimeoutError) as error:
            self.stop.set()
            self._process.stdin.close()
            raise SessionUnavailable("local_preview_control_unconfirmed") from error
        except asyncio.CancelledError:
            self.stop.set()
            self._process.stdin.close()
            raise
        finally:
            self._control = None

    async def set_view(self, window: PreviewWindow | None) -> None:
        from ..windows_session import process_session

        if window and process_session(window.parent_pid) != process_session(
            os.getpid()
        ):
            raise SessionUnavailable("local_preview_window_invalid")
        async with self._write_lock:
            if (
                self._process is None
                or self._process.stdin is None
                or self.stop.is_set()
            ):
                raise SessionUnavailable("local_preview_disconnected")
            code = f"A{window.hwnd},{window.parent_pid}\n" if window else "D"
            expected = "attached" if window else "detached"
            # The wire has no command IDs. Keep a timed-out request in flight
            # until ITS reply (or EOF) is consumed. A late ACK may never be
            # interpreted as acknowledging a later HWND or detach.
            previous = self._view
            if previous is not None:
                try:
                    await asyncio.wait_for(asyncio.shield(previous), VIEW_ACK_TIMEOUT)
                except TimeoutError as error:
                    raise SessionUnavailable(
                        "local_preview_view_unconfirmed"
                    ) from error
            if self._process.returncode is not None:
                raise SessionUnavailable("local_preview_disconnected")
            self._view = asyncio.get_running_loop().create_future()
            try:
                self._process.stdin.write(code.encode("ascii"))
                await self._process.stdin.drain()
                if (
                    await asyncio.wait_for(asyncio.shield(self._view), VIEW_ACK_TIMEOUT)
                    != expected
                ):
                    raise SessionUnavailable("local_preview_view_unconfirmed")
            except (OSError, TimeoutError) as error:
                raise SessionUnavailable("local_preview_view_unconfirmed") from error
            finally:
                if self._view.done():
                    self._view = None

    async def _disconnect(self) -> bool:
        process, reader = self._process, self._reader
        if process is None or reader is None:
            return True
        if process.stdin is not None:
            process.stdin.close()
        try:
            await asyncio.wait_for(asyncio.shield(reader), 7)
        except TimeoutError:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            except OSError:
                return False
            try:
                await asyncio.wait_for(asyncio.shield(reader), 3)
            except TimeoutError:
                return False
        return process.returncode is not None

    async def request_close(
        self, session_id: int, *, mode: CloseMode = "disconnect", force: bool = False
    ) -> CloseResult:
        self.stop.set()
        closed = await self._disconnect()
        return CloseResult(closed, "" if closed else "close_unverified")


class LocalPreviewService:
    """Owns channels and view attachments; manager owns readiness and lifetime."""

    def __init__(
        self, sessions: ExecutionSessionManager, executable: Callable[[], Path]
    ):
        self.sessions = sessions
        self.executable = executable
        self.connections: dict[str, LocalPreview] = {}
        self._views: dict[str, UUID] = {}
        # A close can arrive while the /attach HTTP handler is still checking
        # its arguments. Never let that delayed request reattach a released HWND.
        self._detached = RetiredPreviewRequests()
        self._opening: dict[str, _OpeningPreview] = {}

    def startup_size(self, channel_id: str) -> tuple[int, int]:
        opening = self._opening.get(channel_id)
        return opening.size if opening and not opening.stop.is_set() else DEFAULT_SIZE

    def stopped(self, preview: LocalPreview) -> None:
        channel_id = preview.channel.id
        if self.connections.get(channel_id) is preview:
            self.connections.pop(channel_id)
            self._views.pop(channel_id, None)
            self.sessions.preview_transport_lost(preview.target)

    def get(self, channel_id: str, request_id: UUID) -> LocalPreview | None:
        return (
            self.connections.get(channel_id)
            if self._views.get(channel_id) == request_id
            else None
        )

    async def attach(
        self,
        channel_id: str,
        request_id: UUID,
        window: PreviewWindow,
        stop: asyncio.Event,
        *,
        resume_from: UUID | None = None,
        existing_only: bool = False,
    ) -> None:
        target = ExecutionSessionTarget(kind="local_user", channel_id=channel_id)
        if self._detached.contains((channel_id, request_id)):
            raise SessionUnavailable("local_preview_cancelled")
        # 脱离凭据只随这一个原生连接存活。同通道重新登录也不能恢复旧窗口。
        restoring = existing_only or resume_from is not None
        original = self.connections.get(channel_id)
        if restoring and (
            original is None
            or original.stop.is_set()
            or not self.sessions.can_restore_preview(target)
            or (resume_from is not None and original.last_detached != resume_from)
        ):
            raise SessionUnavailable("session_changed")
        if channel_id in self._views or channel_id in self._opening:
            raise SessionConflict("session_in_use")
        self._views[channel_id] = request_id
        finished = asyncio.Event()
        self._opening[channel_id] = _OpeningPreview(
            request_id, stop, finished, (window.width, window.height)
        )
        attached = False
        possibly_attached = False
        try:
            lease = (
                None
                if restoring
                else await self.sessions.acquire_session_lease(
                    target, preview=True, cancel_event=stop
                )
            )
            try:
                host = self.get(channel_id, request_id)
                if host is None or stop.is_set():
                    raise SessionUnavailable("local_preview_cancelled")
                possibly_attached = True
                await host.set_view(window)
                # 等原生 ACK 时任务可能结束。只允许对刚才写入的进程撤销挂载。
                if (
                    stop.is_set()
                    or self.get(channel_id, request_id) is not host
                    or (restoring and not self.sessions.can_restore_preview(target))
                ):
                    if host.is_live:
                        await host.set_view(None)
                    possibly_attached = False
                    raise SessionUnavailable(
                        "local_preview_cancelled"
                        if stop.is_set()
                        else "session_changed"
                    )
                host.last_detached = None
                host.attached = True
                self.sessions.preview(target, True)
                attached = True
            finally:
                if lease is not None:
                    lease.release(abandoned=not attached)
        finally:
            if not possibly_attached and self._views.get(channel_id) == request_id:
                self._views.pop(channel_id, None)
            self._opening.pop(channel_id, None)
            finished.set()

    async def detach(self, channel_id: str, request_id: UUID) -> None:
        self._detached.retire((channel_id, request_id))
        if opening := self._opening.get(channel_id):
            if opening.request_id == request_id:
                opening.stop.set()
                await opening.finished.wait()
            else:
                return
        preview = self.get(channel_id, request_id)
        if preview is None:
            return
        await preview.set_view(None)
        if self.get(channel_id, request_id) is preview:
            preview.last_detached = request_id
            preview.attached = False
            self._views.pop(channel_id, None)
            self.sessions.preview(preview.target, False)

    async def logoff(self, channel_id: str, request_id: UUID) -> None:
        preview = self.get(channel_id, request_id)
        if preview is None:
            raise SessionUnavailable("session_changed")
        # 预览的请求 ID 已限定当前窗口；再绑定登录代次，并在仲裁器内复核实际占用。
        result = await self.sessions.manual_logoff(
            preview.target, self.sessions.close_token(preview.target)
        )
        if not result.closed:
            raise SessionUnavailable(result.reason)
