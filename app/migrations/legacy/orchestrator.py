"""宿主数据升级编排：通过声明式版本流水线驱动各阶段迁移与检查点。"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Awaitable, Callable
from contextlib import closing
from typing import TYPE_CHECKING

from app.config import (
    ConfigCollection,
    ConfigEntry,
    NodeState,
    config_manager,
)
from app.core.business_readiness import business_stage
from app.core.config.layout import (
    finish_layout,
    migrate_layout,
    migrate_maafw_layout,
    migrate_windows_credentials,
)
from app.models.config import BAAHConfig, GlobalConfig
from app.plugin.runtime.version_plugins import (
    bundled_plugins,
)
from app.utils import environment as _utils_environment
from app.utils import get_logger
from app.utils import io as _utils_io
from app.utils.common.startup_timing import startup_stage

if TYPE_CHECKING:
    from app.core.config.manager import AppConfig

from ..pipeline import build_data_version_pipeline
from .games import (
    migrate_desktop_targets,
    migrate_game_documents,
    required_desktop_plugins,
    required_game_plugins,
)
from .io_helpers import (
    CONFIG_FILES,
    MIGRATION_RECORD,
    is_blank_file,
    preserve_pre_upgrade,
)
from .legacy_json import (
    _clear_legacy_history,
    _legacy_community_plugins,
    convert_legacy,
    upgrade_json_configs,
    upgrade_legacy_data,
)
from .m9a import (
    migrate_legacy_m9a_scripts,
    normalize_m9a_managed_entries,
    repair_m9a_migration_losses,
)
from .plugins import (
    MAAEND_ADAPTER_NAME,
    MAAFW_FAMILY_PLUGINS,
    OKNTE_ADAPTER_NAME,
    activate_adapter_plugins,
    backup_legacy_adapter_users,
    backup_legacy_baah,
    backup_legacy_general_documents,
    backup_legacy_maaend_documents,
    backup_legacy_maafw_documents,
    backup_legacy_oknte_documents,
    backup_legacy_okww,
    backup_legacy_zzzod_users,
    migrate_adapter_configs,
    prepare_plugin_documents,
    required_adapter_plugins,
)
from .retirements import _prepare_active_documents, retire_general_plans
from .settings import (
    _absorb_legacy_execution_session,
    _settle_m9a_migration,
    legacy_tool_settings,
    migrate_account_webhooks,
    migrate_execution_sessions,
    migrate_game_parent_bindings,
    migrate_tool_settings,
)

logger = get_logger("数据升级")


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
    # 按声明式版本主链逐段推进检查点：任一步骤失败则停在上一成功版本。
    pipeline = build_data_version_pipeline(
        clear_legacy_history=lambda ctx: asyncio.to_thread(_clear_legacy_history, ctx),
    )
    version = await pipeline.run_checkpoints(
        current=version,
        database_path=config.database_path,
        context=config,
    )

    await asyncio.to_thread(
        finish_layout, config, config.config_path / MIGRATION_RECORD, maafw_layout
    )
    if m9a_migration is not None and (m9a_migration.changed or m9a_migration.failure):
        await _settle_m9a_migration(config, m9a_migration)
    for result in (m9a_repair, m9a_managed):
        if result is not None and result.needs_notice:
            config.startup_notices.append(result.notice())
