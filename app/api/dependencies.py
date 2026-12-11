"""HTTP 路由共享依赖。"""

from __future__ import annotations

import re
from ipaddress import IPv6Address, ip_address
from urllib.parse import urlsplit

from fastapi import HTTPException, Request


def _is_loopback(host: str) -> bool:
    try:
        address = ip_address(host)
    except ValueError:
        return False
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped.is_loopback
    return address.is_loopback


async def require_local_change_client(request: Request) -> None:
    """只允许本机桌面客户端调用环境变更接口。"""
    if request.client is None or not _is_loopback(request.client.host):
        raise HTTPException(403, detail="仅允许本机客户端控制环境变更")

    host = request.headers.get("Host", "").lower()
    authority = re.fullmatch(r"(\[[\w.:%-]*:[\w.:%-]*\]|[\w.-]+)(?::[0-9]+)?", host)
    if authority is not None:
        host = authority[1].strip("[]")
    if host != "localhost" and not _is_loopback(host):
        raise HTTPException(403, detail="仅允许本机客户端控制环境变更")

    origin = request.headers.get("Origin")
    if origin is not None:
        try:
            origin_host = urlsplit(origin).hostname
        except ValueError:
            origin_host = None
        if origin_host is None or (
            origin_host != "localhost" and not _is_loopback(origin_host)
        ):
            raise HTTPException(403, detail="仅允许本机客户端控制环境变更")
