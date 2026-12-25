"""清理应用临时目录中残留的 PyInstaller 解压目录。"""

import os
import re
import stat
import threading
import time
from pathlib import Path
from uuid import uuid4

from app.utils.common.log.logger import get_logger
from app.utils.common.update_files import (
    is_link_or_reparse,
    iter_tree,
    lstat_path,
    native_path,
    remove_tree,
    replace_path,
)

logger = get_logger("临时目录清理")

PYINSTALLER_TEMP_PREFIX = "_MEI"
PYINSTALLER_TEMP_MAX_AGE_DAYS = 7
# 改名占位后的残留目录：清理中途失败时保留，下次在原目录上重试，不再追加后缀
_QUARANTINE_SUFFIX = re.compile(r"\.cleanup-[0-9a-f]{32}$")


def _tree_contains_link(root: Path) -> bool:
    """目录树内任一条目为链接或重解析点时返回 True，不进入链接目标。"""
    for relative, _info in iter_tree(root):
        if is_link_or_reparse(root / relative):
            return True
    return False


def cleanup_pyinstaller_temp(
    temp_root: Path,
    *,
    max_age_days: int = PYINSTALLER_TEMP_MAX_AGE_DAYS,
    now: float | None = None,
) -> list[Path]:
    """删除 temp_root 第一层中超过 max_age_days 天的 _MEI* 解压目录。

    仅处理已超过保留期且目录树内没有链接或重解析点的目录；删除前先改名占位，
    仍被占用的目录会改名失败而整个跳过，不会只删掉一部分。改名后删除失败或
    清理中途退出的目录保留占位名，下次不再检查保留期，直接就地重试。
    任何失败只记日志。改名占位的占用判定依赖 Windows 语义，仅应在 Windows 上
    启用。返回被删除目录的原路径列表。
    """
    root = Path(temp_root)
    deleted: list[Path] = []
    cutoff = (time.time() if now is None else now) - max_age_days * 86400
    try:
        names = os.listdir(native_path(root, force=True))
    except OSError as error:
        logger.warning(f"无法读取临时目录 {root}: {error}")
        return deleted
    for name in names:
        if not name.startswith(PYINSTALLER_TEMP_PREFIX):
            continue
        candidate = root / name
        try:
            info = lstat_path(candidate)
            if is_link_or_reparse(candidate) or not stat.S_ISDIR(info.st_mode):
                continue
            quarantined = bool(_QUARANTINE_SUFFIX.search(name))
            # 占位目录上轮已判定过期；删除中途失败或退出会刷新目录 mtime，
            # 不再检查保留期，直接就地重试
            if not quarantined and info.st_mtime >= cutoff:
                continue
            if _tree_contains_link(candidate):
                logger.info(f"临时解压目录包含链接，已跳过: {name}")
                continue
            if quarantined:
                target = candidate
            else:
                target = root / f"{name}.cleanup-{uuid4().hex}"
                try:
                    replace_path(candidate, target)
                except OSError as error:
                    logger.warning(
                        f"临时解压目录仍被占用或无法清理，已跳过: {name} ({error})"
                    )
                    continue
            try:
                remove_tree(target, missing_ok=True)
            except OSError as error:
                logger.warning(f"删除过期临时解压目录失败: {name} ({error})")
                continue
            deleted.append(candidate)
            logger.info(f"已删除过期临时解压目录: {name}")
        except OSError as error:
            logger.warning(f"清理临时解压目录失败: {name} ({error})")
    return deleted


def start_pyinstaller_temp_cleanup(
    temp_root: Path, *, max_age_days: int = PYINSTALLER_TEMP_MAX_AGE_DAYS
) -> threading.Thread:
    """在后台线程清理残留目录，不阻塞启动；任何失败只记日志。"""

    def run() -> None:
        try:
            cleanup_pyinstaller_temp(temp_root, max_age_days=max_age_days)
        except Exception:
            logger.exception("清理临时解压目录时发生未预期错误")

    thread = threading.Thread(target=run, name="cleanup-pyinstaller-temp", daemon=True)
    thread.start()
    return thread
