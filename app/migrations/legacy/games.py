"""v2.4 → v2.5 游戏对象、设备绑定与桌面目标迁移。"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import sys
from collections import Counter
from collections.abc import Callable, Mapping
from copy import deepcopy
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import NAMESPACE_URL, UUID, uuid5

from app.config.types import normalize_path_input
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
)
from app.utils import get_logger, io

if TYPE_CHECKING:
    pass

from .io_helpers import is_blank_file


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

logger = get_logger("数据升级")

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


def _desktop_game(games, sid, title, path, *, replace_uid):
    """复用已识别的安装。仅转换当前托管独占的旧进程，不能改动共享目标。"""
    tag = "EndfieldGame" if path else "WinProcessGame"
    identity = _identity(path) if path else sid
    uid = str(uuid5(NAMESPACE_URL, f"auto-mas:{tag}:{identity}"))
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
