"""插件化文档准备、历史原件备份、必需插件判定与适配配置迁移。"""

from __future__ import annotations

from collections.abc import Iterator
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any

from packaging.version import InvalidVersion, Version

from app.plugin.runtime.legacy_game_config import (
    collection_entries as _entries,
)
from app.plugin.runtime.version_plugins import (
    bundled_plugins,
    config_signal_adapter_minimum,
)
from app.plugin.types import PluginCodeDrift, PluginState
from app.utils import get_logger
from app.utils import io as _utils_io

if TYPE_CHECKING:
    from app.core.business_readiness import MissingPlugin, MissingPluginReason
    from app.models.config import PluginRegistryCollection

from .games import configured_game_plugins, configured_tool_plugins
from .io_helpers import _read_collection, is_blank_file, preserve_pre_upgrade

GENERAL_ADAPTER_NAME = "general_adapter"

logger = get_logger("数据升级")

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
