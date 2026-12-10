"""旧游戏配置迁移和求解预检共用的只读规则。"""

import json
from collections.abc import Iterator
from typing import Any

RECORD = ".game-migration-v1.json"
PLUGINS = {
    "mumu": ("mumu_adapter", "auto-mas-mumu-adapter", "MuMuGame", "MuMuDevice"),
    "ldplayer": (
        "ldplayer_adapter",
        "auto-mas-ldplayer-adapter",
        "LDPlayerGame",
        "LDPlayerDevice",
    ),
    "avd": (
        "mod_avd_adapter",
        "auto-mas-mod-avd-adapter",
        "ModAvdGame",
        "ModAvdDevice",
    ),
    "general": (
        "general_emulator_adapter",
        "auto-mas-general-emulator-adapter",
        "GeneralGame",
        "GeneralDevice",
    ),
    "client": (
        "win_process_adapter",
        "auto-mas-win-process-adapter",
        "WinProcessGame",
        "WinProcessDevice",
    ),
}


def collection_entries(
    document: dict[str, Any],
) -> Iterator[tuple[str, str, dict[str, Any]]]:
    data = document.get("data", document)
    order = document.get("order", document.get("instances", []))
    if not isinstance(order, list) or not isinstance(data, dict):
        raise ValueError("配置集合的索引或数据无效")
    for item in order:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("type"), str)
            or "uid" not in item
        ):
            raise ValueError("配置集合的索引项无效")
        uid = str(item["uid"])
        if not isinstance(body := data.get(uid), dict):
            raise ValueError("配置集合的索引项缺少数据")
        yield uid, item["type"], body


def legacy_users(script: dict[str, Any]) -> dict[str, Any]:
    nested = script.get("SubConfigsInfo")
    if not isinstance(nested, dict):
        nested = {}
    users = script.get(
        "users", script.get("UserData", nested.get("users", nested.get("UserData", {})))
    )
    return users if isinstance(users, dict) else {}


def legacy_list(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value or []


def legacy_client_path(kind: str, script: dict, user: dict | None = None) -> str | None:
    raw_game = script.get("Game")
    game = raw_game if isinstance(raw_game, dict) else {}
    if user is not None:
        if kind == "BetterGIConfig":
            config = user.get("Switch")
            return config.get("GamePath") or None if isinstance(config, dict) else None
        if kind == "ZzzOdConfig":
            config = user.get("Game")
            return config.get("GamePath") or None if isinstance(config, dict) else None
        return None
    if kind == "ZzzOdConfig":
        return game.get("Path") or None
    if kind in {"MaaFWConfig", "M9AConfig", "MSSConfig"}:
        return game.get("LaunchPath") or None
    if kind == "GeneralConfig" and game.get("Type") in {"Emulator", "URL"}:
        return None
    if kind == "HSRConfig" and game.get("Platform") == "Cloud":
        return None
    if kind == "OkwwConfig":
        return game.get("ClientPath") or game.get("Path") or None
    if kind in {"GeneralConfig", "MaaEndConfig", "HSRConfig", "OkNteConfig"}:
        return game.get("Path") or None
    return None


def legacy_emulator_kinds(raw: dict[str, Any]) -> list[str]:
    info = raw.get("Info", raw.get("Data", {}))
    if not isinstance(info, dict):
        raise ValueError("旧模拟器配置的 Info 无效")
    kind = info.get("Type") or "general"
    if kind != "emulator2":
        return [kind]
    paths = legacy_list(info.get("Paths"))
    if not isinstance(paths, list) or any(not isinstance(path, dict) for path in paths):
        raise ValueError("旧模拟器配置的 Paths 无效")
    return [path["type"] for path in paths]
