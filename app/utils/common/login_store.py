"""全局设置中由 Windows 登录进程维护的私有密文区。"""

import sys
from contextlib import contextmanager
from pathlib import Path

from app.utils.common.io import read_dict_file

KEY = "WindowsCredentials"


class CredentialError(RuntimeError):
    def __init__(self, code: str, *, native_code: int | None = None) -> None:
        self.code = code
        self.native_code = native_code
        super().__init__(code)


@contextmanager
def _locked_store():
    if sys.platform != "win32":
        yield
        return
    from contextlib import closing

    import win32event
    from pywintypes import error

    try:
        with closing(
            win32event.CreateMutex(None, False, r"Global\AUTO-MAS-desktop-credentials")
        ) as mutex:
            acquired = win32event.WaitForSingleObject(mutex, 5000)
            if acquired not in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED_0):
                raise CredentialError("credential_save_failed")
            try:
                yield
            finally:
                win32event.ReleaseMutex(mutex)
    except error:
        raise CredentialError("credential_save_failed") from None


@contextmanager
def locked_settings(path: Path):
    """跨进程读改写必须在同一把锁内完成；损坏的密文区不能当作空配置。"""
    with _locked_store():
        settings = read_dict_file(path, allow_empty=True)
        stores = settings.get(KEY, {})
        if not isinstance(stores, dict) or any(
            not isinstance(store, dict) for store in stores.values()
        ):
            raise CredentialError("credential_unreadable")
        yield settings
