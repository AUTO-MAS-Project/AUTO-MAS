"""游戏升级在真实隔离文件上保留设备身份、账号覆盖及代理计次。"""

from copy import deepcopy
from uuid import uuid4

import pytest

from app.core.config.layout import finish_layout
from app.core.config.upgrade import (
    MIGRATION_RECORD,
    RECORD,
    migrate_desktop_targets,
    migrate_game_documents,
    migrate_game_parent_bindings,
    recover_maaend_bindings,
    required_desktop_plugins,
)
from app.utils import io


def collection(*entries):
    return {
        "order": [{"uid": uid, "type": kind} for uid, kind, _ in entries],
        "data": {uid: payload for uid, _, payload in entries},
    }


@pytest.mark.parametrize("interrupt", [False, True])
def test_mixed_emulators_and_account_paths_survive_upgrade_and_retry(
    tmp_path, monkeypatch, interrupt
):
    """混合安装拆分、同路径复用、多路径独立，并保留已成功账号计次。"""
    emulator, script_id, first, second, same_path, inherited = (
        str(uuid4()) for _ in range(6)
    )
    game_a = tmp_path / "client-a.exe"
    game_b = tmp_path / "client-b.exe"
    game_a.touch()
    game_b.touch()
    emulators = collection(
        (
            emulator,
            "EmulatorConfig",
            {
                "Info": {
                    "Type": "emulator2",
                    "Name": "mixed",
                    "Paths": [
                        {
                            "pathId": "mu",
                            "type": "mumu",
                            "installPath": str(tmp_path / "missing-mumu"),
                            "alias": "MuMu",
                        },
                        {
                            "pathId": "ld",
                            "type": "ldplayer",
                            "installPath": str(tmp_path / "missing-ld"),
                            "alias": "LD",
                        },
                    ],
                    "Slots": [
                        {
                            "slot": 2,
                            "pathId": "mu",
                            "nativeIndex": "0",
                            "state": "active",
                        },
                        {
                            "slot": 5,
                            "pathId": "ld",
                            "nativeIndex": "1",
                            "state": "active",
                        },
                        {
                            "slot": 7,
                            "pathId": "",
                            "nativeIndex": "",
                            "state": "tombstone",
                        },
                    ],
                    "Baselines": {"2": {"width": 1280}},
                    "ConfigGuard": True,
                }
            },
        )
    )
    emulator_script = str(uuid4())
    scripts = collection(
        (emulator_script, "SrcConfig", {"Emulator": {"Id": emulator, "Index": "2"}}),
        (
            script_id,
            "ZzzOdConfig",
            {
                "Game": {"Enabled": False, "CloseOnFinish": False, "Path": str(game_b)},
                "UserData": collection(
                    (
                        first,
                        "ZzzOdUserConfig",
                        {"Game": {"GamePath": str(game_a)}, "Data": {"ProxyTimes": 4}},
                    ),
                    (
                        second,
                        "ZzzOdUserConfig",
                        {"Game": {"GamePath": str(game_b)}, "Data": {"ProxyTimes": 7}},
                    ),
                    (
                        same_path,
                        "ZzzOdUserConfig",
                        {"Game": {"GamePath": str(game_a)}, "Data": {"ProxyTimes": 2}},
                    ),
                    (inherited, "ZzzOdUserConfig", {"Data": {"ProxyTimes": 1}}),
                ),
            },
        ),
    )
    io.write_file(tmp_path / "emulators.yaml", emulators)
    io.write_file(tmp_path / "scripts.yaml", scripts)
    original = deepcopy(scripts)
    write = io.write_file
    if interrupt:
        with monkeypatch.context() as failure:

            def fail_scripts(path, payload, **kwargs):
                if path == tmp_path / "scripts.yaml":
                    raise OSError("disk write interrupted")
                return write(path, payload, **kwargs)

            failure.setattr(io, "write_file", fail_scripts)
            with pytest.raises(OSError):
                migrate_game_documents(tmp_path)
        assert io.read_dict_file(tmp_path / "scripts.yaml") == original
        partial_games = io.read_dict_file(tmp_path / "games.yaml")

    migrate_game_documents(tmp_path)
    games = io.read_dict_file(tmp_path / "games.yaml")
    migrated = io.read_dict_file(tmp_path / "scripts.yaml")
    if interrupt:
        assert games == partial_games
    assert len(games["order"]) == 4
    users = migrated["data"][script_id]["UserData"]["data"]
    assert users[second]["game"] == migrated["data"][script_id]["game"]
    assert "game" not in users[inherited]
    assert users[first]["game"] == users[same_path]["game"]
    assert users[first]["game"]["game_id"] != users[second]["game"]["game_id"]
    assert [users[uid]["Data"]["ProxyTimes"] for uid in (first, second, same_path)] == [
        4,
        7,
        2,
    ]
    assert migrated["data"][script_id]["Game"] == original["data"][script_id]["Game"]
    binding = migrated["data"][emulator_script]["game"]
    mu = games["data"][binding["game_id"]]
    assert mu["devices"]["data"][binding["device_id"]]["info"]["index"] == "0"
    assert mu["info"]["baselines"][binding["device_id"]] == {"width": 1280}
    assert any(
        device["info"]["slot"] == 7 and device["info"]["tombstone"]
        for device in mu["devices"]["data"].values()
    )
    assert io.read_dict_file(tmp_path / "legacy-game" / "scripts.yaml") == original
    before = (
        (tmp_path / "games.yaml").read_bytes(),
        (tmp_path / "scripts.yaml").read_bytes(),
    )
    migrate_game_documents(tmp_path)
    assert before == (
        (tmp_path / "games.yaml").read_bytes(),
        (tmp_path / "scripts.yaml").read_bytes(),
    )
    assert io.read_dict_file(tmp_path / RECORD)["complete"]


def test_legacy_json_account_paths_are_mapped_before_schema_conversion(tmp_path):
    sid, uid = str(uuid4()), str(uuid4())
    client = tmp_path / "game.exe"
    client.touch()
    user = {"Switch": {"GamePath": str(client)}, "Data": {"ProxyTimes": 3}}
    scripts = {
        "instances": [{"uid": sid, "type": "BetterGIConfig"}],
        sid: {
            "SubConfigsInfo": {
                "UserData": {
                    "instances": [{"uid": uid, "type": "BetterGIUserConfig"}],
                    uid: user,
                }
            },
        },
    }
    io.write_file(tmp_path / "ScriptConfig.json", scripts)
    migrate_game_documents(tmp_path)
    target = io.read_dict_file(tmp_path / "ScriptConfig.json")
    mapped = target[sid]["SubConfigsInfo"]["UserData"][uid]
    assert (
        mapped["game"]["game_id"] in io.read_dict_file(tmp_path / "games.yaml")["data"]
    )
    assert mapped["Data"] == user["Data"]


@pytest.mark.parametrize(
    ("field", "value", "target_field", "expected"),
    [
        ("Arguments", "-krqlv=sd", "arguments", ["-krqlv=sd"]),
        ("Type", "Client", "launch_with_launcher", False),
        ("Path", "other-launcher.exe", "launch_path", "other-launcher.exe"),
    ],
    ids=["arguments", "launch-mode", "launcher-path"],
)
def test_shared_client_with_different_launch_settings_migrates_separately(
    tmp_path, field, value, target_field, expected
):
    first, second = str(uuid4()), str(uuid4())
    client = tmp_path / "game.exe"
    launcher = tmp_path / "launcher.exe"
    client.touch()
    launcher.touch()
    game = {
        "ClientPath": str(client),
        "Path": str(launcher),
        "Type": "Launcher",
        "Arguments": "-krqlv=hd",
    }
    if field == "Path":
        (tmp_path / value).touch()
        value = expected = str(tmp_path / value)
    script_path = tmp_path / "scripts.yaml"
    io.write_file(
        script_path,
        collection(
            (first, "OkwwConfig", {"Game": game}),
            (second, "OkwwConfig", {"Game": {**game, field: value}}),
        ),
    )

    migrate_game_documents(tmp_path)

    bindings = io.read_dict_file(script_path)["data"]
    games = io.read_dict_file(tmp_path / "games.yaml")["data"]
    first_id, second_id = (bindings[uid]["game"]["game_id"] for uid in (first, second))
    assert first_id != second_id
    first_info = games[first_id]["info"]
    assert first_info["arguments"] == ["-krqlv=hd"]
    assert first_info["launch_with_launcher"] is True
    assert first_info["launch_path"] == str(launcher)
    assert games[second_id]["info"][target_field] == expected


@pytest.mark.parametrize("old_game_migration_done", [False, True])
def test_protocol_placeholder_and_endfield_bindings_survive_retry(
    tmp_path, old_game_migration_done
):
    url, end, cn, other, mfw, manual = (str(uuid4()) for _ in range(6))
    client = str(tmp_path / "Endfield.exe")
    scripts = collection(
        (
            url,
            "MaaFWConfig",
            {
                "Info": {"Name": "旧协议"},
                "Game": {
                    "LaunchMode": "URL",
                    "URL": "steam://example",
                    "LaunchPath": "example.exe",
                },
                "users": collection(
                    (manual, "MaaFWUserConfig", {"game": {"game_id": "@parent"}})
                ),
            },
        ),
        (
            end,
            "MaaEndConfig",
            {
                "Game": {"Path": client, "ControllerType": "Win32-Front"},
                "users": collection(
                    (cn, "MaaEndUserConfig", {"Info": {"Resource": "官服"}}),
                    (other, "MaaEndUserConfig", {"info": {"server": "US"}}),
                ),
            },
        ),
        (mfw, "MSSConfig", {"Game": {"LaunchMode": "URL", "LaunchPath": client}}),
    )
    original = tmp_path / "scripts.yaml"
    io.write_file(original, scripts)
    before = original.read_bytes()

    def resolve(path):
        return client if path == client else None

    if old_game_migration_done:
        io.write_file(tmp_path / RECORD, {"complete": True})
    assert required_desktop_plugins(tmp_path) == {
        "hypergryph_launcher": "auto-mas-hypergryph-launcher",
        "win_process_adapter": "auto-mas-win-process-adapter",
    }
    if not old_game_migration_done:
        migrate_game_documents(tmp_path, resolve_installation={"EndfieldGame": resolve})
    migrate_desktop_targets(tmp_path, resolve)
    migrate_game_parent_bindings(tmp_path)
    games_path = tmp_path / "games.yaml"
    first = original.read_bytes(), games_path.read_bytes()
    migrate_desktop_targets(tmp_path, resolve)
    assert first == (original.read_bytes(), games_path.read_bytes())
    backup = "legacy-json/v2.4-desktop" if old_game_migration_done else "legacy-game"
    assert (tmp_path / backup / original.name).read_bytes() == before
    games = io.read_dict_file(games_path)
    rows = io.read_dict_file(original)["data"]
    assert [item["type"] for item in games["order"]] == [
        "WinProcessGame",
        "EndfieldGame",
    ]
    assert games["data"][games["order"][0]["uid"]] == {"info": {"name": "旧协议"}}
    assert rows[url]["game"] == {"game_id": "-", "device_id": "-"}
    assert rows[url]["users"]["data"][manual]["game"]["game_id"] == "-"
    assert rows[url]["Game"] == {"LaunchMode": "DirectExe"}
    target = rows[end]["game"]
    assert rows[mfw]["game"] == target
    game = games["data"][target["game_id"]]
    assert game["info"]["path"] == client
    assert game["info"]["name"] == "明日方舟：终末地"
    assert game["devices"]["data"][target["device_id"]]["info"]["index"] == "client"
    accounts = rows[end]["users"]["data"]
    assert accounts[cn]["game"]["game_id"] == "@parent"
    assert accounts[other]["game"]["game_id"] == "-"


@pytest.mark.parametrize(
    ("kind", "game", "expected"),
    [
        ("MaaEndConfig", {"ControllerType": "ADB", "Path": "old.exe"}, set()),
        ("MaaEndConfig", {"ControllerType": "Win32-Front"}, set()),
        ("M9AConfig", {"LaunchMode": "AttachOnly"}, set()),
        ("MSSConfig", {"LaunchMode": "URL"}, {"win_process_adapter"}),
        (
            "MaaEndConfig",
            {"LauncherPath": "Launcher.exe"},
            {"win_process_adapter", "hypergryph_launcher"},
        ),
    ],
)
def test_desktop_upgrade_only_requires_plugins_for_pending_targets(
    tmp_path, kind, game, expected
):
    """旧版完成通用迁移后新建的托管也要预备目标，安卓与空托管不触发。"""
    io.write_file(tmp_path / RECORD, {"complete": True})
    io.write_file(
        tmp_path / "scripts.yaml", collection((str(uuid4()), kind, {"Game": game}))
    )
    assert set(required_desktop_plugins(tmp_path)) == expected


@pytest.mark.parametrize("shared", [False, True])
def test_protocol_migration_only_replaces_exclusive_process(tmp_path, shared):
    sid, game, other = (str(uuid4()) for _ in range(3))
    old = {"info": {"name": "原进程", "path": "old.exe", "arguments": ["-launch"]}}
    io.write_file(tmp_path / "games.yaml", collection((game, "WinProcessGame", old)))
    rows = [
        (sid, "M9AConfig", {"Game": {"LaunchMode": "URL"}, "game": {"game_id": game}})
    ]
    if shared:
        rows.append((other, "GeneralConfig", {"game": {"game_id": game}}))
    io.write_file(tmp_path / "scripts.yaml", collection(*rows))
    assert set(required_desktop_plugins(tmp_path)) == {
        "win_process_adapter",
        "hypergryph_launcher",
    }
    migrate_desktop_targets(tmp_path, lambda _: None)
    saved = io.read_dict_file(tmp_path / "scripts.yaml")["data"]
    games = io.read_dict_file(tmp_path / "games.yaml")["data"]
    assert saved[sid]["game"]["game_id"] == "-"
    if shared:
        assert saved[other]["game"]["game_id"] == game
        assert games.pop(game) == old
    assert list(games.values()) == [{"info": {"name": "原进程"}}]


def test_beta1_maaend_account_targets_survive_parent_migration(tmp_path):
    """账号独立目标必须单独转换，不能因托管已成功迁移就继承另一份安装。"""
    sid, parent, own, unsupported, cn, other, lost, inherited = (
        str(uuid4()) for _ in range(8)
    )
    first, second = (str(tmp_path / name / "Endfield.exe") for name in ("a", "b"))
    io.write_file(
        tmp_path / "games.yaml",
        collection(
            (parent, "WinProcessGame", {"info": {"name": "托管", "path": first}}),
            (own, "WinProcessGame", {"info": {"name": "账号", "path": second}}),
            (
                unsupported,
                "WinProcessGame",
                {"info": {"name": "未知", "path": "old.exe"}},
            ),
        ),
    )

    def account(uid, target, server="官服"):
        return (
            uid,
            "MaaEndUserConfig",
            {
                "Info": {"Resource": server},
                "game": {
                    "game_id": target,
                    "device_id": str(uuid4()) if target != "-" else "-",
                },
            },
        )

    script = {
        "Game": {"ControllerType": "Win32-Front", "Path": "stale.exe"},
        "game": {"game_id": parent},
        "UserData": collection(
            account(cn, own),
            account(other, own, "US"),
            account(lost, unsupported),
            account(inherited, "-"),
        ),
    }
    path = tmp_path / "scripts.yaml"
    io.write_file(path, collection((sid, "MaaEndConfig", script)))
    migrate_game_parent_bindings(tmp_path)
    migrate_desktop_targets(
        tmp_path,
        lambda raw: raw if raw in (first, second) else None,
        legacy_inheritance=True,
    )
    saved = io.read_dict_file(path)["data"][sid]
    users = saved["UserData"]["data"]
    games = io.read_dict_file(tmp_path / "games.yaml")["data"]
    assert games[saved["game"]["game_id"]]["info"]["path"] == first
    binding = users[cn]["game"]
    target = games[binding["game_id"]]
    assert target["info"]["path"] == second
    assert target["info"]["name"] == "账号"
    assert binding["device_id"] in target["devices"]["data"]
    assert users[inherited]["game"]["game_id"] == "@parent"
    assert users[other]["game"]["game_id"] == users[lost]["game"]["game_id"] == "-"
    assert games[unsupported] == {"info": {"name": "未知"}}
    before = path.read_bytes()
    migrate_game_parent_bindings(tmp_path)
    migrate_desktop_targets(tmp_path, lambda _: None, legacy_inheritance=True)
    assert path.read_bytes() == before


@pytest.mark.parametrize("source", ["desktop", "legacy", "both"])
def test_maaend_recovers_lost_desktop_binding_after_launcher_update(tmp_path, source):
    """先升级宿主再升级定位器，不能因第一次迁移清空路径而永远失去绑定。"""
    sid, gid, uid, other = (str(uuid4()) for _ in range(4))
    client = str(tmp_path / "custom" / "Endfield.exe")
    games = tmp_path / "games.yaml"
    scripts = tmp_path / "scripts.yaml"
    io.write_file(
        games,
        collection(
            (gid, "WinProcessGame", {"info": {"name": "Endfield", "path": client}})
        ),
    )
    users = collection(
        (uid, "MaaEndUserConfig", {"game": {"game_id": "@parent"}}),
        (other, "MaaEndUserConfig", {"game": {"game_id": "-"}}),
    )
    script = {
        "Game": {"ControllerType": "Win32-Front"},
        "game": {"game_id": gid, "device_id": str(uuid4())},
        "UserData": users,
    }
    io.write_file(scripts, collection((sid, "MaaEndConfig", script)))
    original = games.read_bytes()
    if source == "legacy":
        migrate_game_documents(
            tmp_path, resolve_installation={"EndfieldGame": lambda _: None}
        )
    elif source == "both":
        # 同一托管在两批中都有明确选择时，采用较新的原件。
        early = tmp_path / "legacy-game"
        old = io.read_dict_file(games)
        old["data"][gid]["info"]["path"] = str(tmp_path / "stale" / "Endfield.exe")
        io.write_file(early / "games.yaml", old)
        io.write_file(early / "scripts.yaml", io.read_dict_file(scripts))
    migrate_desktop_targets(tmp_path, lambda _: None)
    document = io.read_dict_file(scripts)
    saved = document["data"][sid]
    assert saved["game"]["game_id"] == "-"
    # 插件在首次激活时将旧字段转为当前字段。
    saved.pop("Game")
    saved["game_settings"] = {"controller_type": "Win32-Front"}
    saved["users"] = saved.pop("UserData")
    saved["info"] = {"name": "升级后改名"}
    io.write_file(scripts, document)
    before = scripts.read_bytes(), games.read_bytes()
    recover_maaend_bindings(tmp_path, lambda _: None)
    assert (scripts.read_bytes(), games.read_bytes()) == before

    def unavailable(raw):
        raise OSError("旧安装所在的磁盘暂时离线")

    recover_maaend_bindings(tmp_path, unavailable)
    assert (scripts.read_bytes(), games.read_bytes()) == before

    def resolve(raw):
        return raw if raw == client else None

    recover_maaend_bindings(tmp_path, resolve)
    restored = io.read_dict_file(scripts)
    owner = restored["data"][sid]
    binding = owner["game"]
    target = io.read_dict_file(games)["data"][binding["game_id"]]
    assert target["info"]["path"] == client
    assert binding["device_id"] in target["devices"]["data"]
    assert owner["info"]["name"] == "升级后改名"
    assert owner["users"]["data"][uid]["game"]["game_id"] == "@parent"
    assert owner["users"]["data"][other]["game"]["game_id"] == "-"
    backup = "legacy-game" if source == "legacy" else "legacy-json/v2.4-desktop"
    assert (tmp_path / backup / "games.yaml").read_bytes() == original

    # 恢复后主动解除绑定，不能在下次启动时重新选上。
    owner["game"] = {"game_id": "-", "device_id": "-"}
    io.write_file(scripts, restored)
    before = scripts.read_bytes(), games.read_bytes()
    recover_maaend_bindings(tmp_path, resolve)
    assert (scripts.read_bytes(), games.read_bytes()) == before


def test_maaend_recovers_on_next_start_after_backup_archived(isolated_app_paths):
    """首次未识别安装，启动收尾归档备份后仍能在下次启动恢复。"""
    config = isolated_app_paths
    root = config.config_path
    sid, gid = str(uuid4()), str(uuid4())
    client = str(config.work_path / "custom" / "Endfield.exe")
    games, scripts = root / "games.yaml", root / "scripts.yaml"
    io.write_file(
        games,
        collection(
            (gid, "WinProcessGame", {"info": {"name": "Endfield", "path": client}})
        ),
    )
    script = {"Game": {"ControllerType": "Win32-Front"}, "game": {"game_id": gid}}
    io.write_file(scripts, collection((sid, "MaaEndConfig", script)))
    migrate_desktop_targets(root, lambda _: None)
    assert io.read_dict_file(scripts)["data"][sid]["game"]["game_id"] == "-"
    finish_layout(config, root / MIGRATION_RECORD, "absent")
    backup = "legacy-json/v2.4-desktop/games.yaml"
    assert not (root / backup).exists()
    assert (config.backup_path / "migrations" / backup).is_file()

    recover_maaend_bindings(root, lambda path: path)
    binding = io.read_dict_file(scripts)["data"][sid]["game"]
    assert binding["game_id"] != "-"
    target = io.read_dict_file(games)["data"][binding["game_id"]]
    assert target["info"]["path"] == client
    assert binding["device_id"] in target["devices"]["data"]


@pytest.mark.parametrize("replaced", [False, True])
def test_maaend_recovery_uses_earlier_backup_when_account_migrated_later(
    tmp_path, replaced
):
    """第一次转换托管 A，第二次转换独立账号 B，第二份备份中的 A 已为空。"""
    sid, uid, parent, own = (str(uuid4()) for _ in range(4))
    first, second = (str(tmp_path / name / "Endfield.exe") for name in ("a", "b"))
    games, scripts = tmp_path / "games.yaml", tmp_path / "scripts.yaml"
    io.write_file(
        games,
        collection(
            (parent, "WinProcessGame", {"info": {"name": "托管", "path": first}}),
            (own, "WinProcessGame", {"info": {"name": "账号", "path": second}}),
        ),
    )
    script = {
        "Game": {"ControllerType": "Win32-Front"},
        "game": {"game_id": parent},
        "UserData": collection((uid, "MaaEndUserConfig", {"game": {"game_id": own}})),
    }
    io.write_file(scripts, collection((sid, "MaaEndConfig", script)))
    migrate_game_documents(
        tmp_path, resolve_installation={"EndfieldGame": lambda _: None}
    )
    migrate_desktop_targets(tmp_path, lambda path: path if path == second else None)
    early = tmp_path / "legacy-game" / "scripts.yaml"
    late = tmp_path / "legacy-json" / "v2.4-desktop" / "scripts.yaml"
    assert io.read_dict_file(early)["data"][sid]["game"]["game_id"] == parent
    assert io.read_dict_file(late)["data"][sid]["game"]["game_id"] == "-"
    current = io.read_dict_file(scripts)["data"][sid]
    independent = current["UserData"]["data"][uid]["game"]
    saved = io.read_dict_file(games)
    assert saved["data"][independent["game_id"]]["info"]["path"] == second
    if replaced:
        # 新建同名游戏不等于迁移留下的原占位，不能仅按名称选回。
        new = str(uuid4())
        next(row for row in saved["order"] if row["uid"] == parent)["uid"] = new
        saved["data"][new] = saved["data"].pop(parent)
        io.write_file(games, saved)
    recover_maaend_bindings(tmp_path, lambda _: None)
    recover_maaend_bindings(tmp_path, lambda path: path)
    restored = io.read_dict_file(scripts)["data"][sid]
    assert restored["UserData"]["data"][uid]["game"] == independent
    target = restored["game"]["game_id"]
    if replaced:
        assert target == "-"
    else:
        assert io.read_dict_file(games)["data"][target]["info"]["path"] == first
    before = scripts.read_bytes(), games.read_bytes()
    recover_maaend_bindings(tmp_path, lambda path: path)
    assert (scripts.read_bytes(), games.read_bytes()) == before


@pytest.mark.parametrize("repurposed", [False, True])
def test_maaend_recovery_preserves_edits_and_resumes_shared_installation(
    tmp_path, monkeypatch, repurposed
):
    client = str(tmp_path / "custom" / "Endfield.exe")
    gid, first, second, edited, android = (str(uuid4()) for _ in range(5))
    games, scripts = tmp_path / "games.yaml", tmp_path / "scripts.yaml"
    io.write_file(
        games,
        collection((gid, "WinProcessGame", {"info": {"name": "共享", "path": client}})),
    )
    io.write_file(
        scripts,
        collection(
            *(
                (
                    sid,
                    "MaaEndConfig",
                    {
                        "game": {"game_id": gid},
                        "Game": {"ControllerType": "Win32-Front"},
                    },
                )
                for sid in (first, second, edited, android)
            )
        ),
    )
    migrate_desktop_targets(tmp_path, lambda _: None)
    document = io.read_dict_file(scripts)
    manual = {"game_id": str(uuid4()), "device_id": str(uuid4())}
    document["data"][edited]["game"] = manual
    document["data"][android]["Game"]["ControllerType"] = "ADB"
    io.write_file(scripts, document)
    original = io.write_file

    def interrupt(path, *args, **kwargs):
        if path == scripts:
            raise OSError("中断写入")
        return original(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(io, "write_file", interrupt)
        with pytest.raises(OSError, match="中断写入"):
            recover_maaend_bindings(tmp_path, lambda path: path)
    if repurposed:
        # 游戏已落盘后被改指其他客户端。重试时不可按确定性 ID 误选。
        saved = io.read_dict_file(games)
        target = next(
            row["uid"] for row in saved["order"] if row["type"] == "EndfieldGame"
        )
        saved["data"][target]["info"]["path"] = str(tmp_path / "other" / "Endfield.exe")
        io.write_file(games, saved)
        before = scripts.read_bytes(), games.read_bytes()
        recover_maaend_bindings(tmp_path, lambda path: path)
        assert (scripts.read_bytes(), games.read_bytes()) == before
        return
    recover_maaend_bindings(tmp_path, lambda path: path)
    rows = io.read_dict_file(scripts)["data"]
    targets = io.read_dict_file(games)
    assert sum(item["type"] == "EndfieldGame" for item in targets["order"]) == 1
    assert targets["data"][gid]["info"]["path"] == client
    assert rows[first]["game"] == rows[second]["game"]
    assert rows[first]["game"]["game_id"] != "-"
    assert rows[edited]["game"] == manual
    assert rows[android]["game"]["game_id"] == "-"


def test_desktop_migration_resumes_after_games_are_replaced(tmp_path, monkeypatch):
    sid, gid, device = (str(uuid4()) for _ in range(3))
    client = str(tmp_path / "Endfield.exe")
    io.write_file(
        tmp_path / "games.yaml",
        collection(
            (gid, "WinProcessGame", {"info": {"name": "终末地", "path": client}})
        ),
    )
    io.write_file(
        tmp_path / "scripts.yaml",
        collection(
            (
                sid,
                "MaaEndConfig",
                {
                    "Game": {"Path": client, "ControllerType": "Win32-Front"},
                    "game": {"game_id": gid, "device_id": device},
                },
            )
        ),
    )
    write = io.write_file

    def interrupted(path, payload):
        if path.name == "scripts.yaml":
            raise OSError("write failed")
        write(path, payload)

    with monkeypatch.context() as patch:
        patch.setattr(io, "write_file", interrupted)
        with pytest.raises(OSError, match="write failed"):
            migrate_desktop_targets(tmp_path, lambda path: path)
    migrate_desktop_targets(tmp_path, lambda _: None)
    target = io.read_dict_file(tmp_path / "scripts.yaml")["data"][sid]["game"]
    games = io.read_dict_file(tmp_path / "games.yaml")
    assert games["order"] == [{"uid": gid, "type": "EndfieldGame"}]
    # 用户起的名称原样保留。
    assert games["data"][gid]["info"]["name"] == "终末地"
    assert target["game_id"] == gid
    assert target["device_id"] in games["data"][gid]["devices"]["data"]


def test_okww_direct_launch_migration_adds_quality_arg_and_splits_quoted_args(tmp_path):
    """鸣潮直启未配档位时自动补画质参数，且参数拆解不保留分组引号。"""
    import base64
    import json

    launcher = tmp_path / "launcher.exe"
    client = (
        tmp_path
        / "Wuthering Waves Game"
        / "Client"
        / "Binaries"
        / "Win64"
        / "Client-Win64-Shipping.exe"
    )
    client.parent.mkdir(parents=True)
    launcher.touch()
    client.touch()

    # 写入官方启动器当前画质选择（uhd）
    state_file = tmp_path / "kr_game_cache" / "platform_ui_state.bin"
    state_file.parent.mkdir(parents=True)
    raw = json.dumps(
        {"activeGameScope": {"gameIdentity": "Aki", "bundleName": "uhd"}}
    ).encode("utf-8")
    state_file.write_bytes(base64.b64encode(bytes(b ^ 0x63 for b in raw)))

    direct_uid, launcher_uid = str(uuid4()), str(uuid4())
    script_path = tmp_path / "scripts.yaml"
    io.write_file(
        script_path,
        collection(
            (
                direct_uid,
                "OkwwConfig",
                {
                    "Game": {
                        "ClientPath": str(client),
                        "Path": str(launcher),
                        "Type": "Client",
                        "Arguments": r'-profile "D:\Game Data\Profile A" -tag user#1 -fullscreen',
                    }
                },
            ),
            (
                launcher_uid,
                "OkwwConfig",
                {
                    "Game": {
                        "ClientPath": str(client),
                        "Path": str(launcher),
                        "Type": "Launcher",
                        "Arguments": "",
                    }
                },
            ),
        ),
    )

    migrate_game_documents(tmp_path)

    bindings = io.read_dict_file(script_path)["data"]
    games = io.read_dict_file(tmp_path / "games.yaml")["data"]
    direct_info = games[bindings[direct_uid]["game"]["game_id"]]["info"]
    launcher_info = games[bindings[launcher_uid]["game"]["game_id"]]["info"]

    assert direct_info["launch_with_launcher"] is False
    assert direct_info["arguments"] == [
        "-krqlv=uhd",
        "-profile",
        r"D:\Game Data\Profile A",
        "-tag",
        "user#1",
        "-fullscreen",
    ]
    assert launcher_info["launch_with_launcher"] is True
    assert launcher_info["arguments"] == []


def test_okww_direct_launch_migration_matches_explicit_client_bundle_before_launcher_selection(
    tmp_path,
):
    """旧直启显式保存的客户端路径应优先匹配启动器资源记录对应档位，而非当前选中档位。"""
    import base64
    import json

    def _encode_bin(payload: dict) -> bytes:
        raw = json.dumps(payload).encode("utf-8")
        return base64.b64encode(bytes(b ^ 0x63 for b in raw))

    launcher = tmp_path / "launcher.exe"
    rel_client = "Client/Binaries/Win64/Client-Win64-Shipping.exe"
    sd_root = tmp_path / "Wuthering Waves SD"
    uhd_root = tmp_path / "Wuthering Waves UHD"
    sd_client = sd_root / rel_client
    uhd_client = uhd_root / rel_client
    sd_client.parent.mkdir(parents=True)
    uhd_client.parent.mkdir(parents=True)
    launcher.touch()
    sd_client.touch()
    uhd_client.touch()

    cache_dir = tmp_path / "kr_game_cache"
    cache_dir.mkdir(parents=True)
    (cache_dir / "kr_game_temp.bin").write_bytes(
        _encode_bin(
            {
                "resources": json.dumps(
                    [
                        {"bundleName": "SD", "installDirPath": str(sd_root)},
                        {"bundleName": "UHD", "installDirPath": str(uhd_root)},
                    ]
                )
            }
        )
    )
    # 启动器当前选中 UHD，但旧直启绑定的是 SD 客户端
    (cache_dir / "platform_ui_state.bin").write_bytes(
        _encode_bin({"activeGameScope": {"gameIdentity": "Aki", "bundleName": "uhd"}})
    )

    inferred_uid, explicit_arg_uid = str(uuid4()), str(uuid4())
    script_path = tmp_path / "scripts.yaml"
    io.write_file(
        script_path,
        collection(
            (
                inferred_uid,
                "OkwwConfig",
                {
                    "Game": {
                        "ClientPath": str(sd_client),
                        "Path": str(launcher),
                        "Type": "Client",
                        "Arguments": "-fullscreen",
                    }
                },
            ),
            (
                explicit_arg_uid,
                "OkwwConfig",
                {
                    "Game": {
                        "ClientPath": str(sd_client),
                        "Path": str(launcher),
                        "Type": "Client",
                        "Arguments": "-krqlv=hd -fullscreen",
                    }
                },
            ),
        ),
    )

    migrate_game_documents(tmp_path)

    bindings = io.read_dict_file(script_path)["data"]
    games = io.read_dict_file(tmp_path / "games.yaml")["data"]
    inferred_info = games[bindings[inferred_uid]["game"]["game_id"]]["info"]
    explicit_arg_info = games[bindings[explicit_arg_uid]["game"]["game_id"]]["info"]

    assert inferred_info["path"] == str(sd_client)
    assert inferred_info["arguments"] == ["-krqlv=sd", "-fullscreen"]
    assert explicit_arg_info["path"] == str(sd_client)
    assert explicit_arg_info["arguments"] == ["-krqlv=hd", "-fullscreen"]


def test_oknte_migration_resolves_global_launcher_autoplay_and_skips_url_mode(tmp_path):
    """异环迁移支持国际服目录与客户端反推启动器、Autoplay 补 /autoplay，且排除 URL 模式。"""
    # 国际服：启动器路径 -> 找 HTGame.exe，且 Autoplay 补 /autoplay
    global_root = tmp_path / "global"
    global_launcher = global_root / "NTEGlobal" / "NTEGlobalGame.exe"
    global_client = global_root / "Client" / "HTGame.exe"
    global_launcher.parent.mkdir(parents=True)
    global_client.parent.mkdir(parents=True)
    global_launcher.touch()
    global_client.touch()

    # 国服：旧路径为 HTGame.exe -> 向上反推启动器；LauncherUi 不补 /autoplay
    cn_root = tmp_path / "cn"
    cn_launcher = cn_root / "NTELauncher" / "NTEGame.exe"
    cn_client = cn_root / "hd" / "Client" / "HTGame.exe"
    cn_launcher.parent.mkdir(parents=True)
    cn_client.parent.mkdir(parents=True)
    cn_launcher.touch()
    cn_client.touch()

    global_uid, cn_uid, url_uid = str(uuid4()), str(uuid4()), str(uuid4())
    script_path = tmp_path / "scripts.yaml"
    io.write_file(
        script_path,
        collection(
            (
                global_uid,
                "OkNteConfig",
                {
                    "Game": {
                        "Type": "Client",
                        "Path": str(global_launcher),
                        "LaunchMode": "Autoplay",
                    }
                },
            ),
            (
                cn_uid,
                "OkNteConfig",
                {
                    "Game": {
                        "Type": "Client",
                        "Path": str(cn_client),
                        "LaunchMode": "LauncherUi",
                    }
                },
            ),
            (
                url_uid,
                "OkNteConfig",
                {
                    "Game": {
                        "Type": "URL",
                        "Path": str(cn_client),
                    }
                },
            ),
        ),
    )

    migrate_game_documents(tmp_path)

    bindings = io.read_dict_file(script_path)["data"]
    games = io.read_dict_file(tmp_path / "games.yaml")["data"]

    global_info = games[bindings[global_uid]["game"]["game_id"]]["info"]
    assert global_info["path"] == str(global_client)
    assert global_info["launch_path"] == str(global_launcher)
    assert global_info["launch_with_launcher"] is True
    assert global_info["arguments"] == ["/autoplay"]

    cn_info = games[bindings[cn_uid]["game"]["game_id"]]["info"]
    assert cn_info["path"] == str(cn_client)
    assert cn_info["launch_path"] == str(cn_launcher)
    assert cn_info["arguments"] == []

    assert "game" not in bindings[url_uid]
