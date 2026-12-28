"""将旧数据根里的本机文件移出操作备份。只在启动升级阶段运行。"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from app.core.operation_restore import check_location
from app.utils.common.io import read_dict_file, write_file
from app.utils.common.login_store import KEY, locked_settings

if TYPE_CHECKING:
    from app.core.config.manager import AppConfig

STEP = "data_directory_layout"


def move_legacy_path(source: Path, target: Path, migrations: Path) -> None:
    # 同卷改名保留运行池的硬链接；拒绝重定向和跨卷复制失败后的半份目录。
    if check_location(source) is None:
        return
    if check_location(target) is not None:
        # 旧归档恢复或新旧版交替使用时，现有本机状态（尤其是投递账本）优先。
        # 不合并 SQLite 主库及边车，不覆盖已有文件，旧副本整份保留。
        target = migrations / "conflicts" / uuid4().hex / source.name
        check_location(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    source.rename(target)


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
    check_location(path)
    with locked_settings(path) as settings:
        sources = []
        for name in ("desktop-session", "local-rdp"):
            source = config.config_path / name / "credentials.json"
            if check_location(source) is None:
                continue
            accounts = settings.setdefault(KEY, {}).setdefault(name, {})
            for account, value in _legacy_credentials(source).items():
                if account in accounts and accounts[account] != value:
                    raise ValueError(f"{name} 的新旧登录凭据不一致，已保留原件")
                accounts[account] = value
            sources.append(source)
        # 只重定位 MAS 自管的程序，保留用户指定的外部安装。
        update = settings.get("Update")
        changed = False
        if isinstance(update, dict) and isinstance(update.get("FluxdownPath"), str):
            old = Path(update["FluxdownPath"])
            for folder in ("fluxdown/bin", "fluxdown-cli"):
                for base in (config.data_path / folder, Path("data") / folder):
                    if old == base or old.parent == base:
                        update["FluxdownPath"] = str(
                            config.cache_path / "fluxdown/bin" / old.relative_to(base)
                        )
                        changed = True
        if sources or changed:
            write_file(path, settings)
            if read_dict_file(path) != settings:
                raise ValueError("迁移全局设置后校验失败，已保留原件")
            for source in sources:
                source.unlink()


def migrate_layout(config: AppConfig, record_path: Path) -> None:
    """激活脚本前移动删除暂存和运行数据；中断后只处理还存在的来源。"""
    record = read_dict_file(record_path)
    if record and record.get("version") != 2:
        raise ValueError("配置迁移记录版本无效")
    if record.get("steps", {}).get(STEP, {}).get("state") == "complete":
        return
    cfg, data = config.config_path, config.data_path
    cache, state, temp = config.cache_path, config.state_path, config.temp_path
    migrations = config.backup_path / "migrations"
    _merge_settings(config)
    for name in ("maafw_runtime_pool", "maafw_agent_venvs", "maafw_env_cache"):
        move_legacy_path(cfg / name, cache / name, migrations)
    for name in (
        "taskboard_state.json",
        "desktop-session/pending_reboot_resolved.json",
    ):
        move_legacy_path(cfg / name, state / name, migrations)
    if check_location(cfg / "upgrade-backup-state.json") is not None:
        from app.core.config.upgrade_backup import move_upgrade_state

        move_upgrade_state(config.work_path)
    for name in (
        "mfw",
        "maafw_blobs",
        "maafw_agent_constraints",
        "maafw_update_cache",
        "history-capture",
        "downloads",
        "script_update",
        "plugin-dependencies-cache.json",
        "pypi-source.json",
        "pypi-source.lock",
    ):
        move_legacy_path(data / name, cache / name, migrations)
    for path in data.glob("plugin-market*cache.json"):
        if path.name == "plugin-market-cache.json" or path.match(
            "plugin-market-*-cache.json"
        ):
            move_legacy_path(path, cache / path.name, migrations)
    for name in (
        "maafw_resolution_journal",
        "maafw_notifications",
        "maafw_project_locks",
    ):
        move_legacy_path(data / name, state / name, migrations)
    for source, target in (
        ("maafw_runner_jobs", temp / "maafw_runner_jobs"),
        ("GameApk", cache / "downloads/GameApk"),
        ("cache/hpatchz", cache / "hpatchz"),
        ("cache/maafw_interface_loader", cache / "maafw_interface_loader"),
        ("fluxdown/bin", cache / "fluxdown/bin"),
        ("fluxdown-cli", cache / "fluxdown/bin"),
        ("fluxdown/install_tmp", temp / "fluxdown/install_tmp"),
        ("fluxdown/server", state / "fluxdown/server"),
        ("fluxdown/local", state / "fluxdown/local"),
        ("fluxdown_server", state / "fluxdown/server"),
        ("fluxdown_local", state / "fluxdown/local"),
        (".script-removals", temp / ".script-removals"),
        ("_removal_staging", temp / ".script-removals"),
    ):
        move_legacy_path(data / source, target, migrations)
    for script in data.iterdir():
        if not script.is_dir() or script.is_symlink() or script.is_junction():
            continue
        move_legacy_path(script / "Temp", temp / script.name / "Temp", migrations)
        for name in ("GeneralBackups", "MaaFWBackups"):
            move_legacy_path(
                script / name, config.backup_path / script.name / name, migrations
            )
    for folder in (
        cfg / "desktop-session",
        cfg / "local-rdp",
        data / "cache",
        data / "fluxdown",
    ):
        if (
            check_location(folder) is not None
            and folder.is_dir()
            and not any(folder.iterdir())
        ):
            folder.rmdir()


def finish_layout(config: AppConfig, record_path: Path) -> None:
    """旧升级步骤可能仍需读取原件，等转换和持久化完成才归档并提交检查点。"""
    record = read_dict_file(record_path)
    steps = record.setdefault("steps", {})
    if steps.get(STEP, {}).get("state") == "complete":
        return
    target = config.backup_path / "migrations"
    # v2.0 的清理步骤只处理旧位置，不能删除现有的本机回放缓存。
    move_legacy_path(
        config.data_path / "replays", config.cache_path / "replays", target
    )
    for pattern in (
        "legacy-json",
        "legacy-game",
        "legacy-plugin",
        "legacy-*-plugin",
        "retired-*",
        "*.m9a-*-*.bak",
    ):
        for source in config.config_path.glob(pattern):
            move_legacy_path(source, target / source.name, target)
    record.setdefault("version", 2)
    steps[STEP] = {"state": "complete"}
    write_file(record_path, record)
