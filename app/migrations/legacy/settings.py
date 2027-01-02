"""执行会话、游戏父绑定、工具设置与账号 Webhook 迁移。"""

from __future__ import annotations

import shutil
import uuid
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.config import (
    config_manager,
)
from app.models.config import GlobalConfig, ScriptEntry
from app.models.config.setting import DESKTOP_SESSION_TARGET_LIMIT
from app.plugin.runtime.legacy_game_config import (
    collection_entries as _entries,
)
from app.plugin.runtime.legacy_game_config import (
    legacy_users as _users,
)
from app.utils import get_logger, io
from app.utils import io as _utils_io
from app.utils.common.security import normalize_stored_secret

if TYPE_CHECKING:
    from app.core.config.manager import AppConfig

from .games import _endfield_cn_account
from .io_helpers import MIGRATION_RECORD, _digest, is_blank_file

logger = get_logger("数据升级")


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
