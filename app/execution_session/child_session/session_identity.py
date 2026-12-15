"""在 Win32 会话号之外核对实际登录用户和登录代次。"""

import ctypes as C
import os
from collections.abc import Callable
from ctypes import wintypes as W
from dataclasses import dataclass

from ..errors import SessionUnavailable
from ..types import CloseResult, ExecutionSessionTarget, ReadySession

_NOT_FOUND = frozenset({2, 1168, 7022})


class _WTSInfo(C.Structure):
    # WTSINFOW，WTSSessionInfo；用户名和域另取完整 WTS 字符串，避免固定宽度截断。
    _fields_ = [
        ("state", W.DWORD),
        ("session", W.DWORD),
        ("counters", W.DWORD * 6),
        ("station", W.WCHAR * 32),
        ("domain", W.WCHAR * 17),
        ("user", W.WCHAR * 21),
        ("connect", C.c_int64),
        ("disconnect", C.c_int64),
        ("last_input", C.c_int64),
        ("logon", C.c_int64),
        ("now", C.c_int64),
    ]


@dataclass(frozen=True)
class _Login:
    session: int
    sid: str
    logon: int
    state: int


def _query[T](session: int, kind: int, parse: Callable[[C.c_void_p, int], T]) -> T:
    from .native import bind, checked, wtsapi32

    query = bind(
        wtsapi32,
        "WTSQuerySessionInformationW",
        W.BOOL,
        W.HANDLE,
        W.DWORD,
        C.c_int,
        C.POINTER(C.c_void_p),
        C.POINTER(W.DWORD),
    )
    ptr, size = C.c_void_p(), W.DWORD()
    checked(
        query(None, session, kind, C.byref(ptr), C.byref(size)),
        "WTSQuerySessionInformationW",
    )
    try:
        if not ptr or not size.value:
            raise SessionUnavailable("close_unverified")
        return parse(ptr, size.value)
    finally:
        bind(wtsapi32, "WTSFreeMemory", None, C.c_void_p)(ptr)


def _info(ptr: C.c_void_p, size: int) -> tuple[int, int, int]:
    if size < C.sizeof(_WTSInfo):
        raise SessionUnavailable("close_unverified")
    info = C.cast(ptr, C.POINTER(_WTSInfo)).contents
    return info.session, info.logon, info.state


def _text(ptr: C.c_void_p, size: int) -> str:
    width = C.sizeof(W.WCHAR)
    if size % width:
        raise SessionUnavailable("close_unverified")
    return C.wstring_at(ptr, size // width).partition("\x00")[0]


def _read_login(session: int) -> _Login | None:
    import pywintypes
    import win32security

    try:
        number, logon, state = _query(session, 24, _info)
        if number != session or logon <= 0:
            raise SessionUnavailable("close_unverified")
        user = _query(session, 5, _text)
        domain = _query(session, 7, _text)
        if not user or not domain:
            raise SessionUnavailable("close_unverified")
        account, _, _ = win32security.LookupAccountName(None, f"{domain}\\{user}")
        sid = win32security.ConvertSidToStringSid(account)
        # 用户名和会话信息是不同系统查询，确认期间仍是同一次登录。
        if _query(session, 24, _info)[:2] != (number, logon):
            raise SessionUnavailable("session_changed")
        return _Login(number, sid, logon, state)
    except pywintypes.error as error:
        raise SessionUnavailable("close_unverified") from error
    except OSError as error:
        if getattr(error, "winerror", None) in _NOT_FOUND:
            return None
        raise


def _context() -> tuple[int, int | None, str]:
    import pywintypes

    from .credentials import current_identity
    from .native import child_session, process_session

    try:
        return process_session(os.getpid()), child_session(), current_identity()[1]
    except pywintypes.error as error:
        raise SessionUnavailable("close_unverified") from error


def _logoff(session: int) -> None:
    from .native import bind, checked, wtsapi32

    logoff = bind(wtsapi32, "WTSLogoffSession", W.BOOL, W.HANDLE, W.DWORD, W.BOOL)
    checked(logoff(None, session, True), "WTSLogoffSession")


def identity(target: ExecutionSessionTarget, session: int) -> ReadySession:
    parent, child, owner = _context()
    if session in (0, parent) or child != session:
        raise SessionUnavailable("桌面分身已变化")
    login = _read_login(session)
    if login is None or login.state != 0 or login.sid != owner:
        raise SessionUnavailable("无法核对桌面分身的当前用户与登录代次")
    return ReadySession(target, login.session, login.sid, login.logon)


def no_child_session() -> bool:
    from .native import child_session

    try:
        return child_session() is None
    except (OSError, RuntimeError):
        return False


def logoff_ready_session(session: ReadySession) -> CloseResult:
    """只注销已持有的同用户登录，并核实原登录已经结束。"""
    try:
        parent, child, owner = _context()
        number = session.session_id
        if (
            session.target.kind != "child_session"
            or number in (0, parent)
            or owner != session.user_sid
            or session.logon_id <= 0
        ):
            return CloseResult(False, "close_unverified")
        current = _read_login(number)
        if current is None:
            return CloseResult(True)
        # 预览进程消失后，WTS 子会话关系可能已解除；仍必须确认原登录身份。
        if child not in (None, number) or (
            current.session,
            current.sid,
            current.logon,
        ) != (
            number,
            session.user_sid,
            session.logon_id,
        ):
            return CloseResult(False, "session_changed")
        _logoff(number)
        current = _read_login(number)
        if current is None or (current.session, current.sid, current.logon) != (
            number,
            session.user_sid,
            session.logon_id,
        ):
            return CloseResult(True)
    except SessionUnavailable as error:
        return CloseResult(False, str(error) or "close_unverified")
    except (OSError, RuntimeError):
        return CloseResult(False, "close_unverified")
    return CloseResult(False, "logoff_unconfirmed")
