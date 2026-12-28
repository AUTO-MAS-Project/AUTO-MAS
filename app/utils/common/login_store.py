"""全局设置中由 Windows 登录进程维护的私有密文区。"""

import sys
from contextlib import contextmanager
from pathlib import Path

from app.utils.common.io import read_dict_file, write_file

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
        yield read_dict_file(path, allow_empty=True)


def accounts_for(settings: dict, store: str, *, replace_invalid: bool = False) -> dict:
    """只校验当前通道，仅显式重录允许替换损坏的节点。"""
    stores = settings.setdefault(KEY, {})
    if not isinstance(stores, dict):
        if not replace_invalid:
            raise CredentialError("credential_unreadable")
        stores = settings[KEY] = {}
    accounts = stores.setdefault(store, {})
    if not isinstance(accounts, dict):
        if not replace_invalid:
            raise CredentialError("credential_unreadable")
        accounts = stores[store] = {}
    return accounts


def write_settings(path: Path, payload: dict) -> bool:
    """保留登录进程最新写入的私有区，普通设置保存不解释或导出密文。"""
    with locked_settings(path) as current:
        updated = payload.copy()
        updated.pop(KEY, None)
        if KEY in current:
            updated[KEY] = current[KEY]
        if path.is_file() and current == updated:
            return False
        write_file(path, updated)
        return True
