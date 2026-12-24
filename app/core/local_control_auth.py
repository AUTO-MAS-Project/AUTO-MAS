"""Electron 本机控制请求与工具面板鉴权。"""

import os
from hmac import compare_digest, digest
from time import time

CONTROL_TOKEN = "AUTO_MAS_DESKTOP_CONTROL_TOKEN"
CONTROL_HEADER = "x-mas-desktop-session"
_control_token = os.environ.pop(CONTROL_TOKEN, "")


def control_enabled() -> bool:
    return bool(_control_token)


def authenticated(value: str | None) -> bool:
    return bool(
        _control_token
        and value
        and value.isascii()
        and compare_digest(_control_token, value)
    )


def authenticated_local_tool(
    plugin: str, activation: str, page: str, proof: str
) -> bool:
    """校验 Electron 签发给本机当前工具面板的短期凭据。"""
    issued, _, signature = proof.partition(".")
    if (
        not _control_token
        or len(issued) > 12
        or not issued.isascii()
        or not issued.isdecimal()
    ):
        return False
    if not 0 <= int(time()) - int(issued) <= 10 or not signature.isascii():
        return False
    payload = "\n".join(("local-tool-v1", plugin, activation, page, issued)).encode()
    expected = digest(_control_token.encode(), payload, "sha256").hex()
    return compare_digest(expected, signature)
