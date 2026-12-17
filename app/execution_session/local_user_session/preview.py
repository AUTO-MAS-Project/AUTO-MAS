"""本机 FreeRDP 预览。宿主持有进程，窗口只负责展示。"""

import asyncio
import json
import os
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from ..errors import SessionConflict, SessionUnavailable
from ..manager import ExecutionSessionManager
from ..types import (
    CloseMode,
    CloseResult,
    EnvironmentProbeResult,
    ExecutionSessionTarget,
    ReadySession,
    SessionControlMode,
)
from .settings import LocalChannel

SESSION_CONFIRM_TIMEOUT = 6.0
SESSION_POLL_INTERVAL = 0.2
RESOLUTION_SIZES = {"1080p": (1920, 1080), "1440p": (2560, 1440)}


def _primary_size() -> tuple[int, int]:
    from ..child_session.native import primary_size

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
class AccountSession:
    active: bool
    rdp: bool
    connected_at: int
    logged_on_at: int


def _account_sessions(username: str) -> dict[int, AccountSession]:
    import pywintypes
    import win32api
    import win32ts

    from ..child_session.worker import session_times

    server = win32ts.WTS_CURRENT_SERVER_HANDLE
    machine = win32api.GetComputerName().casefold()
    found: dict[int, AccountSession] = {}
    states = (win32ts.WTSActive, win32ts.WTSDisconnected)
    try:
        for row in win32ts.WTSEnumerateSessions(server, 1, 0):
            session_id = row["SessionId"]
            if not session_id or row["State"] not in states:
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
            if logged_on and state in states:
                found[session_id] = AccountSession(
                    state == win32ts.WTSActive, protocol == 2, connected, logged_on
                )
    except pywintypes.error as error:
        raise OSError(None, "Windows 会话查询失败", None, error.winerror) from error
    return found


def _parameters(
    channel: LocalChannel, window: PreviewWindow
) -> tuple[bytes, dict[int, AccountSession]]:
    from app.utils.windows.local_rdp.accounts import credential

    from ..child_session.native import process_session

    if process_session(window.parent_pid) != process_session(os.getpid()):
        raise SessionUnavailable("local_preview_window_invalid")
    saved = credential({"username": channel.username, "sid": channel.sid})
    payload = json.dumps(
        {
            **saved,
            "host": "127.0.0.2",
            "hwnd": window.hwnd,
            "parentPid": window.parent_pid,
            "width": window.width,
            "height": window.height,
        },
        ensure_ascii=False,
    ).encode("utf-8")
    return payload + b"\n", _account_sessions(channel.username)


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
        window: PreviewWindow,
        request_id: UUID,
        executable: Path,
        stopped: Callable[["LocalPreview"], None],
        stop: asyncio.Event,
    ):
        self.channel = channel
        self.window = window
        self.request_id = request_id
        self.executable = executable
        self.target = ExecutionSessionTarget(kind="local_user", channel_id=channel.id)
        self.stop = stop
        self.attached = False
        self.error: str | None = None
        self.diagnostics: str | None = None
        self._stopped = stopped
        self._process: asyncio.subprocess.Process | None = None
        self._reader: asyncio.Task[None] | None = None
        self._ready: asyncio.Future[str | None] = (
            asyncio.get_running_loop().create_future()
        )
        self._control: asyncio.Future[str] | None = None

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
        stop = asyncio.create_task((cancel_event or self.stop).wait())
        try:
            payload, previous = await asyncio.to_thread(
                _parameters, self.channel, self.window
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
            pipe.write(payload)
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
            return await self._confirm_session(target, previous, stop, self._reader)
        except BaseException:
            if not await self._disconnect() and self._reader is not None:
                # 进程仍未确认退出，由宿主持有占用直到管道和进程收尾。
                await asyncio.shield(self._reader)
            raise
        finally:
            stop.cancel()

    async def _confirm_session(
        self,
        target: ExecutionSessionTarget,
        previous: dict[int, AccountSession],
        stop: asyncio.Task[bool],
        reader: asyncio.Task[None],
    ) -> ReadySession:
        from app.utils import get_logger

        # FreeRDP PostConnect 早于 Windows 发布登录或重连状态。
        loop = asyncio.get_running_loop()
        deadline = loop.time() + SESSION_CONFIRM_TIMEOUT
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
        get_logger("本地多用户").warning(
            "FreeRDP 握手后未确认 Windows 会话，申请={}，连接前={}，最后查询={}，查询错误={}",
            self.request_id,
            previous,
            current,
            query_error,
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
                    case "diagnostics" if isinstance(event.get("detail"), str):
                        self.diagnostics = event["detail"][:8192]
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
            if not self._ready.done():
                self._ready.set_result(self.error or "local_preview_disconnected")
            if self._control and not self._control.done():
                self._control.set_result("")
            self._stopped(self)

    async def set_control_mode(self, mode: SessionControlMode) -> None:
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
    def __init__(
        self, sessions: ExecutionSessionManager, executable: Callable[[], Path]
    ):
        self.sessions = sessions
        self.executable = executable
        self.connections: dict[str, LocalPreview] = {}

    def _stopped(self, preview: LocalPreview) -> None:
        if self.connections.get(preview.channel.id) is preview:
            if preview.attached:
                self.sessions.invalidate(preview.target)
            self.connections.pop(preview.channel.id)

    def get(self, channel_id: str, request_id: UUID) -> LocalPreview | None:
        preview = self.connections.get(channel_id)
        return preview if preview and preview.request_id == request_id else None

    async def attach(
        self,
        channel_id: str,
        request_id: UUID,
        window: PreviewWindow,
        stop: asyncio.Event,
    ) -> None:
        if channel_id in self.connections:
            raise SessionConflict("session_in_use")
        channel = next(
            (
                item
                for item in self.sessions.local_settings().channels
                if item.id == channel_id
            ),
            None,
        )
        if channel is None:
            raise SessionUnavailable("local_channel_missing")
        preview = LocalPreview(
            channel, window, request_id, self.executable(), self._stopped, stop
        )
        self.connections[channel_id] = preview
        try:
            lease = await self.sessions.acquire_local_preview(
                channel_id, preview, cancel_event=preview.stop
            )
            try:
                if preview.stop.is_set() or self.get(channel_id, request_id) is None:
                    raise SessionUnavailable(
                        preview.error or "local_preview_disconnected"
                    )
                self.sessions.preview(preview.target, True)
                preview.attached = True
            finally:
                lease.release(abandoned=not preview.attached)
        except BaseException:
            if self.get(channel_id, request_id) is preview:
                self.connections.pop(channel_id)
            raise

    async def detach(self, channel_id: str, request_id: UUID) -> None:
        if preview := self.get(channel_id, request_id):
            preview.stop.set()
            result = await self.sessions.request_close(
                preview.target, mode="disconnect", expected_provider=preview
            )
            if not result.closed:
                raise SessionUnavailable(result.reason)
