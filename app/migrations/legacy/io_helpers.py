"""升级迁移共用的文件读写、摘要与预升级备份原语。"""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
from collections.abc import Callable, Mapping
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.config import (
    ConfigEntry,
)
from app.utils import get_logger
from app.utils import io as _utils_io

if TYPE_CHECKING:
    pass

logger = get_logger("数据升级")


MIGRATION_RECORD = ".config-migration-v2.json"
CONFIG_FILES = (
    ("Config.json", "setting.yaml", "setting"),
    ("EmulatorConfig.json", "emulators.yaml", "EmulatorConfig"),
    ("PlanConfig.json", "plans.yaml", "PlanConfig"),
    ("ScriptConfig.json", "scripts.yaml", "ScriptConfig"),
    ("QueueConfig.json", "queues.yaml", "QueueConfig"),
    ("ToolsConfig.json", "tools.yaml", "ToolsConfig"),
    ("GameSignAccounts.json", "game_sign_accounts.yaml", "GameSignAccounts"),
)

# 专项只解释当前条目的旧载荷；递归、校验和持久化仍由升级管道负责。
LegacyEntryMigrations = Mapping[type[ConfigEntry], Callable[[dict[str, Any]], None]]


def _read_collection(path: Path) -> dict[str, Any]:
    if not path.is_file() or is_blank_file(path):
        return {}
    return _utils_io.read_dict_file(path, allow_empty=True)


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# BOM 与 ASCII 空白（含 VT/FF）；strip 后不剩字节的遗留文件视为无数据。
_BLANK_MARKS = b"\xef\xbb\xbf \t\r\n\x0b\x0c"


def is_blank_file(path: Path) -> bool:
    """0 字节或仅剩 BOM 与空白的遗留文件视为无数据，不判损坏。

    空文件没有任何可迁移的数据，按默认值重建并照常归档，与「空白或仅
    注释的配置按默认值处理」的既有口径一致；非空但解析失败仍报损坏。
    """
    return not path.read_bytes().strip(_BLANK_MARKS)


def preserve_pre_upgrade(
    config_path: Path, *, database_path: Path | None = None, backup: Path | None = None
) -> None:
    """按配置白名单及 SQLite 一致性快照留存升级原件，重试不覆盖首次备份。"""
    if backup is None:
        backup = config_path / "legacy-json" / "pre-upgrade"
    backup.mkdir(parents=True, exist_ok=True)
    # 新旧聚合配置及早期升级涉及的 JSON；按固定范围保留相对路径，不复制历史备份。
    for pattern in (
        *(old for old, _new, _key in CONFIG_FILES),
        *(new for _old, new, _key in CONFIG_FILES),
        "games.yaml",
        "plugin_tools.yaml",
        "plugins/*.yaml",
        "plugin_registry.yaml",
        "plugin_catalog.yaml",
        "config.json",
        "QueueConfig/*.json",
        "MaaPlanConfig/*/config.json",
        "MaaConfig/*/config.json",
        "MaaConfig/*/Default/gui.json",
        "MaaConfig/*/UserData/*/config.json",
        "MaaConfig/*/UserData/*/Routine/gui.json",
        "MaaConfig/*/UserData/*/Infrastructure/infrastructure.json",
        "GeneralConfig/*/config.json",
        "GeneralConfig/*/SubData/*/config.json",
    ):
        for source in config_path.glob(pattern):
            if not source.is_file():
                continue
            target = backup / source.relative_to(config_path)
            if target.exists():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    if database_path is not None and database_path.is_file():
        target = backup / database_path.name
        if not target.exists():
            temporary = target.with_suffix(target.suffix + ".tmp")
            temporary.unlink(missing_ok=True)
            with (
                closing(sqlite3.connect(database_path)) as source_db,
                closing(sqlite3.connect(temporary)) as target_db,
            ):
                source_db.backup(target_db)
            temporary.replace(target)
