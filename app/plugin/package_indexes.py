"""内置发行源及 Electron、Runtime、后端共用的上次成功源。"""

import json
import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

OFFICIAL_MIRROR = "https://pypi.org/simple/"
DEFAULT_MIRRORS = {
    OFFICIAL_MIRROR: "pypi",
    "https://mirrors.aliyun.com/pypi/simple/": "aliyun",
    "https://pypi.tuna.tsinghua.edu.cn/simple/": "tsinghua",
    "https://mirrors.cloud.tencent.com/pypi/simple/": "tencent",
    "https://pypi.mirrors.ustc.edu.cn/simple/": "ustc",
    "https://mirrors.huaweicloud.com/repository/pypi/simple/": "huawei",
}


def _source_path(root: Path | None) -> Path | None:
    if override := os.getenv("AUTO_MAS_APP_ROOT"):
        root = Path(override)
    elif Path(sys.prefix).parts[-3:] == ("runtime", "environment", "venv"):
        root = Path(sys.prefix).parents[2]
    if root is None or not root.is_absolute():
        return None
    return root / "runtime-state" / "pypi-source.json"


def source_candidates(root: Path | None = None, legacy: str = "") -> list[str]:
    """显式私有源独占；内置源只在共享记录缺失时沿用旧偏好。"""
    configured = (legacy or "").strip()
    builtin = DEFAULT_MIRRORS.get(configured.rstrip("/") + "/")
    if configured and not builtin:
        parsed = urlsplit(configured)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username is not None
        ):
            raise ValueError("自定义发行源须为不含凭据的 HTTP(S) 地址")
        return [configured]
    path = _source_path(root)
    preferred = None
    if path is not None:
        try:
            with path.open("rb") as stream:
                raw = stream.read(1025)
                record = json.loads(raw) if len(raw) <= 1024 else None
            if isinstance(record, dict):
                preferred = record.get("lastSuccessfulSource")
        except FileNotFoundError:
            preferred = builtin
        except (OSError, ValueError, RecursionError):
            pass
    return sorted(DEFAULT_MIRRORS, key=lambda url: DEFAULT_MIRRORS[url] != preferred)


def remember_source(url: str, root: Path | None = None) -> None:
    """同目录原子替换，写入失败不改变已校验的业务结果。"""
    path = _source_path(root)
    key = DEFAULT_MIRRORS.get(url.rstrip("/") + "/")
    if not path or not key:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            dir=path.parent, prefix="pypi-source.", delete_on_close=False
        ) as stream:
            stream.write(json.dumps({"lastSuccessfulSource": key}).encode())
            stream.close()
            os.replace(stream.name, path)
    except OSError:
        pass
