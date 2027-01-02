#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team
#   SPDX-License-Identifier: AGPL-3.0-or-later

"""代理环境与网络指纹，避免把认证信息放进命令行或缓存键。"""

import hashlib
import os
from urllib.parse import urlsplit

import httpx


def proxy_fingerprint(proxy: httpx.Proxy | str | None) -> str:
    """按代理模式与代理主机生成网络指纹（严格不含认证凭据）。"""
    if proxy is None:
        return "direct"
    raw = str(proxy.url if isinstance(proxy, httpx.Proxy) else proxy).strip()
    if not raw:
        return "direct"
    try:
        parsed = urlsplit(raw)
        host = parsed.hostname or ""
        port = f":{parsed.port}" if parsed.port else ""
        canonical = f"{parsed.scheme.lower()}://{host}{port}"
    except ValueError:
        canonical = "proxy-custom"
    return f"proxy:{hashlib.sha256(canonical.encode('utf-8')).hexdigest()[:12]}"


def proxy_environment(proxy: httpx.Proxy | None) -> dict[str, str] | None:
    """显式代理优先于继承值；未配置时保留原有环境继承行为。

    返回值可能包含代理密码，只供子进程 env 使用，不得记录或持久化。
    """
    if proxy is None:
        return None
    url = proxy.url
    if proxy.auth is not None:
        username, password = proxy.auth
        url = url.copy_with(username=username, password=password)
    environment = {
        key: value
        for key, value in os.environ.items()
        if key.lower() not in {"http_proxy", "https_proxy", "all_proxy", "no_proxy"}
    }
    environment.update(http_proxy=str(url), https_proxy=str(url), no_proxy="")
    return environment
