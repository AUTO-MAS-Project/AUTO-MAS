"""用外部示例通过公共 HTTP 接口编辑托管、账号和计划。"""

import asyncio
import json
from dataclasses import replace
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal, cast

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api import config_triggers, plan_router, plugin_router, scripts_router
from app.config import (
    UI_MASKED_VALUE,
    ConfigCollection,
    ConfigGroup,
    ConfigManager,
    config_manager,
    select,
)
from app.core import Config, Plugin
from app.core.background_tasks import BackgroundTaskRegistry
from app.models.config import (
    GeneralConfig,
    GeneralUserConfig,
    PluginRecord,
    PluginRegistryCollection,
)
from app.utils.common.config import archive
from app.utils.common.config.restore import ConfigRestorePool

if TYPE_CHECKING:
    from demo15 import Demo15Config


pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def editor_client():
    app = FastAPI()
    for router in (scripts_router, plan_router, plugin_router, config_triggers.router):
        app.include_router(router)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test/api/"
    ) as client:
        yield client


@pytest_asyncio.fixture
async def editors(monkeypatch, editor_client, isolated_app_paths):
    monkeypatch.syspath_prepend(Config.source_path / "examples/demo15/src")
    from demo15 import PLUGIN

    scripts = ConfigCollection.build(
        [GeneralConfig],
        file=Config.config_path / "scripts.yaml",
    )
    plans = ConfigCollection.build()
    registry = PluginRegistryCollection.build()
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    monkeypatch.setattr(Config, "PlanConfig", plans)
    monkeypatch.setitem(config_manager._collections, "PlanConfig", plans)
    monkeypatch.setattr(Config, "plugin_registry", registry)
    monkeypatch.setattr(Plugin, "script_types", {})
    for collection in (scripts, plans, registry):
        await collection.activate()
    uid = registry.add(
        PluginRecord, payload={"info": {"plugin_name": "demo15", "state": "disabled"}}
    )
    await registry.commit()
    record = registry[uid]
    record._plugin_cls = PLUGIN
    await Plugin.enable(record)
    try:
        script_id, script_entry = await Config.add_script("Demo15")
        script = cast("Demo15Config", script_entry)
        user_id, user = await Config.add_user(str(script_id))
        plan_id, plan = await Config.add_plan("Demo15PlanConfig")

        async def post(path, **body):
            response = await editor_client.post(path, json=body)
            response.raise_for_status()
            return response.json()

        yield (
            post,
            {
                "scripts": ({"scriptId": str(script_id)}, script),
                "scripts/user": (
                    {"scriptId": str(script_id), "userId": str(user_id)},
                    user,
                ),
                "plan": ({"planId": str(plan_id)}, plan),
            },
        )
    finally:
        await Plugin.disable(record)


@pytest.fixture
def local_crypto(monkeypatch):
    crypto = import_module("app.utils.common.security")
    monkeypatch.setattr(crypto, "dpapi_encrypt", lambda value: value.encode().hex())
    monkeypatch.setattr(
        crypto, "dpapi_decrypt", lambda value: bytes.fromhex(value).decode()
    )


@pytest.mark.parametrize(
    ("path", "group", "secret", "change"),
    [
        ("scripts", "Run", "Token", {"Mode": "repeat", "Retries": 2}),
        ("scripts/user", "Info", "Password", {"Id": "alice"}),
    ],
)
async def test_masked_partial_update(
    editors, local_crypto, path, group, secret, change
):
    post, targets = editors
    ids, entry = targets[path]
    saved = await post(f"{path}/update", **ids, data={group: {secret: "original"}})
    assert saved["status"] == "success", saved
    uid = str(entry.uid)
    detail = await post(f"{path}/get", **ids)
    hints = {item["field"]: item for item in detail["data"][uid]["ui"]["hints"][group]}
    assert hints[secret]["masked"] and hints[secret]["secret"]
    placeholder = detail["data"][uid][group][secret]
    assert placeholder == UI_MASKED_VALUE
    saved = await post(
        f"{path}/update", **ids, data={group: {secret: placeholder, **change}}
    )
    assert saved["status"] == "success" and saved["fieldErrors"] == {}
    after = (await post(f"{path}/get", **ids))["data"][uid][group]
    assert all(after[key] == value for key, value in change.items())
    assert after[secret] == placeholder
    restored = type(entry).build(payload=await entry.to_dict())
    await restored.activate()
    assert getattr(getattr(restored, group), secret) == "original"
    if path == "scripts":
        assert hints["Retries"]["min"] == 0
        assert [item["value"] for item in hints["Mode"]["options"]] == [
            "once",
            "repeat",
        ]
    else:
        assert hints["UsePassword"]["component"] == "switch"
        plan_hint = next(
            h
            for h in detail["data"][uid]["ui"]["hints"]["info"]
            if h["field"] == "plan_id"
        )
        assert {"value": str(targets["plan"][1].uid)} in plan_hint["options"]
        await post(f"{path}/update", **ids, data={group: {"UsePassword": False}})
        hidden = await post(f"{path}/get", **ids)
        assert secret not in hidden["data"][uid][group]
        assert secret not in {
            item["field"] for item in hidden["data"][uid]["ui"]["hints"][group]
        }


async def test_transposed_plan_update(editors):
    post, targets = editors
    ids, plan = targets["plan"]
    before = await post("plan/get", **ids)
    assert before["data"][str(plan.uid)]["ui"]["tables"] == [
        {
            "key": "tasks",
            "columns": ["First", "Second"],
            "rows": ["Enabled", "Count"],
            "transpose": True,
        }
    ]
    saved = await post(
        "plan/update", **ids, data={"First": {"Count": 3}, "Second": {"Enabled": False}}
    )
    assert saved["status"] == "success", saved
    document = (await post("plan/get", **ids))["data"][str(plan.uid)]
    assert document["First"] == {"Enabled": True, "Count": 3}
    assert document["Second"] == {"Enabled": False, "Count": 1}


@pytest.mark.parametrize(
    ("path", "patch", "invalid_fields"),
    [
        (
            "plan",
            {"ui": {"hints": {}}},
            set(),
        ),
        (
            "scripts",
            {"info": {"name": "changed"}, "Run": {"Retries": -1}},
            {"Run.Retries"},
        ),
        (
            "scripts/user",
            {"Info": {"Id": "changed", "UsePassword": "invalid"}},
            {"Info.UsePassword"},
        ),
        (
            "plan",
            {"First": {"Count": -1}, "Second": {"Enabled": False, "Unknown": 0}},
            {"First.Count", "Second.Unknown"},
        ),
        (
            "scripts",
            {
                "game": {"device_id": "00000000-0000-0000-0000-000000000001"},
                "Run": {"Retries": 4},
            },
            {"game.device_id"},
        ),
    ],
)
async def test_rejected_patch_is_atomic(editors, path, patch, invalid_fields):
    post, targets = editors
    ids, _ = targets[path]
    before = (await post(f"{path}/get", **ids))["data"]
    result = await post(f"{path}/update", **ids, data=patch)
    assert result["status"] == "error" and result["message"]
    assert set(result["fieldErrors"]) == invalid_fields
    assert all(result["fieldErrors"].values())
    assert (await post(f"{path}/get", **ids))["data"] == before


async def test_adapter_can_reject_save_without_changing_script(editors, monkeypatch):
    from demo15 import Demo15Plugin

    reason = "此专项只支持单次运行"

    def validate_update(self, data):
        if data.get("Run", {}).get("Mode") == "repeat":
            raise ValueError(reason)

    monkeypatch.setattr(Demo15Plugin, "validate_update", validate_update)
    post, targets = editors
    ids, _ = targets["scripts"]
    saved = await post("scripts/update", **ids, data={"Run": {"Retries": 2}})
    assert saved["status"] == "success", saved
    before = (await post("scripts/get", **ids))["data"]

    rejected = await post(
        "scripts/update", **ids, data={"Run": {"Mode": "repeat", "Retries": 3}}
    )

    assert rejected["code"] == 422 and rejected["status"] == "error"
    assert reason in rejected["message"]
    assert (await post("scripts/get", **ids))["data"] == before


async def test_config_import_finishes_in_the_selected_account(
    editors, monkeypatch, tmp_path
):
    from demo15 import Demo15Plugin

    post, targets = editors
    ids, _ = targets["scripts/user"]
    other = (await post("scripts/user/add", scriptId=ids["scriptId"]))["userId"]
    source = tmp_path / ids["userId"] / "profile.json"
    source.parent.mkdir()
    source.write_text('{"profile": "imported"}', encoding="utf-8")

    async def import_config(self, _script, target_directory, *, user_id=None):
        profile = tmp_path / str(user_id) / source.name
        contents = await asyncio.to_thread(profile.read_bytes)
        target_directory.mkdir(parents=True, exist_ok=True)
        (target_directory / profile.name).write_bytes(contents)

    monkeypatch.setattr(Demo15Plugin, "import_config", import_config)
    root = Config.data_path / ids["scriptId"]
    originals = {
        root / "Default" / "ConfigFile" / source.name: b"shared",
        root / other / "ConfigFile" / source.name: b"other account",
    }
    for file, contents in originals.items():
        file.parent.mkdir(parents=True)
        file.write_bytes(contents)

    result = await post("scripts/config/import", **ids)

    assert result["code"] == 200, result
    imported = root / ids["userId"] / "ConfigFile" / source.name
    assert imported.read_bytes() == source.read_bytes()
    assert {file: file.read_bytes() for file in originals} == originals


async def test_editor_capabilities_follow_scope_and_supported_modes(
    editors, monkeypatch
):
    post, targets = editors
    _, script = targets["scripts"]
    user_ids, user = targets["scripts/user"]
    owner = Plugin.trigger_owner(script)
    assert owner is not None
    decl = Plugin.script_types[owner]
    (pool,) = decl.restore_pools
    monkeypatch.setitem(
        Plugin.script_types,
        owner,
        replace(
            decl,
            restore_pools=(
                replace(pool, key="second", editor_scope="user"),
                pool,
                replace(
                    pool,
                    key="first",
                    kind="user",
                    editor_scope="user",
                    editor_events=("leave",),
                ),
                replace(pool, key="legacy", editor_scope=None),
            ),
        ),
    )
    monkeypatch.setattr(type(user), "ui_native_session", "config")
    monkeypatch.setattr(type(user), "ui_auto_save", True)
    detail = (await post("scripts/user/get", **user_ids))["editor"]
    assert detail["nativeSession"] is None
    assert detail["autoSave"] is True
    assert detail["backupTargets"] == [
        {"key": "second", "kind": "script", "editorEvents": ["enter", "save"]},
        {"key": "first", "kind": "user", "editorEvents": ["leave"]},
    ]
    monkeypatch.setattr(type(user), "ui_native_session", "view")
    assert (await post("scripts/user/get", **user_ids))["editor"][
        "nativeSession"
    ] == "view"
    assert (await post("plan/get", **targets["plan"][0]))["editor"][
        "backupTargets"
    ] == []


async def test_discover_path_uses_the_lock_and_only_updates_path(editors, monkeypatch):
    import demo15

    post, targets = editors
    ids, entry = targets["scripts"]
    manager = ConfigManager()
    monkeypatch.setattr(
        manager, "iter_persist_roots", config_manager.iter_persist_roots
    )
    background = BackgroundTaskRegistry()
    manager.initialize_triggers(
        background, max_running=1, resolve_owner=Plugin.trigger_owner
    )
    monkeypatch.setattr(config_triggers, "config_manager", manager)
    command = {
        "configUid": ids["scriptId"],
        "group": "Info",
        "field": "DiscoverPath",
        "value": True,
    }
    before = await entry.to_dict()
    try:
        ticket = await entry.lock_s()
        try:
            rejected = await post("config/triggers/write", **command)
            assert (rejected["code"], rejected["message"]) == (
                409,
                "trigger_target_locked",
            )
            assert await entry.to_dict() == before
        finally:
            await entry.unlock(ticket)
        accepted = await post("config/triggers/write", **command)
        assert accepted["code"] == 200 and accepted["data"]
        group = background.get_group("config-triggers")
        assert group is not None
        assert await group.drain(2)
        outcome = await post("config/triggers/result", taskId=accepted["data"])
        assert outcome["data"]["state"] == "succeeded", outcome
        assert demo15.__file__ is not None
        before["Info"]["Path"] = str(Path(demo15.__file__).resolve().parent)
        assert await entry.to_dict() == before
    finally:
        await manager.shutdown_triggers()


async def test_first_account_concurrent_and_ordered(editors, monkeypatch):
    from demo15 import PLUGIN

    post, _ = editors
    script_id, script_entry = await Config.add_script("Demo15")
    script = cast("Demo15Config", script_entry)
    ids = {"scriptId": str(script_id)}
    release_hook = asyncio.Event()
    initialized = []

    async def on_user_added(_plugin, _script, user):
        initialized.append(str(user.uid))
        await release_hook.wait()

    monkeypatch.setattr(PLUGIN, "on_user_added", on_user_added)
    async with config_manager.execution_gate():
        requests = [
            asyncio.create_task(post("scripts/user/add", **ids, firstOnly=True))
            for _ in range(2)
        ]
        await asyncio.sleep(0)
    try:
        # 重试在首个请求的提交后钩子仍在等待时就能取回账号。
        done, _ = await asyncio.wait(
            requests, timeout=2, return_when=asyncio.FIRST_COMPLETED
        )
        assert done
    finally:
        release_hook.set()
        responses = await asyncio.gather(*requests)
    first = initialized[0]
    assert all(r["code"] == 200 and r["userId"] == first for r in responses)
    assert initialized == [first] and list(map(str, script.users.keys())) == [first]
    second = (await post("scripts/user/add", **ids, firstOnly=False))["userId"]
    assert first != second and initialized == [first, second]
    await post("scripts/user/order", **ids, indexList=[second, first])
    assert (await post("scripts/user/add", **ids, firstOnly=True))["userId"] == second


async def test_first_account_retry_after_post_commit_failure(editors, monkeypatch):
    from demo15 import PLUGIN

    post, _ = editors
    script_id, script_entry = await Config.add_script("Demo15")
    script = cast("Demo15Config", script_entry)
    ids = {"scriptId": str(script_id), "firstOnly": True}

    async def fail(_plugin, _script, _user):
        raise RuntimeError("初始化账号失败")

    monkeypatch.setattr(PLUGIN, "on_user_added", fail)
    failed = await post("scripts/user/add", **ids)
    assert failed["status"] == "error" and "初始化账号失败" in failed["message"]
    (uid,) = script.users.keys()
    retry = await post("scripts/user/add", **ids)
    assert retry["code"] == 200 and retry["userId"] == str(uid)
    assert list(script.users.keys()) == [uid]


async def test_script_backup_lifecycle(editors, editor_client, local_crypto):
    post, targets = editors
    ids, script = targets["scripts"]
    scope = dict(**ids, target="run")
    saved = {"Mode": "repeat", "Retries": 3}
    current = {"Mode": "once", "Retries": 7}
    assert (
        await post("scripts/update", **ids, data={"Run": {**saved, "Token": "old"}})
    )["code"] == 200
    ensured = await post("scripts/backup/ensure", **scope)
    assert ensured["code"] == 200 and ensured["created"]
    selected = dict(**scope, time=ensured["time"])
    listing = (await editor_client.get("scripts/backup/list", params=scope)).json()
    assert listing["data"] == [{"time": selected["time"], "base": None}]
    assert not (await post("scripts/backup/ensure", **scope))["created"]
    assert (
        await post("scripts/update", **ids, data={"Run": {**current, "Token": "keep"}})
    )["code"] == 200
    before = await script.to_dict()
    preview = (
        await editor_client.get("scripts/backup/preview", params=selected)
    ).json()
    file = (
        await editor_client.get(
            "scripts/backup/file", params={**selected, "path": "run.json"}
        )
    ).json()
    assert file["code"] == preview["code"] == 200
    assert preview["data"]["files"] == [{"path": "run.json", "size": file["size"]}]
    assert json.loads(file["content"]) == saved
    assert await script.to_dict() == before

    (snapshot,) = Config.data_path.rglob("run.json")
    for invalid in (
        "{",
        json.dumps({**saved, "Token": "overwrite"}),
        json.dumps({**saved, "Retries": -1}),
    ):
        snapshot.write_text(invalid, encoding="utf-8")
        failed = await post("scripts/backup/restore", **selected)
        assert failed["code"] == 400 and failed["message"]
        assert await script.to_dict() == before
    snapshot.write_text(file["content"], encoding="utf-8")
    assert (await post("scripts/backup/restore", **selected))["code"] == 200
    after = (await post("scripts/get", **ids))["data"][ids["scriptId"]]["Run"]
    assert after == {**saved, "Token": UI_MASKED_VALUE}
    assert script.Run.Token == "keep"


@pytest.mark.parametrize(
    ("scope", "user", "expected"),
    [
        ("user", None, 400),
        (None, None, 400),
        ("user", "other", 400),
        ("script", "other", 400),
        ("user", "own", 200),
        ("script", None, 200),
    ],
)
async def test_backup_account_scope(
    editors, editor_client, monkeypatch, scope, user, expected
):
    post, targets = editors
    ids, script = targets["scripts"]
    owner = Plugin.trigger_owner(script)
    assert owner is not None
    decl = Plugin.script_types[owner]
    (pool,) = decl.restore_pools
    monkeypatch.setitem(
        Plugin.script_types,
        owner,
        replace(decl, restore_pools=(replace(pool, editor_scope=scope),)),
    )
    params = dict(**ids, target=pool.key)
    if user == "other":
        other_id, _ = await Config.add_script("Demo15")
        params["userId"] = (await post("scripts/user/add", scriptId=str(other_id)))[
            "userId"
        ]
    elif user == "own":
        params["userId"] = targets["scripts/user"][0]["userId"]
    response = (await editor_client.get("scripts/backup/list", params=params)).json()
    assert response["code"] == expected, response
    if expected == 400:
        assert ("不属于" if user else "userId") in response["message"]


@pytest.mark.parametrize("failure", ["copy", "after_files", None])
async def test_cross_base_restore_keeps_original_files_on_failure(
    editors, monkeypatch, tmp_path, failure
):
    post, _ = editors
    script_uid = Config.ScriptConfig.add(GeneralConfig)
    await Config.ScriptConfig.commit()
    script = Config.ScriptConfig[script_uid]
    assert isinstance(script, GeneralConfig)
    users = script.UserData
    user_uid = users.add(GeneralUserConfig, payload={"Info": {"Base": "independent"}})
    await users.commit()
    user = users[user_uid]
    root, live = tmp_path / "snapshots", tmp_path / "live"
    snapshot = archive.archive_files(
        {"engine/settings/run": "saved", "root.txt": "saved"}, root
    )
    assert snapshot is not None
    archive.write_backup_base(snapshot, "shared")
    original = {
        "engine/settings/old": b"old",
        "engine/unmanaged": b"keep",
        "whole/old": b"old",
        "root.txt": b"old",
    }
    for rel, data in original.items():
        path = live / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    async def backup_root(ctx):
        return root

    async def set_base(ctx, base):
        user.Info.Base = base
        await user.commit()

    async def restore(ctx, ts):
        assert user.Info.Base == "shared"
        archive.restore_dir(root, ts, live / "whole")
        if failure == "copy":
            copyfile = archive.shutil.copyfile

            def fail_last(source, dest):
                if source == snapshot / "root.txt":
                    raise PermissionError("文件正在使用")
                return copyfile(source, dest)

            monkeypatch.setattr(archive.shutil, "copyfile", fail_last)
        archive.restore_files(snapshot, live, dir_map={"engine": live / "engine"})
        if failure == "after_files":
            raise ValueError("回填失败")

    pool = ConfigRestorePool(
        key="mas",
        kind="user",
        mas_base="tri_state",
        backup_root=backup_root,
        set_base=set_base,
        restore=restore,
    )
    monkeypatch.setattr(Config, "_restore_pool_resolver", lambda _: [pool])
    response = await post(
        "scripts/backup/restore",
        scriptId=str(script_uid),
        userId=str(user_uid),
        target="mas",
        time=snapshot.name,
    )
    files = {key: path.read_bytes() for key, path in archive.dir_files(live).items()}
    if failure:
        assert response["status"] == "error" and user.Info.Base == "independent"
        assert files == original
    else:
        assert response["code"] == 200 and user.Info.Base == "shared"
        assert files == {
            "engine/settings/run": b"saved",
            "engine/unmanaged": b"keep",
            "root.txt": b"saved",
            "whole/engine/settings/run": b"saved",
            "whole/root.txt": b"saved",
        }


async def test_overlapping_restores_to_shared_directory(editors, monkeypatch, tmp_path):
    post, targets = editors
    ids, script = targets["scripts"]
    other_id, _ = await Config.add_script("Demo15")
    root, live = tmp_path / "backups", tmp_path / "shared"
    first = archive.archive_files({"config": "first"}, root)
    second = archive.archive_files({"config": "second"}, root)
    assert first is not None and second is not None
    started, finish = asyncio.Event(), asyncio.Event()

    async def restore(ctx, ts):
        archive.restore_dir(root, ts, live)
        if ts == first.name:
            started.set()
            await finish.wait()
            raise ValueError("回填失败")

    owner = Plugin.trigger_owner(script)
    assert owner is not None
    decl = Plugin.script_types[owner]
    (pool,) = decl.restore_pools
    monkeypatch.setitem(
        Plugin.script_types,
        owner,
        replace(decl, restore_pools=(replace(pool, restore=restore),)),
    )
    endpoint = "scripts/backup/restore"
    failing = asyncio.create_task(
        post(endpoint, **ids, target=pool.key, time=first.name)
    )
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        following = asyncio.create_task(
            post(endpoint, scriptId=str(other_id), target=pool.key, time=second.name)
        )
        await asyncio.sleep(0)
    finally:
        finish.set()
        failed = await failing
    assert failed["status"] == "error" and (await following)["status"] == "success"
    assert (live / "config").read_text() == "second"


async def test_option_source_is_one_segment_and_replaces_literal_inference():
    from app.config.fields.hints import hint_for_field

    for invalid in ("", ".", "../profiles", "nested/profiles", "a..b"):
        with pytest.raises(ValueError, match="option_source"):
            select(option_source=invalid)

    class Options(ConfigGroup):
        Profile: Annotated[Literal["a", "b"], select(option_source="profiles")] = "a"

    hint = hint_for_field("Profile", Options.model_fields["Profile"])
    assert hint.get("component") == "select" and "options" not in hint
