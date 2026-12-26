"""本机通道账户与 Windows 加密凭据。"""

from pathlib import Path

import pywintypes
import win32api
import win32con
import win32net
import win32netcon
import win32security
from win32com.shell import shell

from app.execution_session.child_session import credentials

from .system import connection_port

RDP_GROUP = "S-1-5-32-555"
ADMIN_GROUP = "S-1-5-32-544"


def _current_sid() -> str:
    token = win32security.OpenProcessToken(
        win32api.GetCurrentProcess(), win32con.TOKEN_QUERY
    )
    try:
        user, _ = win32security.GetTokenInformation(token, win32security.TokenUser)
        return win32security.ConvertSidToStringSid(user)
    finally:
        token.Close()


def _account_sid(username: str):
    machine = win32api.GetComputerName()
    sid, domain, kind = win32security.LookupAccountName(None, f"{machine}\\{username}")
    if domain.casefold() != machine.casefold() or kind != win32security.SidTypeUser:
        raise RuntimeError("通道用户必须是本机 Windows 账户")
    return sid


def _group_name(identity: str) -> str:
    group, _, _ = win32security.LookupAccountSid(
        None, win32security.ConvertStringSidToSid(identity)
    )
    return group


def _account_groups(username: str) -> set[str]:
    return {
        group.casefold()
        for group in win32net.NetUserGetLocalGroups(
            None, username, win32netcon.LG_INCLUDE_INDIRECT
        )
    }


def is_admin_sid(sid_str: str) -> bool:
    """判断本机 SID 是否直接或间接属于 Administrators 组。"""
    try:
        sid = win32security.ConvertStringSidToSid(sid_str)
        name, domain, kind = win32security.LookupAccountSid(None, sid)
        machine = win32api.GetComputerName()
        if domain.casefold() != machine.casefold() or kind != win32security.SidTypeUser:
            return False
        admin_group = _group_name(ADMIN_GROUP).casefold()
        return admin_group in _account_groups(name)
    except (pywintypes.error, OSError):
        return False


def _rdp_groups() -> set[str]:
    return {_group_name(RDP_GROUP).casefold(), _group_name(ADMIN_GROUP).casefold()}


def _account(user: dict, current_sid: str, rdp_groups: set[str]) -> dict:
    name = user["name"]
    sid = win32security.ConvertSidToStringSid(_account_sid(name))
    enabled = not bool(user["flags"] & win32netcon.UF_ACCOUNTDISABLE)
    current = sid == current_sid
    built_in = int(sid.rsplit("-", 1)[-1]) < 1000
    groups = _account_groups(name)
    allowed = bool(groups & rdp_groups)
    is_admin = _group_name(ADMIN_GROUP).casefold() in groups
    result = {
        "username": name,
        "sid": sid,
        "builtIn": built_in,
        "enabled": enabled,
        "current": current,
        "usable": enabled and not current and not built_in,
        "rdpAllowed": allowed,
        "isAdmin": is_admin,
    }
    if current:
        result["reason"] = "当前主控账户"
    elif built_in:
        result["reason"] = "Windows 内置账户"
    elif not enabled:
        result["reason"] = "账户已禁用"
    elif not allowed:
        result["reason"] = "尚未加入远程桌面用户组"
    return result


def scan() -> dict:
    current_sid = _current_sid()
    groups = _rdp_groups()
    accounts = []
    cursor = 0
    while True:
        page, _, cursor = win32net.NetUserEnum(
            None, 1, win32netcon.FILTER_NORMAL_ACCOUNT, cursor
        )
        # Windows 初始化时的临时账户可能仍在列表中，跳过它的 SID 和组查询。
        accounts.extend(
            _account(user, current_sid, groups)
            for user in page
            if user["name"].casefold() != "defaultuser0"
        )
        if not cursor:
            break
    return {
        "accounts": sorted(accounts, key=lambda account: account["username"].casefold())
    }


def _username(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 256
        or any(char in value for char in "\0\\/@\r\n")
    ):
        raise RuntimeError("无效的本机账户名称")
    return value.strip()


def _load_account(username: str) -> dict:
    return _account(
        win32net.NetUserGetInfo(None, username, 1), _current_sid(), _rdp_groups()
    )


def add(request: dict) -> dict:
    username = _username(request.get("username"))
    password = request.get("password")
    create, grant = request.get("create"), request.get("grantAccess")
    grant_admin = request.get("grantAdmin", False)
    if (
        not isinstance(password, str)
        or not password
        or "\0" in password
        or len(password) > 512
    ):
        raise RuntimeError("请输入有效的 Windows 登录密码")
    if (
        not isinstance(create, bool)
        or not isinstance(grant, bool)
        or not isinstance(grant_admin, bool)
    ):
        raise RuntimeError("无效的账户操作")
    if create and not shell.IsUserAnAdmin():
        raise RuntimeError("新建账户或授权需要以管理员身份运行 AUTO-MAS")
    if create:
        if (
            len(username) > 20
            or username.endswith(".")
            or any(char in username for char in '"[]:;|=,+*?<>')
        ):
            raise RuntimeError("Windows 本机账户名称无效")
        win32net.NetUserAdd(
            None,
            1,
            {
                "name": username,
                "password": password,
                "priv": win32netcon.USER_PRIV_USER,
                "flags": win32netcon.UF_SCRIPT | win32netcon.UF_NORMAL_ACCOUNT,
            },
        )
    try:
        account = _load_account(username)
        if not account["usable"]:
            raise RuntimeError(account["reason"])
        if grant and not account["rdpAllowed"]:
            if not shell.IsUserAnAdmin():
                raise RuntimeError("新建账户或授权需要以管理员身份运行 AUTO-MAS")
            sid = win32security.ConvertStringSidToSid(account["sid"])
            try:
                win32net.NetLocalGroupAddMembers(
                    None, _group_name(RDP_GROUP), 0, [{"sid": sid}]
                )
            except pywintypes.error as exc:
                if exc.winerror != 1378:
                    raise
        if grant_admin and not account["isAdmin"]:
            if not shell.IsUserAnAdmin():
                raise RuntimeError("新建账户或授权需要以管理员身份运行 AUTO-MAS")
            sid = win32security.ConvertStringSidToSid(account["sid"])
            try:
                win32net.NetLocalGroupAddMembers(
                    None, _group_name(ADMIN_GROUP), 0, [{"sid": sid}]
                )
            except pywintypes.error as exc:
                if exc.winerror != 1378:
                    raise
        _save_password(account["sid"], password)
    except (RuntimeError, pywintypes.error) as exc:
        if create:
            raise RuntimeError(
                "账户已创建。配置通道失败，请重新扫描并选择该账户"
            ) from exc
        raise
    return {"username": account["username"], "sid": account["sid"]}


def _credential_store(target_sid: str) -> tuple[Path, str]:
    from app.core import Config

    # Share protection, not the desktop-clone file or its account namespace.
    return Config.config_path / "local-rdp" / "credentials.json", (
        f"{_current_sid()}/{target_sid}"
    )


def _save_password(target_sid: str, password: str) -> None:
    try:
        path, key = _credential_store(target_sid)
        credentials.save(
            path, key, credentials.LoginChoice("password", f"{key}\0{password}")
        )
    except (credentials.CredentialError, OSError, ValueError):
        raise RuntimeError("无法保存 Windows 登录凭据，请重试") from None


def _load_password(target_sid: str) -> str:
    path, key = _credential_store(target_sid)
    try:
        choice = credentials.load(path, key)
    except credentials.CredentialError as exc:
        if exc.code == "password_required":
            raise RuntimeError("通道缺少 Windows 登录凭据，请重新绑定账户") from None
        raise RuntimeError("无法读取 Windows 登录凭据，请重新绑定账户") from None
    except OSError:
        raise RuntimeError("无法读取 Windows 登录凭据，请重新绑定账户") from None

    if choice.mode == "password" and choice.password:
        identity, _, password = choice.password.partition("\0")
        if identity == key and password:
            return password
    raise RuntimeError("无法读取 Windows 登录凭据，请重新绑定账户")


def credential(request: dict) -> dict:
    user = _load_account(_username(request.get("username")))
    if not user["usable"] or user["sid"] != request.get("sid"):
        raise RuntimeError("通道账户已变更或不可用，请重新扫描")
    return {
        "username": user["username"],
        "password": _load_password(user["sid"]),
        "port": connection_port(),
    }
