"""仅为本机桌面分身配置 Windows 默认凭据委派。"""

import winreg
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from fnmatch import fnmatchcase

from .native import handle_scope

KEY = r"SOFTWARE\Policies\Microsoft\Windows\CredentialsDelegation"
TARGETS = ("TERMSRV/localhost", "TERMSRV/127.0.0.1")
POLICIES = (
    ("AllowDefaultCredentials", "ConcatenateDefaults_AllowDefault"),
    # Windows 的 CredSsp.admx 在 NTLM 策略名中使用 Def。
    ("AllowDefCredentialsWhenNTLMOnly", "ConcatenateDefaults_AllowDefNTLMOnly"),
)
_READ = winreg.KEY_READ | winreg.KEY_WOW64_64KEY
_WRITE = _READ | winreg.KEY_WRITE


class PolicyError(RuntimeError):
    pass


def _values(path: str) -> dict[str, tuple[object, int]]:
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, _READ) as key:
            count = winreg.QueryInfoKey(key)[1]
            entries = (winreg.EnumValue(key, index) for index in range(count))
            return {name.casefold(): (value, kind) for name, value, kind in entries}
    except FileNotFoundError:
        return {}


def _targets(values: dict[str, tuple[object, int]]) -> set[str]:
    return {
        value.casefold()
        for value, kind in values.values()
        if kind == winreg.REG_SZ and isinstance(value, str)
    }


def _denied(root: dict[str, tuple[object, int]]) -> bool:
    if root.get("denydefaultcredentials") != (1, winreg.REG_DWORD):
        return False
    denied = _targets(_values(KEY + r"\DenyDefaultCredentials"))
    return any(
        fnmatchcase(target.casefold(), pattern)
        for target in TARGETS
        for pattern in denied
    )


def _ready() -> bool:
    root = _values(KEY)
    wanted = {target.casefold() for target in TARGETS}
    return not _denied(root) and all(
        root.get(policy.casefold())
        == root.get(concatenate.casefold())
        == (1, winreg.REG_DWORD)
        and wanted <= _targets(_values(KEY + "\\" + policy))
        for policy, concatenate in POLICIES
    )


def ready() -> bool:
    try:
        return _ready()
    except OSError:
        return False


@contextmanager
def _locked_policy() -> Iterator[None]:
    import win32event
    from pywintypes import error

    try:
        with handle_scope(
            win32event.CreateMutex(None, False, r"Global\AUTO-MAS-desktop-credssp")
        ) as mutex:
            acquired = win32event.WaitForSingleObject(mutex, 5000)
            if acquired not in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED_0):
                raise PolicyError("credssp_policy_blocked")
            try:
                yield
            finally:
                win32event.ReleaseMutex(mutex)
    except error:
        raise PolicyError("credssp_policy_blocked") from None


def _open_for_write(path: str, handles: ExitStack, undo: ExitStack) -> winreg.HKEYType:
    try:
        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, _WRITE)
    except FileNotFoundError:
        key = winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, path, 0, _WRITE)
        undo.callback(
            winreg.DeleteKeyEx, winreg.HKEY_LOCAL_MACHINE, path, winreg.KEY_WOW64_64KEY
        )
    return handles.enter_context(key)


@contextmanager
def configure() -> Iterator[None]:
    """写入并复检策略，调用方失败时撤销本次写入。"""
    wanted = {target.casefold() for target in TARGETS}
    with _locked_policy(), ExitStack() as handles, ExitStack() as undo:
        root_values = _values(KEY)
        if _denied(root_values) or any(
            root_values.get(policy.casefold()) == (0, winreg.REG_DWORD)
            for policy, _ in POLICIES
        ):
            raise PolicyError("credssp_policy_blocked")

        def set_value(handle, name, value, kind, old=None):
            if old == (value, kind):
                return
            winreg.SetValueEx(handle, name, 0, kind, value)
            if old is None:
                undo.callback(winreg.DeleteValue, handle, name)
            else:
                undo.callback(winreg.SetValueEx, handle, name, 0, old[1], old[0])

        root = _open_for_write(KEY, handles, undo)
        for policy, concatenate in POLICIES:
            path = KEY + "\\" + policy
            current = _values(path)
            existing = _targets(current)
            if (
                root_values.get(policy.casefold()) != (1, winreg.REG_DWORD)
                and existing - wanted
            ):
                # 启用停用的策略会同时启用其中已有的外部目标。
                raise PolicyError("credssp_policy_blocked")
            key = _open_for_write(path, handles, undo)
            number = 1
            for target in TARGETS:
                if target.casefold() in existing:
                    continue
                while str(number) in current:
                    number += 1
                set_value(key, str(number), target, winreg.REG_SZ)
                number += 1
            set_value(
                root,
                concatenate,
                1,
                winreg.REG_DWORD,
                root_values.get(concatenate.casefold()),
            )
            set_value(
                root, policy, 1, winreg.REG_DWORD, root_values.get(policy.casefold())
            )
        if not _ready():
            raise PolicyError("credssp_policy_blocked")
        yield
        undo.pop_all()
