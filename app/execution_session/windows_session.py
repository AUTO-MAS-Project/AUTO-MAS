"""Read-only WTS identity queries and the bounded local-session closure guard."""

import ctypes as C
import os
from ctypes import wintypes as W

from .errors import SessionUnavailable
from .types import CloseResult, ReadySession


class _WTSInfo(C.Structure):
    # WTSINFOW，WTSQuerySessionInformation 的 WTSSessionInfo 信息类。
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


def session_times(session_id: int) -> tuple[int, int, int]:
    """同一次 WTS 查询返回会话状态、连接时间及登录时间。"""
    from .child_session.native import bind, checked, wtsapi32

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
    ptr = C.c_void_p()
    size = W.DWORD()
    checked(query(None, session_id, 24, C.byref(ptr), C.byref(size)), "WTSSessionInfo")
    try:
        if not ptr or size.value < C.sizeof(_WTSInfo):
            raise SessionUnavailable("无法读取 Windows 会话登录时间")
        info = C.cast(ptr, C.POINTER(_WTSInfo)).contents
        if info.session != session_id:
            raise SessionUnavailable("Windows 会话未就绪")
        return info.state, info.connect, info.logon
    finally:
        bind(wtsapi32, "WTSFreeMemory", None, C.c_void_p)(ptr)


def process_session(pid: int) -> int:
    from .child_session.native import process_session as query

    return query(pid)


def primary_size() -> tuple[int, int]:
    from .child_session.native import primary_size as query

    return query()


def verify_local_login(session: ReadySession, allowed_sid: str) -> None:
    # WTS account+generation after readiness is authoritative, not a FreeRDP callback alone.
    from .child_session.session_identity import read_session_login

    if session.target.kind != "local_user" or session.session_id in (
        0,
        process_session(os.getpid()),
    ):
        raise SessionUnavailable("local_session_identity_unverified")
    if session.user_sid.casefold() != allowed_sid.casefold() or session.logon_id <= 0:
        raise SessionUnavailable("local_session_identity_unverified")
    current = read_session_login(session.session_id)
    if (
        current is None
        or current.state != 0
        or (current.session, current.sid.casefold(), current.logon)
        != (session.session_id, allowed_sid.casefold(), session.logon_id)
    ):
        raise SessionUnavailable("local_session_identity_unverified")


def logoff_local_login(
    session: ReadySession, allowed_sid: str, *, explicit: bool = False
) -> CloseResult:
    from .child_session.session_identity import (
        confirm_logoff,
        issue_logoff,
        read_session_login,
    )

    if session.adopted and not explicit:
        return CloseResult(False, "local_session_not_owned")
    try:
        if (
            session.target.kind != "local_user"
            or session.session_id in (0, process_session(os.getpid()))
            or session.user_sid.casefold() != allowed_sid.casefold()
            or session.logon_id <= 0
        ):
            return CloseResult(False, "close_unverified")
        current = read_session_login(session.session_id)
        if current is None:
            return CloseResult(True)
        if current.session != session.session_id or current.logon <= 0:
            return CloseResult(False, "close_unverified")
        if current.logon != session.logon_id:
            # The original generation is gone. Never send logoff to its successor.
            return CloseResult(True)
        if current.sid.casefold() != allowed_sid.casefold():
            return CloseResult(False, "close_unverified")
        if current.state == 8:
            # WTSDown(8) 表示会话已进入注销销毁阶段，不重复发注销，只做只读收尾确认。
            return confirm_logoff(session, None)
        if current.state not in (0, 4):
            return CloseResult(False, "close_unverified")
    except (OSError, RuntimeError):
        return CloseResult(False, "close_unverified")
    failure = None
    try:
        issue_logoff(session.session_id)
    except (OSError, RuntimeError) as error:
        failure = error
    return confirm_logoff(session, failure)
