"""应用大型数据升级：历史版本段、文档转换、插件接手及失败重试统一维护。"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import importlib.util
import json
import os
import shlex
import shutil
import sqlite3
import sys
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable, Collection, Iterable, Iterator, Mapping
from contextlib import closing
from copy import deepcopy
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import date, datetime, time, timezone
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any, Literal, get_args
from uuid import NAMESPACE_URL, UUID, uuid5

from packaging.version import InvalidVersion, Version

from app.config import (
    ConfigCollection,
    ConfigEntry,
    ExportContext,
    NodeState,
    config_manager,
)
from app.config.fields import is_encrypted_model_field, is_reactive_model_field
from app.config.fields.encrypted import EncryptedValue
from app.config.fields.hints import migrate_legacy_collections, migrate_legacy_fields
from app.config.types import TzMarker, normalize_path_input
from app.core.business_readiness import business_stage
from app.core.config.layout import (
    finish_layout,
    migrate_layout,
    migrate_maafw_layout,
    migrate_windows_credentials,
)
from app.models.config import BAAHConfig, GlobalConfig, ScriptEntry
from app.models.config.setting import DESKTOP_SESSION_TARGET_LIMIT
from app.models.config.shared import local_timezone
from app.plugin.runtime.legacy_game_config import (
    PLUGINS,
    RECORD,
    legacy_emulator_kinds,
)
from app.plugin.runtime.legacy_game_config import (
    collection_entries as _entries,
)
from app.plugin.runtime.legacy_game_config import (
    legacy_client_path as _client_path,
)
from app.plugin.runtime.legacy_game_config import (
    legacy_list as _list,
)
from app.plugin.runtime.legacy_game_config import (
    legacy_users as _users,
)
from app.plugin.runtime.registry_read import game_config_owners, registry_infos
from app.plugin.runtime.version_plugins import (
    bundled_plugins,
    config_signal_adapter_minimum,
)
from app.plugin.types import PluginCodeDrift, PluginState
from app.utils import UTC4, get_logger, io, looks_like_dpapi_blob
from app.utils import constants as _utils_constants
from app.utils import environment as _utils_environment
from app.utils import io as _utils_io
from app.utils.common.security import normalize_stored_secret
from app.utils.common.startup_timing import startup_stage

if TYPE_CHECKING:
    from app.core.business_readiness import MissingPlugin, MissingPluginReason
    from app.core.config.manager import AppConfig
    from app.models.config import PluginRegistryCollection

# ── 升级入口与版本段 ──

logger = get_logger("数据升级")


def _clear_legacy_history(config: AppConfig) -> None:
    """清理旧版历史存储的目录、升级标记和整数主键数据库。"""

    for path in (config.history_path, config.data_path / "replays"):
        if path.exists():
            shutil.rmtree(path)
    (config.data_path / "history-storage.json").unlink(missing_ok=True)
    for name in (
        "history.db",
        "history.db-journal",
        "history.db-shm",
        "history.db-wal",
    ):
        (config.data_path / name).unlink(missing_ok=True)


def _legacy_community_plugins(config: AppConfig) -> dict[str, str]:
    """只在旧版交接时按原开关恢复服务，尊重已手动停用的记录。"""
    legacy = config.ToolsConfig.GameSign
    if legacy is None:
        return {}

    def allowed(name: str) -> bool:
        record = config.plugin_registry.by_name(name)
        return record is None or record.info.enabled or record.info.auto_registered

    if not allowed("signflow"):
        return {}

    def has_notes_account() -> bool:
        for _, entry in config.ToolsConfig.GameSign_Accounts.items():
            account = entry.GameSignAccount
            if not account.Enabled:
                continue
            for key in ("MiyousheToken", "SklandToken"):
                try:
                    if getattr(account, key, "").strip():
                        return True
                except ValueError:
                    # 本地无法解密的凭据不能作为启用便笺的依据。
                    continue
        return False

    notes = legacy.ActivityEnabled and allowed("signflow_notes") and has_notes_account()
    if not legacy.Enabled and not notes:
        return {}
    names = {"signflow", "signflow_notes"} if notes else {"signflow"}
    return {
        item.pluginName: item.packageName
        for item in bundled_plugins().companions
        if item.pluginName in names
    }


async def upgrade_data(
    config: AppConfig, *, prepare_plugins: Callable[[], Awaitable[None]] | None = None
) -> None:
    """按版本准备旧数据，激活并落盘后提交相应版本检查点。

    v1.7 至 v1.11 每段独立提交；v2 文档须经当前插件类型激活和保存验证，
    才能确认升级成功。失败保留既有检查点及逐文件记录，下次从该处继续。
    """
    m9a_migration = m9a_repair = m9a_managed = None
    if config.database_path.exists():
        with closing(sqlite3.connect(config.database_path)) as database:
            version = database.execute("SELECT v FROM version").fetchone()[0]
    else:
        version = "v1.11"
    if version not in {
        "v1.7",
        "v1.8",
        "v1.9",
        "v1.10",
        "v1.11",
        "v2.0",
        "v2.1",
        "v2.2",
        "v2.3",
        "v2.4",
        "v2.5",
    }:
        raise ValueError(f"不支持的数据版本：{version}，配置文件未迁移")
    needs_plugin_upgrade = version not in {"v2.3", "v2.4", "v2.5"}
    # 升级前置：先保留原始数据，再准备各版本转换所需的插件类型。
    if needs_plugin_upgrade:
        # 在任何配置框架或插件化转换前保留完整旧数据，重试沿用首次备份。
        await asyncio.to_thread(
            preserve_pre_upgrade, config.config_path, database_path=config.database_path
        )
        if version.startswith("v1."):
            # 转换聚合 JSON 之前保留通用托管、计划和队列的原始文档。
            await asyncio.to_thread(
                backup_legacy_general_documents,
                config.config_path,
                backup_dir=config.backup_path / "migrations",
                prefer_json=True,
            )
    # 插件化升级只激活存量配置所需的已有插件，缺包时保留原档。
    required = (
        required_adapter_plugins(config.config_path) if needs_plugin_upgrade else {}
    )
    if "baah_adapter" in required and version == "v2.2":
        # 首次由插件接手前保留该专项的原始文件。
        await asyncio.to_thread(
            backup_legacy_baah, config.config_path, config.database_path
        )
    if "okww_adapter" in required and version == "v2.2":
        await asyncio.to_thread(
            backup_legacy_okww, config.config_path, config.database_path
        )
    if needs_plugin_upgrade and _utils_environment.install_zzzod_for_development():
        required.setdefault("zzzod_adapter", "auto-mas-zzzod-adapter")
    for adapter, config_type in (
        ("src", "SrcConfig"),
        ("bettergi", "BetterGIConfig"),
    ):
        if f"{adapter}_adapter" in required:
            await asyncio.to_thread(
                backup_legacy_adapter_users, config.config_path, adapter, config_type
            )
    if MAAFW_FAMILY_PLUGINS & required.keys():
        await asyncio.to_thread(backup_legacy_maafw_documents, config.config_path)
    if version == "v2.2" and MAAEND_ADAPTER_NAME in required:
        # 既有 v2.2 安装首次由插件接手前，另留专项原件。
        await asyncio.to_thread(backup_legacy_maaend_documents, config.config_path)
    if version == "v2.2" and OKNTE_ADAPTER_NAME in required:
        await asyncio.to_thread(backup_legacy_oknte_documents, config.config_path)

    required_games = (
        required_game_plugins(config.config_path) if needs_plugin_upgrade else {}
    )
    required.update(required_games)
    # 旧设置根激活后会丢弃已移出的字段。先保存本次升级的输入，供失败重试。
    legacy_tools = (
        await asyncio.to_thread(
            legacy_tool_settings,
            config.config_path,
            backup_dir=config.backup_path / "migrations",
        )
        if version in {"v2.1", "v2.2"}
        else {}
    )
    if legacy_tools:
        packages = {p.pluginName: p.packageName for p in bundled_plugins().companions}
        required.update({name: packages[name] for name in legacy_tools})
    # beta.1 的通用游戏迁移可能早已完成，桌面目标仍须由本次升级单独接手。
    if version != "v2.5":
        required.update(
            await asyncio.to_thread(required_desktop_plugins, config.config_path)
        )
    prepare_runtime = prepare_plugins

    def game_resolvers():
        from app.core import Plugin

        return {
            declaration.game_class.__name__: declaration.resolve_installation
            for declaration in Plugin.game_types.values()
            if declaration.resolve_installation is not None
        }

    async def migrate_games() -> None:
        await asyncio.to_thread(
            migrate_game_documents,
            config.config_path,
            resolve_installation=game_resolvers(),
        )

    async def prepare_plugin_upgrade() -> None:
        """装配运行环境并补齐已有配置所需的插件，旧格式转换只在升级阶段执行。"""
        if "zzzod_adapter" in required:
            await asyncio.to_thread(backup_legacy_zzzod_users, config.config_path)
        with business_stage("plugin_load"):
            if prepare_runtime is not None:
                await prepare_runtime()
            if version in {"v2.1", "v2.2"}:
                required.update(_legacy_community_plugins(config))
            await activate_adapter_plugins(required)
            if (
                "hypergryph_launcher" in required
                and "EndfieldGame" not in game_resolvers()
            ):
                raise RuntimeError(
                    "鹰角启动器未登记安装定位器，不能判定旧游戏是否可迁移"
                )
            if prepare_runtime is not None:
                from app.core.plugin.required import (
                    enable_discovered_required_plugins,
                    ensure_required_plugins,
                )

                # 本次才登记的必需插件没有用户停用意图，先按接手方式启用。
                await enable_discovered_required_plugins(config.config_path)
                # 激活前确认必需插件都已就绪，缺包按插件加载失败，不当作配置损坏。
                ensure_required_plugins(config.config_path)
        if needs_plugin_upgrade:
            prepare_plugin_documents(config.config_path)

    async def activate_root(node: ConfigEntry | ConfigCollection) -> None:
        # 启动期激活失败须回滚整根，避免防抖保存或退出 flush 覆盖原文件。
        async with config_manager.transaction():
            await node.activate(fast_init=True)

    prepare_plugins = prepare_plugin_upgrade

    # v1.7 → v1.11：历史分目录格式，每个版本段在成功后独立提交。
    if version not in {"v2.0", "v2.1", "v2.2", "v2.3", "v2.4", "v2.5"}:
        prepared_early = version != "v1.11"
        if prepared_early:
            # 最老的分目录配置升级也会创建专项成员，须先登记插件的冷类型。
            await activate_root(config.setting)
            for registry in (config.plugin_registry, config.plugin_catalog):
                if registry.activation_state == NodeState.INACTIVE:
                    await activate_root(registry)
            await prepare_plugins()
            prepare_plugins = None
        await upgrade_legacy_data(config)
        version = "v1.11"

    # v1.11 → v2.0：聚合 JSON 转 YAML，保留来源、逐文件恢复记录和专项旧载荷。
    if version == "v1.11":
        if prepared_early or config.setting.activation_state == NodeState.INACTIVE:
            source = config.config_path / "Config.json"
            if source.exists() and not is_blank_file(source):
                # 空白主配置没有可迁数据，跳过转换；随后统一升级会按默认
                # 配置生成 setting.yaml 并照常归档，激活走下方统一分支。

                config.setting = GlobalConfig.build(
                    payload=convert_legacy(
                        _utils_io.read_dict_file(source), config.setting
                    )
                )
                config._config_nodes["setting"] = config.setting
                config.startup_notices = config.setting.startup_notices
                await activate_root(config.setting)

        if prepare_plugins is not None:
            if config.setting.activation_state == NodeState.INACTIVE:
                await activate_root(config.setting)
            for registry in (config.plugin_registry, config.plugin_catalog):
                if registry.activation_state == NodeState.INACTIVE:
                    await activate_root(registry)
            await prepare_plugins()
            prepare_plugins = None

        # 早期分目录升级刚生成聚合 JSON，须在插件就绪、转换 YAML 前补齐迁移标记。
        prepare_plugin_documents(config.config_path)
        script_path = config.config_path / "ScriptConfig.json"
        if script_path.exists() and "M9AConfig" in config.ScriptConfig.entry_types:
            m9a_migration = await asyncio.to_thread(
                migrate_legacy_m9a_scripts,
                script_path,
                global_mirror_cdk=str(config.setting.Update.MirrorChyanCDK or ""),
            )
            m9a_repair = await asyncio.to_thread(
                repair_m9a_migration_losses,
                script_path,
                skip_uids=set(m9a_migration.migrated_uids),
            )
            m9a_managed = await asyncio.to_thread(
                normalize_m9a_managed_entries,
                script_path,
                backup_dir=config.backup_path / "migrations",
                registered_types=config.ScriptConfig.entry_types,
            )
        await asyncio.to_thread(
            retire_general_plans,
            config.config_path,
            registered_plan_types=config.PlanConfig.entry_types,
            data_path=config.data_path,
            backup_dir=config.backup_path / "migrations",
            legacy_json=True,
        )
        prepared = {
            key: await node.to_dict()
            for key, node in config._config_nodes.items()
            if node.activation_state == NodeState.ACTIVE
        }
        # 先保留旧设备及账号路径并转换绑定，再让当前模型转换历史 JSON。
        with business_stage("plugin_load"):
            await activate_adapter_plugins(required_game_plugins(config.config_path))
        await migrate_games()
        migration_nodes = config._config_nodes
        if "baah_adapter" in required:
            # v1 JSON 以 SubConfigsInfo.UserData 保存账号。先按旧模型处理嵌套
            # 集合、日期和密文，随后由已就绪的插件接手 YAML。
            script_types: dict[str, type[ConfigEntry]] = dict(
                config.ScriptConfig.entry_types
            )
            script_types["BAAHConfig"] = BAAHConfig
            migration_nodes = {
                **migration_nodes,
                "ScriptConfig": ConfigCollection.build(list(script_types.values())),
            }
        await asyncio.to_thread(
            upgrade_json_configs,
            config.config_path,
            migration_nodes,
            prepared_documents=prepared,
        )
    layout_pending = await asyncio.to_thread(
        migrate_layout, config, config.config_path / MIGRATION_RECORD
    )
    # v2.1 → v2.2、v2.2 → v2.3：专项插件接手及旧设备转换。
    # 上面的旧 JSON 转换也需要这些类型；YAML 存量在激活前完成同样的准备。
    # 中断的 JSON→YAML 迁移已按原摘要结账，旧计划退役必须早于集合激活。
    retired_hsr, has_general_plans = await asyncio.to_thread(
        _prepare_active_documents,
        config.config_path,
        backup_dir=config.backup_path / "migrations",
        check_general=prepare_plugins is not None,
    )
    if retired_hsr:
        config.startup_notices.append(
            {
                "level": "warning",
                "title": "旧版星铁托管已移除",
                "lines": [
                    "旧星铁托管及其账号、关联队列项已移除。",
                    "请在插件中心安装 SRA / 三月七插件后重新创建托管。",
                    f"原配置已备份：本次从 scripts.yaml / queues.yaml 移除的配置保存在 backup/migrations/retired-hsr-configs（{', '.join(retired_hsr)}）；仅从旧 JSON 升级的原始文件保留在 backup/migrations/legacy-json/ScriptConfig.json。",
                ],
            }
        )
    for _old, new, key in CONFIG_FILES:
        if key == "EmulatorConfig":
            continue
        config_manager.register_root(
            config._config_nodes[key], config.config_path / new
        )
    if config.setting.activation_state == NodeState.INACTIVE:
        await activate_root(config.setting)
    for collection in (config.plugin_registry, config.plugin_catalog):
        if collection.activation_state == NodeState.INACTIVE:
            await activate_root(collection)
    if prepare_plugins is not None:
        # 插件启用回调首次接管时要读取旧签到开关与账号；这两个根不依赖插件，
        # 先于插件初始化激活，后续统一激活会跳过已激活节点。
        for key in ("ToolsConfig", "GameSignAccounts"):
            node = config._config_nodes[key]
            if node.activation_state == NodeState.INACTIVE:
                with startup_stage(f"后端/配置/激活/{key}"):
                    await activate_root(node)
        # 这里的 prepare_plugins 已换成 prepare_plugin_upgrade：插件发现、激活与
        # 必需插件核对都在 plugin_load 内（触发器与下载中心归 business_start）；
        # 只有之前的 zzzod 旧用户备份出错时归外层 config_migration。
        await prepare_plugins()
    # 插件缺失或被停用时，启动检查应先给出修复入口，不提前改写用户存档。
    if has_general_plans:
        await asyncio.to_thread(
            retire_general_plans,
            config.config_path,
            registered_plan_types=config.PlanConfig.entry_types,
            data_path=config.data_path,
            backup_dir=config.backup_path / "migrations",
        )
    # 普通安装和本地源码库在插件初始化时才挂载，托管激活前再决定是否搬迁。
    maafw_layout = await asyncio.to_thread(
        migrate_maafw_layout, config, config.config_path / MIGRATION_RECORD
    )
    if m9a_managed is None:
        # 整理要读 interface，MFW 解析库随插件装进插件环境，所以排在插件就绪之后、
        # 托管集合激活之前（激活后旧键就按插件类丢了）。
        m9a_managed = await asyncio.to_thread(
            normalize_m9a_managed_entries,
            config.config_path / "scripts.yaml",
            backup_dir=config.backup_path / "migrations",
            registered_types=config.ScriptConfig.entry_types,
        )
    if needs_plugin_upgrade:
        await migrate_games()

    # 先结算旧版隐式继承。此后账号迁移产生的未选择不能再变成继承托管。
    await asyncio.to_thread(migrate_game_parent_bindings, config.config_path)
    # v2.4 → v2.5：已完成通用游戏迁移的旧档也要在激活前转换桌面启动方式。
    if version != "v2.5":
        await asyncio.to_thread(
            migrate_desktop_targets,
            config.config_path,
            game_resolvers().get("EndfieldGame"),
            legacy_inheritance=needs_plugin_upgrade,
        )
    else:
        # 定位器可能晚于宿主更新。只重试首次升级留下的空绑定，不重跑整套转换。
        await asyncio.to_thread(
            recover_maaend_bindings,
            config.config_path,
            game_resolvers().get("EndfieldGame"),
            backup_dir=config.backup_path / "migrations",
        )
    # v2.3 → v2.4：旧专项与基类同时持久化的 Webhook 必须在账号激活前处理。
    if version not in {"v2.4", "v2.5"}:
        await asyncio.to_thread(
            migrate_account_webhooks,
            config.config_path,
            backup_dir=config.backup_path / "migrations",
        )
    if legacy_tools:
        from app.core.plugin import Plugin

        # 旧凭据仅交给发行表指定的工具，不能仅凭同名配置类型接手。
        for name, tool in legacy_tools.items():
            record = config.plugin_registry.by_name(name)
            registered = Plugin.registered_tool(record) if record else None
            if (
                record is None
                or record.info.package_name != required[name]
                or registered is None
                or registered.tool_class.__name__ != tool.kind
            ):
                raise RuntimeError(f"工具插件未按预期登记，无法迁移旧设置：{name}")
        await asyncio.to_thread(migrate_tool_settings, config.config_path, legacy_tools)
    from app.core.game_manager import GameManager

    # 当前配置统一激活与保存；该阶段失败不得提前推进 v2 的任何检查点。
    config.GameConfig.connect(GameManager.on_add, phase="both", kind="add")
    if config.GameConfig.activation_state == NodeState.INACTIVE:
        await activate_root(config.GameConfig)
    if config.ToolConfig.activation_state == NodeState.INACTIVE:
        from app.core.plugin import Plugin
        from app.core.plugin.extensions import ensure_tool_entry

        async with config_manager.transaction():
            await config.ToolConfig.activate(fast_init=True)
            for tool in Plugin.tool_types.values():
                await ensure_tool_entry(config.ToolConfig, tool.tool_class)
    for _old, _new, key in CONFIG_FILES:
        if key == "EmulatorConfig":
            continue
        node = config._config_nodes[key]
        if node.activation_state == NodeState.INACTIVE:
            with startup_stage(f"后端/配置/激活/{key}"):
                await activate_root(node)
            if key == "ScriptConfig":
                config._script_configs_loaded = True
    with startup_stage("后端/配置/专项初始化与保存"):
        if needs_plugin_upgrade:
            await migrate_adapter_configs(config)
        await _absorb_legacy_execution_session(config)
        await migrate_execution_sessions(config)
        if layout_pending:
            await migrate_windows_credentials(config)
        await config_manager.flush()
    # v1.11 → v2.0：文档转换、当前类型激活及最终保存全部成功。
    if version == "v1.11":
        with closing(sqlite3.connect(config.database_path)) as database:
            database.execute("UPDATE version SET v = ?", ("v2.0",))
            database.commit()
        version = "v2.0"
    # v2.0 → v2.1：清除旧历史存储，清理失败不推进该段版本。
    if version == "v2.0":
        await asyncio.to_thread(_clear_legacy_history, config)
        with closing(sqlite3.connect(config.database_path)) as database:
            database.execute("UPDATE version SET v = ?", ("v2.1",))
            database.commit()
        version = "v2.1"
    # v2.1 → v2.2：专项插件化，激活、载荷接手及最终保存已成功。
    if version == "v2.1":
        with closing(sqlite3.connect(config.database_path)) as database:
            database.execute("UPDATE version SET v = ?", ("v2.2",))
            database.commit()
        version = "v2.2"
    # v2.2 → v2.3：其余专项和游戏插件化，配置及游戏资源已成功激活并保存。
    if version == "v2.2":
        with closing(sqlite3.connect(config.database_path)) as database:
            database.execute("UPDATE version SET v = ?", ("v2.3",))
            database.commit()
        version = "v2.3"
    # v2.3 → v2.4：新集合已通过激活和保存，才提交检查点。
    if version == "v2.3":
        with closing(sqlite3.connect(config.database_path)) as database:
            database.execute("UPDATE version SET v = ?", ("v2.4",))
            database.commit()
        version = "v2.4"
    # v2.4 → v2.5：游戏与托管都已激活并持久化。
    if version == "v2.4":
        with closing(sqlite3.connect(config.database_path)) as database:
            database.execute("UPDATE version SET v = ?", ("v2.5",))
            database.commit()

    await asyncio.to_thread(
        finish_layout, config, config.config_path / MIGRATION_RECORD, maafw_layout
    )
    if m9a_migration is not None and (m9a_migration.changed or m9a_migration.failure):
        await _settle_m9a_migration(config, m9a_migration)
    for result in (m9a_repair, m9a_managed):
        if result is not None and result.needs_notice:
            config.startup_notices.append(result.notice())


async def upgrade_legacy_data(config: AppConfig) -> None:
    """沿用历史分段升级策略，每段成功后提交对应版本检查点。"""

    # 生成主数据库
    if not config.database_path.exists():
        db = sqlite3.connect(config.database_path)
        cur = db.cursor()
        cur.execute("CREATE TABLE version(v text)")
        cur.execute("INSERT INTO version VALUES(?)", ("v1.11",))
        db.commit()
        cur.close()
        db.close()

    # 数据文件版本更新
    db = sqlite3.connect(config.database_path)
    cur = db.cursor()
    cur.execute("SELECT * FROM version WHERE True")
    version = cur.fetchall()

    if version[0][0] != "v1.11":
        logger.info(
            "数据文件版本更新开始",
        )
        if_streaming = False
        # v1.7-->v1.8
        if version[0][0] == "v1.7" or if_streaming:
            logger.info(
                "数据文件版本更新: v1.7-->v1.8",
            )
            if_streaming = True

            if (config.config_path / "QueueConfig").exists():
                for QueueConfig in (config.config_path / "QueueConfig").glob("*.json"):
                    with QueueConfig.open(encoding="utf-8") as f:
                        queue_config = json.load(f)

                    queue_config["QueueSet"]["TimeEnabled"] = queue_config["QueueSet"][
                        "Enabled"
                    ]

                    for i in range(10):
                        queue_config["Queue"][f"Script_{i}"] = queue_config["Queue"][
                            f"Member_{i + 1}"
                        ]
                        queue_config["Time"][f"Enabled_{i}"] = queue_config["Time"][
                            f"TimeEnabled_{i}"
                        ]
                        queue_config["Time"][f"Set_{i}"] = queue_config["Time"][
                            f"TimeSet_{i}"
                        ]

                    with QueueConfig.open("w", encoding="utf-8") as f:
                        json.dump(queue_config, f, ensure_ascii=False, indent=4)

            cur.execute("DELETE FROM version WHERE v = ?", ("v1.7",))
            cur.execute("INSERT INTO version VALUES(?)", ("v1.8",))
            db.commit()
        # v1.8-->v1.9
        if version[0][0] == "v1.8" or if_streaming:
            logger.info(
                "数据文件版本更新: v1.8-->v1.9",
            )
            if_streaming = True

            # 仅历史阶段临时使用旧基类。此时新配置尚无持久化根，不能用
            # 新 commit 代替旧 load 的同步保存，再删除来源或推进检查点。
            from app.models.legacy_config import LegacyCollection, LegacyConfig

            legacy_emulators = LegacyCollection()
            legacy_plans = LegacyCollection()
            legacy_scripts = LegacyCollection()
            legacy_queues = LegacyCollection()
            for node, filename in (
                (legacy_emulators, "EmulatorConfig.json"),
                (legacy_plans, "PlanConfig.json"),
                (legacy_scripts, "ScriptConfig.json"),
                (legacy_queues, "QueueConfig.json"),
            ):
                await node.connect(config.config_path / filename)

            def legacy_uid(path: Path) -> uuid.UUID:
                # 旧目录没有 UUID；使用相对来源身份，阶段中断重试不会重复导入。
                return uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"auto-mas:legacy-v1.8:{path.relative_to(config.config_path).as_posix()}",
                )

            if (config.config_path / "config.json").exists():
                (config.config_path / "config.json").rename(
                    config.config_path / "Config.json"
                )
            # 保留尚待后续阶段转换的旧键；不提前按新字段表加载和裁剪。
            legacy_setting = LegacyConfig()
            await legacy_setting.connect(config.config_path / "Config.json")

            plan_dict = {"固定": "Fixed"}

            if (config.config_path / "MaaPlanConfig").exists():
                for MaaPlanConfig in (config.config_path / "MaaPlanConfig").iterdir():
                    if (
                        MaaPlanConfig.is_dir()
                        and (MaaPlanConfig / "config.json").exists()
                    ):
                        maa_plan_config = json.loads(
                            (MaaPlanConfig / "config.json").read_text(encoding="utf-8")
                        )
                        uid = legacy_uid(MaaPlanConfig)
                        await legacy_plans.put(
                            uid=uid,
                            type_name="MaaPlanConfig",
                            payload=maa_plan_config,
                        )
                        plan_dict[MaaPlanConfig.name] = str(uid)

            # 旧引用校验器会把“禁用”纠正为 '-'；中间文档直接使用该标记。
            script_dict: dict[str, str] = {"禁用": "-"}

            if (config.config_path / "MaaConfig").exists():
                for MaaConfig in (config.config_path / "MaaConfig").iterdir():
                    if MaaConfig.is_dir():
                        maa_config = json.loads(
                            (MaaConfig / "config.json").read_text(encoding="utf-8")
                        )
                        maa_config["Info"] = maa_config["MaaSet"]
                        maa_config["Run"] = maa_config["RunSet"]

                        uid = legacy_uid(MaaConfig)
                        sc = await legacy_scripts.put(
                            uid=uid, type_name="MaaConfig", payload=maa_config
                        )
                        script_dict[MaaConfig.name] = str(uid)

                        if (MaaConfig / "Default/gui.json").exists():
                            (config.data_path / f"{uid}/Default/ConfigFile").mkdir(
                                parents=True, exist_ok=True
                            )
                            shutil.copy(
                                MaaConfig / "Default/gui.json",
                                config.data_path / f"{uid}/Default/ConfigFile/gui.json",
                            )

                        for user in (MaaConfig / "UserData").iterdir():
                            if user.is_dir() and (user / "config.json").exists():
                                user_config = json.loads(
                                    (user / "config.json").read_text(encoding="utf-8")
                                )

                                stage_cfg = user_config.setdefault("Stage", {})
                                plan_name = user_config["Info"]["StageMode"]
                                if (
                                    isinstance(plan_name, str)
                                    and plan_name not in plan_dict
                                ):
                                    # 清理旧目录中断时，计划目录可能已删，但聚合文件已保存。
                                    plan_uid = legacy_uid(
                                        config.config_path / "MaaPlanConfig" / plan_name
                                    )
                                    if plan_uid in legacy_plans:
                                        plan_dict[plan_name] = str(plan_uid)
                                stage_cfg["StageMode"] = plan_dict.get(
                                    plan_name, "Fixed"
                                )
                                user_config["Info"]["Password"] = ""

                                user_uid = legacy_uid(user)
                                users = await sc.get_collection(
                                    "users"
                                    if isinstance(sc, ScriptEntry)
                                    else "UserData"
                                )
                                await users.put(
                                    uid=user_uid,
                                    type_name="MaaUserConfig",
                                    payload=user_config,
                                )

                                if (user / "Routine/gui.json").exists():
                                    (
                                        config.data_path
                                        / f"{uid}/{user_uid}/ConfigFile"
                                    ).mkdir(parents=True, exist_ok=True)
                                    shutil.copy(
                                        user / "Routine/gui.json",
                                        config.data_path
                                        / f"{uid}/{user_uid}/ConfigFile/gui.json",
                                    )
                                if (
                                    user / "Infrastructure/infrastructure.json"
                                ).exists():
                                    (
                                        config.data_path
                                        / f"{uid}/{user_uid}/Infrastructure"
                                    ).mkdir(parents=True, exist_ok=True)
                                    shutil.copy(
                                        user / "Infrastructure/infrastructure.json",
                                        config.data_path
                                        / f"{uid}/{user_uid}/Infrastructure/infrastructure.json",
                                    )

            if (config.config_path / "GeneralConfig").exists():
                for GeneralConfig in (config.config_path / "GeneralConfig").iterdir():
                    if GeneralConfig.is_dir():
                        general_config = json.loads(
                            (GeneralConfig / "config.json").read_text(encoding="utf-8")
                        )
                        general_config["Info"] = {
                            "Name": general_config["Script"]["Name"],
                            "RootPath": general_config["Script"]["RootPath"],
                        }

                        uid = legacy_uid(GeneralConfig)
                        sc = await legacy_scripts.put(
                            uid=uid,
                            type_name="GeneralConfig",
                            payload=general_config,
                        )
                        script_dict[GeneralConfig.name] = str(uid)

                        for user in (GeneralConfig / "SubData").iterdir():
                            if user.is_dir() and (user / "config.json").exists():
                                user_config = json.loads(
                                    (user / "config.json").read_text(encoding="utf-8")
                                )

                                user_uid = legacy_uid(user)
                                users = await sc.get_collection(
                                    "users"
                                    if isinstance(sc, ScriptEntry)
                                    else "UserData"
                                )
                                await users.put(
                                    uid=user_uid,
                                    type_name="GeneralUserConfig",
                                    payload=user_config,
                                )

                                if (user / "ConfigFiles").exists():
                                    (config.data_path / f"{uid}/{user_uid}").mkdir(
                                        parents=True, exist_ok=True
                                    )
                                    shutil.move(
                                        user / "ConfigFiles",
                                        config.data_path
                                        / f"{uid}/{user_uid}/ConfigFile",
                                    )

            if (config.config_path / "QueueConfig").exists():
                for QueueConfig in (config.config_path / "QueueConfig").glob("*.json"):
                    queue_config = json.loads(QueueConfig.read_text(encoding="utf-8"))

                    queue_config["Info"] = queue_config["QueueSet"]
                    uid = legacy_uid(QueueConfig)
                    qc = await legacy_queues.put(
                        uid=uid, type_name="QueueConfig", payload=queue_config
                    )

                    times = await qc.get_collection("TimeSet")
                    items = await qc.get_collection("QueueItem")
                    for i in range(10):
                        script_name = queue_config["Queue"][f"Script_{i}"]
                        if (
                            isinstance(script_name, str)
                            and script_name not in script_dict
                        ):
                            for folder in ("GeneralConfig", "MaaConfig"):
                                script_uid = legacy_uid(
                                    config.config_path / folder / script_name
                                )
                                if script_uid in legacy_scripts:
                                    script_dict[script_name] = str(script_uid)
                                    break
                        await times.put(
                            uid=legacy_uid(QueueConfig / f"TimeSet/{i}"),
                            type_name="TimeSet",
                            payload={
                                "Info": {
                                    "Enabled": queue_config["Time"][f"Enabled_{i}"],
                                    "Time": queue_config["Time"][f"Set_{i}"],
                                }
                            },
                        )
                        await items.put(
                            uid=legacy_uid(QueueConfig / f"QueueItem/{i}"),
                            type_name="QueueItem",
                            payload={
                                "Info": {"ScriptId": script_dict.get(script_name, "-")}
                            },
                        )

            # 旧保存链已逐笔写入聚合 JSON；最终再次等待全部文件落盘，
            # 才允许清理来源并推进版本。后续 YAML 失败可从这些 JSON 继续。
            for node in (
                legacy_emulators,
                legacy_plans,
                legacy_scripts,
                legacy_queues,
            ):
                await node.save()

            if (config.config_path / "QueueConfig").exists():
                shutil.rmtree(config.config_path / "QueueConfig")
            if (config.config_path / "MaaPlanConfig").exists():
                shutil.rmtree(config.config_path / "MaaPlanConfig")
            if (config.config_path / "MaaConfig").exists():
                shutil.rmtree(config.config_path / "MaaConfig")
            if (config.config_path / "GeneralConfig").exists():
                shutil.rmtree(config.config_path / "GeneralConfig")
            if (config.data_path / "gameid.txt").exists():
                (config.data_path / "gameid.txt").unlink()
            if (config.data_path / "key").exists():
                shutil.rmtree(config.data_path / "key")

            cur.execute("DELETE FROM version WHERE v = ?", ("v1.8",))
            cur.execute("INSERT INTO version VALUES(?)", ("v1.9",))
            db.commit()
        # v1.9-->v1.10
        if version[0][0] == "v1.9" or if_streaming:
            logger.info(
                "数据文件版本更新: v1.9-->v1.10",
            )
            if_streaming = True

            if (config.config_path / "Config.json").exists():
                data = json.loads(
                    (config.config_path / "Config.json").read_text(encoding="utf-8")
                )
                function = data.setdefault("Function", {})
                function["IfBlockAd"] = function.get(
                    "IfBlockAd", function.get("IfSkipMumuSplashAds", False)
                )
                (config.config_path / "Config.json").write_text(
                    json.dumps(data, ensure_ascii=False, indent=4), encoding="utf-8"
                )

            cur.execute("DELETE FROM version WHERE v = ?", ("v1.9",))
            cur.execute("INSERT INTO version VALUES(?)", ("v1.10",))
            db.commit()
        # v1.10-->v1.11
        if version[0][0] == "v1.10" or if_streaming:
            logger.info(
                "数据文件版本更新: v1.10-->v1.11",
            )
            if_streaming = True

            cur.execute("DELETE FROM version WHERE v = ?", ("v1.10",))
            cur.execute("INSERT INTO version VALUES(?)", ("v1.11",))
            db.commit()

        logger.success("数据文件版本更新完成")

    cur.close()
    db.close()


async def migrate_execution_sessions(config: AppConfig) -> None:
    """切换到逐项派发时调用。旧调度仍读取队列设置期间不能提前消费迁移。"""
    from app.core import Plugin
    from app.models.config import QueueItem
    from app.models.script_access import entry_name
    from app.models.task import TaskMode

    def requires_main(entry: object) -> bool:
        decl = Plugin.script_decl(entry)
        return decl is not None and (
            decl.execution_session_check is None
            or TaskMode.AUTO_PROXY not in decl.supported_modes
        )

    group = config.setting.DesktopSession
    if group.QueueSessionsMigrated and not group.Targets:
        return
    changed: set[str] = set()
    pending: list[str] = []
    async with config_manager.transaction():
        if not group.QueueSessionsMigrated:
            for queue in config.QueueConfig.values():
                desktop = queue.Info.ExecutionSession == "desktop"
                for item in queue.QueueItem.values():
                    script = config.ScriptConfig.get(item.Info.ScriptId)
                    target = "child_session" if desktop else "main"
                    if desktop and requires_main(script):
                        changed.add(entry_name(script))
                        target = "main"
                    await item.update(
                        QueueItem.model_validate(
                            {"Info": {"ExecutionSession": target}}
                        ),
                        check_visibility=False,
                    )
        for uid in group.Targets:
            entry = config.ScriptConfig.get(uid)
            if requires_main(entry):
                changed.add(entry_name(entry))
            elif isinstance(entry, ScriptEntry):
                await entry.update(
                    type(entry).model_validate(
                        {"execution_session": {"target": "child_session"}}
                    ),
                    check_visibility=False,
                )
            else:
                # 缺包档案保留原始 UID，重试时不再覆盖用户后来新增的队列项。
                pending.append(uid)
    # 先落盘新位置，再消耗旧清单，异常中断时可安全重试。
    await config_manager.flush()
    await config.setting.update(
        GlobalConfig.model_validate(
            {
                "DesktopSession": {
                    "Targets": pending,
                    "QueueSessionsMigrated": True,
                }
            }
        ),
        check_visibility=False,
    )
    if changed:
        config.startup_notices.append(
            {
                "level": "warning",
                "title": "部分托管已改为在主桌面运行",
                "lines": [
                    "以下托管暂不支持桌面分身，单独启动和队列执行都将使用主桌面。",
                    *sorted(changed),
                ],
            }
        )


async def _absorb_legacy_execution_session(config: AppConfig) -> None:
    """把托管旧的「执行会话=桌面分身」并入单独启动清单，只做一次。

    只写单独启动清单 Targets，不动一并启动清单 StartOnOpen：后者只承接
    Electron 本地旧的卡片勾选，由前端迁移。托管上的字段原样保留、不写回，降级后旧版本照旧按字段路由。
    """
    group = config.setting.DesktopSession
    if group.LegacyMigrated:
        return
    found: list[str] = []
    for uid, script in config.ScriptConfig.items():
        run = getattr(script, "Run", None)
        if getattr(run, "ExecutionSession", "main") == "desktop":
            found.append(str(uid))
    limit = DESKTOP_SESSION_TARGET_LIMIT
    targets = list(dict.fromkeys([*group.Targets, *found]))
    if len(targets) > limit:
        logger.warning(
            f"桌面分身清单超过 {limit} 条，以下托管未并入: {targets[limit:]}"
        )
        targets = targets[:limit]
    if found:
        logger.info(f"已把 {len(found)} 个托管的执行会话设置并入桌面分身清单")
    await config.setting.update(
        GlobalConfig.model_validate(
            {"DesktopSession": {"Targets": targets, "LegacyMigrated": True}}
        ),
        check_visibility=False,
    )


async def _settle_m9a_migration(config: AppConfig, report: Any) -> None:
    """旧 M9A 配置迁完之后把结果攒成系统通知。

    旧 M9A 池（``data/<sid>/M9ABackups/``）不再被列出也不支持恢复，目录原地保留；按新格式
    归档由 M9A 插件在首次运行前做。
    """

    lines = list(report.summary_lines())
    if report.failure:
        lines.insert(
            0,
            "旧 M9A 配置迁移失败，既有托管的任务队列与周期记录可能已被重置；"
            f"迁移前的原文件已备份为 {report.backup_path.name if report.backup_path else '（备份也失败）'}，"
            f"原因：{report.failure}",
        )
    # 失败行已经带了备份文件名（或「备份也失败」），不再重复一遍
    if report.backup_path is not None and not report.failure:
        lines.append(f"迁移前的配置已备份为 {report.backup_path.name}")
    config.startup_notices.append(
        {
            "level": "warning" if report.needs_attention else "info",
            "title": (
                "M9A 托管迁移失败" if report.failure else "M9A 托管已并入 MFW 引擎"
            ),
            "lines": lines,
        }
    )


# ── 配置文档转换与迁移记录 ──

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


def migrate_game_parent_bindings(config_path: Path) -> None:
    """激活前一次性转换旧账号隐式继承，沿现有迁移记录恢复中断换入。"""
    record_path = config_path / MIGRATION_RECORD
    record = _utils_io.read_dict_file(record_path)
    if record and record.get("version") != 2:
        raise ValueError("配置迁移记录版本无效")
    record.setdefault("version", 2)
    steps = record.setdefault("steps", {})
    progress = steps.get("game_parent_binding", {})
    if progress.get("state") == "complete":
        return
    path = config_path / "scripts.yaml"
    if progress.get("state") == "prepared":
        digest = _digest(path)
        if digest == progress["target_sha256"]:
            steps["game_parent_binding"] = {**progress, "state": "complete"}
            _utils_io.write_file(record_path, record)
            return
        if digest != progress["source_sha256"]:
            raise ValueError("游戏继承迁移期间托管配置已变化，保留文件待核对")
    changed = False
    document = _utils_io.read_dict_file(path, allow_empty=True)
    games = _utils_io.read_dict_file(config_path / "games.yaml", allow_empty=True)
    available_games = {str(item["uid"]) for item in games.get("order", [])}
    for item in document.get("order", []):
        script = document["data"][str(item["uid"])]
        selected = str(script.get("game", {}).get("game_id", "-")) in available_games
        if not selected:
            continue
        accounts = script.get("users", script.get("UserData", {}))
        for account_index in accounts.get("order", []):
            account = accounts["data"][str(account_index["uid"])]
            binding = account.setdefault("game", {})
            if (
                item["type"] == "MaaEndConfig"
                and script.get("Game", {}).get("ControllerType") == "Win32-Front"
                and not _endfield_cn_account(account)
            ):
                continue
            if binding.get("game_id", "-") == "-":
                binding["game_id"] = "@parent"
                changed = True
    if changed:
        source_digest = _digest(path)
        backup = config_path / "legacy-json" / "game-parent-binding" / path.name
        backup.parent.mkdir(parents=True, exist_ok=True)
        if backup.exists():
            if _digest(backup) != source_digest:
                raise ValueError("游戏继承迁移原件备份冲突，未覆盖托管配置")
        else:
            shutil.copy2(path, backup)
        temporary = path.with_name(path.name + ".game-parent.tmp")
        _utils_io.write_file(temporary, document, format=".yaml")
        if _utils_io.read_dict_file(temporary, format=".yaml") != document:
            raise ValueError("游戏继承迁移文件校验失败")
        progress = {
            "state": "prepared",
            "source_sha256": source_digest,
            "target_sha256": _digest(temporary),
        }
        steps["game_parent_binding"] = progress
        _utils_io.write_file(record_path, record)
        temporary.replace(path)
    steps["game_parent_binding"] = {**progress, "state": "complete"}
    _utils_io.write_file(record_path, record)


@dataclass(frozen=True)
class LegacyToolSettings:
    kind: str
    group: str
    values: dict[str, Any] = dataclass_field(repr=False)


def legacy_tool_settings(
    root: Path, *, backup_dir: Path | None = None
) -> dict[str, LegacyToolSettings]:
    """只接手有实际设置的工具。beta.1 可能已有更早的 pre-upgrade 备份。"""
    backup_dir = backup_dir or root.parent / "backup/migrations"
    source = root / "setting.yaml"
    relative = Path("legacy-json/v2.2-tools/setting.yaml")
    backup = backup_dir / relative
    if (root / relative).is_file():
        source = root / relative
    if backup.exists():
        source = backup
    if not source.is_file() or is_blank_file(source):
        return {}
    settings = io.read_dict_file(source)
    replay = settings.get("Replay", {})
    display = settings.get("Display", {})
    tools = {}
    enabled = replay.get("Enabled", False)
    port = replay.get("Port", 4455)
    password = replay.get("Password", "")
    if enabled or port != 4455 or password:
        tools["obs_replay"] = LegacyToolSettings(
            "ObsReplayTool",
            "replay",
            {
                "enabled": enabled,
                "port": port,
                "password": normalize_stored_secret(password),
            },
        )
    attach = display.get("IfEnableVirtualDisplay", False)
    low_refresh = display.get("VirtualDisplayMode") == "1920x1080@30"
    if attach or low_refresh:
        tools["virtual_display"] = LegacyToolSettings(
            "VirtualDisplayTool",
            "display",
            {
                "auto_attach": attach,
                "refresh": "30 Hz" if low_refresh else "60 Hz",
            },
        )
    if tools and source != backup:
        backup.parent.mkdir(parents=True, exist_ok=True)
        io.atomic_write(backup, source.read_bytes())
    return tools


def migrate_tool_settings(root: Path, tools: dict[str, LegacyToolSettings]) -> None:
    """在工具和托管激活前填入缺失值，保留已有条目、显式关闭和重试时的身份。"""
    path = root / "plugin_tools.yaml"
    document = io.read_dict_file(path, allow_empty=True) if path.exists() else {}
    entries = {kind: body for _, kind, body in _entries(document)}
    for tool in tools.values():
        if tool.kind not in entries:
            uid = str(uuid.uuid4())
            document.setdefault("order", []).append({"uid": uid, "type": tool.kind})
            entries[tool.kind] = document.setdefault("data", {})[uid] = {}
        group = entries[tool.kind].setdefault(tool.group, {})
        for field, value in tool.values.items():
            group.setdefault(field, value)
    io.write_file(path, document)

    replay = tools.get("obs_replay")
    scripts_path = root / "scripts.yaml"
    if not replay or not replay.values["enabled"] or not scripts_path.is_file():
        return
    scripts = io.read_dict_file(scripts_path, allow_empty=True)
    changed = False
    replay_scripts = {
        "MaaConfig",
        "SrcConfig",
        "WhimboxConfig",
        "BetterGIConfig",
        "OkwwConfig",
        "OkNteConfig",
        "BAAHConfig",
        "ZzzOdConfig",
        "SRAConfig",
        "M7AConfig",
    }
    for _, kind, script in _entries(scripts):
        if kind not in replay_scripts:
            continue
        # 插件激活时才会迁移旧 Run 分组，不能用全局默认值覆盖显式关闭。
        if "failure_replay_enabled" in script.get("Run", {}):
            continue
        run = script.setdefault("run", {})
        if "failure_replay_enabled" not in run:
            run["failure_replay_enabled"] = True
            changed = True
    if changed:
        io.write_file(scripts_path, scripts)


def migrate_account_webhooks(
    config_path: Path, *, backup_dir: Path | None = None
) -> None:
    """仅移除旧账号上遮蔽专项 Webhook 的空基类集合。"""
    backup_dir = backup_dir or config_path.parent / "backup/migrations"
    path = config_path / "scripts.yaml"
    if not path.is_file() or is_blank_file(path):
        return
    document = _utils_io.read_dict_file(path)
    changed = False
    for _, kind, script in _entries(document):
        if kind not in {
            "MaaConfig",
            "SrcConfig",
            "WhimboxConfig",
            "BetterGIConfig",
            "OkwwConfig",
            "OkNteConfig",
            "BAAHConfig",
            "ZzzOdConfig",
        }:
            continue
        for _, _, account in _entries(_users(script)):
            old = account.get("Notify_CustomWebhooks")
            if not old or old == {"order": [], "data": {}}:
                continue
            if account.get("custom_webhooks") in ({}, {"order": [], "data": {}}):
                del account["custom_webhooks"]
                changed = True
    if changed:
        backup = backup_dir / "legacy-json" / "v2.3-webhooks" / path.name
        if not backup.exists():
            _utils_io.atomic_write(backup, path.read_bytes())
        _utils_io.write_file(path, document)


def _read_collection(path: Path) -> dict[str, Any]:
    if not path.is_file() or is_blank_file(path):
        return {}
    return _utils_io.read_dict_file(path, allow_empty=True)


def _prepare_active_documents(
    config_path: Path, *, backup_dir: Path, check_general: bool
) -> tuple[list[str], bool]:
    """共用退役检查所需的活动文档，首次接手前留存原件，普通启动不额外读取。"""
    scripts = _read_collection(config_path / "scripts.yaml")
    plans = _read_collection(config_path / "plans.yaml")
    # 这里只保留原件。已采用插件框架的存档由启动时的统一检查汇总缺包和停用项。
    if check_general:
        backup_legacy_general_documents(
            config_path, backup_dir=backup_dir, active_yaml=(scripts, plans)
        )
    retire_baah_plans(config_path, backup_dir=backup_dir, document=plans)
    retired_hsr = retire_legacy_hsr_configs(
        config_path, backup_dir=backup_dir, scripts=scripts
    )
    return retired_hsr, any(
        kind == "UniversalPlanConfig" for _, kind, _ in _entries(plans)
    )


def retire_general_plans(
    config_path: Path,
    *,
    registered_plan_types: Collection[str],
    data_path: Path,
    backup_dir: Path,
    legacy_json: bool = False,
) -> None:
    """一次性拆分旧周计划。先复制文件，再提交账号，最后移除旧索引，重试不覆盖已保存的配置。"""
    from app.models.config.script import restore_staged_script_data

    plan_path = config_path / ("PlanConfig.json" if legacy_json else "plans.yaml")
    plans = _read_collection(plan_path)
    retired = {
        uid: body
        for uid, kind, body in _entries(plans)
        if kind == "UniversalPlanConfig"
    }
    if not retired:
        return
    # 旧开发包仍注册计划类型，激活账号时会丢弃 weekly。保留原档等待配套插件。
    if "UniversalPlanConfig" in registered_plan_types:
        raise RuntimeError("当前通用脚本插件仍使用计划表，请更新插件后重试周轮换迁移")

    scripts_path = config_path / (
        "ScriptConfig.json" if legacy_json else "scripts.yaml"
    )
    scripts = _read_collection(scripts_path)
    for path in (plan_path, scripts_path):
        target = backup_dir / "legacy-general-plugin" / path.name
        if path.is_file() and not target.exists():
            _utils_io.atomic_write(target, path.read_bytes())

    changed = False
    for sid, kind, script in _entries(scripts):
        if kind != "GeneralConfig":
            continue
        # 退役早于托管集合激活。上次删除若在索引提交前中断，原计划仍在暂存目录。
        restore_staged_script_data(data_path, UUID(sid))
        for uid, _, account in _entries(_users(script)):
            info = account.get("info", account.get("Info", {}))
            pid = info.pop("plan_id", info.pop("PlanMode", None))
            if pid in (None, "-", "Fixed"):
                continue
            changed = True
            body = retired.get(str(pid), {})
            plan = body.get("info", body.get("Info", {}))
            if (
                plan.get("mode", plan.get("Mode", "Weekly")) != "Weekly"
                or plan.get("script_id", plan.get("ScriptId")) != sid
            ):
                continue
            root = data_path / str(UUID(sid))
            source = root / "Plans" / str(UUID(str(pid)))
            weekly = root / str(UUID(uid)) / "Weekly"
            for day in (
                "Monday",
                "Tuesday",
                "Wednesday",
                "Thursday",
                "Friday",
                "Saturday",
                "Sunday",
            ):
                original = source / day / "ConfigFile"
                destination = weekly / day / "ConfigFile"
                if not original.is_dir() or destination.exists():
                    continue
                destination.parent.mkdir(parents=True, exist_ok=True)
                with TemporaryDirectory(dir=destination.parent) as temp:
                    staged = Path(temp) / "ConfigFile"
                    shutil.copytree(original, staged)
                    staged.rename(destination)
            account["weekly"] = {
                "enabled": True,
                "reset_hour": plan.get("reset_hour", plan.get("ResetHour", 4)),
                "reset_minute": plan.get("reset_minute", plan.get("ResetMinute", 0)),
            }
    if changed:
        _utils_io.write_file(scripts_path, scripts)
    order = "order" if "order" in plans else "instances"
    plans[order] = [item for item in plans[order] if str(item["uid"]) not in retired]
    for pid in retired:
        plans.get("data", plans).pop(pid)
    _utils_io.write_file(plan_path, plans)


def retire_baah_plans(
    config_path: Path,
    *,
    backup_dir: Path | None = None,
    document: dict[str, Any] | None = None,
) -> None:
    """归档并移除已停用的 MAS 计划，不接触 BAAH 原生配置。"""
    backup_dir = backup_dir or config_path.parent / "backup/migrations"
    path = config_path / "plans.yaml"
    if document is None:
        document = _read_collection(path)
    order = document.get("order", [])
    retired = {item["uid"] for item in order if item["type"] == "BAAHPlanConfig"}
    if not retired:
        return

    # 先保留完整原文件；备份失败就不改有效配置，重试也不覆盖已有备份。
    original = path.read_bytes()
    backup = backup_dir / "retired-baah-plans" / hashlib.sha256(original).hexdigest()
    target = backup / path.name
    if not target.exists():
        _utils_io.atomic_write(target, original)
    document["order"] = [item for item in order if item["uid"] not in retired]
    for uid in retired:
        document["data"].pop(uid, None)
    _utils_io.write_file(path, document)


def retire_legacy_hsr_configs(
    config_path: Path,
    *,
    backup_dir: Path | None = None,
    scripts: dict[str, Any] | None = None,
) -> list[str]:
    """归档并移除已退役的旧统一星铁托管及其队列引用。

    返回值是被移除或清理引用的托管名称；没有可移除项且无残留引用时返回空列表，
    不改写任何文件。原 ``scripts.yaml`` / ``queues.yaml`` 按字节归档到
    ``backup/migrations/retired-hsr-configs/<sha256>/``，备份失败时不修改活动配置。
    """
    backup_dir = backup_dir or config_path.parent / "backup/migrations"
    scripts_path = config_path / "scripts.yaml"
    queues_path = config_path / "queues.yaml"
    setting_path = config_path / "setting.yaml"
    if scripts is None:
        scripts = _read_collection(scripts_path)
    active = {str(item["uid"]) for item in scripts.get("order", [])}
    retired = {
        str(item["uid"]): scripts.get("data", {}).get(str(item["uid"]), {})
        for item in scripts.get("order", [])
        if item.get("type") == "HSRConfig"
    }
    # 历史 JSON 只用于补齐已不在活动配置里的旧 UID 的残留引用；
    # 已转换为 SRAConfig/M7AConfig 的同一 UID 仍在使用，不能按历史快照移除。
    bodies: dict[str, Any] = dict(retired)
    legacy_json = config_path / "legacy-json" / "ScriptConfig.json"
    if not legacy_json.is_file():
        legacy_json = backup_dir / "legacy-json/ScriptConfig.json"
    if legacy_json.is_file() and not is_blank_file(legacy_json):
        legacy = _utils_io.read_dict_file(legacy_json, allow_empty=True)
        for item in legacy.get("instances", []):
            if item.get("type") != "HSRConfig":
                continue
            uid = str(item["uid"])
            if uid in active:
                continue
            bodies.setdefault(uid, legacy.get(uid, {}))
    cleanup_ids = set(bodies)
    if not cleanup_ids:
        return []

    queues_update: dict[str, Any] | None = None
    if queues_path.is_file() and not is_blank_file(queues_path):
        queues = _utils_io.read_dict_file(queues_path, allow_empty=True)
        changed = False
        for _, _, queue in _entries(queues):
            items = queue.get("QueueItem")
            if not isinstance(items, dict):
                continue
            kept = []
            queue_changed = False
            for ref in items.get("order", []):
                uid = str(ref.get("uid"))
                body = items.get("data", {}).get(uid, {})
                script_id = str((body.get("Info") or {}).get("ScriptId", "-"))
                if script_id in cleanup_ids:
                    items.get("data", {}).pop(uid, None)
                    queue_changed = True
                    continue
                kept.append(ref)
            if queue_changed:
                items["order"] = kept
                changed = True
        if changed:
            queues_update = queues

    setting_update: dict[str, Any] | None = None
    if setting_path.is_file() and not is_blank_file(setting_path):
        setting = _utils_io.read_dict_file(setting_path, allow_empty=True)
        desktop = setting.get("DesktopSession")
        changed = False
        if isinstance(desktop, dict):
            for key in ("StartOnOpen", "Targets"):
                values = desktop.get(key)
                if isinstance(values, list):
                    kept = [v for v in values if str(v) not in cleanup_ids]
                    if kept != values:
                        desktop[key] = kept
                        changed = True
        if changed:
            setting_update = setting

    if not retired and queues_update is None and setting_update is None:
        return []

    original_scripts = (
        scripts_path.read_bytes()
        if scripts_path.is_file() and not is_blank_file(scripts_path)
        else None
    )
    original_queues = (
        queues_path.read_bytes()
        if queues_path.is_file() and not is_blank_file(queues_path)
        else None
    )
    digest = hashlib.sha256()
    digest.update(original_scripts or b"")
    digest.update(b"\0")
    digest.update(original_queues or b"")
    backup_dir = backup_dir / "retired-hsr-configs" / digest.hexdigest()

    def archive_if_needed(path: Path, data: bytes | None) -> None:
        if data is None:
            return
        target = backup_dir / path.name
        if not target.exists():
            _utils_io.atomic_write(target, data)

    archive_if_needed(scripts_path, original_scripts)
    archive_if_needed(queues_path, original_queues)

    # 先清引用、最后移除托管，中断后重启仍能凭 scripts.yaml 里的旧类型继续清理。
    if queues_update is not None:
        _utils_io.write_file(queues_path, queues_update)
    if setting_update is not None:
        _utils_io.write_file(setting_path, setting_update)
    if retired:
        scripts["order"] = [
            item
            for item in scripts.get("order", [])
            if str(item.get("uid")) not in retired
        ]
        for uid in retired:
            scripts.get("data", {}).pop(uid, None)
        _utils_io.write_file(scripts_path, scripts)

    return [
        str((body.get("Info") or {}).get("Name") or uid) for uid, body in bodies.items()
    ]


def convert_legacy(
    document: dict[str, Any],
    node: ConfigEntry | ConfigCollection,
    *,
    entry_migrations: LegacyEntryMigrations | None = None,
    script_collection: bool = False,
) -> dict[str, Any]:
    """转换旧分组和 instances/SubConfigsInfo，不推断或重建成员身份。"""
    if not isinstance(document, dict):
        raise ValueError("旧配置必须为映射")
    if isinstance(node, ConfigCollection):
        instances = document.get("instances", [])
        if not isinstance(instances, list):
            raise ValueError("旧集合索引无效")
        order = []
        data = {}
        for item in instances:
            # 旧 JSON 会由升级管道完整归档；不再导入重复的 BAAH 计划。
            if item["type"] == "BAAHPlanConfig":
                continue
            # 旧统一星铁托管已退役，升级时直接丢弃，旧文件留在归档中。
            if script_collection and item["type"] == "HSRConfig":
                continue
            uid = str(UUID(item["uid"]))
            if uid in data or not isinstance(document.get(uid), dict):
                raise ValueError("旧集合成员缺失或身份重复")
            entry_type = node.entry_types.get(item["type"])
            if entry_type is None:
                raise ValueError(f"尚未迁移的配置类型：{item['type']}")
            order.append({"uid": uid, "type": item["type"]})
            data[uid] = convert_legacy(
                document[uid], entry_type.build(), entry_migrations=entry_migrations
            )
        return {"order": order, "data": data}

    from app.models.config.plan import PlanDaysConfig

    if isinstance(node, PlanDaysConfig):
        # 历史 JSON 的 Days 容器仅在一次性升级展开；运行期直接使用配置分组。
        document = dict(document)
        days = document.pop("Days", None)
        if isinstance(days, dict):
            for day, value in days.items():
                group = node.day_group_of(str(day))
                if group is not None:
                    document[group] = value

    normalize = getattr(type(node), "normalize_payload", None)
    source = migrate_legacy_fields(
        type(node), normalize(document) if normalize else document
    )
    migrate = entry_migrations.get(type(node)) if entry_migrations else None
    if migrate is not None:
        migrate(source)
    groups = {}
    # 只在一次性升级中解释旧日期/钟点；运行时无时区输入统一按 UTC 解释。
    legacy_naive: list[tuple[str, str, datetime, bool]] = []
    for group_name in node._cfg_group_fields:
        if group_name == "ui":
            continue
        group = node.__dict__[group_name]
        old_group = source.get(group_name, {})
        if not isinstance(old_group, dict):
            raise ValueError(f"配置分组无效：{group_name}")
        values = {}
        for name, field in type(group).model_fields.items():
            if is_reactive_model_field(field):
                continue
            found = name in old_group
            value = old_group.get(name)
            if found:
                if field.annotation is datetime or datetime in get_args(
                    field.annotation
                ):
                    if value is None or value == "":
                        if type(None) in get_args(field.annotation):
                            values[name] = None
                            continue
                    try:
                        if isinstance(value, datetime):
                            parsed = value
                        elif isinstance(value, date):
                            parsed = datetime.combine(value, time.min)
                        elif isinstance(value, str):
                            try:
                                parsed = datetime.fromisoformat(value)
                            except ValueError:
                                if (type(node).__name__, group_name, name) == (
                                    "MaaUserConfig",
                                    "Data",
                                    "GreenTicketStoreMonth",
                                ):
                                    month = datetime.strptime(value, "%Y-%m")
                                    if (month.year, month.month) == (2000, 1):
                                        values[name] = None
                                        continue
                                    # 旧数据只有月份，以月中代表时刻保留所属月，并非实际完成时间。
                                    parsed = month.replace(day=15, hour=12, tzinfo=UTC4)
                                else:
                                    # 旧协议仅这两个字段保存纯时分；迁移不依赖可变的 UI 提示。
                                    if (type(node).__name__, group_name, name) in {
                                        ("TimeSet", "Info", "Time"),
                                        ("QueueItem", "Schedule", "Time"),
                                    }:
                                        # 旧校验允许未补零，迁移沿用其解析范围。
                                        parsed = datetime.combine(
                                            date(2000, 1, 1),
                                            datetime.strptime(value, "%H:%M").time(),
                                        )
                                    else:
                                        # 旧完整日期时间也使用 strptime，合法值未必补零。
                                        for date_format in (
                                            "%Y-%m-%d %H:%M:%S",
                                            "%Y-%m-%d %H:%M",
                                            "%Y-%m-%d",
                                        ):
                                            try:
                                                parsed = datetime.strptime(
                                                    value, date_format
                                                )
                                            except ValueError:
                                                continue
                                            break
                                        else:
                                            raise
                        else:
                            raise TypeError("旧日期时间必须为字符串或日期对象")
                        if parsed.utcoffset() is None:
                            full_datetime = isinstance(value, datetime) or (
                                isinstance(value, str)
                                and ("T" in value or " " in value)
                            )
                            legacy_naive.append(
                                (group_name, name, parsed, full_datetime)
                            )
                        value = parsed
                    except (TypeError, ValueError):
                        raise ValueError(
                            f"旧日期时间无效：{type(node).__name__}.{group_name}.{name}"
                        ) from None
                if (
                    is_encrypted_model_field(field)
                    and isinstance(value, str)
                    and looks_like_dpapi_blob(value)
                ):
                    value = "DPAPI:" + value
                values[name] = value
        groups[group_name] = values
    try:
        # Persist serialization preserves ciphertext and excludes reactive fields.
        converted = type(node).model_validate(groups)
        # 全部业务字段已完成冷态校验及绑定，动态预设可读取原服务器设置。
        for group_name, name, parsed, full_datetime in legacy_naive:
            group = converted.__dict__[group_name]
            markers = type(group).model_fields[name].metadata
            # 完整本地时间采用该历史日期的系统偏移；旧纯日期/钟点保留其显示口径。
            value = (
                parsed.astimezone()
                if full_datetime
                and any(
                    isinstance(marker, TzMarker) and marker.tz is local_timezone
                    for marker in markers
                )
                else parsed.replace(tzinfo=group._read_zone(name))
            )
            setattr(
                group,
                name,
                value.astimezone(timezone.utc),
            )
        result = converted.model_dump(context=ExportContext(audience="persist"))
    except Exception:
        raise ValueError(f"配置字段转换失败：{type(node).__name__}") from None
    subconfigs = source.get("SubConfigsInfo", {})
    if not isinstance(subconfigs, dict):
        raise ValueError("嵌套配置无效")
    subconfigs = migrate_legacy_collections(type(node), subconfigs)
    for name in node._cfg_collection_fields:
        result[name] = convert_legacy(
            subconfigs.get(name, {}),
            getattr(node, name),
            entry_migrations=entry_migrations,
        )
    return result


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


def upgrade_json_configs(
    config_path: Path,
    nodes: dict[str, ConfigEntry | ConfigCollection],
    *,
    prepared_documents: dict[str, dict[str, Any]] | None = None,
    entry_migrations: LegacyEntryMigrations | None = None,
) -> None:
    """逐文件完成 JSON→YAML 转换；调用方须在激活及保存成功后提交 v2.0。"""
    config_path.mkdir(parents=True, exist_ok=True)
    record_path = config_path / MIGRATION_RECORD
    record = _utils_io.read_dict_file(record_path)
    if record and record.get("version") != 2:
        raise ValueError("配置迁移记录版本无效")
    record.setdefault("version", 2)
    if record.get("complete") and all(
        record.get("files", {}).get(old, {}).get("state") == "complete"
        and (config_path / old).is_file()
        for old, _new, _key in CONFIG_FILES
    ):
        # 调用方只在旧数据库版本进入迁移；整套 JSON 再现时以当前旧版配置为准。
        # 先检查来源并登记重迁，逐文件准备好替代结果后再覆盖，不生成 YAML 备份。
        for old, _new, _key in CONFIG_FILES:
            source = config_path / old
            if not is_blank_file(source):
                _utils_io.read_dict_file(source)
        record = {"version": 2, "files": {}, "reset_targets": True}
        _utils_io.write_file(record_path, record)
    files = record.setdefault("files", {})
    backup_dir = config_path / "legacy-json"
    backup_dir.mkdir(exist_ok=True)
    prepared_documents = prepared_documents or {}

    tools_source = config_path / "ToolsConfig.json"
    if not tools_source.exists() and files.get("ToolsConfig.json"):
        # 工具文件已归档但账号文件尚未写入时，重试仍须读取原嵌套账号。
        tools_source = backup_dir / "ToolsConfig.json"
    embedded_accounts: dict[str, Any] = {}
    if tools_source.exists():
        # 空白工具配置没有内嵌账号可读，不判损坏。
        tools = (
            {}
            if is_blank_file(tools_source)
            else _utils_io.read_dict_file(tools_source)
        )
        embedded_accounts = tools.get("SubConfigsInfo", {}).get("GameSign_Accounts", {})

    for old_name, new_name, key in CONFIG_FILES:
        source = config_path / old_name
        target = config_path / new_name
        archived = backup_dir / old_name
        progress = files.get(old_name)
        reset_target = record.get("reset_targets") and (
            not progress or (progress["state"] == "prepared" and source.is_file())
        )
        if reset_target:
            if not source.is_file():
                raise ValueError(f"重新迁移的原配置缺失：{old_name}")
            if progress and _digest(source) != progress["source_sha256"]:
                raise ValueError(f"迁移期间原配置发生变化：{old_name}")
        elif progress:
            if (
                progress["state"] == "complete"
                and target.exists()
                and not source.exists()
            ):
                # 已归档的文件不再导入；保留迁移后正常校正或用户修改的 YAML。
                _utils_io.read_dict_file(target)
                continue
            if target.exists() and _digest(target) == progress["target_sha256"]:
                if source.exists():
                    if _digest(source) != progress["source_sha256"]:
                        raise ValueError(f"迁移期间原配置发生变化：{old_name}")
                    if not archived.exists():
                        source.replace(archived)
                    elif _digest(archived) == _digest(source):
                        source.unlink()
                    else:
                        raise ValueError(f"旧配置归档冲突：{old_name}")
                progress["state"] = "complete"
                _utils_io.write_file(record_path, record)
                continue
            if target.exists():
                raise ValueError(f"迁移目标发生变化，已保留现有文件：{new_name}")
            if progress["state"] == "complete":
                raise ValueError(f"已迁移文件缺失：{new_name}")
        elif target.exists():
            raise ValueError(f"存在未登记的目标配置，未覆盖：{new_name}")

        node = nodes[key]
        if key in prepared_documents:
            payload = prepared_documents[key]
        elif source.exists() and not is_blank_file(source):
            payload = convert_legacy(
                _utils_io.read_dict_file(source),
                node,
                entry_migrations=entry_migrations,
                script_collection=key == "ScriptConfig",
            )
        elif key == "GameSignAccounts" and embedded_accounts:
            # 空白的账号文件没有可迁数据，优先沿用 ToolsConfig 内嵌账号。
            payload = convert_legacy(
                embedded_accounts, node, entry_migrations=entry_migrations
            )
        else:
            # 空白遗留文件按默认配置生成目标，源文件仍照常记录摘要并归档。
            payload = node.model_dump(context=ExportContext(audience="persist"))
        temporary = target.with_name(target.name + ".migration.tmp")
        _utils_io.write_file(temporary, payload, format=".yaml")
        if _utils_io.read_dict_file(temporary, format=".yaml") != payload:
            raise ValueError(f"迁移文件校验失败：{new_name}")
        files[old_name] = {
            "target": new_name,
            "source_sha256": _digest(source) if source.exists() else None,
            "target_sha256": _digest(temporary),
            "state": "prepared",
        }
        _utils_io.write_file(record_path, record)
        if reset_target:
            archived.unlink(missing_ok=True)
        temporary.replace(target)
        if source.exists():
            if archived.exists() and _digest(archived) != _digest(source):
                raise ValueError(f"旧配置归档冲突：{old_name}")
            if not archived.exists():
                source.replace(archived)
            else:
                source.unlink()
        files[old_name]["state"] = "complete"
        _utils_io.write_file(record_path, record)
    record.pop("reset_targets", None)
    record["complete"] = True
    _utils_io.write_file(record_path, record)


# ── 内置专项插件化升级 ──

GENERAL_ADAPTER_NAME = "general_adapter"
GENERAL_PACKAGE = "auto-mas-general-adapter"
MAAEND_ADAPTER_NAME = "maaend_adapter"
OKNTE_ADAPTER_NAME = "oknte_adapter"

# MFW 一族（通用 MFW、M9A、MSS）改由插件提供后，首次接手前备份的托管与计划表类型。
MAAFW_FAMILY_TYPE_NAMES = frozenset(
    {"MaaFWConfig", "M9AConfig", "MSSConfig", "MSSPlanConfig"}
)
MAAFW_FAMILY_PLUGINS = frozenset({"maafw_adapter", "m9a_adapter", "mss_adapter"})
# 宿主内置托管要的库：托管类型 → 需求。它们不是插件，不进注册表，只随启动前的共享环境
# 准备装进插件环境；只写下限，和依赖同一个库的插件按各自范围共存。
_HOST_LIBRARIES: dict[str, str] = {}


def _minimum_version(name: str) -> Version | None:
    # MFW 0.2.x 直接导入同族插件的模块，与 0.3 的服务接口不能混装。
    table = bundled_plugins()
    for entry in (*table.adapters, *table.presets, *table.companions):
        if entry.pluginName == name and entry.minVersion is not None:
            minimum = Version(entry.minVersion)
            signal_minimum = config_signal_adapter_minimum(name)
            return max(minimum, signal_minimum) if signal_minimum else minimum
    return config_signal_adapter_minimum(name)


def adapter_package(config_type: str) -> str | None:
    """已插件化的托管或计划表类型由哪个发行包提供；不认识的类型返回 None。"""
    return next(
        (
            p.packageName
            for p in bundled_plugins().adapters
            if config_type in p.configTypes
        ),
        None,
    )


def automatic_plugin_packages(
    required: dict[str, str], registry: PluginRegistryCollection, uninstalled: list[str]
) -> dict[str, str]:
    """已升级的数据只激活首次接手或仍希望启用的插件；发现新包前读取持久意图。"""
    return {
        name: package
        for name, package in required.items()
        if (
            record.info.enabled
            if (record := registry.by_name(name)) is not None
            else name not in uninstalled
        )
    }


def adapter_plugin_types(name: str) -> set[str]:
    """某个专项插件接手的托管与计划表类型；不是专项插件时为空集。"""
    return {
        kind
        for p in bundled_plugins().adapters
        if p.pluginName == name
        for kind in p.configTypes
    }


def _indexed_types(config_path: Path) -> Iterator[str]:
    """按活动集合登记类型匹配；已退役的旧星铁托管不再要求任何插件。"""
    for name in ("ScriptConfig.json", "PlanConfig.json", "scripts.yaml", "plans.yaml"):
        path = config_path / name
        if not path.is_file() or is_blank_file(path):
            continue
        document = _utils_io.read_dict_file(path, allow_empty=True)
        for item in document.get("order", document.get("instances", [])):
            yield item["type"]


def required_adapter_plugins(config_path: Path) -> dict[str, str]:
    """按旧托管及计划索引识别升级所需插件，不扫描备份或业务字段中的字符串。"""
    table = bundled_plugins()
    by_type = {kind: p for p in table.adapters for kind in p.configTypes}
    required = {}
    for kind in _indexed_types(config_path):
        if target := by_type.get(kind):
            required[target.pluginName] = target.packageName
    # v1.8 之前仍按目录保存专项，尚无聚合集合索引。
    if any(config_path.glob("MaaConfig/*/config.json")) or any(
        config_path.glob("MaaPlanConfig/*/config.json")
    ):
        required["maa_adapter"] = "auto-mas-maa-adapter"
    if any(config_path.glob("GeneralConfig/*/config.json")):
        required[GENERAL_ADAPTER_NAME] = GENERAL_PACKAGE
    if any(config_path.glob("WhimboxConfig/*/config.json")):
        required["whimbox_adapter"] = "auto-mas-whimbox-adapter"
    if any(config_path.glob("BetterGIConfig/*/config.json")):
        required["bettergi_adapter"] = "auto-mas-bettergi-adapter"
    return required


def required_minimum_versions(config_path: Path) -> dict[str, Version]:
    """存量配置要求的专项、游戏和工具插件中带版本下限的那些：插件 ID → 下限。

    启动前的共享环境准备按它把低于下限的已装插件（连同同族）升上来；仍没达标的，
    插件管理器这一轮不启用它，免得旧类接手配置。
    """
    names = {
        *required_adapter_plugins(config_path),
        *configured_game_plugins(config_path),
        *configured_tool_plugins(config_path),
    }
    return {
        name: minimum
        for name in sorted(names)
        if (minimum := _minimum_version(name)) is not None
    }


def required_host_libraries(config_path: Path) -> list[str]:
    """配置里的宿主内置托管要装进插件环境的库（需求串）；没有这类托管时为空。"""
    types = set(_indexed_types(config_path))
    return sorted(
        {requirement for kind, requirement in _HOST_LIBRARIES.items() if kind in types}
    )


class RequiredPluginUnavailable(Exception):
    """进程内激活必需插件没能就绪：携带要汇总的缺包项。"""

    def __init__(self, missing: MissingPlugin) -> None:
        super().__init__(f"{missing.plugin_name}：{missing.reason}")
        self.missing = missing


async def activate_adapter_plugins(required: dict[str, str]) -> None:
    """迁移前核对已准备好的插件，缺包汇总后交启动管理程序处理。"""
    from app.core.plugin.required import build_missing_plugin, missing_plugins_error

    missing = []
    cause: BaseException | None = None
    for name, package in required.items():
        try:
            await activate_adapter_plugin(name, package)
        except RequiredPluginUnavailable as error:
            if error.__cause__ is not None:
                logger.opt(exception=error.__cause__).warning(
                    f"激活必需插件 {package} 未就绪：{error.missing.reason}"
                )
                cause = cause or error.__cause__
            missing.append(error.missing)
        except Exception as error:
            logger.opt(exception=True).warning(f"激活必需插件 {package} 失败：{error}")
            missing.append(
                build_missing_plugin(
                    name, package, "load_failed", error_type=type(error).__name__
                )
            )
            cause = cause or error
    if missing:
        error = missing_plugins_error(missing)
        if cause is None:
            raise error
        raise error from cause


async def activate_adapter_plugin(name: str, package: str) -> None:
    """只加载和启用环境里已有的适配插件。"""
    from app.core import Config, Plugin
    from app.core.plugin.required import (
        build_missing_plugin,
        installed_version,
    )

    if name in {MAAEND_ADAPTER_NAME, OKNTE_ADAPTER_NAME}:
        from app.plugin.runtime import discover

        # 开发目录里的专项插件可能还没进旧注册表，先发现本地源码。
        await discover.refresh()
    record = Config.plugin_registry.by_name(name)
    minimum = _minimum_version(name)

    def unavailable(
        reason: MissingPluginReason,
        error: BaseException | None = None,
    ) -> RequiredPluginUnavailable:
        # 按插件 ID 与原因结算进缺包清单；异常只留类型名，正文留在原因链与日志里。
        return RequiredPluginUnavailable(
            build_missing_plugin(
                name,
                package,
                reason,
                record=record,
                error_type=None if error is None else type(error).__name__,
            ),
        )

    if (
        record is None
        or record.info.code_drift == PluginCodeDrift.PACKAGE_REMOVED
        or record._project_dir is None
        or not (record._project_dir / record.info.import_name).is_dir()
    ):
        raise unavailable("not_installed")
    if not record.info.enabled and not record.info.auto_registered:
        # 只有自动发现的新记录可以代用户启用，旧档明确停用的插件交给修复页。
        raise unavailable("disabled")
    installed = installed_version(record)
    try:
        needs_upgrade = bool(
            minimum is not None
            and record.info.source == "installed"
            and installed
            and Version(installed) < minimum
        )
    except InvalidVersion:
        needs_upgrade = False
    if needs_upgrade:
        raise unavailable("version_mismatch")
    if record._plugin_cls is None:
        try:
            await Plugin.load(record)
        except Exception as error:
            raise unavailable("load_failed", error) from error
    if record.info.state != PluginState.ENABLED:
        try:
            await Plugin.enable(record)
        except Exception as error:
            raise unavailable("not_enabled", error) from error
    if record.info.state != PluginState.ENABLED:
        raise unavailable("not_enabled")


def _has_legacy_adapter_entry(collection: dict[str, Any], kind: str) -> bool:
    """内置托管和账号只有 Info，插件保存后还会写入 SDK 的 info。"""
    order = collection.get("order", collection.get("instances"))
    if not isinstance(order, list):
        return kind in {"BAAHUserConfig", "OkwwUserConfig"}
    entries = collection.get("data", collection)
    for item in order:
        if not isinstance(item, dict) or "type" not in item:
            return True
        if item["type"] != kind:
            continue
        body = entries.get(item.get("uid")) if isinstance(entries, dict) else None
        if not isinstance(body, dict) or not all(
            isinstance(body.get(key), dict) for key in ("Info", "info")
        ):
            return True
        if kind in {"BAAHConfig", "OkwwConfig"}:
            users = body.get("UserData", body.get("users"))
            if not isinstance(users, dict) or _has_legacy_adapter_entry(
                users, kind.removesuffix("Config") + "UserConfig"
            ):
                return True
    return False


def backup_legacy_baah(config_path: Path, database_path: Path) -> None:
    """首次接手前留下同一启动时点的配置及数据库；中断时不暴露半份备份。"""
    _backup_legacy_adapter(
        config_path,
        database_path,
        "legacy-baah-plugin",
        {"scripts.yaml": "BAAHConfig", "ScriptConfig.json": "BAAHConfig"},
    )


def backup_legacy_okww(config_path: Path, database_path: Path) -> None:
    """首次接手 Okww 的托管或计划时保存同一时点的原件。"""
    _backup_legacy_adapter(
        config_path,
        database_path,
        "legacy-okww-plugin",
        {
            "scripts.yaml": "OkwwConfig",
            "ScriptConfig.json": "OkwwConfig",
            "plans.yaml": "OkwwPlanConfig",
            "PlanConfig.json": "OkwwPlanConfig",
        },
    )


def _backup_legacy_adapter(
    config_path: Path, database_path: Path, folder: str, sources: dict[str, str]
) -> None:
    destination = config_path / folder
    if destination.is_dir():
        return
    for name, kind in sources.items():
        path = config_path / name
        if not path.is_file() or is_blank_file(path):
            continue
        if _has_legacy_adapter_entry(_utils_io.read_dict_file(path), kind):
            with TemporaryDirectory(dir=config_path) as temp:
                snapshot = Path(temp) / "snapshot"
                preserve_pre_upgrade(
                    config_path, database_path=database_path, backup=snapshot
                )
                snapshot.rename(destination)
            return


def backup_legacy_adapter_users(
    config_path: Path, adapter: str, config_type: str
) -> None:
    """首次接手内置托管索引时备份原文件，正文的加载和校验交给配置集合。"""
    for name in ("scripts.yaml", "ScriptConfig.json"):
        path = config_path / name
        backup = config_path / f"legacy-{adapter}-plugin" / name
        if backup.exists() or not path.is_file() or is_blank_file(path):
            continue
        document = _utils_io.read_dict_file(path)
        index = document.get("order", document.get("instances", []))
        if any(item["type"] == config_type for item in index):
            backup.parent.mkdir(parents=True, exist_ok=True)
            _utils_io.atomic_write(backup, path.read_bytes())


def backup_legacy_maafw_documents(config_path: Path) -> None:
    """首次由插件接手 MFW 一族前按字节备份托管与计划表文件；已有备份不覆盖。

    插件类激活后会把账号集合以新形状写回（``UserData`` → ``users``），旧宿主读不了；
    回退到旧宿主时把 ``config/legacy-maafw-plugin/`` 下的文件拷回 ``config/``。
    """
    for name in ("scripts.yaml", "ScriptConfig.json", "plans.yaml", "PlanConfig.json"):
        path = config_path / name
        backup = config_path / "legacy-maafw-plugin" / name
        if backup.exists() or not path.is_file() or is_blank_file(path):
            continue
        document = _utils_io.read_dict_file(path)
        index = document.get("order", document.get("instances", []))
        if any(item["type"] in MAAFW_FAMILY_TYPE_NAMES for item in index):
            backup.parent.mkdir(parents=True, exist_ok=True)
            _utils_io.atomic_write(backup, path.read_bytes())


def backup_legacy_zzzod_users(config_path: Path) -> None:
    """在插件接手旧结构前保留索引原件，供回退旧版宿主时还原。"""
    for name in ("scripts.yaml", "ScriptConfig.json"):
        path = config_path / name
        backup = config_path / "legacy-zzzod-plugin" / name
        if backup.exists() or not path.is_file() or is_blank_file(path):
            continue
        document = _utils_io.read_dict_file(path)
        index = document.get("order", document.get("instances", []))
        entries = document.get("data", document)
        if any(
            item["type"] == "ZzzOdConfig"
            and "users" not in entries.get(item["uid"], {})
            for item in index
        ):
            backup.parent.mkdir(parents=True, exist_ok=True)
            _utils_io.atomic_write(backup, path.read_bytes())


def _has_builtin_general(document: dict[str, Any], kind: str) -> bool:
    """未填任何字段的旧成员也要保留，迁移后单独保留的 Run 不作为旧档标志。"""
    for _, entry_type, body in _entries(document):
        if entry_type != kind:
            continue
        if not body or {"Info", "Script", "Game", "UserData"} & body.keys():
            return True
        if "Run" in body and "run" not in body:
            return True
    return False


def backup_legacy_general_documents(
    config_path: Path,
    *,
    backup_dir: Path,
    prefer_json: bool = False,
    active_yaml: tuple[dict[str, Any], dict[str, Any]] | None = None,
) -> bool:
    """留存内置版原件。v1 转换前读聚合 JSON，v2 复用退役检查已读的活动 YAML。"""
    names = ("scripts.yaml", "plans.yaml", "queues.yaml")
    if active_yaml is not None:
        scripts, plans = active_yaml
    else:
        if prefer_json or not any((config_path / name).is_file() for name in names[:2]):
            names = ("ScriptConfig.json", "PlanConfig.json", "QueueConfig.json")
        scripts = _read_collection(config_path / names[0])
        plans = _read_collection(config_path / names[1])
    if not (
        _has_builtin_general(scripts, "GeneralConfig")
        or _has_builtin_general(plans, "UniversalPlanConfig")
    ):
        return False
    # 托管、计划和队列相互引用，只备份当前格式的整组文件，重试沿用首次副本。
    for name in names:
        path = config_path / name
        backup = backup_dir / "legacy-general-plugin" / name
        if path.is_file() and not backup.exists():
            _utils_io.atomic_write(backup, path.read_bytes())
    return True


def backup_legacy_maaend_documents(config_path: Path) -> None:
    """首次接手前保留完整的 YAML 托管、计划与队列，支持退回内置 MaaEnd。"""
    for name in ("scripts.yaml", "plans.yaml", "queues.yaml"):
        path = config_path / name
        backup = config_path / "legacy-maaend-plugin" / name
        if path.is_file() and not backup.exists():
            _utils_io.atomic_write(backup, path.read_bytes())


def backup_legacy_oknte_documents(config_path: Path) -> None:
    """首次接手前保留完整的 YAML 托管、计划与队列，支持退回内置 OkNte。"""
    for name in ("scripts.yaml", "plans.yaml", "queues.yaml"):
        path = config_path / name
        backup = config_path / "legacy-oknte-plugin" / name
        if path.is_file() and not backup.exists():
            _utils_io.atomic_write(backup, path.read_bytes())


def prepare_plugin_documents(config_path: Path) -> None:
    """备份并转换插件化前的类型标签与迁移标记，保持 UID、顺序及业务值。"""
    names = {
        "MaaPluginConfig": "MaaConfig",
        "MaaPluginUserConfig": "MaaUserConfig",
        "MaaPluginPlanConfig": "MaaPlanConfig",
    }

    def convert(value):
        """递归只替换集合索引中的旧类型标签，不改用户输入字符串或业务字段。"""
        changed = False
        if isinstance(value, dict):
            for item in value.get("order", value.get("instances", [])):
                if isinstance(item, dict) and item.get("type") in names:
                    item["type"] = names[item["type"]]
                    changed = True
            for child in value.values():
                changed = convert(child) or changed
        elif isinstance(value, list):
            for child in value:
                changed = convert(child) or changed
        return changed

    for name in ("ScriptConfig.json", "PlanConfig.json", "scripts.yaml", "plans.yaml"):
        path = config_path / name
        if not path.is_file():
            continue
        if is_blank_file(path):
            continue
        document = _utils_io.read_dict_file(path, allow_empty=True)
        changed = convert(document)
        index = document.get("order", document.get("instances", []))
        entries = document.get("data", document)
        for item in index:
            if item["type"] != "MaaConfig":
                continue
            entry = entries[item["uid"]]
            current_names = "updates" in entry
            update = entry.setdefault("updates" if current_names else "Update", {})
            takeover_marker = (
                "takeover_migration_version"
                if current_names
                else "TakeoverMigrationVersion"
            )
            channel_marker = (
                "channel_migration_version"
                if current_names
                else "ChannelMigrationVersion"
            )
            channel = "channel" if current_names else "Channel"
            if takeover_marker not in update:
                update[takeover_marker] = 0
                changed = True
            if channel_marker not in update and channel not in update:
                update[channel_marker] = 0
                changed = True
        if changed:
            backup = config_path / "legacy-plugin" / name
            if not backup.exists():
                _utils_io.atomic_write(backup, path.read_bytes())
            _utils_io.write_file(path, document)


async def migrate_maa_update_channel(config: Any, *, data_path: Path) -> None:
    """旧脚本首次升级沿用原配置通道；持久化后只服从用户的新选择。"""
    # 即将移除：旧版 MAA 插件仍使用 Update/Info；配套包迁完后删除旧字段入口。
    current_names = "updates" in type(config).model_fields
    updates = config.updates if current_names else config.Update
    marker = "channel_migration_version" if current_names else "ChannelMigrationVersion"
    if getattr(updates, marker):
        return
    from app.task.proxy_helpers import (
        CONFIG_BASE_NATIVE,
        CONFIG_BASE_SHARED,
        read_config_base,
    )

    # 此时所需插件已经安装并加载；仅复用正常更新业务的只读识别能力，
    # 不再由插件声明迁移钩子或负责迁移写入。
    software = import_module("maa_adapter.updates.software.service")
    install = config.info.path if current_names else config.Info.Path
    root = data_path / str(config.uid)
    directories = []
    for user_id, user in config.users.items():
        enabled = user.info.enabled if current_names else user.Info.Status
        remained_day = (
            user.info.remained_day if current_names else user.Info.RemainedDay
        )
        if not enabled or remained_day == 0:
            continue
        base = read_config_base(user, CONFIG_BASE_SHARED)
        if base == CONFIG_BASE_NATIVE:
            if install is not None:
                directories.append(install / "config")
        elif base == CONFIG_BASE_SHARED:
            directories.append(root / "Default" / "ConfigFile")
        else:
            directories.append(root / str(user_id) / "ConfigFile")
    directories.append(root / "Default" / "ConfigFile")
    if install is not None:
        directories.append(install / "config")
    channel = next(
        (
            value
            for directory in directories
            if (value := software.read_config_channel(directory))
        ),
        None,
    )
    if channel is None and install is not None:
        release = software.read_installed_release(install)
        channel = software.detect_channel(release[0]) if release else None
    # 界面只开放正式版与公测版；旧 nightly 归入公测选项，安装仍受不降级守卫保护。
    channel = "beta" if channel in ("beta", "alpha") else "stable"
    await config.update(
        type(config).model_validate(
            {
                "updates" if current_names else "Update": {
                    "channel" if current_names else "Channel": channel,
                    marker: 1,
                }
            }
        ),
        check_visibility=False,
    )


async def migrate_adapter_configs(config: Any) -> None:
    """仅在主程序插件化升级段落中迁移已有托管，按现有标记保持重试幂等。"""
    from app.core import Plugin

    for script in config.ScriptConfig.values():
        decl = Plugin.script_decl(script)
        if decl is None or decl.script_type.__name__ != "MaaConfig":
            continue
        # 即将移除：仅支持更新期间尚未切换小写字段的旧配套包。
        current_names = "updates" in type(script).model_fields
        updates = script.updates if current_names else script.Update
        marker = (
            "takeover_migration_version"
            if current_names
            else "TakeoverMigrationVersion"
        )
        if not getattr(updates, marker):
            enabled = bool(
                getattr(
                    updates, "mirror_chyan_cdk" if current_names else "MirrorChyanCDK"
                ).strip()
                or config.setting.Update.MirrorChyanCDK.strip()
            )
            values = {marker: 1}
            if enabled:
                values["takeover_enabled" if current_names else "TakeoverEnabled"] = (
                    True
                )
            await script.update(
                type(script).model_validate(
                    {"updates" if current_names else "Update": values}
                ),
                check_visibility=False,
            )
        await migrate_maa_update_channel(script, data_path=config.data_path)


# ── 游戏设备及绑定迁移 ──


def default_game_plugins() -> tuple[tuple[str, str], ...]:
    """按本版本的预置清单选择插件；macOS 源码开发只使用通用模拟器。"""
    return tuple(
        (p.pluginName, p.packageName)
        for p in bundled_plugins().presets
        if sys.platform != "darwin" or p.pluginName == "general_emulator_adapter"
    )


def _document(root: Path, stem: str, legacy: str):
    for name in (stem + ".yaml", legacy + ".json"):
        path = root / name
        if path.is_file():
            return io.read_dict_file(path)
    return {"order": [], "data": {}}


def required_game_plugins(root: Path) -> dict[str, str]:
    kinds: set[str] = set()
    complete = (root / RECORD).exists() and io.read_dict_file(root / RECORD).get(
        "complete"
    )
    legacy_devices = (
        {"order": [], "data": {}}
        if complete
        else _document(root, "emulators", "EmulatorConfig")
    )
    for _, _, raw in _entries(legacy_devices):
        kinds.update(legacy_emulator_kinds(raw))
    # 旧档升级只激活已知的官方包，注册表仍可用于报缺包。
    configured = configured_game_plugins(root)
    plugins = {
        name: package for name, package, _, _ in PLUGINS.values() if name in configured
    }
    # 客户端对象来自 MAS 自己保存的配置；不扫描系统进程或任意硬盘目录。
    for _, kind, script in _entries(
        {"order": [], "data": {}}
        if complete
        else _document(root, "scripts", "ScriptConfig")
    ):
        if _client_path(kind, script):
            kinds.add("client")
        for _, _, user in _entries(_users(script)):
            if _client_path(kind, script, user):
                kinds.add("client")
    return {**plugins, **{PLUGINS[k][0]: PLUGINS[k][1] for k in kinds}}


def configured_game_plugins(root: Path) -> dict[str, str | None]:
    """按存量游戏的配置类名核对必需插件，停用或缺包时仍保留登记的归属。"""
    kinds = [kind for _, kind, _ in _entries(_document(root, "games", "games"))]
    if not kinds:
        return {}
    records = list(registry_infos(root / "plugin_registry.yaml"))
    owners = game_config_owners(
        (info["plugin_name"], info.get("config_types")) for info in records
    )
    packages = {name: package for name, package, _, _ in PLUGINS.values()}
    packages.update(
        (info["plugin_name"], info["package_name"])
        for info in records
        if info.get("package_name")
    )
    return {owner: packages.get(owner) for kind in kinds if (owner := owners.get(kind))}


def configured_tool_plugins(root: Path) -> dict[str, str | None]:
    """只核对仍有配置的工具。正常停用后注册表仍保留上次启用的类型。"""
    path = root / "plugin_tools.yaml"
    if not path.is_file():
        return {}
    kinds = {kind for _, kind, _ in _entries(io.read_dict_file(path, allow_empty=True))}
    if not kinds:
        return {}
    required: dict[str, str | None] = {}
    for info in registry_infos(root / "plugin_registry.yaml"):
        kind = info.get("config_types", {}).get("tool")
        if kind in kinds and info.get("plugin_name"):
            required[info["plugin_name"]] = info.get("package_name") or None
    return required


_OKNTE_LAUNCHER_PROFILES = (
    ("NTELauncher.exe", "NTELauncher", "NTEGame.exe"),
    ("NTEGlobalLauncher.exe", "NTEGlobal", "NTEGlobalGame.exe"),
    ("NTETWLauncher.exe", "NTETW", "NTETWGame.exe"),
)
_OKNTE_LAUNCHER_DIRS = frozenset(
    subdir.casefold() for _, subdir, _ in _OKNTE_LAUNCHER_PROFILES
)


def _find_oknte_launcher_from_client(client_path: Path) -> str | None:
    """从异环客户端路径沿安装根目录查找对应的官方启动器。"""
    for ancestor in client_path.parents:
        if ancestor.name.casefold() != "client":
            continue
        for root in ancestor.parents[:2]:
            for _, subdir, window in _OKNTE_LAUNCHER_PROFILES:
                candidate = root / subdir / window
                if candidate.is_file():
                    return str(candidate)
            for shell, _, _ in _OKNTE_LAUNCHER_PROFILES:
                candidate = root / shell
                if candidate.is_file():
                    return str(candidate)
        break
    return None


def _client_info(kind, script, path):
    """只转换 MAS 保存的路径，复用现有官方启动器定位器。"""
    from app.task.proxy_helpers import split_args

    game = script.get("Game", {})
    executable = normalize_path_input(path)
    if executable is None:
        raise ValueError("原游戏路径无法解析，请重新选择游戏目标")
    launcher = game.get("LauncherPath")
    if kind == "OkwwConfig":
        launcher = game.get("Path")
        if not game.get("ClientPath") and launcher:
            from app.services import wuthering_waves

            executable = wuthering_waves.resolve_wuthering_waves_process_path(
                Path(launcher)
            )
    elif kind == "OkNteConfig":
        if executable.name.casefold() != "htgame.exe":
            launcher = str(executable)
            # 官方安装把 Client 与启动器目录放在同一安装根下，不按全盘或进程名猜测。
            install = (
                executable.parent.parent
                if executable.parent.name.casefold() in _OKNTE_LAUNCHER_DIRS
                else executable.parent
            )
            candidates = (
                list((install / "Client").rglob("HTGame.exe"))
                if (install / "Client").is_dir()
                else []
            )
            if len(candidates) != 1:
                raise ValueError(
                    "无法从异环启动器确定唯一客户端路径，请在游戏管理中重新选择客户端"
                )
            executable = candidates[0]
        elif not launcher:
            launcher = _find_oknte_launcher_from_client(executable)
    arguments = game.get("Arguments") or ""
    parsed_arguments = (
        list(arguments) if isinstance(arguments, list) else split_args(arguments)
    )
    launch_with_launcher = kind != "OkwwConfig" or game.get("Type") == "Launcher"
    if kind == "OkwwConfig" and not launch_with_launcher:
        if not any(arg.lower().startswith("-krqlv=") for arg in parsed_arguments):
            quality = "hd"
            if launcher:
                launcher_file = normalize_path_input(launcher)
                if launcher_file is not None and launcher_file.is_file():
                    from app.services import wuthering_waves

                    has_explicit_client = bool(game.get("ClientPath"))
                    selected = (
                        wuthering_waves.read_wuthering_waves_bundle_for_client(
                            launcher_file, executable
                        )
                        if has_explicit_client
                        else None
                    )
                    if not selected:
                        try:
                            selected = (
                                wuthering_waves.read_wuthering_waves_launcher_selection(
                                    launcher_file
                                )
                            )
                        except ValueError:
                            selected = None
                        if has_explicit_client:
                            logger.warning(
                                f"鸣潮旧直启客户端路径未匹配到启动器资源记录档位，"
                                f"已回退为 -krqlv={selected or quality}：{executable}"
                            )
                    if selected:
                        quality = selected
            parsed_arguments.insert(0, f"-krqlv={quality}")
    elif (
        kind == "OkNteConfig"
        and launcher
        and str(game.get("LaunchMode") or "").strip() == "Autoplay"
        and not any(arg.casefold() == "/autoplay" for arg in parsed_arguments)
    ):
        parsed_arguments.append("/autoplay")
    return {
        "name": executable.stem,
        "type": "client",
        "concurrent_execution": False,
        "path": str(executable),
        "launch_path": launcher,
        "launch_with_launcher": launch_with_launcher,
        "arguments": parsed_arguments,
    }


def _identity(path: str) -> str:
    resolved = normalize_path_input(path)
    if resolved is None:
        raise ValueError("原路径无法解析，请重新选择游戏目标")
    return os.path.normcase(str(resolved))


def _client_launch_identity(info: dict) -> tuple[list[str], bool | None, str | None]:
    launcher = normalize_path_input(info.get("launch_path"))
    return (
        info.get("arguments", []),
        info.get("launch_with_launcher"),
        os.path.normcase(str(launcher)) if launcher is not None else None,
    )


def _hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _endfield_cn_account(account):
    server = account.get("info", {}).get(
        "server", account.get("Info", {}).get("Resource", "官服")
    )
    return server in ("官服", "CN")


def _desktop_uid(tag: str, identity: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"auto-mas:{tag}:{identity}"))


def _desktop_game(games, sid, title, path, *, replace_uid):
    """复用已识别的安装。仅转换当前托管独占的旧进程，不能改动共享目标。"""
    tag = "EndfieldGame" if path else "WinProcessGame"
    identity = _identity(path) if path else sid
    uid = _desktop_uid(tag, identity)
    if path:
        for existing, kind, entry in _entries(games):
            saved = entry.get("info", {}).get("path")
            if kind == tag and saved and _identity(saved) == identity:
                uid = existing
                break
    data = games.setdefault("data", {})
    if uid not in data:
        if replace_uid:
            uid = replace_uid
            item = next(row for row in games["order"] if str(row["uid"]) == uid)
            item["type"] = tag
        else:
            games.setdefault("order", []).append({"uid": uid, "type": tag})
        data[uid] = {"info": {"name": title}}
        if path:
            data[uid]["info"].update(path=path, channel="CN")
    if not path:
        return {"game_id": "-", "device_id": "-"}
    devices = data[uid].setdefault("devices", {"order": [], "data": {}})
    for device, _, item in _entries(devices):
        if item.get("info", {}).get("index") == "client":
            return {"game_id": uid, "device_id": device}
    device = str(uuid5(UUID(uid), "client"))
    devices["order"].append({"uid": device, "type": "EndfieldDevice"})
    devices["data"][device] = {
        "info": {"name": data[uid]["info"]["name"], "index": "client"}
    }
    return {"game_id": uid, "device_id": device}


def _desktop_targets(scripts, games):
    """预备插件与正式转换共用同一组旧绑定，含 beta.1 已转成游戏的路径。"""
    targets = {uid: (kind, row.get("info", {})) for uid, kind, row in _entries(games)}
    for sid, kind, script in _entries(scripts):
        game = script.get("Game", {})
        maaend = kind == "MaaEndConfig"
        protocol = (
            kind in {"MaaFWConfig", "M9AConfig", "MSSConfig"}
            and game.get("LaunchMode") == "URL"
        )
        if not (maaend or protocol):
            continue
        binding = script.get("game", {})
        previous = str(binding.get("game_id", "-"))
        old_type, old = targets.get(previous, (None, {}))
        # 先前已写入游戏但托管尚未换入时，重新关联实际设备。
        converted = old_type == "EndfieldGame"
        if converted and not (protocol or game.get("Path") or game.get("LauncherPath")):
            continue
        if previous != "-" and old_type not in ("WinProcessGame", "EndfieldGame"):
            continue
        # beta.1 实际运行优先使用所选游戏，旧托管里可能仍有改选前的路径。
        source = (
            old.get("path")
            or old.get("launch_path")
            or game.get("Path" if maaend else "LaunchPath")
            or game.get("LauncherPath")
        )
        if maaend and previous == "-" and not source:
            continue
        yield sid, script, protocol, old_type, old, source


def _desktop_accounts(scripts, games):
    """beta.1 账号可以独立选择客户端，即使托管本身没有目标。"""
    targets = {uid: (kind, row) for uid, kind, row in _entries(games)}
    for _, kind, script in _entries(scripts):
        if (
            kind != "MaaEndConfig"
            or script.get("Game", {}).get("ControllerType") != "Win32-Front"
        ):
            continue
        for uid, _, account in _entries(_users(script)):
            binding = account.get("game", {})
            previous = str(binding.get("game_id", "-"))
            old_type, row = targets.get(previous, (None, {}))
            if old_type == "EndfieldGame":
                # 游戏文件已换入但账号还指向旧设备时，重启后复用已转换的设备。
                if str(binding.get("device_id")) in row.get("devices", {}).get(
                    "data", {}
                ):
                    continue
            elif old_type != "WinProcessGame":
                continue
            yield uid, account, previous, old_type, row.get("info", {})


def required_desktop_plugins(root: Path) -> dict[str, str]:
    """新建的游戏尚未进入游戏索引，须在写入旧档前准备定位器与回退类型。"""
    scripts = _document(root, "scripts", "ScriptConfig")
    games = _document(root, "games", "games")
    required = {}
    name, package, _, _ = PLUGINS["client"]
    needs_launcher = False
    for _, script, protocol, old_type, _, source in _desktop_targets(scripts, games):
        if not protocol and script.get("Game", {}).get("ControllerType") not in (
            None,
            "",
            "Win32-Front",
        ):
            continue
        required[name] = package
        if source or old_type == "EndfieldGame":
            needs_launcher = True
            break
    for _, _, _, old_type, old in _desktop_accounts(scripts, games):
        required[name] = package
        if old.get("path") or old.get("launch_path") or old_type == "EndfieldGame":
            needs_launcher = True
            break
    if needs_launcher:
        launcher = next(
            item
            for item in bundled_plugins().companions
            if item.pluginName == "hypergryph_launcher"
        )
        required[launcher.pluginName] = launcher.packageName
    return required


_MAAEND_GAME_NAME = "明日方舟：终末地"
# 自动生成的旧名称：脚本默认名与进程名。用户自己起的名称不替换。
_MAAEND_DEFAULT_NAMES = {None, "", "新 MaaEnd 脚本", "新 MaaEnd 托管", "Endfield"}


def _game_references(scripts):
    references: Counter[str] = Counter()
    for _, _, script in _entries(scripts):
        references[str(script.get("game", {}).get("game_id", "-"))] += 1
        for _, _, account in _entries(_users(script)):
            references[str(account.get("game", {}).get("game_id", "-"))] += 1
    return references


def _convert_desktop_targets(
    scripts, games, resolve_endfield, *, legacy_inheritance=False
):
    changed = False
    references = _game_references(scripts)

    for sid, script, protocol, old_type, old, source in _desktop_targets(
        scripts, games
    ):
        game = script.get("Game", {})
        previous = str(script.get("game", {}).get("game_id", "-"))
        maaend = not protocol
        # 安卓和云端不使用 PC 客户端，保留原模拟器绑定。
        if maaend and game.get("ControllerType") not in (None, "", "Win32-Front"):
            game.pop("Path", None)
            game.pop("LauncherPath", None)
            changed = True
            continue
        if old_type == "EndfieldGame":
            path = old.get("path")
        else:
            path = (
                resolve_endfield(str(source)) if source and resolve_endfield else None
            )
        title = (
            old.get("name")
            or script.get("info", {}).get("name")
            or script.get("Info", {}).get("Name")
        )
        if maaend and path and title in _MAAEND_DEFAULT_NAMES:
            title = _MAAEND_GAME_NAME
        title = title or "未命名游戏"
        exclusive = old_type == "WinProcessGame" and references[previous] == 1
        script["game"] = _desktop_game(
            games, sid, title, path, replace_uid=previous if exclusive else None
        )
        if protocol:
            # 选择设备后即可按设备方式启动，不再进入已经退役的协议分支。
            game["LaunchMode"] = "DirectExe"
            game.pop("URL", None)
            game.pop("LaunchPath", None)
            game.pop("Arguments", None)
        else:
            game.pop("Path", None)
            if path and not game.get("ControllerType"):
                game["ControllerType"] = "Win32-Front"
        game.pop("LauncherPath", None)
        for _, _, user in _entries(_users(script)):
            target = user.get("game", {}).get("game_id")
            if target not in (None, "@parent") and not (
                legacy_inheritance and target == "-"
            ):
                continue
            inherit = path and (not maaend or _endfield_cn_account(user))
            user["game"] = {"game_id": "@parent" if inherit else "-", "device_id": "-"}
        changed = True
    return changed


def migrate_desktop_targets(
    root: Path,
    resolve_endfield: Callable[[str], str | None] | None,
    *,
    legacy_inheritance=False,
):
    """v2.5 在插件激活前替换旧协议配置。先写游戏，重试沿用已有身份。"""
    script_path = root / "scripts.yaml"
    if not script_path.is_file() or is_blank_file(script_path):
        return
    game_path = root / "games.yaml"
    scripts = io.read_dict_file(script_path)
    games = io.read_dict_file(game_path, allow_empty=True)
    changed = _convert_desktop_targets(
        scripts, games, resolve_endfield, legacy_inheritance=legacy_inheritance
    )
    overrides = list(_desktop_accounts(scripts, games))
    if not changed and not overrides:
        return
    if overrides:
        references = _game_references(scripts)
        for uid, account, previous, old_type, old in overrides:
            source = old.get("path") or old.get("launch_path")
            path = (
                old.get("path")
                if old_type == "EndfieldGame"
                else (
                    resolve_endfield(str(source))
                    if source and resolve_endfield
                    else None
                )
            )
            title = old.get("name")
            if path and title in _MAAEND_DEFAULT_NAMES:
                title = _MAAEND_GAME_NAME
            target = _desktop_game(
                games,
                uid,
                title or "未命名游戏",
                path,
                replace_uid=previous if references[previous] == 1 else None,
            )
            account["game"] = (
                target
                if _endfield_cn_account(account)
                else {"game_id": "-", "device_id": "-"}
            )
    backup = root / "legacy-json" / "v2.4-desktop"
    for path in (script_path, game_path):
        original = backup / path.name
        if path.is_file() and not original.exists():
            io.atomic_write(original, path.read_bytes())
    io.write_file(game_path, games)
    io.write_file(script_path, scripts)


def _unbound_desktop(owner: dict) -> bool:
    binding = owner.get("game", {})
    return (
        binding.get("game_id") == "-"
        and binding.get("device_id") == "-"
        and not binding.get("unavailable_reason")
    )


def _maaend_recovery_sources(backup: Path):
    """仅从同批备份推导旧游戏和迁移失败时应当留下的占位，不按显示名猜安装。"""
    scripts = io.read_dict_file(backup / "scripts.yaml")
    games = io.read_dict_file(backup / "games.yaml")
    references = _game_references(scripts)
    for sid, old, protocol, kind, info, source in _desktop_targets(scripts, games):
        if (
            protocol
            or kind != "WinProcessGame"
            or not isinstance(source, str)
            or not source
        ):
            continue
        if old.get("Game", {}).get("ControllerType") not in (None, "", "Win32-Front"):
            continue
        previous = str(old["game"]["game_id"])
        # 与 _convert_desktop_targets 一致，独占进程原位转换，共享目标保留原件。
        placeholder = (
            previous
            if references[previous] == 1
            else _desktop_uid("WinProcessGame", sid)
        )
        inherited = {
            uid
            for uid, _, user in _entries(_users(old))
            if user.get("game", {}).get("game_id") == "@parent"
            and _endfield_cn_account(user)
        }
        title = (
            info.get("name")
            or old.get("info", {}).get("name")
            or old.get("Info", {}).get("Name")
            or "未命名游戏"
        )
        yield sid, (placeholder, title, source, inherited)


def recover_maaend_bindings(
    root: Path,
    resolve_endfield: Callable[[str], str | None] | None,
    *,
    backup_dir: Path | None = None,
) -> None:
    """国服启动器后来能识别自定义目录时，补回 v2.5 升级丢失的桌面绑定。"""
    if resolve_endfield is None:
        return
    record_path = root / MIGRATION_RECORD
    record = io.read_dict_file(record_path)
    steps = record.setdefault("steps", {})
    progress = steps.get("maaend_desktop_bindings", {})
    if progress.get("state") == "complete":
        return
    pending = progress.get("pending")

    # 先迁移托管、再单独迁移账号时，后一次备份中的托管已经解绑。
    # 各批只在内部配对脚本和游戏，只有仍有原始绑定的后批记录才覆盖同一托管。
    backup_dir = backup_dir or root.parent / "backup/migrations"
    targets = {}
    for relative in ("legacy-game", "legacy-json/v2.4-desktop"):
        # 首次启动收尾时整批归档，不能把归档和旧目录里的文件拼成一对。
        backup = backup_dir / relative
        if not backup.exists():
            backup = root / relative
        if not all(
            (backup / name).is_file() for name in ("scripts.yaml", "games.yaml")
        ):
            continue
        try:
            batch = dict(_maaend_recovery_sources(backup))
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            logger.warning(f"终末地升级备份 {backup.name} 不可用，跳过本批旧绑定恢复")
            continue
        targets.update(batch)
    if not targets:
        return

    script_path, game_path = root / "scripts.yaml", root / "games.yaml"
    scripts = io.read_dict_file(script_path, allow_empty=True)
    games = io.read_dict_file(game_path, allow_empty=True)
    current = {
        uid: row for uid, kind, row in _entries(scripts) if kind == "MaaEndConfig"
    }
    clients = {
        uid: row.get("info", {})
        for uid, kind, row in _entries(games)
        if kind == "WinProcessGame"
    }
    remaining = []
    changed = False
    for sid, (placeholder, title, source, inherited) in targets.items():
        if sid not in current or (pending is not None and sid not in pending):
            continue
        script = current[sid]
        controller = script.get("game_settings", {}).get(
            "controller_type", script.get("Game", {}).get("ControllerType")
        )
        if controller != "Win32-Front" or not _unbound_desktop(script):
            continue
        empty = clients.get(placeholder)
        if (
            not empty
            or empty.get("path")
            or empty.get("launch_path")
            or empty.get("name") != title
        ):
            continue
        try:
            path = resolve_endfield(source)
        except (OSError, ValueError):
            # 旧盘离线或备份路径已失效时，不能阻止现有配置启动。
            path = None
        if not path:
            remaining.append(sid)
            continue
        # 之前写入的确定性 ID 可能被改指其他安装，不能仅凭 ID 把它选回来。
        identity = _identity(path)
        expected = _desktop_uid("EndfieldGame", identity)
        if expected in games.get("data", {}) and not any(
            uid == expected
            and kind == "EndfieldGame"
            and (saved := row.get("info", {}).get("path"))
            and _identity(saved) == identity
            for uid, kind, row in _entries(games)
        ):
            continue
        # 不替换用户现有的游戏。写完游戏后若被中断，重试按已验证的路径复用同一设备。
        script["game"] = _desktop_game(
            games,
            sid,
            _MAAEND_GAME_NAME if title in _MAAEND_DEFAULT_NAMES else title,
            path,
            replace_uid=None,
        )
        for uid, _, user in _entries(_users(script)):
            if (
                uid in inherited
                and _endfield_cn_account(user)
                and _unbound_desktop(user)
            ):
                user["game"]["game_id"] = "@parent"
        changed = True
    if changed:
        io.write_file(game_path, games)
        io.write_file(script_path, scripts)
    # 成功或已由用户处理的托管退出重试，之后手动解绑也不再恢复。
    if remaining != pending:
        record.setdefault("version", 2)
        steps["maaend_desktop_bindings"] = (
            {"state": "pending", "pending": remaining}
            if remaining
            else {"state": "complete"}
        )
        io.write_file(record_path, record)


def migrate_game_documents(
    root: Path,
    *,
    resolve_installation: Mapping[str, Callable[[str], str | None]] | None = None,
) -> None:
    """先落盘游戏对象，再转换绑定；中断沿用原件及确定身份，不重复创建。"""
    record_path = root / RECORD
    record = io.read_dict_file(record_path) if record_path.exists() else {}
    if record.get("complete"):
        return
    backup = root / "legacy-game"
    backup.mkdir(parents=True, exist_ok=True)
    script_name = record.get("script_source") or (
        "scripts.yaml"
        if (root / "scripts.yaml").exists() or not (root / "ScriptConfig.json").exists()
        else "ScriptConfig.json"
    )
    record["script_source"] = script_name
    for name in (
        "scripts.yaml",
        "emulators.yaml",
        "games.yaml",
        "ScriptConfig.json",
        "EmulatorConfig.json",
    ):
        source = root / name
        if source.exists() and not (backup / name).exists():
            io.atomic_write(backup / name, source.read_bytes())
    scripts = _document(backup, "scripts", "ScriptConfig")
    emulators = _document(backup, "emulators", "EmulatorConfig")
    games = _document(root, "games", "games")
    games = deepcopy(games)
    games.setdefault("order", [])
    games.setdefault("data", {})
    diagnostics = []
    mapping = {}

    def add_game(kind, uid, info):
        tag = PLUGINS[kind][2]
        path = info.get("path")
        canonical = _identity(path) if path else None
        launch = _client_launch_identity(info) if kind == "client" else None
        for other_uid, other_kind, other in _entries(games):
            other_info = other.get("info", {})
            if (
                other_kind == tag
                and canonical
                and other_info.get("path")
                and _identity(other_info["path"]) == canonical
                and (launch is None or _client_launch_identity(other_info) == launch)
            ):
                return other_uid
        uid = str(uid)
        if uid in games["data"]:
            existing = games["data"][uid]
            if existing.get("info", {}).get("path") != path:
                raise ValueError(f"游戏迁移目标冲突：{uid}")
            return uid
        games["order"].append({"uid": uid, "type": tag})
        games["data"][uid] = {"info": info, "devices": {"order": [], "data": {}}}
        return uid

    def add_device(game_uid, kind, native, slot, *, tombstone=False, extra=None):
        game = games["data"][game_uid]
        devices = game.setdefault("devices", {"order": [], "data": {}})
        uid = str(
            uuid5(UUID(game_uid), "client" if kind == "client" else f"{native}:{slot}")
        )
        if uid not in devices["data"]:
            devices["order"].append({"uid": uid, "type": PLUGINS[kind][3]})
            info = {
                "name": game["info"]["name"],
                "status": 1,
                "index": str(native),
                "tombstone": tombstone,
            }
            if kind != "client":
                info.update(
                    index=str(native),
                    slot=int(slot),
                    tombstone=tombstone,
                    adb_address="",
                )
            info.update(extra or {})
            devices["data"][uid] = {"info": info}
        return uid

    # 保存旧模拟器的实际引用，避免首次发现前丢掉离线实例身份。
    referenced: dict[str, set[str]] = {}
    for _, _, script in _entries(scripts):
        for owner in [script, *(u for _, _, u in _entries(_users(script)))]:
            group = owner.get("Emulator", {})
            game = owner.get("Game", {})
            emulator_id = str(group.get("Id", game.get("EmulatorId", "-")))
            index = str(group.get("Index", game.get("EmulatorIndex", "-")))
            if emulator_id != "-" and index not in {"", "-"}:
                referenced.setdefault(emulator_id, set()).add(index)

    for old_uid, _, raw in _entries(emulators):
        info = raw.get("Info", raw.get("Data", {}))
        kind = info.get("Type", "general")
        paths = (
            _list(info.get("Paths"))
            if kind == "emulator2"
            else [
                {
                    "pathId": old_uid,
                    "type": kind,
                    "installPath": info.get("Path"),
                    "alias": info.get("Name", "模拟器"),
                }
            ]
        )
        slots = _list(info.get("Slots")) if kind == "emulator2" else []
        path_games = {}
        for path in paths:
            actual = path["type"]
            if actual not in PLUGINS or actual == "client":
                raise ValueError(f"尚未支持的旧模拟器类型：{actual}")
            proposed = (
                UUID(old_uid)
                if len(paths) == 1
                else uuid5(UUID(old_uid), str(path["pathId"]))
            )
            manager = path.get("installPath")
            resolver = (resolve_installation or {}).get(PLUGINS[actual][2])
            if manager and resolver is not None:
                manager = resolver(str(manager)) or manager
            game_uid = add_game(
                actual,
                proposed,
                {
                    "name": path.get("alias") or info.get("Name", "模拟器"),
                    "type": "emulator",
                    "concurrent_execution": True,
                    "path": manager,
                    "max_wait_time": info.get("MaxWaitTime", 300),
                    "stable_mode": info.get("StableMode", False),
                    "config_guard": info.get("ConfigGuard", False),
                    "force_kill_before_launch": info.get(
                        "ForceKillBeforeLaunch", False
                    ),
                    "force_kill_on_close": info.get("ForceKillOnClose", False),
                    "boss_key": _list(info.get("BossKey")),
                },
            )
            path_games[str(path["pathId"])] = (game_uid, actual)
        if kind == "emulator2":
            for slot in slots:
                key = str(slot["slot"])
                target = path_games.get(str(slot.get("pathId", "")))
                if target is None:
                    # 完全退役的槽位没有真实归属；在每条安装保留墓碑，防止重用旧号。
                    if slot.get("state") == "tombstone":
                        for game_uid, actual in path_games.values():
                            add_device(
                                game_uid, actual, "", slot["slot"], tombstone=True
                            )
                    continue
                game_uid, actual = target
                device_uid = add_device(
                    game_uid,
                    actual,
                    slot["nativeIndex"],
                    slot["slot"],
                    tombstone=slot.get("state") == "tombstone",
                )
                mapping[(old_uid, key)] = (game_uid, device_uid)
        elif path_games:
            game_uid, actual = next(iter(path_games.values()))
            for position, index in enumerate(sorted(referenced.get(old_uid, []))):
                native = index
                extra = {}
                if actual == "general":
                    if "|" not in index:
                        continue  # 绑定阶段标记失效，其他托管仍可迁移。
                    args, address = index.rsplit("|", 1)
                    address = address.strip().replace("：", ":").replace("。", ".")
                    if not address:
                        continue
                    try:
                        arguments = shlex.split(args)
                    except ValueError:
                        continue
                    extra = {
                        "arguments": arguments,
                        "adb_address": address,
                    }
                device_uid = add_device(game_uid, actual, native, position, extra=extra)
                mapping[(old_uid, index)] = (game_uid, device_uid)

    def bind(owner, script, script_type, source):
        previous = owner.get("game", {})
        if previous.get("game_id") not in {None, "-"}:
            return
        emulator = owner.get("Emulator", {})
        game = owner.get("Game", {})
        old_uid = str(emulator.get("Id", game.get("EmulatorId", "-")))
        old_index = str(emulator.get("Index", game.get("EmulatorIndex", "-")))
        client_path = _client_path(
            script_type, script, owner if owner is not script else None
        )
        if old_uid != "-" and not client_path:
            target = mapping.get((old_uid, old_index))
            if target is None:
                reason = f"原设备不可用：{old_uid}/{old_index}"
                owner["game"] = {
                    "game_id": "-",
                    "device_id": "-",
                    "unavailable_reason": reason,
                }
                diagnostics.append({"source": source, "reason": reason})
            else:
                owner["game"] = {"game_id": target[0], "device_id": target[1]}
        elif client_path:
            try:
                info = _client_info(script_type, script, client_path)
            except (OSError, ValueError, RuntimeError) as error:
                reason = str(error)
                owner["game"] = {
                    "game_id": "-",
                    "device_id": "-",
                    "unavailable_reason": reason,
                }
                diagnostics.append({"source": source, "reason": reason})
                return
            identity = (_identity(info["path"]), *_client_launch_identity(info))
            uid = uuid5(NAMESPACE_URL, "auto-mas:client:" + json.dumps(identity))
            game_uid = add_game(
                "client",
                uid,
                info,
            )
            device_uid = add_device(game_uid, "client", "client", 0)
            owner["game"] = {"game_id": game_uid, "device_id": device_uid}
        # 旧设备字段只参与本次转换，普通运行只读取 game。
        owner.pop("Emulator", None)
        if isinstance(owner.get("Game"), dict):
            owner["Game"].pop("EmulatorId", None)
            owner["Game"].pop("EmulatorIndex", None)

    # JSON 在转换为当前模型时会丢弃旧启动字段，须在通用路径绑定之前处理。
    _convert_desktop_targets(
        scripts, games, (resolve_installation or {}).get("EndfieldGame")
    )
    for sid, script_type, script in _entries(scripts):
        old_info = script.get("info", {})
        if old_info.get("game_id") not in {None, "-"}:
            script["game"] = {
                "game_id": old_info.pop("game_id"),
                "device_id": old_info.pop("game_device_id", "-"),
            }
        bind(script, script, script_type, sid)
        for uid, _, user in _entries(_users(script)):
            bind(user, script, script_type, f"{sid}/{uid}")

    # 配置守卫基准随稳定设备 UID 转换，不能丢掉用户明确保存的设置。
    for old_uid, _, raw in _entries(emulators):
        baselines = raw.get("Info", raw.get("Data", {})).get("Baselines", {})
        baselines = json.loads(baselines) if isinstance(baselines, str) else baselines
        for index, values in baselines.items():
            target = mapping.get((old_uid, str(index)))
            if target is not None:
                games["data"][target[0]]["info"].setdefault("baselines", {})[
                    target[1]
                ] = values

    record.update(
        {
            "version": 1,
            "diagnostics": diagnostics,
            "mapping": {
                f"{uid}/{index}": list(target)
                for (uid, index), target in mapping.items()
            },
        }
    )
    io.write_file(record_path, record)
    # 文件级原子替换；配置对象始终先于引用写盘，重试使用首次备份与确定 UID。
    for name, payload in (("games.yaml", games), (script_name, scripts)):
        if name == script_name and not (backup / script_name).exists():
            # 空用户目录的脚本文档仍由已有 JSON 升级管道初始化，不能抢先创建未登记目标。
            continue
        output = root / name
        if (
            output.exists()
            and name in record.get("written", {})
            and _hash(output) != record["written"][name]
        ):
            raise ValueError(f"游戏升级目标已被修改，保留文件待处理：{name}")
        io.write_file(output, payload)
        record.setdefault("written", {})[name] = _hash(output)
        io.write_file(record_path, record)
    record["complete"] = True
    io.write_file(record_path, record)


# ── 旧 M9A 任务整理 ──

STARTUP_ENTRY = "StartUp"
SWITCH_ACCOUNT_ENTRY = "SwitchAccount"
CLOSE_ENTRY = "Close1999"
#: 由 MAS 控制、不许留在账号队列里的三类任务（按 entry）。
MANAGED_ENTRIES = frozenset({STARTUP_ENTRY, SWITCH_ACCOUNT_ENTRY, CLOSE_ENTRY})
OFFICIAL_RESOURCE_NAME = "官服"
#: ``Run.LoginMode`` 的两种取值；``Mas`` 表示 B 服登录由 MAS 完成（见 ``login.py``）。
LOGIN_MODE_PROJECT = "Project"
LOGIN_MODE_MAS = "Mas"
#: 写进用户备注的前缀，备注里有同一句就不再追加（启动整理幂等靠它）。
NOTE_TAG = "[M9A]"
_EMPTY_NOTES = ("", "无")


def supports_account_switch(
    resource: str | None, *, login_mode: str | None = None
) -> bool:
    """这个资源下 M9A 的切号任务能不能跑。

    官服沿用原有规则；``Run.LoginMode`` 为 ``Mas`` 时登录（含选号）由 MAS 完成，
    切号任务不再下发，队列里残留的切号按「资源不支持切号」的既有规则处理。
    """

    if str(login_mode or "").strip() == LOGIN_MODE_MAS:
        return False
    return str(resource or "").strip() == OFFICIAL_RESOURCE_NAME


class M9ASplitRequiredError(ValueError):
    """账号队列里有多个有效切号：M9A 一个账号对应一个账号，要先拆成多个账号。"""


def split_message(accounts: list[str]) -> str:
    """多个切号要拆用户的那句话；用户备注、启动通知、运行日志都用它。"""

    count = len(accounts)
    return (
        f"该账号队列里有 {count} 个切换账号（账号 {'、'.join(accounts)}），"
        f"M9A 一个账号对应一个账号，请拆成 {count} 个账号"
        "（每个账号在上方「账号」填一个）后才能正常运行"
    )


def replaced_account_note(old: str, new: str) -> str:
    return f"{NOTE_TAG} 原「账号」{old} 已换成队列里切换账号的目标账号 {new}"


def append_note(notes: str, message: str) -> str:
    """备注里追加一句；原来是空或「无」就直接换成这句。"""

    text = str(notes or "").strip()
    return message if text in _EMPTY_NOTES else f"{text} {message}"


@dataclass
class Settlement:
    """一份快照按规则整理后的结果。"""

    snapshot: dict[str, Any]
    changed: bool = False
    #: 移除的任务实例 id（队列顺序）。
    removed: list[str] = dataclass_field(default_factory=list)
    #: 恰好一个有效切号时要进 ``Info.Id`` 的账号；否则为空。
    account: str = ""
    #: 有效切号 ≥ 2 且保留在队列里时，各自的账号（队列顺序）。
    split_accounts: list[str] = dataclass_field(default_factory=list)


def settle_snapshot(
    snapshot: dict[str, Any],
    *,
    entry_of: Callable[[str], str],
    account_of: Callable[[str, Any], str],
    supports_switch: bool,
) -> Settlement:
    """按模块说明的规则整理一份 ``{taskOrder, taskChecked, taskOptions}``，不改入参。

    ``entry_of(task_id)`` 给出实例的 entry（重复实例 id 由调用方还原成任务名）；
    ``account_of(task_id, 该实例的选项)`` 给出切号实例的目标账号；
    ``supports_switch`` 见 :func:`supports_account_switch`。
    """

    order = [str(task_id) for task_id in snapshot.get("taskOrder") or []]
    raw_checked = snapshot.get("taskChecked")
    checked = raw_checked if isinstance(raw_checked, dict) else {}
    raw_options = snapshot.get("taskOptions")
    options = raw_options if isinstance(raw_options, dict) else {}

    switches: list[tuple[str, str]] = []  # (实例 id, 账号) —— 只收有效切号
    for task_id in order:
        if entry_of(task_id) != SWITCH_ACCOUNT_ENTRY:
            continue
        if not checked.get(task_id, False):
            continue  # 与运行期同一口径：taskChecked 里没有的算没勾
        account = str(account_of(task_id, options.get(task_id)) or "").strip()
        if account:
            switches.append((task_id, account))

    keep_switches = supports_switch and len(switches) >= 2
    removed = [
        task_id
        for task_id in order
        if entry_of(task_id) in MANAGED_ENTRIES
        and not (keep_switches and entry_of(task_id) == SWITCH_ACCOUNT_ENTRY)
    ]
    removed_set = set(removed)
    kept_order = [task_id for task_id in order if task_id not in removed_set]
    kept_set = set(kept_order)

    def keep_key(task_id: Any) -> bool:
        key = str(task_id)
        if key in removed_set:
            return False
        # 不在队列里的孤儿键：受管任务的一并清掉（保留态的切号都在队列里）
        return key in kept_set or entry_of(key) not in MANAGED_ENTRIES

    new_checked = {key: value for key, value in checked.items() if keep_key(key)}
    new_options = {key: value for key, value in options.items() if keep_key(key)}
    raw_schedules = snapshot.get("taskSchedules")
    schedules = raw_schedules if isinstance(raw_schedules, dict) else {}
    # 运行日只认整理后队列里的实例，每次都剪：实例 id 以后可能被重新入队（首份就是裸任务名），
    # 不在队列里的旧限制不能跟着回来
    new_schedules = {
        key: value for key, value in schedules.items() if str(key) in kept_set
    }
    changed = (
        bool(removed)
        or new_checked != checked
        or new_options != options
        or new_schedules != schedules
    )

    settled = dict(snapshot)
    if changed:
        settled["taskOrder"] = kept_order
        settled["taskChecked"] = new_checked
        settled["taskOptions"] = new_options
        # 实例显示名跟着实例走：移出队列的受管任务连同它一起清掉，其余原样保留；
        # 清完一条不剩就不写这个键（与前端一致，没有显示名 / 运行日的快照不带空表）
        raw_labels = snapshot.get("taskLabels")
        if isinstance(raw_labels, dict):
            kept_labels = {
                key: value
                for key, value in raw_labels.items()
                if str(key) not in removed_set
            }
            if kept_labels:
                settled["taskLabels"] = kept_labels
            else:
                settled.pop("taskLabels", None)
        if new_schedules:
            settled["taskSchedules"] = new_schedules
        else:
            settled.pop("taskSchedules", None)
    return Settlement(
        snapshot=settled,
        changed=changed,
        removed=removed,
        account=switches[0][1] if len(switches) == 1 else "",
        split_accounts=[account for _, account in switches] if keep_switches else [],
    )


@dataclass
class InfoChange:
    """整理结果落到账号 ``Info`` 上的改动。"""

    account: str | None = None
    notes: str | None = None
    #: 被队列里的切号账号取代的原「账号」（没有取代就是空串）。
    replaced_account: str = ""
    #: 这次新写进备注的拆分提示（备注里已经有同一句就是空串）。
    split_note: str = ""

    def updates(self) -> dict[str, str]:
        result: dict[str, str] = {}
        if self.account is not None:
            result["Id"] = self.account
        if self.notes is not None:
            result["Notes"] = self.notes
        return result


def settle_user_info(
    settlement: Settlement,
    *,
    account: str,
    notes: str,
    note_split: bool,
) -> InfoChange:
    """整理结果对 ``Info.Id`` / ``Info.Notes`` 的改动；``note_split`` 为假时不写拆分提示。"""

    change = InfoChange()
    current_account = str(account or "").strip()
    current_notes = str(notes or "")
    if settlement.account and settlement.account != current_account:
        change.account = settlement.account
        if current_account:
            change.replaced_account = current_account
            current_notes = append_note(
                current_notes,
                replaced_account_note(current_account, settlement.account),
            )
            change.notes = current_notes
    if settlement.split_accounts and note_split:
        message = f"{NOTE_TAG} {split_message(settlement.split_accounts)}"
        if message not in current_notes:
            change.split_note = message
            change.notes = append_note(current_notes, message)
    return change


def effective_switch_accounts(
    task_ids: Iterable[str],
    task_options: dict[str, Any],
    *,
    entry_of: Callable[[str], str],
    account_of: Callable[[str, Any], str],
) -> list[str]:
    """运行期的勾选列表里有效切号的账号（队列顺序）。"""

    accounts: list[str] = []
    for task_id in task_ids:
        if entry_of(task_id) != SWITCH_ACCOUNT_ENTRY:
            continue
        account = str(account_of(task_id, task_options.get(task_id)) or "").strip()
        if account:
            accounts.append(account)
    return accounts


def first_text_value(value: Any) -> str:
    """input 选项的值里第一个非空字符串（找不到约定字段时的兜底）。"""

    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        for item in value.values():
            text = first_text_value(item)
            if text:
                return text
    return ""


# ── 旧 M9A 配置迁移与修复 ──

# 宿主启动时（``app.core.config.manager``）就导入本模块；MFW 解析库只在真的要迁移 / 整理
# M9A 托管时才在函数里现导入，没有 M9A 托管的启动不碰它（解析库以后不在宿主里）。

m9a_logger = get_logger("M9A 迁移")


def mfw_interface_missing(stage: str) -> bool:
    """MFW 解析库（``maafw_interface``，随 MFW 插件装进插件环境）不在时记一条提示，调用方这次跳过。"""

    if importlib.util.find_spec("maafw_interface") is not None:
        return False
    m9a_logger.warning(
        f"{stage}这次跳过：没找到 MFW 解析库 maafw_interface（随 M9A 插件一起安装），"
        "装好插件后重启会再做"
    )
    return True


# 旧版 M9A 专项按名字记任务；名字随版本变过（「每日心相」→「每日心相（意志解析）」），
# 迁移时按 entry 反查。这张表只服务迁移与无 interface 降级，运行期不用。
LEGACY_ENTRY_ALIASES: dict[str, str] = {
    "每日心相（意志解析）": "Psychube",
    "每日心相": "Psychube",
    "自动深眠": "Limbo",
    "自动醒梦": "Lucidscape",
    "启动游戏": STARTUP_ENTRY,
    "关闭游戏": CLOSE_ENTRY,
    "切换账号": SWITCH_ACCOUNT_ENTRY,
}
# 没有 interface 可查时（迁移的降级路径）按 v4.9 的名字兜底。
FALLBACK_TASK_NAMES: dict[str, str] = {
    "Psychube": "每日心相（意志解析）",
    "Limbo": "自动深眠",
    "Lucidscape": "自动醒梦",
    STARTUP_ENTRY: "启动游戏",
    CLOSE_ENTRY: "关闭游戏",
    SWITCH_ACCOUNT_ENTRY: "切换账号",
}


def resolve_task_instance_name(task_id: str, valid_task_names: Collection[str]) -> str:
    """解析库同名函数（重复实例 id 还原成任务名），用到时才导入。"""

    from maafw_interface.interface.models import (
        resolve_task_instance_name as resolve,
    )

    return resolve(task_id, valid_task_names)


def _account_of(info: dict) -> str:
    """读取账号：旧版存 ``Account``，新版存加密的 ``Id``，两种都认。"""

    raw = info.get("Id") or info.get("Account") or ""
    text = raw.plaintext() if isinstance(raw, EncryptedValue) else str(raw)
    return text.strip()


LEGACY_BACKUP_SUFFIX = ".m9a-legacy-"
LEGACY_BACKUP_KEEP = 3
# 旧 Run.RunTimeLimit 是「日志停滞」阈值（默认 10 分钟），MaaFW 的是整轮硬超时；照抄会把
# 整轮跑 10 分钟就杀掉，固定成 MaaFW 的默认。
MAAFW_RUN_TIME_LIMIT = 120
# 快速配置的旧引擎自己在首尾补启动 / 关闭、按「账号」插切号，队列里这三个是陈旧数据，直接剔。
_RUNTIME_MANAGED_ENTRIES = {STARTUP_ENTRY, CLOSE_ENTRY, SWITCH_ACCOUNT_ENTRY}
# 实例文件来源先只剔首尾：旧版原样照跑实例文件，里面勾选的「切换账号」是用户自己配的，要先
# 带着选项翻译出来，再按 managed.py 的规则落地（1 个进「账号」，多个照搬并提示拆分）。
_INSTANCE_FILE_MANAGED_ENTRIES = {STARTUP_ENTRY, CLOSE_ENTRY}
# 旧前端把 input 的 default 预填进输入框、旧引擎照抄提交。只有兑换码的「占位」是哨兵（真提交会中断
# 兑换；特调声明了它不回落 default），其余 default 都是能跑的真值（自定义作战关卡的章节号 2、关卡号 6），不清。
_PREFILL_SENTINELS = frozenset({"占位"})
# 迁移通知与补救通知共用的一句：关了快速配置时旧版直接跑实例文件、不读「账号」。
_ACCOUNT_NOW_SWITCHES = (
    "「账号」在旧版不参与运行，现在会用于自动切换账号（仅官服），如果原来只是备注请清空"
)
_LEGACY_SCRIPT_KEYS = (
    "IfPsychubeDailyOnce",
    "IfSleepDreamMonthlyOnce",
    "IfAutoUpdateAfterQueue",
)
_DUPLICATE_SUFFIX = "__MAS_DUP__"


@dataclass
class MigrationReport:
    """一趟迁移的结果，给启动通知与日志用。"""

    migrated_scripts: list[str] = dataclass_field(default_factory=list)
    migrated_uids: list[str] = dataclass_field(default_factory=list)
    disabled_users: list[str] = dataclass_field(default_factory=list)
    dropped_tasks: list[str] = dataclass_field(default_factory=list)
    dropped_options: list[str] = dataclass_field(default_factory=list)
    degraded_scripts: list[str] = dataclass_field(default_factory=list)
    #: 关了快速配置、但找不到 MFAA 实例文件，退回任务队列的用户。
    instance_file_fallbacks: list[str] = dataclass_field(default_factory=list)
    #: 关了快速配置的账号：旧版不读「账号」，迁移后特调会拿它切号。
    account_switch_users: list[str] = dataclass_field(default_factory=list)
    #: 实例文件里恰好一个切号：目标账号进了「账号」（``账号（账号 a）``）。
    imported_accounts: list[str] = dataclass_field(default_factory=list)
    #: 上一项里原「账号」非空且不同、被切号账号取代的（``账号（原 c → 现 a）``）。
    replaced_accounts: list[str] = dataclass_field(default_factory=list)
    #: 实例文件里有多个切号、照搬进队列等用户拆分的（``账号：拆分提示``）。
    split_users: list[str] = dataclass_field(default_factory=list)
    backup_path: Path | None = None
    #: 迁移函数自己抛了异常：原文件已另存，后续 connect() 会按新类加载。
    failure: str = ""

    @property
    def changed(self) -> bool:
        return bool(self.migrated_scripts)

    @property
    def needs_attention(self) -> bool:
        """通知要不要用 warning 级别。"""

        return bool(
            self.failure
            or self.disabled_users
            or self.dropped_tasks
            or self.degraded_scripts
            or self.instance_file_fallbacks
            or self.account_switch_users
            or self.replaced_accounts
            or self.split_users
        )

    def summary_lines(self) -> list[str]:
        lines: list[str] = []
        if self.migrated_scripts:
            lines.append(f"已迁移 M9A 脚本：{'、'.join(self.migrated_scripts)}")
        if self.degraded_scripts:
            lines.append(
                "读不到项目 interface、按内置别名迁移（任务选项与实例文件里的「切换账号」已丢弃）："
                + "、".join(self.degraded_scripts)
            )
        if self.disabled_users:
            lines.append(
                "服务器与脚本资源不一致、已停用的账号："
                + "、".join(self.disabled_users)
            )
        if self.account_switch_users:
            lines.append(
                f"以下用户原先关闭了快速配置，{_ACCOUNT_NOW_SWITCHES}："
                + "、".join(self.account_switch_users)
            )
        if self.instance_file_fallbacks:
            lines.append(
                "关闭了快速配置但找不到 MFAA 实例文件、已改用任务队列的账号："
                + "、".join(self.instance_file_fallbacks)
            )
        lines.extend(
            managed_notice_lines(
                imported=self.imported_accounts,
                replaced=self.replaced_accounts,
                split=self.split_users,
            )
        )
        if self.dropped_tasks:
            lines.append("找不到对应任务、已丢弃：" + "、".join(self.dropped_tasks))
        if self.dropped_options:
            lines.append("找不到对应选项、已丢弃：" + "、".join(self.dropped_options))
        return lines


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------


def migrate_legacy_m9a_scripts(
    script_config_path: Path,
    *,
    global_mirror_cdk: str = "",
    now: datetime | None = None,
) -> MigrationReport:
    """启动期入口：读文件、判定、改写、备份。任何异常都只记日志，不阻断启动。"""

    report = MigrationReport()
    path = Path(script_config_path)
    if not path.is_file():
        return report
    try:
        text = path.read_text(encoding="utf-8").removeprefix("\ufeff")
        data = json.loads(text) if text.strip() else {}
    except (OSError, ValueError) as exc:
        m9a_logger.warning(f"M9A 迁移跳过：ScriptConfig.json 读取失败：{exc}")
        return report
    if not isinstance(data, dict):
        return report
    if "M9AConfig" in text and mfw_interface_missing("M9A 旧配置迁移"):
        return report

    try:
        changed = migrate_script_config_payload(
            data, report, global_mirror_cdk=global_mirror_cdk
        )
    except Exception as exc:  # noqa: BLE001 - 迁移炸了也要让程序起来
        # 「配置未改动」只保得住这一刻：紧接着 ScriptConfig.connect() 会按新类加载，
        # 旧键当场丢掉。所以失败也要先把原文件另存一份，并把失败带进启动通知。
        m9a_logger.opt(exception=True).warning(f"M9A 迁移失败：{exc}")
        # 文件没写回：出错前记下的「已迁移 / 已停用 / 已丢弃」都没落盘，一条也不能报。
        report = MigrationReport(failure=f"{type(exc).__name__}: {exc}")
        stamp = (now or datetime.now()).strftime("%Y%m%d%H%M%S")
        failed_backup = path.with_name(
            f"{path.name}{LEGACY_BACKUP_SUFFIX}failed-{stamp}.bak"
        )
        try:
            shutil.copyfile(path, failed_backup)
            report.backup_path = failed_backup
        except OSError as copy_exc:
            m9a_logger.warning(f"M9A 迁移失败后的原文件备份也失败了：{copy_exc}")
        return report
    if not changed:
        return report

    stamp = (now or datetime.now()).strftime("%Y%m%d%H%M%S")
    backup = path.with_name(f"{path.name}{LEGACY_BACKUP_SUFFIX}{stamp}.bak")
    tmp = path.with_name(f"{path.name}.m9a-migrating")
    try:
        shutil.copyfile(path, backup)
        report.backup_path = backup
        _prune_backups(path)
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=4), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        m9a_logger.opt(exception=True).warning(f"M9A 迁移写回失败，配置未改动：{exc}")
        # 与迁移函数抛异常同一口径：文件没写回，「已迁移」一条也不能报；但紧接着
        # connect() 会按新类加载、旧键当场丢掉，所以失败与备份要带进启动通知。
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return MigrationReport(
            failure=f"写回失败：{type(exc).__name__}: {exc}",
            backup_path=report.backup_path,
        )
    for line in report.summary_lines():
        m9a_logger.info(f"M9A 迁移：{line}")
    return report


def _prune_backups(path: Path) -> None:
    backups = sorted(
        path.parent.glob(f"{path.name}{LEGACY_BACKUP_SUFFIX}*.bak"),
        key=lambda item: item.name,
    )
    for stale in backups[:-LEGACY_BACKUP_KEEP]:
        try:
            stale.unlink()
        except OSError:
            pass


def migrate_script_config_payload(
    data: dict[str, Any],
    report: MigrationReport,
    *,
    global_mirror_cdk: str = "",
) -> bool:
    """对整份 ``ScriptConfig.json`` 字典就地迁移；返回有没有改动。纯逻辑，方便单测。"""

    instances = data.get("instances")
    if not isinstance(instances, list):
        return False
    changed = False
    for instance in instances:
        if not isinstance(instance, dict):
            continue
        uid = str(instance.get("uid") or "")
        payload = data.get(uid)
        if not isinstance(payload, dict):
            continue
        type_name = str(instance.get("type") or "")
        if type_name == "M9AConfig" and _is_legacy_m9a_payload(payload):
            data[uid] = migrate_legacy_script(
                payload, report, global_mirror_cdk=global_mirror_cdk, script_uid=uid
            )
            _retag_users(data[uid], "M9AUserConfig")
            report.migrated_scripts.append(_script_label(payload, uid))
            report.migrated_uids.append(uid)
            changed = True
    return changed


def _is_legacy_m9a_payload(payload: dict[str, Any]) -> bool:
    run = payload.get("Run")
    if isinstance(run, dict) and any(key in run for key in _LEGACY_SCRIPT_KEYS):
        return True
    for user in _iter_users(payload):
        task = user.get("Task")
        if isinstance(task, dict) and "Queue" in task:
            return True
    return False


def _project_root_for_detection(
    payload: dict[str, Any], uid: str, *, prefer_source: bool = False
) -> Path | None:
    """识别用的项目根：副本在就读副本（路径由托管 ID 推出），否则读来源目录。

    ``prefer_source`` 反过来先读来源目录：补救要用迁移当时读的那份 interface 重算。
    """

    candidates: list[Path] = []
    try:
        from app.core import Config

        # 视图目录 cache/mfw/<托管 uuid 前 12 位>，与项目更新插件的约定一致
        candidates.extend(
            root / "mfw" / uuid.UUID(uid).hex[:12]
            for root in (Config.cache_path, Config.data_path)
        )
    except Exception:  # noqa: BLE001 - uid 不合法就只看来源目录
        pass
    info = payload.get("Info") or {}
    source = str(info.get("Path") or "").strip() if isinstance(info, dict) else ""
    if source:
        candidates.insert(0 if prefer_source else len(candidates), Path(source))
    for candidate in candidates:
        if (candidate / "interface.json").is_file():
            return candidate
    return None


def _script_label(payload: dict[str, Any], uid: str) -> str:
    info = payload.get("Info")
    name = str(info.get("Name") or "").strip() if isinstance(info, dict) else ""
    return name or uid[:8]


def _user_data_of(payload: dict[str, Any]) -> dict[str, Any] | None:
    """脚本数据块里的账号表：``ConfigEntry.toDict`` 把子配置放在 ``SubConfigsInfo`` 下。"""

    if isinstance(payload.get("UserData"), dict):
        return payload["UserData"]
    sub = payload.get("SubConfigsInfo")
    user_data = sub.get("UserData") if isinstance(sub, dict) else None
    return user_data if isinstance(user_data, dict) else None


def _iter_users(payload: dict[str, Any]) -> list[dict[str, Any]]:
    user_data = _user_data_of(payload)
    if user_data is None:
        return []
    users: list[dict[str, Any]] = []
    for instance in user_data.get("order", user_data.get("instances")) or []:
        if not isinstance(instance, dict):
            continue
        user = user_data.get("data", user_data).get(str(instance.get("uid") or ""))
        if isinstance(user, dict):
            users.append(user)
    return users


def _retag_users(payload: dict[str, Any], type_name: str) -> None:
    user_data = _user_data_of(payload)
    if user_data is None:
        return
    for instance in user_data.get("instances") or []:
        if isinstance(instance, dict):
            instance["type"] = type_name


# ---------------------------------------------------------------------------
# 旧 M9AConfig → MaaFW 形状
# ---------------------------------------------------------------------------


class _InterfaceIndex:
    """迁移要问 interface 的几件事：entry → 任务名、任务名集合、选项定义、资源名。"""

    def __init__(self, interface: dict[str, Any] | None) -> None:
        self.available = bool(interface)
        self.task_by_name: dict[str, dict[str, Any]] = {}
        self.name_by_entry: dict[str, str] = {}
        self.options: dict[str, dict[str, Any]] = {}
        self.resources: list[str] = []
        self.adb_controller: str = ""
        if not interface:
            return
        for task in interface.get("task") or []:
            if not isinstance(task, dict) or not task.get("name"):
                continue
            name = str(task["name"])
            self.task_by_name[name] = task
            entry = str(task.get("entry") or "")
            if entry and entry not in self.name_by_entry:
                self.name_by_entry[entry] = name
        options = interface.get("option")
        if isinstance(options, dict):
            self.options = {
                str(key): value
                for key, value in options.items()
                if isinstance(value, dict)
            }
        for resource in interface.get("resource") or []:
            if isinstance(resource, dict) and resource.get("name"):
                self.resources.append(str(resource["name"]))
        for controller in interface.get("controller") or []:
            if isinstance(controller, dict) and controller.get("type") == "Adb":
                self.adb_controller = str(controller.get("name") or "")
                break

    def task_name_for_entry(self, entry: str) -> str | None:
        if self.available:
            return self.name_by_entry.get(entry)
        return FALLBACK_TASK_NAMES.get(entry)

    def resolve_task_name(self, raw_name: str) -> str | None:
        """旧队列里的名字 → 现在的任务名；先按名字，再按旧别名反查 entry。"""

        name = str(raw_name or "").strip()
        if not name:
            return None
        if not self.available:
            entry = LEGACY_ENTRY_ALIASES.get(name)
            return FALLBACK_TASK_NAMES.get(entry, name) if entry else name
        if name in self.task_by_name:
            return name
        entry = LEGACY_ENTRY_ALIASES.get(name)
        if entry:
            return self.name_by_entry.get(entry)
        return None

    def entry_of(self, task_name: str) -> str:
        task = self.task_by_name.get(task_name)
        if task is not None:
            return str(task.get("entry") or "")
        return LEGACY_ENTRY_ALIASES.get(task_name, "")

    def match_resource(self, raw_name: str) -> str | None:
        name = str(raw_name or "").strip()
        if not name:
            return None
        if not self.available:
            return name
        if name in self.resources:
            return name
        squeezed = name.replace(" ", "")
        for candidate in self.resources:
            if candidate.replace(" ", "") == squeezed:
                return candidate
        return None


def migrate_legacy_script(
    payload: dict[str, Any],
    report: MigrationReport,
    *,
    global_mirror_cdk: str = "",
    script_uid: str = "",
    settle_switches: bool = True,
) -> dict[str, Any]:
    """把一个旧 M9AConfig 数据块翻译成 MaaFW 形状（含全部用户）。

    ``settle_switches`` 为假时实例文件里的切号原样留在快照里、不按 ``managed.py`` 落地——
    只给补救用：它要拿「那版本该留下什么切号」和现状比。
    """

    info = payload.get("Info") if isinstance(payload.get("Info"), dict) else {}
    run = payload.get("Run") if isinstance(payload.get("Run"), dict) else {}
    emulator = (
        payload.get("Emulator") if isinstance(payload.get("Emulator"), dict) else {}
    )
    label = _script_label(payload, "")
    source_path = str(info.get("Path") or "").strip()
    interface = _read_interface_dict(Path(source_path)) if source_path else None
    index = _InterfaceIndex(interface)
    if not index.available:
        report.degraded_scripts.append(label or source_path or "未命名脚本")

    users = _iter_users(payload)
    resource_name = _choose_script_resource(users, index)

    daily_once: list[str] = []
    monthly_once: list[str] = []
    if _truthy(run.get("IfPsychubeDailyOnce")):
        name = index.task_name_for_entry("Psychube")
        if name:
            daily_once.append(name)
    if _truthy(run.get("IfSleepDreamMonthlyOnce")):
        for entry in ("Limbo", "Lucidscape"):
            name = index.task_name_for_entry(entry)
            if name:
                monthly_once.append(name)

    source, cdk = _seed_update_source(source_path, global_mirror_cdk)
    migrated: dict[str, Any] = {
        "Info": {
            "Name": str(info.get("Name") or "新 M9A 脚本"),
            "ProjectLabel": "",
            "Path": source_path,
            "Controller": index.adb_controller,
            "Resource": resource_name or "",
        },
        "Emulator": {
            "Id": str(emulator.get("Id") or "-"),
            "Index": str(emulator.get("Index") or "-"),
        },
        "Run": {
            "ProxyTimesLimit": _int(run.get("ProxyTimesLimit"), 0),
            "RunTimesLimit": _int(run.get("RunTimesLimit"), 3),
            "RunTimeLimit": MAAFW_RUN_TIME_LIMIT,
            "DailyOnceTasks": json.dumps(daily_once, ensure_ascii=False),
            "WeeklyOnceTasks": "[]",
            "MonthlyOnceTasks": json.dumps(monthly_once, ensure_ascii=False),
        },
        "Update": {
            "AutoUpdateMode": "AfterRun"
            if _truthy(run.get("IfAutoUpdateAfterQueue"))
            else "Off",
            "Source": source,
            "Channel": "stable",
            "MirrorChyanCDK": cdk,
        },
        "SubConfigsInfo": {
            "UserData": _migrate_users(
                payload,
                users,
                index,
                resource_name,
                label,
                script_uid,
                report,
                settle_switches=settle_switches,
            )
        },
    }
    return migrated


def _choose_script_resource(users: list[dict[str, Any]], index: _InterfaceIndex) -> str:
    """启用账号里出现最多的服务器；没有启用账号取全部；并列取先出现的。"""

    def resource_of(user: dict[str, Any]) -> str:
        info = user.get("Info")
        return str(info.get("Resource") or "").strip() if isinstance(info, dict) else ""

    enabled = [u for u in users if _truthy((u.get("Info") or {}).get("Status", True))]
    pool = enabled or users
    counter: Counter[str] = Counter()
    order: list[str] = []
    for user in pool:
        name = resource_of(user)
        if not name:
            continue
        if name not in counter:
            order.append(name)
        counter[name] += 1
    if not counter:
        return ""
    best = max(counter.values())
    chosen = next(name for name in order if counter[name] == best)
    return index.match_resource(chosen) or chosen


def _migrate_users(
    payload: dict[str, Any],
    users: list[dict[str, Any]],
    index: _InterfaceIndex,
    script_resource: str,
    script_label: str,
    script_uid: str,
    report: MigrationReport,
    *,
    settle_switches: bool = True,
) -> dict[str, Any]:
    user_data = _user_data_of(payload)
    if user_data is None:
        return {"instances": []}
    migrated: dict[str, Any] = {"instances": []}
    for instance in user_data.get("instances") or []:
        if not isinstance(instance, dict):
            continue
        uid = str(instance.get("uid") or "")
        user = user_data.get(uid)
        if not isinstance(user, dict):
            continue
        migrated["instances"].append({"uid": uid, "type": "M9AUserConfig"})
        migrated[uid] = _migrate_user(
            user,
            index,
            script_resource,
            script_label,
            payload,
            script_uid,
            uid,
            report,
            settle_switches=settle_switches,
        )
    return migrated


def _migrate_user(
    user: dict[str, Any],
    index: _InterfaceIndex,
    script_resource: str,
    script_label: str,
    script_payload: dict[str, Any],
    script_uid: str,
    user_uid: str,
    report: MigrationReport,
    *,
    settle_switches: bool = True,
) -> dict[str, Any]:
    info = user.get("Info") if isinstance(user.get("Info"), dict) else {}
    data = user.get("Data") if isinstance(user.get("Data"), dict) else {}
    notify = user.get("Notify") if isinstance(user.get("Notify"), dict) else {}
    name = str(info.get("Name") or "新账号")
    status = _truthy(info.get("Status", True))
    notes = str(info.get("Notes") or "无")

    user_resource = index.match_resource(str(info.get("Resource") or ""))
    raw_resource = str(info.get("Resource") or "").strip()
    if (
        raw_resource
        and script_resource
        and (user_resource or raw_resource) != script_resource
    ):
        status = False
        notes = (
            f"[迁移] 原服务器「{raw_resource}」与脚本资源「{script_resource}」不一致，已停用；"
            f"请新建 M9A 脚本（资源选 {raw_resource}）后重建该账号。"
            + ("" if notes in ("", "无") else f" {notes}")
        )
        report.disabled_users.append(f"{script_label} / {name}")

    snapshot = _build_snapshot(
        user, index, script_payload, script_uid, user_uid, script_label, report
    )
    account = _account_of(info)
    switch_supported = supports_account_switch(
        script_resource, login_mode=_login_mode(script_payload)
    )
    # 关了快速配置时旧版原样跑实例文件、不读「账号」；迁移后特调只看账号非空、资源支持切号就补切号。
    # 实例文件里本来就勾了切号的，目标账号下面会收进「账号」，行为不变；没勾的要提醒一句。
    if (
        status
        and account.strip()
        and not _truthy(info.get("IfQuickConfig", True))
        and switch_supported
        and not _has_switch_account(snapshot["taskOrder"], index)
    ):
        report.account_switch_users.append(f"{script_label} / {name}")
    if settle_switches:
        settlement = _settle_with_index(
            snapshot, index, supports_switch=switch_supported
        )
        snapshot = settlement.snapshot
        change = settle_user_info(
            settlement, account=account, notes=notes, note_split=True
        )
        account = change.account if change.account is not None else account
        notes = change.notes if change.notes is not None else notes
        _record_settlement(
            f"{script_label} / {name}",
            settlement,
            change,
            imported=report.imported_accounts,
            replaced=report.replaced_accounts,
            split=report.split_users,
        )

    period_records = {
        "daily": {},
        "weekly": {},
        "monthly": {},
    }
    psychube = index.task_name_for_entry("Psychube")
    limbo = index.task_name_for_entry("Limbo")
    lucidscape = index.task_name_for_entry("Lucidscape")
    if psychube and data.get("LastPsychubeDate"):
        period_records["daily"][psychube] = str(data["LastPsychubeDate"])
    if limbo and data.get("LastLimboMonth"):
        period_records["monthly"][limbo] = str(data["LastLimboMonth"])
    if lucidscape and data.get("LastLucidscapeMonth"):
        period_records["monthly"][lucidscape] = str(data["LastLucidscapeMonth"])

    migrated: dict[str, Any] = {
        "Info": {
            "Name": name,
            "Status": status,
            "RemainedDay": _int(info.get("RemainedDay"), -1),
            "IfScriptBeforeTask": _truthy(info.get("IfScriptBeforeTask")),
            "ScriptBeforeTask": str(info.get("ScriptBeforeTask") or ""),
            "IfScriptAfterTask": _truthy(info.get("IfScriptAfterTask")),
            "ScriptAfterTask": str(info.get("ScriptAfterTask") or ""),
            "Notes": notes,
            "Tag": str(info.get("Tag") or "[ ]"),
            "Id": account,
            "Password": "",
        },
        "Task": {
            "SelectedPreset": "",
            "TaskSnapshot": json.dumps(snapshot, ensure_ascii=False),
        },
        "Data": {
            "LastProxyDate": str(data.get("LastProxyDate") or "2000-01-01"),
            "ProxyTimes": _int(data.get("ProxyTimes"), 0),
            "LastProxyStatus": "未知",
            "PeriodTaskRecords": json.dumps(period_records, ensure_ascii=False),
        },
        "Notify": {
            key: notify[key]
            for key in (
                "Enabled",
                "IfSendStatistic",
                "IfSendMail",
                "ToAddress",
                "IfServerChan",
                "ServerChanKey",
            )
            if key in notify
        },
    }
    # 自定义 Webhook 是用户下的子配置，两边同形，整块照搬。
    sub = user.get("SubConfigsInfo")
    if isinstance(sub, dict) and isinstance(sub.get("Notify_CustomWebhooks"), dict):
        migrated["SubConfigsInfo"] = {
            "Notify_CustomWebhooks": sub["Notify_CustomWebhooks"]
        }
    return migrated


# ---------------------------------------------------------------------------
# 队列 → 快照
# ---------------------------------------------------------------------------


def _build_snapshot(
    user: dict[str, Any],
    index: _InterfaceIndex,
    script_payload: dict[str, Any],
    script_uid: str,
    user_uid: str,
    script_label: str,
    report: MigrationReport,
) -> dict[str, Any]:
    items, source = _legacy_queue_items(user, script_payload, script_uid, user_uid)
    order: list[str] = []
    checked: dict[str, bool] = {}
    options: dict[str, Any] = {}
    seen: Counter[str] = Counter()
    user_label = (
        f"{script_label} / {str((user.get('Info') or {}).get('Name') or user_uid[:8])}"
    )
    if source == "queue_fallback":
        report.instance_file_fallbacks.append(user_label)
    # 快速配置的旧引擎自己在首尾补启动 / 关闭、按「账号」插切号，队列里这三个是陈旧数据；
    # 实例文件则原样照跑，其中的切号留下（选项要靠 interface 翻译，读不到就只能照旧剔掉）。
    managed_entries = (
        _INSTANCE_FILE_MANAGED_ENTRIES
        if source == "instance_file" and index.available
        else _RUNTIME_MANAGED_ENTRIES
    )
    for raw_name, raw_options in items:
        task_name = index.resolve_task_name(raw_name)
        if not task_name:
            report.dropped_tasks.append(f"{user_label}：{raw_name}")
            continue
        if index.entry_of(task_name) in managed_entries:
            continue  # 由特调运行期补
        task = index.task_by_name.get(task_name) or {}
        groups = task.get("group") or []
        if isinstance(groups, str):
            groups = [groups]
        if any("standalone" in str(group) for group in groups):
            continue
        seen[task_name] += 1
        task_id = (
            task_name
            if seen[task_name] == 1
            else f"{task_name}{_DUPLICATE_SUFFIX}{seen[task_name] - 1}"
        )
        order.append(task_id)
        checked[task_id] = True
        if index.available and raw_options:
            translated = _translate_options(raw_options, index, user_label, report)
            if translated:
                options[task_id] = translated
        elif raw_options and not index.available:
            report.dropped_options.append(f"{user_label}：{task_name}（无 interface）")
    return {"taskOrder": order, "taskChecked": checked, "taskOptions": options}


def _legacy_queue_items(
    user: dict[str, Any],
    script_payload: dict[str, Any],
    script_uid: str,
    user_uid: str,
) -> tuple[
    list[tuple[str, list[dict[str, Any]]]],
    Literal["instance_file", "queue", "queue_fallback"],
]:
    """旧用户的任务来源：快速配置关闭时是 MFAA 实例文件，否则是 ``Task.Queue``。

    第二个返回值是来源；``queue_fallback`` 表示关了快速配置、却找不到实例文件，退回了任务队列。
    """

    info = user.get("Info") if isinstance(user.get("Info"), dict) else {}
    source: Literal["instance_file", "queue", "queue_fallback"] = "queue"
    if not _truthy(info.get("IfQuickConfig", True)):
        instance_items = _instance_file_items(
            user, script_payload, script_uid, user_uid
        )
        if instance_items is not None:
            return instance_items, "instance_file"
        source = "queue_fallback"
    task = user.get("Task") if isinstance(user.get("Task"), dict) else {}
    raw = task.get("Queue")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw.strip() else []
        except ValueError:
            raw = []
    if not isinstance(raw, list):
        return [], source
    items: list[tuple[str, list[dict[str, Any]]]] = []
    for entry in raw:
        if isinstance(entry, str):
            items.append((entry, []))
        elif isinstance(entry, dict) and entry.get("name"):
            raw_options = entry.get("options")
            items.append(
                (
                    str(entry["name"]),
                    [o for o in raw_options if isinstance(o, dict)]
                    if isinstance(raw_options, list)
                    else [],
                )
            )
    return items, source


def _has_switch_account(task_order: list[str], index: _InterfaceIndex) -> bool:
    """快照的任务列表里有没有「切换账号」（按 entry 判，重复实例 id 先还原成任务名）。"""

    return any(
        index.entry_of(resolve_task_instance_name(task_id, index.task_by_name))
        == SWITCH_ACCOUNT_ENTRY
        for task_id in task_order
    )


def _settle_with_index(
    snapshot: dict[str, Any], index: _InterfaceIndex, *, supports_switch: bool
) -> Settlement:
    """按 ``managed.py`` 的规则整理一份快照（interface 是字典形状的迁移索引）。"""

    def entry_of(task_id: str) -> str:
        return index.entry_of(resolve_task_instance_name(task_id, index.task_by_name))

    def account_of(task_id: str, options: Any) -> str:
        if not isinstance(options, dict):
            return ""
        found = _account_field_of(
            index, resolve_task_instance_name(task_id, index.task_by_name)
        )
        if found is not None:
            value = options.get(found[0])
            if isinstance(value, dict):
                return str(value.get(found[1]) or "").strip()
            return first_text_value(value)
        return first_text_value(options)

    return settle_snapshot(
        snapshot,
        entry_of=entry_of,
        account_of=account_of,
        supports_switch=supports_switch,
    )


def _account_field_of(index: _InterfaceIndex, task_name: str) -> tuple[str, str] | None:
    """切号任务第一个 input 选项与它的第一个输入字段（与 ``arrange._account_field`` 同口径）。"""

    task = index.task_by_name.get(task_name) or {}
    raw_options = task.get("option") if isinstance(task, dict) else None
    for option_name in raw_options if isinstance(raw_options, list) else []:
        definition = index.options.get(str(option_name)) or {}
        if definition.get("type") != "input":
            continue
        inputs = definition.get("inputs")
        if isinstance(inputs, list) and inputs and isinstance(inputs[0], dict):
            return str(option_name), str(inputs[0].get("name") or "账号")
    return None


def _record_settlement(
    label: str,
    settlement: Settlement,
    change: InfoChange,
    *,
    imported: list[str],
    replaced: list[str],
    split: list[str],
) -> None:
    """整理结果进通知清单：导入的账号、被取代的原账号、新写了拆分提示的用户。"""

    if change.account is not None:
        if change.replaced_account:
            replaced.append(
                f"{label}（原 {change.replaced_account} → 现 {change.account}）"
            )
        else:
            imported.append(f"{label}（账号 {change.account}）")
    if change.split_note:
        split.append(f"{label}：{split_message(settlement.split_accounts)}")


def managed_notice_lines(
    *,
    cleaned: Collection[str] = (),
    imported: Collection[str],
    replaced: Collection[str],
    split: Collection[str],
) -> list[str]:
    """受管任务整理的通知行；迁移、补救、启动整理共用。"""

    lines: list[str] = []
    if cleaned:
        lines.append(
            "「启动游戏」「切换账号」「关闭游戏」改由 MAS 按上方信息自动加入（启动在前、"
            "切号紧跟、关闭在最后），已从这些用户的任务队列里移除："
            + "、".join(cleaned)
        )
    if imported:
        lines.append(
            "任务队列里「切换账号」的目标账号已填进上方「账号」：" + "、".join(imported)
        )
    if replaced:
        lines.append(
            "以下用户的「账号」与任务队列里切换账号的目标账号不同，已改用后者"
            "（之前实际切换的就是它），原值记进了备注：" + "、".join(replaced)
        )
    lines.extend(split)
    return lines


def _instance_file_items(
    user: dict[str, Any],
    script_payload: dict[str, Any],
    script_uid: str,
    user_uid: str,
) -> list[tuple[str, list[dict[str, Any]]]] | None:
    """旧「配置来源」三态对应的 MFAA 实例文件里 ``default_check`` 为真的任务。"""

    info = user.get("Info") if isinstance(user.get("Info"), dict) else {}
    base = (
        _utils_constants.normalize_base_source(info.get("Base") or info.get("Mode"))
        or _utils_constants.BASE_INDEPENDENT
    )
    source_path = str((script_payload.get("Info") or {}).get("Path") or "").strip()
    candidates: list[Path] = []
    from app.core import Config

    if base == _utils_constants.BASE_SHARED and script_uid:
        candidates.append(
            Config.data_path / script_uid / "Default" / "ConfigFile" / "default.json"
        )
    elif base == _utils_constants.BASE_NATIVE and source_path:
        instances_dir = Path(source_path) / "config" / "instances"
        candidates.append(instances_dir / "default.json")
        if instances_dir.is_dir():
            only = [p for p in instances_dir.glob("*.json")]
            if len(only) == 1:
                candidates.append(only[0])
    elif script_uid:
        candidates.append(
            Config.data_path / script_uid / user_uid / "ConfigFile" / "default.json"
        )
    for candidate in candidates:
        if not candidate.is_file():
            continue
        try:
            content = json.loads(
                candidate.read_text(encoding="utf-8").removeprefix("\ufeff")
            )
        except (OSError, ValueError):
            continue
        task_items = content.get("TaskItems") if isinstance(content, dict) else None
        if not isinstance(task_items, list):
            continue
        items: list[tuple[str, list[dict[str, Any]]]] = []
        for item in task_items:
            if not isinstance(item, dict) or not _truthy(item.get("default_check")):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            raw_options = (
                item.get("option") if isinstance(item.get("option"), list) else []
            )
            items.append((name, [o for o in raw_options if isinstance(o, dict)]))
        return items
    return None


def _translate_options(
    raw_options: list[dict[str, Any]],
    index: _InterfaceIndex,
    user_label: str,
    report: MigrationReport,
) -> dict[str, Any]:
    """旧 ``{name, index, selected_cases?, input_values?/data?, sub_options?}`` → ``{选项名: 值}``。"""

    translated: dict[str, Any] = {}
    for raw in raw_options:
        name = str(raw.get("name") or "").strip()
        definition = index.options.get(name)
        if not name or definition is None:
            report.dropped_options.append(f"{user_label}：{name or '(空)'}")
            continue
        option_type = str(definition.get("type") or "select")
        cases = (
            definition.get("cases") if isinstance(definition.get("cases"), list) else []
        )
        if option_type == "checkbox":
            selected = raw.get("selected_cases")
            if isinstance(selected, list):
                translated[name] = [str(item) for item in selected]
            elif selected is not None:
                report.dropped_options.append(f"{user_label}：{name}（勾选值格式不对）")
        elif option_type == "input":
            values = raw.get("data") if "data" in raw else raw.get("input_values")
            if isinstance(values, dict):
                translated[name] = _clean_input_values(definition, values)
            elif values is not None:
                report.dropped_options.append(f"{user_label}：{name}（输入值格式不对）")
        else:
            position = _int(raw.get("index"), 0)
            if 0 <= position < len(cases) and isinstance(cases[position], dict):
                case_name = cases[position].get("name")
                if case_name is not None:
                    translated[name] = str(case_name)
            else:
                report.dropped_options.append(f"{user_label}：{name}（index 越界）")
        sub_options = raw.get("sub_options")
        if isinstance(sub_options, list):
            translated.update(
                _translate_options(
                    _nested_options(sub_options, cases), index, user_label, report
                )
            )
    return translated


def _nested_options(sub_options: list[Any], cases: list[Any]) -> list[dict[str, Any]]:
    """把 ``sub_options`` 展平成真正的选项条目。

    MFAAvalonia 给 checkbox 选项写的 ``sub_options`` 是**各个 case 的容器**（名字就是 case 名，
    勾选状态另存在 ``selected_cases`` 里），不是选项；把它们当选项去查会一条条报「找不到」，
    把没丢的勾选说成丢了。case 容器自己再带的 ``sub_options`` 才是挂在该 case 下的选项。
    """

    case_names = {
        str(case.get("name") or "")
        for case in cases
        if isinstance(case, dict) and case.get("name") is not None
    }
    flattened: list[dict[str, Any]] = []
    for entry in sub_options:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("name") or "") in case_names:
            inner = entry.get("sub_options")
            if isinstance(inner, list):
                flattened.extend(o for o in inner if isinstance(o, dict))
            continue
        flattened.append(entry)
    return flattened


def _clean_input_values(
    definition: dict[str, Any], values: dict[str, Any]
) -> dict[str, str]:
    """input 选项的值转成字符串，只清掉预填进来的哨兵 default（兑换码的「占位」）。

    旧前端把 ``default`` 预填进输入框，旧引擎也照抄提交；真提交「占位」会中断兑换，所以清成
    空串——M9A 把这个字段声明为不回落 default（``rules.M9A_NO_DEFAULT_FALLBACK_INPUTS``），
    空串就原样下发、不会回落成「占位」。别的 default 是能跑的真值（自定义作战关卡的章节号 2、
    关卡号 6），保留原值（清掉也会被引擎回落成同一个 default）。
    """

    defaults = _input_defaults(definition)
    cleaned: dict[str, str] = {}
    for key, value in values.items():
        text = "" if value is None else str(value)
        if text in _PREFILL_SENTINELS and defaults.get(str(key)) == text:
            text = ""
        cleaned[str(key)] = text
    return cleaned


def _input_defaults(definition: dict[str, Any] | None) -> dict[str, str]:
    """input 选项各字段在 interface 里声明的 ``default``（``{字段名: 值}``）。"""

    defaults: dict[str, str] = {}
    raw_inputs = definition.get("inputs") if isinstance(definition, dict) else None
    for item in raw_inputs if isinstance(raw_inputs, list) else []:
        if isinstance(item, dict) and item.get("name") is not None:
            defaults[str(item["name"])] = str(item.get("default") or "")
    return defaults


# ---------------------------------------------------------------------------
# 更新源推导与工具函数
# ---------------------------------------------------------------------------


#: EncryptValidator 解不开密文时写回的占位值，不是可用的 CDK。
_CORRUPT_SECRET_PLACEHOLDER = "数据损坏, 请重新设置"


def _seed_update_source(source_path: str, global_mirror_cdk: str) -> tuple[str, str]:
    """MFAA config.json 的 DownloadCDK → MAS 全局 CDK → GitHub。"""

    if source_path:
        config_path = Path(source_path) / "config" / "config.json"
        try:
            content = json.loads(
                config_path.read_text(encoding="utf-8").removeprefix("\ufeff")
            )
        except (OSError, ValueError):
            content = None
        if isinstance(content, dict):
            cdk = str(content.get("DownloadCDK") or "").strip()
            if cdk:
                return "MirrorChyan", cdk
    global_cdk = str(global_mirror_cdk or "").strip()
    if global_cdk and _CORRUPT_SECRET_PLACEHOLDER not in global_cdk:
        return "MirrorChyan", global_cdk
    return "GitHub", ""


def _read_interface_dict(root: Path) -> dict[str, Any] | None:
    """按 MaaFW 的加载器读 interface（含 import 合并）；读不到返回 None。"""

    return _dump_interface(_read_interface_model(root))


def _read_interface_model(root: Path) -> Any | None:
    try:
        from maafw_interface.interface.service import (
            MaaFWInterfaceService,
        )

        return MaaFWInterfaceService().load(root)
    except Exception:  # noqa: BLE001 - 迁移只能降级，不能炸
        return None


def _dump_interface(model: Any | None) -> dict[str, Any] | None:
    if model is None:
        return None
    try:
        return model.model_dump(mode="json")
    except Exception:  # noqa: BLE001
        return None


def _truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().casefold() in {"1", "true", "yes", "on"}
    return bool(value)


def _int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# 补救：v5.6.0-beta.1 迁移丢掉的东西
# ---------------------------------------------------------------------------

#: 补救看过备份就在 ``ScriptConfig.json`` 旁留这个标记，此后不再做：用户后来自己删掉的切号、
#: 清空的值不能再被补回来。
REPAIR_MARKER_SUFFIX = ".m9a-repaired"
REPAIR_BACKUP_SUFFIX = ".m9a-repair-"


@dataclass
class RepairReport:
    """一次补救的结果，给启动通知与日志用。"""

    restored_inputs: list[str] = dataclass_field(default_factory=list)
    #: 实例文件里恰好一个切号：目标账号找回进了「账号」（``账号（账号 a）``）。
    restored_accounts: list[str] = dataclass_field(default_factory=list)
    #: 上一项里原「账号」非空且不同、被切号账号取代的（``账号（原 c → 现 a）``）。
    replaced_accounts: list[str] = dataclass_field(default_factory=list)
    #: 实例文件里有多个切号：原样补回任务队列，等用户拆分（拆分提示由启动整理写）。
    restored_switches: list[str] = dataclass_field(default_factory=list)
    #: 升级后改过任务列表或「账号」、切号不自动找回的账号（带原来的目标账号）。
    manual_switches: list[str] = dataclass_field(default_factory=list)
    account_switch_users: list[str] = dataclass_field(default_factory=list)
    #: 来源目录与内嵌副本都读不到 interface、没法按备份核对的脚本。
    unchecked_scripts: list[str] = dataclass_field(default_factory=list)
    backup_path: Path | None = None

    @property
    def needs_notice(self) -> bool:
        return bool(
            self.restored_inputs
            or self.restored_accounts
            or self.replaced_accounts
            or self.restored_switches
            or self.manual_switches
            or self.account_switch_users
            or self.unchecked_scripts
        )

    def summary_lines(self) -> list[str]:
        lines: list[str] = []
        if self.restored_inputs:
            lines.append(
                "升级时被清空的输入值（如自定义作战关卡的章节号、关卡号）已按迁移前的备份找回："
                + "、".join(self.restored_inputs)
            )
        if self.restored_accounts:
            lines.append(
                "升级时丢掉的「切换账号」（关闭快速配置时在 M9A 里配的）已找回，"
                "目标账号填进了上方「账号」，由 MAS 自动切换："
                + "、".join(self.restored_accounts)
            )
        lines.extend(
            managed_notice_lines(imported=(), replaced=self.replaced_accounts, split=())
        )
        if self.restored_switches:
            lines.append(
                "升级时丢掉的多个「切换账号」已原样补回任务队列，需要拆成多个账号才能运行"
                "（见「M9A 任务队列已按新规则整理」通知）："
                + "、".join(self.restored_switches)
            )
        if self.manual_switches:
            lines.append(
                "以下用户升级后改过任务列表或「账号」，「切换账号」的目标账号没有自动找回，"
                "需要的话请填进上方「账号」：" + "、".join(self.manual_switches)
            )
        if self.account_switch_users:
            lines.append(
                f"以下用户原先关闭了快速配置，{_ACCOUNT_NOW_SWITCHES}："
                + "、".join(self.account_switch_users)
            )
        if self.unchecked_scripts:
            lines.append(
                "以下脚本读不到项目文件，没能按迁移前的备份核对，请检查自定义作战关卡的"
                "章节号、关卡号与「切换账号」：" + "、".join(self.unchecked_scripts)
            )
        return lines

    def notice(self) -> dict[str, Any]:
        lines = self.summary_lines()
        if self.backup_path is not None:
            lines.append(f"补救前的配置已备份为 {self.backup_path.name}")
        return {
            "level": "warning"
            if self.manual_switches
            or self.account_switch_users
            or self.unchecked_scripts
            or self.replaced_accounts
            or self.restored_switches
            else "info",
            "title": "已找回 M9A 升级时丢掉的设置"
            if self.restored_inputs or self.restored_accounts or self.restored_switches
            else "M9A 升级后请确认设置",
            "lines": lines,
        }


def repair_m9a_migration_losses(
    script_config_path: Path,
    *,
    skip_uids: Collection[str] = (),
    now: datetime | None = None,
) -> RepairReport:
    """启动期入口：按迁移备份补回 v5.6.0-beta.1 迁移丢掉的东西，只做一次。

    那版迁移把等于 interface default 的输入值一律清空（自定义作战关卡的章节号 2、关卡号 6
    也在内），还把实例文件里勾选的「切换账号」当成首尾任务剔掉了。原料还在
    ``ScriptConfig.json.m9a-legacy-*.bak`` 里，补法见 ``repair_script_config_payload``。

    必须排在 ``migrate_legacy_m9a_scripts`` 之后、``ScriptConfig.connect()`` 之前；``skip_uids``
    传这次启动刚迁过的脚本，它们用的就是修好的迁移，通知也已经发过。没有迁移备份就什么都
    不做；看过备份就留标记，哪怕这次没东西可补。出错只记日志，下次启动再试。
    """

    report = RepairReport()
    path = Path(script_config_path)
    marker = path.with_name(f"{path.name}{REPAIR_MARKER_SUFFIX}")
    if marker.exists() or not path.is_file():
        return report
    failed_prefix = f"{path.name}{LEGACY_BACKUP_SUFFIX}failed-"
    backups = sorted(
        (
            item
            for item in path.parent.glob(f"{path.name}{LEGACY_BACKUP_SUFFIX}*.bak")
            if not item.name.startswith(failed_prefix)
        ),
        key=lambda item: item.name,
        reverse=True,
    )
    if not backups:
        return report
    if mfw_interface_missing("M9A 迁移补救"):
        return report

    tmp = path.with_name(f"{path.name}.m9a-repairing")
    try:
        data = json.loads(path.read_text(encoding="utf-8").removeprefix("\ufeff"))
        legacy_scripts = {
            uid: payload
            for uid, payload in _collect_legacy_scripts(backups).items()
            if uid not in skip_uids
        }
        changed = isinstance(data, dict) and repair_script_config_payload(
            data, legacy_scripts, report
        )
        stamp = now or datetime.now()
        if changed:
            backup = path.with_name(
                f"{path.name}{REPAIR_BACKUP_SUFFIX}{stamp.strftime('%Y%m%d%H%M%S')}.bak"
            )
            shutil.copyfile(path, backup)
            report.backup_path = backup
            tmp.write_text(
                json.dumps(data, ensure_ascii=False, indent=4), encoding="utf-8"
            )
            os.replace(tmp, path)
        marker.write_text(
            json.dumps(
                {
                    "repairedAt": stamp.isoformat(timespec="seconds"),
                    "lines": report.summary_lines(),
                },
                ensure_ascii=False,
                indent=4,
            ),
            encoding="utf-8",
        )
    except Exception as exc:  # noqa: BLE001 - 补救失败不该挡住启动
        m9a_logger.opt(exception=True).warning(f"M9A 迁移补救失败，下次启动再试：{exc}")
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return RepairReport()
    for line in report.summary_lines():
        m9a_logger.info(f"M9A 迁移补救：{line}")
    return report


def _collect_legacy_scripts(backups: list[Path]) -> dict[str, dict[str, Any]]:
    """从新到旧读迁移备份，每个 M9A 脚本取最新一份迁移前的旧数据块。"""

    legacy: dict[str, dict[str, Any]] = {}
    for backup in backups:
        try:
            content = json.loads(
                backup.read_text(encoding="utf-8").removeprefix("\ufeff")
            )
        except (OSError, ValueError):
            continue
        if not isinstance(content, dict):
            continue
        for instance in content.get("instances") or []:
            if not isinstance(instance, dict) or instance.get("type") != "M9AConfig":
                continue
            uid = str(instance.get("uid") or "")
            payload = content.get(uid)
            if (
                uid not in legacy
                and isinstance(payload, dict)
                and _is_legacy_m9a_payload(payload)
            ):
                legacy[uid] = payload
    return legacy


def repair_script_config_payload(
    data: dict[str, Any],
    legacy_scripts: dict[str, dict[str, Any]],
    report: RepairReport,
) -> bool:
    """按迁移前的旧数据块就地补 ``data``，返回有没有改动。

    用修好的迁移把旧数据块重算一遍当答案，逐个账号与现状比，只动两类地方：

    1. input 字段：答案里的值等于 interface default（beta.1 就是清的这种）、现状是空的 → 填回；
       用户升级后自己填过的不动。
    2. 「切换账号」：答案里有、现状一个都没有 → 按 ``managed.py`` 的规则落地：恰好一个有效切号
       就把目标账号填进「账号」（不回队列）；多个（官服）时现状的任务顺序恰好等于答案去掉切号，
       才按答案原位补回队列等用户拆分。用户升级后改过「账号」，或多个切号时调过顺序、增删过
       任务，就不猜，提醒用户自己填。
    """

    changed = False
    for instance in data.get("instances") or []:
        if not isinstance(instance, dict) or instance.get("type") != "M9AConfig":
            continue
        uid = str(instance.get("uid") or "")
        payload = data.get(uid)
        legacy = legacy_scripts.get(uid)
        user_data = _user_data_of(payload) if isinstance(payload, dict) else None
        if legacy is None or user_data is None:
            continue
        script_label = _script_label(payload, uid)
        # 用迁移当时读的来源目录重算，答案才和那版的输出逐项对得上；来源目录删了就退到副本
        # （副本里也有 interface 与原生来源用的 config/instances）
        root = _project_root_for_detection(legacy, uid, prefer_source=True)
        index = _InterfaceIndex(_read_interface_dict(root) if root else None)
        if root is None or not index.available:
            report.unchecked_scripts.append(script_label)  # 认不出 default 与切号，不猜
            continue
        answer_source = copy.deepcopy(legacy)
        if isinstance(answer_source.get("Info"), dict):
            answer_source["Info"]["Path"] = str(root)
        # 切号不在答案里落地：要拿「那版本该留下什么切号」和现状比
        answer = migrate_legacy_script(
            answer_source, MigrationReport(), script_uid=uid, settle_switches=False
        )
        answer_users = _user_data_of(answer) or {}
        legacy_users = _user_data_of(legacy) or {}
        supports_switch = supports_account_switch(
            (payload.get("Info") or {}).get("Resource"), login_mode=_login_mode(payload)
        )
        for user_uid, user in user_data.items():
            answer_user = answer_users.get(user_uid)
            if not isinstance(user, dict) or not isinstance(answer_user, dict):
                continue
            info = user.get("Info") if isinstance(user.get("Info"), dict) else {}
            legacy_info = (legacy_users.get(user_uid) or {}).get("Info") or {}
            label = f"{script_label} / {str(info.get('Name') or user_uid[:8])}"
            account = _account_of(info)
            # 升级后自己填了别的「账号」：补回实例文件里的切号会压过它，交给用户决定
            account_changed = account != _account_of(legacy_info)
            answer_snapshot = _load_snapshot(
                (answer_user.get("Task") or {}).get("TaskSnapshot")
            )
            if _repair_user_snapshot(
                user,
                answer_user,
                index,
                keep_account=bool(account and account_changed),
                supports_switch=supports_switch,
                label=label,
                report=report,
            ):
                changed = True

            # 旧版不读的「账号」beta.1 起被拿去切号了，补一句提醒（判据同迁移）；升级后
            # 自己改过账号的，是有意要切，不提醒；实例文件里本来就配了切号的，「账号」
            # 已经是（或该是）那个切号的目标账号，也不提醒
            if (
                supports_switch
                and _truthy(info.get("Status", True))
                and account
                and not account_changed
                and not _truthy(legacy_info.get("IfQuickConfig", True))
                and not _has_switch_account(
                    list((answer_snapshot or {}).get("taskOrder") or []), index
                )
            ):
                report.account_switch_users.append(label)
    return changed


def _repair_user_snapshot(
    user: dict[str, Any],
    answer_user: dict[str, Any],
    index: _InterfaceIndex,
    *,
    keep_account: bool,
    supports_switch: bool,
    label: str,
    report: RepairReport,
) -> bool:
    """单个账号的两类补救；队列有改动就写回 ``user`` 的 ``Task.TaskSnapshot``，账号写 ``Info``。

    ``keep_account`` 为真（用户升级后自己改了「账号」）时切号不自动找回，只提醒。
    """

    task = user.get("Task")
    current = (
        _load_snapshot(task.get("TaskSnapshot")) if isinstance(task, dict) else None
    )
    answer = _load_snapshot((answer_user.get("Task") or {}).get("TaskSnapshot"))
    if current is None or answer is None or not isinstance(task, dict):
        return False
    current_options = current.setdefault("taskOptions", {})
    answer_options = answer.get("taskOptions") or {}
    if not isinstance(current_options, dict) or not isinstance(answer_options, dict):
        return False

    # 一、被清空的 input 字段
    restored = False
    for task_id, answer_task_options in answer_options.items():
        current_task_options = current_options.get(task_id)
        if not isinstance(answer_task_options, dict) or not isinstance(
            current_task_options, dict
        ):
            continue
        for option_name, answer_value in answer_task_options.items():
            current_value = current_task_options.get(option_name)
            if not isinstance(answer_value, dict) or not isinstance(
                current_value, dict
            ):
                continue
            defaults = _input_defaults(index.options.get(option_name))
            for field_name, text in answer_value.items():
                if (
                    text
                    and text == defaults.get(field_name)
                    and not current_value.get(field_name)
                ):
                    current_value[field_name] = text
                    restored = True
    if restored:
        report.restored_inputs.append(label)

    # 二、被剔掉的切换账号：按 managed.py 落地——一个进「账号」，多个（官服）原样回队列
    switched = False
    account_restored = False
    answer_order = [str(task_id) for task_id in answer.get("taskOrder") or []]
    switch_ids = [
        task_id for task_id in answer_order if _has_switch_account([task_id], index)
    ]
    current_order = current.get("taskOrder")
    if (
        switch_ids
        and isinstance(current_order, list)
        and not _has_switch_account(current_order, index)
    ):
        settlement = _settle_with_index(answer, index, supports_switch=supports_switch)
        accounts = [
            str(value)
            for task_id in switch_ids
            for option_value in (answer_options.get(task_id) or {}).values()
            if isinstance(option_value, dict)
            for value in option_value.values()
            if str(value).strip()
        ]
        manual_line = (
            f"{label}（原目标账号：{'、'.join(accounts)}）" if accounts else label
        )
        if settlement.account:
            if keep_account:
                report.manual_switches.append(manual_line)
            else:
                info = user.get("Info")
                if not isinstance(info, dict):
                    info = user["Info"] = {}
                change = settle_user_info(
                    settlement,
                    account=_account_of(info),
                    notes=str(info.get("Notes") or ""),
                    note_split=False,
                )
                if change.account is not None:  # 「账号」已经是它就没什么可找回的
                    info.update(change.updates())
                    if change.replaced_account:
                        report.replaced_accounts.append(
                            f"{label}（原 {change.replaced_account} → 现 {settlement.account}）"
                        )
                    report.restored_accounts.append(
                        f"{label}（账号 {settlement.account}）"
                    )
                    account_restored = True
        elif settlement.split_accounts:
            if not keep_account and current_order == [
                task_id for task_id in answer_order if task_id not in switch_ids
            ]:
                current["taskOrder"] = answer_order
                checked = current.setdefault("taskChecked", {})
                for task_id in switch_ids:
                    checked[task_id] = True
                    if task_id in answer_options:
                        current_options[task_id] = answer_options[task_id]
                report.restored_switches.append(label)
                switched = True
            else:
                report.manual_switches.append(manual_line)
        # 没有有效切号（没勾或账号空）、或多个切号但资源不是官服（从来没生效过）：无可找回

    if restored or switched:
        task["TaskSnapshot"] = json.dumps(current, ensure_ascii=False)
    return restored or switched or account_restored


def _load_snapshot(raw: Any) -> dict[str, Any] | None:
    """``Task.TaskSnapshot`` 的 JSON 串 → 字典；空串或坏数据返回 None。"""

    try:
        snapshot = json.loads(raw) if isinstance(raw, str) and raw.strip() else None
    except ValueError:
        return None
    return snapshot if isinstance(snapshot, dict) else None


# ---------------------------------------------------------------------------
# 每次启动：受管任务整理（启动游戏 / 切换账号 / 关闭游戏不留在账号队列里）
# ---------------------------------------------------------------------------

MANAGED_BACKUP_SUFFIX = ".m9a-managed-"
MANAGED_BACKUP_KEEP = 3


@dataclass
class ManagedEntriesReport:
    """一次受管任务整理的结果，给启动通知与日志用。"""

    #: 队列里的受管任务被移除的用户。
    cleaned_users: list[str] = dataclass_field(default_factory=list)
    imported_accounts: list[str] = dataclass_field(default_factory=list)
    replaced_accounts: list[str] = dataclass_field(default_factory=list)
    #: 新写了拆分提示的账号（整行文案）。
    split_users: list[str] = dataclass_field(default_factory=list)
    backup_path: Path | None = None

    @property
    def needs_notice(self) -> bool:
        return bool(
            self.cleaned_users
            or self.imported_accounts
            or self.replaced_accounts
            or self.split_users
        )

    def summary_lines(self) -> list[str]:
        return managed_notice_lines(
            cleaned=self.cleaned_users,
            imported=self.imported_accounts,
            replaced=self.replaced_accounts,
            split=self.split_users,
        )

    def notice(self) -> dict[str, Any]:
        lines = self.summary_lines()
        if self.backup_path is not None:
            lines.append(f"整理前的配置已备份为 {self.backup_path.name}")
        return {
            "level": "warning"
            if self.split_users or self.replaced_accounts
            else "info",
            "title": "M9A 任务队列已按新规则整理",
            "lines": lines,
        }


def normalize_m9a_managed_entries(
    script_config_path: Path,
    *,
    registered_types: Collection[str],
    backup_dir: Path | None = None,
    now: datetime | None = None,
) -> ManagedEntriesReport:
    """启动期入口：全部 M9A 用户按 ``managed.py`` 的规则整理一遍，幂等，改了才写盘。

    排在迁移与补救之后、``ScriptConfig.connect()`` 之前（同样改原始 JSON）。读不到 interface
    的脚本这次跳过（视图还没建时下次启动再整理；运行期同一口径，不会跑错）。出错只记日志。
    """

    report = ManagedEntriesReport()
    path = Path(script_config_path)
    backup_dir = backup_dir or path.parent.parent / "backup/migrations"
    if "M9AConfig" not in registered_types or not path.is_file():
        return report
    tmp = path.with_name(f"{path.name}.m9a-normalizing")
    try:
        raw = path.read_bytes()
        if b"M9AConfig" not in raw:
            return report  # 没有 M9A 脚本就不读 interface
        if mfw_interface_missing("M9A 受管任务整理"):
            return report
        from app.utils import io as _utils_io

        data = _utils_io.read_dict_file(path)
        if not isinstance(data, dict) or not normalize_script_config_payload(
            data, report
        ):
            return report
        stamp = (now or datetime.now()).strftime("%Y%m%d%H%M%S")
        backup = backup_dir / f"{path.name}{MANAGED_BACKUP_SUFFIX}{stamp}.bak"
        backup_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, backup)
        report.backup_path = backup
        _prune_managed_backups(backup.parent / path.name)
        _utils_io.write_file(tmp, data, format=path.suffix)
        os.replace(tmp, path)
    except Exception as exc:  # noqa: BLE001 - 整理失败不该挡住启动，运行期照样按规则跑
        m9a_logger.opt(exception=True).warning(
            f"M9A 受管任务整理失败，下次启动再试：{exc}"
        )
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return ManagedEntriesReport()
    for line in report.summary_lines():
        m9a_logger.info(f"M9A 受管任务整理：{line}")
    return report


def _login_mode(payload: dict[str, Any]) -> str:
    """脚本的 ``Run.LoginMode``（原始 JSON 版）；缺省按项目自登录处理。"""

    run = payload.get("Run") if isinstance(payload.get("Run"), dict) else {}
    return str(run.get("LoginMode") or "").strip()


def _run_resource(model: Any, payload: dict[str, Any]) -> str | None:
    """脚本运行时实际生效的资源：与建运行计划同一个 ``resolve_run_selection``（原始 JSON 版）。"""

    from maafw_interface.runner.run_plan import (
        resolve_run_selection,
    )

    info = payload.get("Info") if isinstance(payload.get("Info"), dict) else {}
    emulator = (
        payload.get("Emulator") if isinstance(payload.get("Emulator"), dict) else {}
    )
    _, resource = resolve_run_selection(
        model,
        configured_controller=str(info.get("Controller") or ""),
        emulator_selected=str(emulator.get("Id") or "-") != "-",
        configured_resource=str(info.get("Resource") or ""),
    )
    return resource


def _prune_managed_backups(path: Path) -> None:
    backups = sorted(
        path.parent.glob(f"{path.name}{MANAGED_BACKUP_SUFFIX}*.bak"),
        key=lambda item: item.name,
    )
    for stale in backups[:-MANAGED_BACKUP_KEEP]:
        try:
            stale.unlink()
        except OSError:
            pass


def normalize_script_config_payload(
    data: dict[str, Any], report: ManagedEntriesReport
) -> bool:
    """对整份 ``ScriptConfig.json`` 字典就地整理全部 M9A 用户；返回有没有改动。"""

    changed = False
    for instance in data.get("order", data.get("instances")) or []:
        if not isinstance(instance, dict) or instance.get("type") != "M9AConfig":
            continue
        uid = str(instance.get("uid") or "")
        payload = data.get("data", data).get(uid)
        user_data = _user_data_of(payload) if isinstance(payload, dict) else None
        if not isinstance(payload, dict) or user_data is None:
            continue
        if not any(
            _load_snapshot((user.get("Task") or {}).get("TaskSnapshot"))
            for user in _iter_users(payload)
        ):
            continue  # 没有一个账号有队列：不必读 interface
        root = _project_root_for_detection(payload, uid)
        model = _read_interface_model(root) if root else None
        index = _InterfaceIndex(_dump_interface(model))
        if model is None or not index.available:
            m9a_logger.info(
                f"M9A 受管任务整理跳过「{_script_label(payload, uid)}」：读不到项目 interface"
            )
            continue
        script_label = _script_label(payload, uid)
        switch_supported = supports_account_switch(
            _run_resource(model, payload), login_mode=_login_mode(payload)
        )
        for user_uid in [
            str(item.get("uid") or "")
            for item in user_data.get("order", user_data.get("instances")) or []
            if isinstance(item, dict)
        ]:
            user = user_data.get("data", user_data).get(user_uid)
            if isinstance(user, dict) and _normalize_user(
                user,
                index,
                supports_switch=switch_supported,
                label=f"{script_label} / {str((user.get('Info') or {}).get('Name') or user_uid[:8])}",
                report=report,
            ):
                changed = True
    return changed


def _normalize_user(
    user: dict[str, Any],
    index: _InterfaceIndex,
    *,
    supports_switch: bool,
    label: str,
    report: ManagedEntriesReport,
) -> bool:
    task = user.get("Task")
    snapshot = (
        _load_snapshot(task.get("TaskSnapshot")) if isinstance(task, dict) else None
    )
    if snapshot is None or not isinstance(task, dict):
        return False
    info = user.get("Info")
    if not isinstance(info, dict):
        info = {}
    settlement = _settle_with_index(snapshot, index, supports_switch=supports_switch)
    change = settle_user_info(
        settlement,
        account=_account_of(info),
        notes=str(info.get("Notes") or ""),
        note_split=True,
    )
    updates = change.updates()
    if not settlement.changed and not updates:
        return False
    if settlement.changed:
        task["TaskSnapshot"] = json.dumps(settlement.snapshot, ensure_ascii=False)
        # 只移除了一个切号、账号已写进「账号」的，「已填进账号」那一行就说清了，不再重复
        only_absorbed_switch = change.account is not None and all(
            _has_switch_account([task_id], index) for task_id in settlement.removed
        )
        if settlement.removed and not only_absorbed_switch:
            report.cleaned_users.append(label)
    if updates:
        user["Info"] = {**info, **updates}
    _record_settlement(
        label,
        settlement,
        change,
        imported=report.imported_accounts,
        replaced=report.replaced_accounts,
        split=report.split_users,
    )
    return True
