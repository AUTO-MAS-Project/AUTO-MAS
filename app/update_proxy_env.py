"""隔离 Runtime 注入的更新代理，只给宿主自己的依赖下载复用。"""

import json
import os

_BASELINE_KEY = "AUTO_MAS_UPDATE_PROXY_BASELINE"
_PROXY_KEYS = frozenset({"HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY"})
_update_proxy: dict[str, str] = {}


def isolate_runtime_update_proxy() -> None:
    """在后端启动时恢复 Electron 注入更新代理之前的环境，不改系统设置。"""
    raw = os.environ.pop(_BASELINE_KEY, None)
    if raw is None:
        return
    try:
        baseline = json.loads(raw)
    except ValueError:
        return
    if not isinstance(baseline, dict) or any(
        key.upper() not in _PROXY_KEYS or not isinstance(value, str) or "\0" in value
        for key, value in baseline.items()
    ):
        return
    for key in list(os.environ):
        if key.upper() in _PROXY_KEYS:
            _update_proxy[key] = os.environ.pop(key)
    os.environ.update(baseline)


def update_dependency_environment() -> dict[str, str] | None:
    """仅供宿主 uv 安装/解析插件依赖；不改后端或其他子进程的环境。"""
    if not _update_proxy:
        return None
    return {
        **{
            key: value
            for key, value in os.environ.items()
            if key.upper() not in _PROXY_KEYS
        },
        **_update_proxy,
    }
