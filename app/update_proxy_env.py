"""隔离 Runtime 注入的更新代理，保留原始代理与回环直连。"""

import json
import os

_BASELINE_KEY = "AUTO_MAS_UPDATE_PROXY_BASELINE"
_PROXY_KEYS = frozenset({"HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY"})
_LOOPBACK = ("127.0.0.1", "localhost", "::1")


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
            os.environ.pop(key)
    os.environ.update(baseline)
    # Runtime 的回环直连约定也适用于系统代理。Linux 上 urllib/HTTPX
    # 优先读取小写变量，因此已有别名都要同步，不能只补大写 NO_PROXY。
    keys = [key for key in os.environ if key.upper() == "NO_PROXY"]
    value = os.environ.get("no_proxy", os.environ.get("NO_PROXY", ""))
    entries = [item.strip() for item in value.split(",") if item.strip()]
    bypass = ",".join(
        dict.fromkeys(entries if "*" in entries else [*entries, *_LOOPBACK])
    )
    os.environ["NO_PROXY"] = bypass
    for key in keys:
        os.environ[key] = bypass
