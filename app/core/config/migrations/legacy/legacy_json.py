"""v1.x 分段升级、旧聚合 JSON → YAML 转换与旧历史清理。"""

from __future__ import annotations

import json
import shutil
import sqlite3
import uuid
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, get_args
from uuid import UUID

from app.config import (
    ConfigCollection,
    ConfigEntry,
    ExportContext,
)
from app.config.fields import is_encrypted_model_field, is_reactive_model_field
from app.config.fields.hints import migrate_legacy_collections, migrate_legacy_fields
from app.config.types import TzMarker
from app.models.config import ScriptEntry
from app.models.config.shared import local_timezone
from app.plugin.runtime.version_plugins import (
    bundled_plugins,
)
from app.utils import UTC4, get_logger, looks_like_dpapi_blob
from app.utils import io as _utils_io

if TYPE_CHECKING:
    from app.core.config.manager import AppConfig

from .io_helpers import (
    CONFIG_FILES,
    MIGRATION_RECORD,
    LegacyEntryMigrations,
    _digest,
    is_blank_file,
)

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
