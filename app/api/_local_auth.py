"""本机回环客户端与桌面控制令牌的公共 FastAPI 认证依赖。"""

from __future__ import annotations

import re
from ipaddress import IPv6Address, ip_address
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

from app.core.desktop_session.lifecycle import CONTROL_HEADER, authenticated


def is_loopback(host: str) -> bool:
    """判断给定主机地址是否为 IPv4/IPv6 回环地址（含 IPv4 映射地址）。"""
    try:
        address = ip_address(host)
    except ValueError:
        return False
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped.is_loopback
    return address.is_loopback


async def require_local_change_client(request: Request) -> None:
    """拒绝非回环客户端、非本机 Host 或跨站 Origin，保护本机环境变更与求解接口。"""
    if request.client is None or not is_loopback(request.client.host):
        raise HTTPException(403, detail="仅允许本机客户端控制环境变更")

    host = request.headers.get("Host", "").lower()
    authority = re.fullmatch(r"(\[[\w.:%-]*:[\w.:%-]*\]|[\w.-]+)(?::[0-9]+)?", host)
    if authority is not None:
        host = authority[1].strip("[]")
    if host != "localhost" and not is_loopback(host):
        raise HTTPException(403, detail="仅允许本机客户端控制环境变更")

    origin = request.headers.get("Origin")
    if origin is not None:
        try:
            origin_host = urlsplit(origin).hostname
        except ValueError:
            origin_host = None
        if origin_host is None or (
            origin_host != "localhost" and not is_loopback(origin_host)
        ):
            raise HTTPException(403, detail="仅允许本机客户端控制环境变更")


async def require_change_control_token(request: Request) -> None:
    """核验桌面主进程控制令牌，防止未经验证的本机进程触发受控变更。"""
    if not authenticated(request.headers.get(CONTROL_HEADER)):
        raise HTTPException(403, detail="仅允许已验证的桌面客户端控制环境变更")
