"""将旧数据根里的本机文件移出操作备份。只在启动升级阶段运行。"""

from __future__ import annotations

import base64
import errno
import importlib.util
import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from app.core.operation_restore import checked_lstat
from app.models.taskboard import TASKBOARD_STATE_FILENAME
from app.utils import get_logger
from app.utils.common.io import read_dict_file, write_file
from app.utils.common.login_store import accounts_for, locked_settings

if TYPE_CHECKING:
    from app.core.config.manager import AppConfig

STEP = "data_directory_layout"


logger = get_logger("数据目录迁移")


def exists_in_root(path: Path, root: Path) -> bool:
    """只信任用户指定的工作根；在内部从上到下检查，避免穿过重定向。"""
    current = root
    for part in path.relative_to(root).parts:
        current /= part
        try:
            checked_lstat(current)
        except FileNotFoundError:
            return False
    return True


def move_legacy_path(source: Path, target: Path, root: Path) -> None:
    cache = root / "cache"
    try:
        if not exists_in_root(source, root):
            return
        # 顶层缓存允许迁盘。内部链接不穿透，避免误搬外部文件。
        conflict = exists_in_root(
            target, cache if target.is_relative_to(cache) else root
        )
    except ValueError:
        if not target.is_relative_to(cache):
            raise
        logger.warning(
            f"跳过重定向缓存 source={source.relative_to(root)} target={target.relative_to(root)}"
        )
        return
    if conflict:
        target = root / "backup/migrations/conflicts" / uuid4().hex / source.name
        exists_in_root(target, root)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        source.rename(target)
    except OSError as error:
        if error.errno != errno.EXDEV or not target.is_relative_to(cache):
            raise
        # 跨卷复制会打散运行池和项目视图的硬链接，不能将未搬走的缓存标记为已迁移。
        raise OSError(
            errno.EXDEV,
            f"请先将 cache 与数据根放在同卷完成迁移，再迁盘。已保留 {source.relative_to(root)}",
        ) from error
    logger.info(
        f"迁移完成 source={source.relative_to(root)} target={target.relative_to(root)} conflict={conflict}"
    )


def _rmdir_if_empty(folder: Path, root: Path) -> None:
    if exists_in_root(folder, root) and folder.is_dir() and not any(folder.iterdir()):
        folder.rmdir()


def _script_dirs(data: Path) -> Iterator[Path]:
    if not data.is_dir():
        return
    for script in data.iterdir():
        try:
            UUID(script.name)
        except ValueError:
            continue
        if not script.is_symlink() and not script.is_junction() and script.is_dir():
            yield script


def _legacy_credentials(path: Path) -> dict:
    try:
        with path.open("rb") as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise ValueError
        values = json.loads(raw)
        if not isinstance(values, dict):
            raise ValueError
        for value in values.values():
            if value is None or value == {"mode": "credssp"}:
                continue
            if not isinstance(value, str) or not base64.b64decode(value, validate=True):
                raise ValueError
        return values
    except ValueError:
        raise ValueError(
            f"{path.parent.name} 的 Windows 登录凭据损坏，请重新录入"
        ) from None


def _merge_settings(config: AppConfig) -> None:
    path = config.config_path / "setting.yaml"
    exists_in_root(path, config.work_path)
    with locked_settings(path) as settings:
        sources = []
        for name in ("desktop-session", "local-rdp"):
            source = config.config_path / name / "credentials.json"
            if not exists_in_root(source, config.work_path):
                continue
            accounts = accounts_for(settings, name)
            for account, value in _legacy_credentials(source).items():
                if account in accounts and accounts[account] != value:
                    raise ValueError(f"{name} 的新旧登录凭据不一致，已保留原件")
                accounts[account] = value
            sources.append(source)
        # 只重定位 MAS 自管的程序，保留用户指定的外部安装。
        update = settings.get("Update")
        changed = False
        if isinstance(update, dict) and isinstance(update.get("FluxdownPath"), str):
            old = Path(os.path.abspath(config.work_path / update["FluxdownPath"]))
            for folder in ("fluxdown/bin", "fluxdown-cli"):
                base = config.data_path / folder
                if old != base and old.parent != base:
                    continue
                target = config.cache_path / "fluxdown/bin" / old.relative_to(base)
                # 跳过重定向的旧目录，或目标已有另一份安装但缺少指定文件的情况。
                if not base.exists() and (
                    target.is_dir() if old == base else target.is_file()
                ):
                    update["FluxdownPath"] = str(target)
                    changed = True
                break
        if sources or changed:
            write_file(path, settings)
            if read_dict_file(path) != settings:
                raise ValueError("迁移全局设置后校验失败，已保留原件")
            for source in sources:
                source.unlink()


def _migrate_maafw(config: AppConfig) -> None:
    """只在插件环境就绪后搬迁，包含旧插件运行时可能重新生成的文件。"""
    move_legacy_path(
        config.data_path / "maafw_runner_jobs",
        config.temp_path / "maafw_runner_jobs",
        config.work_path,
    )
    move_legacy_path(
        config.data_path / "cache/maafw_interface_loader",
        config.cache_path / "maafw_interface_loader",
        config.work_path,
    )
    for name in ("maafw_runtime_pool", "maafw_agent_venvs", "maafw_env_cache"):
        move_legacy_path(
            config.config_path / name, config.cache_path / name, config.work_path
        )
    for name in ("mfw", "maafw_blobs", "maafw_agent_constraints", "maafw_update_cache"):
        move_legacy_path(
            config.data_path / name, config.cache_path / name, config.work_path
        )
    for name in (
        "maafw_update_operations",
        "maafw_project_state",
        "maafw_project_locks",
    ):
        move_legacy_path(
            config.data_path / name, config.state_path / name, config.work_path
        )
    for script in _script_dirs(config.data_path):
        move_legacy_path(
            script / "MaaFWBackups",
            config.backup_path / script.name / "MaaFWBackups",
            config.work_path,
        )
    _rmdir_if_empty(config.data_path / "cache", config.work_path)


def migrate_maafw_layout(config: AppConfig, record_path: Path) -> None:
    """插件环境就绪后才能判断当前选用的 MaaFW 是否支持新目录。"""
    record = read_dict_file(record_path)
    progress = record.setdefault("steps", {}).setdefault(STEP, {})
    pending = progress.get("maafw_pending", False)
    complete = progress.get("state") == "complete"
    # 首次启动未安装插件时也可能有待归档的旧目录。保留检查点，支持后来安装旧插件。
    installed = importlib.util.find_spec("maafw_interface") is not None
    if not installed:
        if not complete:
            _migrate_maafw(config)
        deferred = True
    else:
        try:
            from maafw_interface.native.layout import cache_root
        except ImportError:
            if not pending:
                logger.warning("当前 MaaFW 插件仍使用旧目录，推迟迁移托管视图和运行池")
            deferred = True
        else:
            if complete and not pending:
                return
            if cache_root(config.work_path) != config.cache_path:
                raise ValueError("MaaFW 缓存目录与宿主不一致")
            _migrate_maafw(config)
            deferred = False
    if deferred == pending:
        return
    if deferred:
        progress["maafw_pending"] = True
    else:
        progress.pop("maafw_pending", None)
    record.setdefault("version", 2)
    write_file(record_path, record)


def migrate_layout(config: AppConfig, record_path: Path) -> None:
    """激活脚本前移动删除暂存和运行数据；中断后只处理还存在的来源。"""
    from app.core.config.upgrade_backup import move_upgrade_state

    record = read_dict_file(record_path)
    if record and record.get("version") != 2:
        raise ValueError("配置迁移记录版本无效")
    if record.get("steps", {}).get(STEP, {}).get("state") == "complete":
        return
    cfg, data = config.config_path, config.data_path
    cache, state, temp = config.cache_path, config.state_path, config.temp_path
    for name in (
        TASKBOARD_STATE_FILENAME,
        "desktop-session/pending_reboot_resolved.json",
    ):
        move_legacy_path(cfg / name, state / name, config.work_path)
    move_upgrade_state(config.work_path)
    for name in (
        "history-capture",
        "downloads",
        "script_update",
        "plugin-dependencies-cache.json",
        "pypi-source.json",
        "pypi-source.lock",
    ):
        move_legacy_path(data / name, cache / name, config.work_path)
    for path in data.glob("plugin-market*cache.json"):
        if path.name == "plugin-market-cache.json" or path.match(
            "plugin-market-*-cache.json"
        ):
            move_legacy_path(path, cache / path.name, config.work_path)
    for name in (
        "maafw_resolution_journal",
        "maafw_notifications",
    ):
        move_legacy_path(data / name, state / name, config.work_path)
    for source, target in (
        ("GameApk", cache / "downloads/GameApk"),
        ("cache/hpatchz", cache / "hpatchz"),
        ("fluxdown/bin", cache / "fluxdown/bin"),
        ("fluxdown-cli", cache / "fluxdown/bin"),
        ("fluxdown/install_tmp", temp / "fluxdown/install_tmp"),
        (".script-removals", temp / ".script-removals"),
        ("_removal_staging", temp / ".script-removals"),
    ):
        move_legacy_path(data / source, target, config.work_path)
    _merge_settings(config)
    # 顺序与旧版运行时选取活跃目录的规则一致；目标已存在时仅归档其余副本。
    local = ("fluxdown_local", "fluxdown/local")
    if not exists_in_root(data / "fluxdown_local/portable_data", config.work_path):
        local = local[::-1]
    for name, sources in (
        ("server", ("fluxdown_server", "fluxdown/server")),
        ("local", local),
    ):
        for source in sources:
            move_legacy_path(data / source, state / "fluxdown" / name, config.work_path)
    for script in _script_dirs(data):
        move_legacy_path(script / "Temp", temp / script.name / "Temp", config.work_path)
        move_legacy_path(
            script / "GeneralBackups",
            config.backup_path / script.name / "GeneralBackups",
            config.work_path,
        )
    for folder in (
        cfg / "desktop-session",
        cfg / "local-rdp",
        data / "cache",
        data / "fluxdown",
    ):
        _rmdir_if_empty(folder, config.work_path)


def finish_layout(config: AppConfig, record_path: Path) -> None:
    """旧升级步骤可能仍需读取原件，等转换和持久化完成才归档并提交检查点。"""
    record = read_dict_file(record_path)
    steps = record.setdefault("steps", {})
    if steps.get(STEP, {}).get("state") == "complete":
        return
    target = config.backup_path / "migrations"
    # v2.0 的清理步骤只处理旧位置，不能删除现有的本机回放缓存。
    move_legacy_path(
        config.data_path / "replays", config.cache_path / "replays", config.work_path
    )
    legacy = config.config_path / "legacy-json"
    if exists_in_root(legacy, config.work_path) and legacy.is_dir():
        for source in legacy.iterdir():
            move_legacy_path(
                source, target / "legacy-json" / source.name, config.work_path
            )
        legacy.rmdir()
    for pattern in (
        "legacy-game",
        "legacy-plugin",
        "legacy-*-plugin",
        "retired-*",
        "*.m9a-*-*.bak",
    ):
        for source in config.config_path.glob(pattern):
            move_legacy_path(source, target / source.name, config.work_path)
    record.setdefault("version", 2)
    steps.setdefault(STEP, {})["state"] = "complete"
    write_file(record_path, record)
