"""本机通道账户与 Windows 凭据管理器。"""

import pywintypes
import win32api
import win32con
import win32cred
import win32net
import win32netcon
import win32security
from win32com.shell import shell

from . import CREDENTIAL_PREFIX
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


def _rdp_groups() -> set[str]:
    return {_group_name(RDP_GROUP).casefold(), _group_name(ADMIN_GROUP).casefold()}


def _account(user: dict, current_sid: str, rdp_groups: set[str]) -> dict:
    name = user["name"]
    sid = win32security.ConvertSidToStringSid(_account_sid(name))
    enabled = not bool(user["flags"] & win32netcon.UF_ACCOUNTDISABLE)
    current = sid == current_sid
    built_in = int(sid.rsplit("-", 1)[-1]) < 1000
    groups = {
        group.casefold()
        for group in win32net.NetUserGetLocalGroups(
            None, name, win32netcon.LG_INCLUDE_INDIRECT
        )
    }
    allowed = bool(groups & rdp_groups)
    result = {
        "username": name,
        "sid": sid,
        "builtIn": built_in,
        "enabled": enabled,
        "current": current,
        "usable": enabled and not current and not built_in,
        "rdpAllowed": allowed,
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
        accounts.extend(_account(user, current_sid, groups) for user in page)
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
    if (
        not isinstance(password, str)
        or not password
        or "\0" in password
        or len(password) > 512
    ):
        raise RuntimeError("请输入有效的 Windows 登录密码")
    if not isinstance(create, bool) or not isinstance(grant, bool):
        raise RuntimeError("无效的账户操作")
    if (create or grant) and not shell.IsUserAnAdmin():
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
            sid = win32security.ConvertStringSidToSid(account["sid"])
            try:
                win32net.NetLocalGroupAddMembers(
                    None, _group_name(RDP_GROUP), 0, [{"sid": sid}]
                )
            except pywintypes.error as exc:
                if exc.winerror != 1378:
                    raise
        win32cred.CredWrite(
            {
                "Type": win32cred.CRED_TYPE_GENERIC,
                "TargetName": CREDENTIAL_PREFIX + account["sid"],
                "UserName": account["username"],
                # PyWin32 encodes the string as UTF-16LE and returns bytes from CredRead.
                "CredentialBlob": password,
                "Persist": win32cred.CRED_PERSIST_LOCAL_MACHINE,
            },
            0,
        )
    except (RuntimeError, pywintypes.error) as exc:
        if create:
            raise RuntimeError(
                "账户已创建。配置通道失败，请重新扫描并选择该账户"
            ) from exc
        raise
    return {"username": account["username"], "sid": account["sid"]}


def credential(request: dict) -> dict:
    user = _load_account(_username(request.get("username")))
    if not user["usable"] or user["sid"] != request.get("sid"):
        raise RuntimeError("通道账户已变更或不可用，请重新扫描")
    try:
        saved = win32cred.CredRead(
            CREDENTIAL_PREFIX + user["sid"], win32cred.CRED_TYPE_GENERIC, 0
        )
    except pywintypes.error as exc:
        if exc.winerror == 1168:
            raise RuntimeError("通道缺少 Windows 登录凭据") from exc
        raise
    return {
        "username": user["username"],
        "password": saved["CredentialBlob"].decode("utf-16-le"),
        "port": connection_port(),
    }
