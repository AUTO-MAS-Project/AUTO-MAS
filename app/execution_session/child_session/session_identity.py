"""在 Win32 会话号之外核对实际登录用户和登录代次。"""

import ctypes as C
import os
import time
from collections.abc import Callable
from ctypes import wintypes as W
from dataclasses import dataclass

from ..errors import SessionUnavailable
from ..lifecycle_log import lifecycle_event
from ..types import CloseResult, ExecutionSessionTarget, ReadySession

_NOT_FOUND = frozenset({2, 1168, 7022})
_LOGOFF_CONFIRM_SECONDS = 2.0
_LOGOFF_DOWN_CONFIRM_SECONDS = 10.0
_LOGOFF_POLL_SECONDS = 0.1
_WTS_DOWN_STATE = 8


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


def _read_session_info(session: int) -> tuple[int, int, int] | None:
    # 只有核对会话本身的查询能确认会话不存在。用户名、域、SID 等附属查询失败不能证明注销。
    try:
        return _query(session, 24, _info)
    except OSError as error:
        if getattr(error, "winerror", None) in _NOT_FOUND:
            return None
        raise


def _read_login(session: int) -> _Login | None:
    import pywintypes
    import win32security

    try:
        info = _read_session_info(session)
        if info is None:
            return None
        number, logon, state = info
        if number != session or logon <= 0:
            raise SessionUnavailable("close_unverified")
        user = _query(session, 5, _text)
        domain = _query(session, 7, _text)
        if not user or not domain:
            raise SessionUnavailable("close_unverified")
        account, _, _ = win32security.LookupAccountName(None, f"{domain}\\{user}")
        sid = win32security.ConvertSidToStringSid(account)
        # 用户名和会话信息是不同系统查询，确认期间仍是同一次登录。
        current = _read_session_info(session)
        if current is None:
            return None
        if current[:2] != (number, logon):
            raise SessionUnavailable("session_changed")
        return _Login(number, sid, logon, state)
    except pywintypes.error as error:
        raise SessionUnavailable("close_unverified") from error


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


def existing_child(target: ExecutionSessionTarget) -> ReadySession | None:
    """仅供设置页确认注销。断开的分身也可注销，但不能用于执行任务。"""
    parent, child, owner = _context()
    if child is None:
        return None
    if child <= 0 or child == parent or not owner:
        raise SessionUnavailable("close_unverified")
    login = _read_login(child)
    if (
        login is None
        or login.session != child
        or login.sid != owner
        or login.logon <= 0
        or login.state not in (0, 4)  # WTSActive / WTSDisconnected
    ):
        raise SessionUnavailable("close_unverified")
    return ReadySession(target, child, owner, login.logon)


def no_child_session() -> bool:
    from .native import child_session

    try:
        return child_session() is None
    except (OSError, RuntimeError):
        return False


def _same_login(current: _Login | None, expected: ReadySession) -> bool:
    if current is None:
        return False
    if current.session != expected.session_id or current.logon <= 0 or not current.sid:
        raise SessionUnavailable("close_unverified")
    if current.logon != expected.logon_id:
        # 对同一个会话号读到了另一登录代次，原登录已结束，不能再向此编号发注销。
        return False
    if current.sid != expected.user_sid:
        # 单独的名字→SID 查询不一致，不能替代 Windows 登录时间的代次证据。
        raise SessionUnavailable("close_unverified")
    return True


def _winerror(error: BaseException | None) -> int | None:
    native = getattr(error, "winerror", None)
    if native is None and error is not None:
        native = getattr(error.__cause__, "winerror", None)
    return native if isinstance(native, int) else None


def login_ended(session: ReadySession) -> bool:
    """只读核查原登录代次是否已结束；不发注销，查询失败时返回 False。"""
    try:
        info = _read_session_info(session.session_id)
    except (OSError, RuntimeError):
        return False
    if info is None:
        return True
    number, logon, _ = info
    return number == session.session_id and logon > 0 and logon != session.logon_id


def _wait_for_logoff(
    session: ReadySession, logoff_error: Exception | None
) -> CloseResult:
    """只复查原登录，不重新发注销，也不依赖注销中的用户名、域或 SID。"""
    started = time.monotonic()
    deadline = started + _LOGOFF_CONFIRM_SECONDS
    down_deadline = started + _LOGOFF_DOWN_CONFIRM_SECONDS
    lifecycle_event(
        "wts_logoff_reply",
        sessionId=session.session_id,
        acknowledged=logoff_error is None,
        win32=_winerror(logoff_error),
    )
    attempts = 0
    query_code = None
    while True:
        attempts += 1
        reason = "close_unverified"
        observation = "query_error"
        state = None
        try:
            info = _read_session_info(session.session_id)
            if info is None:
                lifecycle_event(
                    "wts_logoff_verified",
                    sessionId=session.session_id,
                    outcome="session_absent",
                    attempts=attempts,
                )
                return CloseResult(True)
            number, logon, state = info
            if number == session.session_id and logon > 0:
                if logon != session.logon_id:
                    # 会话号可能已复用，但新登录不属于本次注销。
                    lifecycle_event(
                        "wts_logoff_verified",
                        sessionId=session.session_id,
                        outcome="login_replaced",
                        wtsState=state,
                        attempts=attempts,
                    )
                    return CloseResult(True)
                observation = "same_login"
                if logoff_error is None:
                    reason = "logoff_unconfirmed"
                    # WTSDown(8) 表示 Windows 正在销毁原登录，允许有界等待其完成收尾。
                    if state == _WTS_DOWN_STATE:
                        deadline = max(deadline, down_deadline)
            else:
                observation = "identity_incomplete"
        except (OSError, RuntimeError) as error:
            if (native := _winerror(error)) is not None:
                query_code = native
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            from app.utils import get_logger

            lifecycle_event(
                "wts_logoff_verification_timeout",
                sessionId=session.session_id,
                attempts=attempts,
                observation=observation,
                wtsState=state,
                lastQueryWin32=query_code,
                reason=reason,
            )
            get_logger("桌面分身").warning(
                "注销确认超时：检查次数={}，状态={}，注销回执={}，注销 Win32={}，查询 Win32={}",
                attempts,
                observation,
                logoff_error is None,
                _winerror(logoff_error),
                query_code,
            )
            return CloseResult(False, reason)
        time.sleep(min(_LOGOFF_POLL_SECONDS, remaining))


def logoff_ready_session(
    session: ReadySession, *, require_child: bool = False
) -> CloseResult:
    """只注销已持有的同用户登录，并核实原登录已经结束。"""
    number = session.session_id
    lifecycle_event("wts_logoff_check", sessionId=number)
    try:
        parent, child, owner = _context()
        if (
            session.target.kind != "child_session"
            or number <= 0
            or number == parent
            or (require_child and child != number)
            or not session.user_sid
            or owner != session.user_sid
            or session.logon_id <= 0
        ):
            lifecycle_event(
                "wts_logoff_skipped", sessionId=number, outcome="identity_rejected"
            )
            return CloseResult(False, "close_unverified")
        current = _read_login(number)
        if not _same_login(current, session):
            if require_child:
                return CloseResult(False, "session_changed")
            lifecycle_event(
                "wts_logoff_skipped",
                sessionId=number,
                outcome="session_absent" if current is None else "login_replaced",
            )
            return CloseResult(True)
        # 预览进程消失后，WTS 子会话关系可能已解除；仍必须确认原登录身份。
        if child not in (None, number):
            lifecycle_event(
                "wts_logoff_skipped", sessionId=number, outcome="child_changed"
            )
            return CloseResult(False, "session_changed")
    except (OSError, RuntimeError) as error:
        from app.utils import get_logger

        lifecycle_event(
            "wts_logoff_skipped",
            sessionId=number,
            outcome="identity_query_failed",
            win32=_winerror(error),
        )
        get_logger("桌面分身").warning(
            "注销前无法核对会话身份：Win32={}", _winerror(error)
        )
        if isinstance(error, SessionUnavailable):
            return CloseResult(False, str(error) or "close_unverified")
        return CloseResult(False, "close_unverified")

    logoff_error = None
    if current is not None and current.state == _WTS_DOWN_STATE:
        # Windows 已在销毁该会话，不重复下发 WTSLogoffSession，只等待原登录消失。
        return _wait_for_logoff(session, None)
    try:
        _logoff(number)
    except (OSError, RuntimeError) as error:
        logoff_error = error
    return _wait_for_logoff(session, logoff_error)


# Shared WTS primitives, not child-session ownership decisions.
read_session_login = _read_login
issue_logoff = _logoff
confirm_logoff = _wait_for_logoff
