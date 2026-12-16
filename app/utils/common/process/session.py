"""Windows 进程会话的归属核验。"""

import os
import sys


def process_session(pid: int) -> int:
    import ctypes
    from ctypes import wintypes

    session = wintypes.DWORD()
    fn = ctypes.WinDLL("kernel32", use_last_error=True).ProcessIdToSessionId
    if not fn(pid, ctypes.byref(session)):
        raise ctypes.WinError(ctypes.get_last_error())
    return session.value


def restricted_session() -> int | None:
    if sys.platform != "win32":
        return None

    return process_session(os.getpid())


def process_in_scope(pid: int) -> bool:
    return matches_session(pid, restricted_session())


def matches_session(pid: int, session_id: int | None) -> bool:
    if session_id is None:
        return True

    try:
        return process_session(pid) == session_id
    except OSError:
        return False
