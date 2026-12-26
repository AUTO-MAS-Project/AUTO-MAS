"""后端的内置发行源及本地成功记录。"""

import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

OFFICIAL_MIRROR = "https://pypi.org/simple/"
DEFAULT_MIRRORS = {
    OFFICIAL_MIRROR: "pypi",
    "https://mirrors.aliyun.com/pypi/simple/": "aliyun",
    "https://pypi.tuna.tsinghua.edu.cn/simple/": "tsinghua",
    "https://mirrors.cloud.tencent.com/pypi/simple/": "tencent",
    "https://pypi.mirrors.ustc.edu.cn/simple/": "ustc",
    "https://mirrors.huaweicloud.com/repository/pypi/simple/": "huawei",
}


@contextmanager
def _locked_index(data_dir: Path):
    """只在本地文件操作期间持锁。竞争时跳过缓存，绝不等待网络。"""
    from app.utils import file_lock

    data_dir.mkdir(parents=True, exist_ok=True)
    with (data_dir / "pypi-source.lock").open("a+b") as lock:
        file_lock.acquire(lock)
        try:
            yield data_dir / "pypi-source.json"
        finally:
            file_lock.release(lock)


def source_candidates(data_dir: Path | None = None) -> list[str]:
    """无持久化目录的一次性命令从官方源开始。"""
    if not data_dir or not data_dir.is_absolute():
        return list(DEFAULT_MIRRORS)
    try:
        with _locked_index(data_dir) as path, path.open("rb") as stream:
            raw = stream.read(1025)
        record = json.loads(raw) if len(raw) <= 1024 else None
    except (OSError, ValueError, RecursionError):
        return list(DEFAULT_MIRRORS)
    preferred = record.get("lastSuccessfulSource") if isinstance(record, dict) else None
    return sorted(DEFAULT_MIRRORS, key=lambda url: DEFAULT_MIRRORS[url] != preferred)


def remember_source(url: str, data_dir: Path) -> None:
    """写入失败不改变已校验的业务结果。"""
    key = DEFAULT_MIRRORS.get(url.rstrip("/") + "/")
    if not key or not data_dir.is_absolute():
        return
    try:
        with (
            _locked_index(data_dir) as path,
            tempfile.NamedTemporaryFile(
                dir=data_dir, prefix="pypi-source.", delete_on_close=False
            ) as stream,
        ):
            stream.write(json.dumps({"lastSuccessfulSource": key}).encode())
            stream.close()
            os.replace(stream.name, path)
    except OSError:
        pass
