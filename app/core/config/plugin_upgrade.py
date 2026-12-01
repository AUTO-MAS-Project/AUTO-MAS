"""主程序从内置专项切换至插件实现的一次性配置升级。"""

from __future__ import annotations

from collections.abc import Iterator
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any

from packaging.version import Version

from app.config import ConfigEntry
from app.core.config.upgrade import is_blank_file, preserve_pre_upgrade
from app.plugin.types import PluginCodeDrift, PluginState
from app.utils import io as _utils_io
from app.utils.common.secret_format import SecretUnavailableError

if TYPE_CHECKING:
    from app.models.config import PluginRegistryCollection


MAAEND_ADAPTER_NAME = "maaend_adapter"
OKNTE_ADAPTER_NAME = "oknte_adapter"

# 只列入已经完成插件化的专项；后续专项迁移随对应的数据升级段落扩展。
_ADAPTER_PLUGINS = {
    "BetterGIConfig": ("bettergi_adapter", "auto-mas-bettergi-adapter"),
    "SrcConfig": ("src_adapter", "auto-mas-src-adapter"),
    "WhimboxConfig": ("whimbox_adapter", "auto-mas-whimbox-adapter"),
    "MaaConfig": ("maa_adapter", "auto-mas-maa-adapter"),
    "MaaPluginConfig": ("maa_adapter", "auto-mas-maa-adapter"),
    "MaaPlanConfig": ("maa_adapter", "auto-mas-maa-adapter"),
    "MaaPluginPlanConfig": ("maa_adapter", "auto-mas-maa-adapter"),
    "HSRConfig": ("hsr_adapter", "auto-mas-hsr-adapter"),
    "OkwwConfig": ("okww_adapter", "auto-mas-okww-adapter"),
    "OkwwPlanConfig": ("okww_adapter", "auto-mas-okww-adapter"),
    "BAAHConfig": ("baah_adapter", "auto-mas-baah-adapter"),
    "ZzzOdConfig": ("zzzod_adapter", "auto-mas-zzzod-adapter"),
    "MaaFWConfig": ("maafw_adapter", "auto-mas-maafw-adapter"),
    "M9AConfig": ("m9a_adapter", "auto-mas-m9a-adapter"),
    "MSSConfig": ("mss_adapter", "auto-mas-mss-adapter"),
    "MSSPlanConfig": ("mss_adapter", "auto-mas-mss-adapter"),
    # MaaEnd 切换插件提供：旧档里的托管与计划表由适配器接手，缺插件要补装。
    "MaaEndConfig": (MAAEND_ADAPTER_NAME, "auto-mas-maaend-adapter"),
    "MaaEndPlanConfig": (MAAEND_ADAPTER_NAME, "auto-mas-maaend-adapter"),
    # OkNte 切换插件提供：旧档里的托管与计划表由适配器接手，缺插件要补装。
    "OkNteConfig": (OKNTE_ADAPTER_NAME, "auto-mas-oknte-adapter"),
    "OkNtePlanConfig": (OKNTE_ADAPTER_NAME, "auto-mas-oknte-adapter"),
}
# MFW 一族（通用 MFW、M9A、MSS）改由插件提供后，首次接手前备份的托管与计划表类型。
MAAFW_FAMILY_TYPE_NAMES = frozenset(
    {"MaaFWConfig", "M9AConfig", "MSSConfig", "MSSPlanConfig"}
)
MAAFW_FAMILY_PLUGINS = frozenset({"maafw_adapter", "m9a_adapter", "mss_adapter"})
_ADAPTER_PLUGIN_NAMES = frozenset(target[0] for target in _ADAPTER_PLUGINS.values())
# 宿主内置托管要的库：托管类型 → 需求。它们不是插件，不进注册表，只随启动前的共享环境
# 准备装进插件环境；只写下限，和依赖同一个库的插件按各自范围共存。
_HOST_LIBRARIES: dict[str, str] = {}
_MINIMUM_ADAPTER_VERSIONS = {
    "maa_adapter": Version("0.1.4"),
    "mumu_adapter": Version("0.1.1"),
    "ldplayer_adapter": Version("0.1.1"),
    "baah_adapter": Version("0.1.0"),
    "okww_adapter": Version("0.1.0"),
    "zzzod_adapter": Version("0.1.1"),
    # 0.3 起插件之间只经宿主的服务调用；0.2.x 的专项直接导入的模块，在 0.3 的服务插件里
    # 已经没有，两代不能混装，所以三个专项的下限提到 0.3.0。
    "maafw_adapter": Version("0.3.0"),
    "m9a_adapter": Version("0.3.0"),
    "mss_adapter": Version("0.3.0"),
}


def adapter_package(config_type: str) -> str | None:
    """已插件化的托管或计划表类型由哪个发行包提供；不认识的类型返回 None。"""
    target = _ADAPTER_PLUGINS.get(config_type)
    return target[1] if target else None


def automatic_plugin_packages(
    required: dict[str, str], registry: PluginRegistryCollection, uninstalled: list[str]
) -> dict[str, str]:
    """已升级的数据只补装首次接手或仍希望启用的插件；发现新包前读取持久意图。"""
    packages = {
        name: package
        for name, package in required.items()
        if (
            record.info.enabled
            if (record := registry.by_name(name)) is not None
            else name not in uninstalled
        )
    }
    # 引擎依赖 HSR 托管的服务；用户停用托管后不能经引擎依赖把它重新启用。
    if "hsr_adapter" in required and "hsr_adapter" not in packages:
        packages.pop("hsr_m7a", None)
        packages.pop("hsr_sra", None)
    return packages


def adapter_plugin_types(name: str) -> set[str]:
    """某个专项插件接手的托管与计划表类型；不是专项插件时为空集。"""
    return {kind for kind, target in _ADAPTER_PLUGINS.items() if target[0] == name}


def _indexed_entries(config_path: Path) -> Iterator[tuple[str, Any]]:
    """只遍历活动集合索引。HSR 的引擎路径从同一索引对应的托管读取。"""
    for name in ("ScriptConfig.json", "PlanConfig.json", "scripts.yaml", "plans.yaml"):
        path = config_path / name
        if not path.is_file() or is_blank_file(path):
            continue
        document = _utils_io.read_dict_file(path)
        entries = document.get("data", document)
        for item in document.get("order", document.get("instances", [])):
            yield (
                item["type"],
                entries.get(item.get("uid")) if isinstance(entries, dict) else None,
            )


def required_adapter_plugins(config_path: Path) -> dict[str, str]:
    """按旧托管及计划索引识别升级所需插件，不扫描备份或业务字段中的字符串。"""
    required = {}
    for kind, entry in _indexed_entries(config_path):
        if target := _ADAPTER_PLUGINS.get(kind):
            required[target[0]] = target[1]
        if kind == "HSRConfig" and isinstance(entry, dict):
            info = entry.get("Info", {})
            if isinstance(info, dict):
                for engine in ("M7A", "SRA"):
                    path = info.get(f"{engine}Path")
                    if isinstance(path, str) and path.strip():
                        required[f"hsr_{engine.lower()}"] = (
                            f"auto-mas-hsr-{engine.lower()}"
                        )
    # v1.8 之前仍按目录保存专项，尚无聚合集合索引。
    if any(config_path.glob("MaaConfig/*/config.json")) or any(
        config_path.glob("MaaPlanConfig/*/config.json")
    ):
        required["maa_adapter"] = "auto-mas-maa-adapter"
    if any(config_path.glob("WhimboxConfig/*/config.json")):
        required["whimbox_adapter"] = "auto-mas-whimbox-adapter"
    if any(config_path.glob("BetterGIConfig/*/config.json")):
        required["bettergi_adapter"] = "auto-mas-bettergi-adapter"
    return required


def required_minimum_versions(config_path: Path) -> dict[str, Version]:
    """存量配置要的专项插件里带版本下限的那些：插件 ID → 下限。

    启动前的共享环境准备按它把低于下限的已装专项（连同同族）升上来；仍没达标的，
    插件管理器这一轮不启用它，免得旧类接手配置。
    """
    return {
        name: _MINIMUM_ADAPTER_VERSIONS[name]
        for name in required_adapter_plugins(config_path)
        if name in _MINIMUM_ADAPTER_VERSIONS
    }


def required_host_libraries(config_path: Path) -> list[str]:
    """配置里的宿主内置托管要装进插件环境的库（需求串）；没有这类托管时为空。"""
    types = {kind for kind, _ in _indexed_entries(config_path)}
    return sorted(
        {requirement for kind, requirement in _HOST_LIBRARIES.items() if kind in types}
    )


# 版本没达标、这一轮不接手配置时给用户看的原因。
BELOW_MINIMUM_RESTART = "新版本已准备好，重启后生效"
BELOW_MINIMUM_FAILED = "插件版本过低，升级没有完成"


async def install_adapter_plugins(required: dict[str, str]) -> None:
    """在领域集合激活前复用插件安装及启用入口，失败时中止配置升级。"""
    for name, package in required.items():
        await install_adapter_plugin(name, package)


async def install_adapter_plugin(name: str, package: str) -> None:
    """确保适配插件已安装、加载并启用。"""
    from app.core import Config, Plugin
    from app.models.config import PluginMeta

    if name in {MAAEND_ADAPTER_NAME, OKNTE_ADAPTER_NAME}:
        from app.plugin.runtime import discover

        # 开发目录里的专项插件可能还没进旧注册表，先发现本地插件，再决定是否下载。
        await discover.refresh()
    record = Config.plugin_registry.by_name(name)
    minimum = _MINIMUM_ADAPTER_VERSIONS.get(name)
    needs_upgrade = (
        minimum is not None
        and record is not None
        and record.info.source == "installed"
        and record.info.version
        and Version(record.info.version) < minimum
    )
    # 专项的旧版本不能接手配置，要等新版代码就绪。
    hold = bool(needs_upgrade) and name in _ADAPTER_PLUGIN_NAMES
    if (
        record is None
        or needs_upgrade
        or record.info.code_drift == PluginCodeDrift.PACKAGE_REMOVED
        or record._project_dir is None
        or not (record._project_dir / record.info.import_name).is_dir()
    ):
        try:
            result = await Plugin.install(
                PluginMeta.build(info={"plugin_name": name, "package_name": package}),
                minimum_version=minimum,
            )
        except Exception as error:
            if hold:
                raise RuntimeError(f"{BELOW_MINIMUM_FAILED}：{error}") from error
            raise
        if hold and (result or {}).get("restart_required"):
            # 新版本只在候选目录里，进程里加载的仍是旧版本：不启用、不接手，等重启。
            raise RuntimeError(BELOW_MINIMUM_RESTART)
        record = Config.plugin_registry.by_name(name)
    if record is None:
        raise RuntimeError(f"适配插件安装后未登记：{name}")
    if record._plugin_cls is None:
        await Plugin.load(record)
    if record.info.state != PluginState.ENABLED:
        await Plugin.enable(record)
    if record.info.state != PluginState.ENABLED:
        raise RuntimeError(f"适配插件未启用：{name}")


def _has_legacy_adapter_entry(collection: dict[str, Any], kind: str) -> bool:
    """内置托管和账号只有 Info，插件保存后还会写入 SDK 的 info。"""
    order = collection.get("order", collection.get("instances"))
    if not isinstance(order, list):
        return kind in {"BAAHUserConfig", "OkwwUserConfig", "HSRUserConfig"}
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
        if kind in {"BAAHConfig", "OkwwConfig", "HSRConfig"}:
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


def backup_legacy_hsr(config_path: Path, database_path: Path) -> None:
    """首次由 HSR 插件接管时保存原托管、账号和同一时点的数据库。"""
    _backup_legacy_adapter(
        config_path,
        database_path,
        "legacy-hsr-plugin",
        {"scripts.yaml": "HSRConfig", "ScriptConfig.json": "HSRConfig"},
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
        document = _utils_io.read_dict_file(path)
        changed = convert(document)
        index = document.get("order", document.get("instances", []))
        entries = document.get("data", document)
        for item in index:
            if item["type"] != "MaaConfig":
                continue
            update = entries[item["uid"]].setdefault("Update", {})
            if "TakeoverMigrationVersion" not in update:
                update["TakeoverMigrationVersion"] = 0
                changed = True
            if "ChannelMigrationVersion" not in update and "Channel" not in update:
                update["ChannelMigrationVersion"] = 0
                changed = True
        if changed:
            backup = config_path / "legacy-plugin" / name
            if not backup.exists():
                _utils_io.atomic_write(backup, path.read_bytes())
            _utils_io.write_file(path, document)


async def migrate_maa_update_channel(config: Any, *, data_path: Path) -> None:
    """旧脚本首次升级沿用原配置通道；持久化后只服从用户的新选择。"""
    if config.Update.ChannelMigrationVersion:
        return
    from app.task.proxy_helpers import (
        CONFIG_BASE_NATIVE,
        CONFIG_BASE_SHARED,
        read_config_base,
    )

    # 此时所需插件已经安装并加载；仅复用正常更新业务的只读识别能力，
    # 不再由插件声明迁移钩子或负责迁移写入。
    software = import_module("maa_adapter.updates.software.service")
    install = config.Info.Path
    root = data_path / str(config.uid)
    directories = []
    for user_id, user in config.UserData.items():
        if not user.Info.Status or user.Info.RemainedDay == 0:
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
            {"Update": {"Channel": channel, "ChannelMigrationVersion": 1}}
        ),
        check_visibility=False,
    )


def _has_mirror_cdk(entry: ConfigEntry) -> bool:
    cdk = entry.stored_secret("Update", "MirrorChyanCDK")
    try:
        return bool(cdk.plaintext().strip())
    except SecretUnavailableError:
        # 换机或钥匙串锁定时仍沿用已配置 CDK 的接管偏好。
        return bool(cdk.ciphertext())


async def migrate_adapter_configs(config: Any) -> None:
    """仅在主程序插件化升级段落中迁移已有托管，按现有标记保持重试幂等。"""
    from app.core import Plugin

    for script in config.ScriptConfig.values():
        decl = Plugin.script_decl(script)
        if decl is None or decl.script_type.__name__ != "MaaConfig":
            continue
        if not script.Update.TakeoverMigrationVersion:
            enabled = _has_mirror_cdk(script) or _has_mirror_cdk(config.setting)
            values = {"TakeoverMigrationVersion": 1}
            if enabled:
                values["TakeoverEnabled"] = True
            await script.update(type(script).model_validate({"Update": values}))
        await migrate_maa_update_channel(script, data_path=config.data_path)
