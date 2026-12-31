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
from pydantic import Field

from app.api import background_tasks, plan_router, plugin_router, scripts_router
from app.config import (
    UI_MASKED_VALUE,
    ConfigCollection,
    ConfigGroup,
    ConfigManager,
    Trigger,
    config_manager,
    legacy,
    select,
    trigger,
    trigger_field,
    ui,
)
from app.core import Config, Plugin
from app.core.background_tasks import BackgroundTaskRegistry
from app.models.config import (
    PlanEntry,
    PluginRecord,
    PluginRegistryCollection,
)
from app.models.task import TaskMode
from app.utils.common.config import archive
from app.utils.common.config.restore import ConfigRestorePool

if TYPE_CHECKING:
    from demo15 import Demo15Config


pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def editor_client():
    app = FastAPI()
    for router in (scripts_router, plan_router, plugin_router, background_tasks.router):
        app.include_router(router)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test/api/"
    ) as client:
        yield client


async def test_universal_plan_requires_owner_without_legacy_marker(monkeypatch):
    class UniversalPlanConfig(PlanEntry):
        class Metadata(PlanEntry.Info):
            script_id: str | None = None

        info: Metadata = Field(default_factory=Metadata)

    plans = ConfigCollection.build([UniversalPlanConfig])
    await plans.activate()
    monkeypatch.setattr(Config, "PlanConfig", plans)
    for alias in ("UniversalPlan", "UniversalPlanConfig"):
        with pytest.raises(ValueError, match="所属脚本"):
            await Config.add_plan(alias)
    assert not list(plans.values())


async def test_ordinary_plan_keeps_its_own_script_id(editor_client, monkeypatch):
    class IndependentPlan(PlanEntry):
        class Metadata(PlanEntry.Info):
            script_id: Annotated[str, legacy(group="Info", name="ScriptId")] = "local"

        info: Annotated[Metadata, ui(span=12)] = Field(default_factory=Metadata)

    plans = ConfigCollection.build([IndependentPlan])
    await plans.activate()
    monkeypatch.setattr(Config, "PlanConfig", plans)
    for unrelated in ("", "foreign"):
        response = await editor_client.post(
            "plan/add", json={"type": "IndependentPlan", "scriptId": unrelated}
        )
        assert response.json()["code"] == 200, response.text
        assert response.json()["data"]["info"]["script_id"] == "local"
        assert "Info" not in response.json()["data"]


@pytest_asyncio.fixture
async def editors(monkeypatch, editor_client, isolated_app_paths):
    monkeypatch.syspath_prepend(Config.source_path / "examples/demo15/src")
    from demo15 import PLUGIN

    scripts = ConfigCollection.build(
        [],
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


async def test_adapter_can_reject_save_without_changing_script(editors):
    reason = "此专项只支持单次运行"

    def reject_mode(_sender, event):
        if event.value == "repeat":
            raise ValueError(reason)

    post, targets = editors
    ids, script = targets["scripts"]
    saved = await post("scripts/update", **ids, data={"Run": {"Retries": 2}})
    assert saved["status"] == "success", saved
    before = (await post("scripts/get", **ids))["data"]

    script.connect(reject_mode, phase="runtime", group="Run", field="Mode")
    try:
        rejected = await post(
            "scripts/update", **ids, data={"Run": {"Mode": "repeat", "Retries": 3}}
        )
    finally:
        script.disconnect(reject_mode, phase="runtime", group="Run", field="Mode")

    assert rejected["code"] == 422 and rejected["status"] == "error"
    assert reason in rejected["message"]
    assert (await post("scripts/get", **ids))["data"] == before


async def test_config_import_trigger_finishes_in_the_selected_account(
    editors, editor_triggers, tmp_path
):
    from demo15 import Demo15UserConfig

    post, targets = editors
    _, script = targets["scripts"]
    previous_ids, _ = targets["scripts/user"]
    source = tmp_path / "profile.json"
    source.write_text('{"profile": "imported"}', encoding="utf-8")

    class ImportUser(Demo15UserConfig):
        Info: Demo15UserConfig.Credentials = Field(
            default_factory=Demo15UserConfig.Credentials
        )

        class Action(ConfigGroup):
            import_native: Trigger = trigger(timeout=120)

        action: Action = Field(default_factory=Action)

        @trigger_field("action.import_native")
        async def import_profile(self) -> None:
            target_directory = (
                Config.data_path / str(script.uid) / str(self.uid) / "ConfigFile"
            )
            contents = await asyncio.to_thread(source.read_bytes)
            target_directory.mkdir(parents=True, exist_ok=True)
            (target_directory / source.name).write_bytes(contents)

    script.users.add_type(ImportUser)
    await script.users.commit()
    user_uid = script.users.add(ImportUser)
    await script.users.commit()
    root = Config.data_path / str(script.uid)
    originals = {
        root / "Default" / "ConfigFile" / source.name: b"shared",
        root / previous_ids["userId"] / "ConfigFile" / source.name: b"other account",
    }
    for file, contents in originals.items():
        file.parent.mkdir(parents=True)
        file.write_bytes(contents)

    result = await post(
        "scripts/user/update",
        scriptId=str(script.uid),
        userId=str(user_uid),
        data={"action": {"import_native": True}},
    )

    assert result["code"] == 200, result
    assert await editor_triggers.drain(2)
    outcome = await post(
        "background_tasks/get", taskId=result["triggerTasks"]["action.import_native"]
    )
    assert outcome["data"]["state"] == "succeeded", outcome
    imported = root / str(user_uid) / "ConfigFile" / source.name
    assert imported.read_bytes() == source.read_bytes()
    assert {file: file.read_bytes() for file in originals} == originals


async def test_editor_capabilities_follow_scope_and_supported_modes(
    editors, monkeypatch
):
    post, targets = editors
    _, script = targets["scripts"]
    user_ids, user = targets["scripts/user"]
    # 已弃用的开关不再影响动态编辑器；同时保留旧消费者所需的 true。
    monkeypatch.setattr(type(user), "ui_auto_save", False)
    monkeypatch.setattr(type(script), "ui_auto_save", False)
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
    detail = (await post("scripts/user/get", **user_ids))["editor"]
    assert detail["autoSave"] is True
    assert detail["backupTargets"] == [
        {"key": "second", "kind": "script", "editorEvents": ["enter", "save"]},
        {"key": "first", "kind": "user", "editorEvents": ["leave"]},
    ]
    script_ids, _ = targets["scripts"]
    script_detail = await post("scripts/get", **script_ids)
    assert script_detail["editor"]["autoSave"] is True
    user_detail = await post("scripts/user/get", **user_ids)
    for response, entry in ((script_detail, script), (user_detail, user)):
        document = response["data"][str(entry.uid)]
        assert document["info"]["supported_modes"] == [TaskMode.SCRIPT_VIEW.value]
        assert "action" not in document["ui"]["hints"]
        assert "supported_modes" not in (await entry.to_dict())["info"]
    assert (await post("plan/get", **targets["plan"][0]))["editor"][
        "backupTargets"
    ] == []


@pytest_asyncio.fixture
async def editor_triggers(editors, monkeypatch):
    manager = ConfigManager()
    background = BackgroundTaskRegistry()
    manager.initialize_triggers(
        background, max_running=1, resolve_owner=Plugin.trigger_owner
    )
    monkeypatch.setattr(background_tasks, "BackgroundTaskManager", background)
    monkeypatch.setattr(config_manager, "_trigger_group", manager._trigger_group)
    monkeypatch.setattr(config_manager, "_trigger_owner", Plugin.trigger_owner)
    group = background.get_group("config-triggers")
    assert group is not None
    try:
        yield group
    finally:
        await manager.shutdown_triggers()


async def test_discover_path_uses_the_lock_and_only_updates_path(
    editors, editor_triggers
):
    import demo15

    post, targets = editors
    ids, entry = targets["scripts"]
    command = {**ids, "data": {"Info": {"DiscoverPath": True}}}
    before = await entry.to_dict()
    ticket = await entry.lock_s()
    try:
        rejected = await post("scripts/update", **command)
        assert rejected["code"] == 409 and not rejected["triggerTasks"]
        assert await entry.to_dict() == before
    finally:
        await entry.unlock(ticket)
    accepted = await post("scripts/update", **command)
    assert accepted["code"] == 200 and accepted["triggerTasks"]
    assert await editor_triggers.drain(2)
    outcome = await post(
        "background_tasks/get", taskId=accepted["triggerTasks"]["Info.DiscoverPath"]
    )
    assert outcome["data"]["state"] == "succeeded", outcome
    assert demo15.__file__ is not None
    before["Info"]["Path"] = str(Path(demo15.__file__).resolve().parent)
    assert await entry.to_dict() == before


async def test_first_account_concurrent_and_ordered(editors):
    post, _ = editors
    script_id, script_entry = await Config.add_script("Demo15")
    script = cast("Demo15Config", script_entry)
    ids = {"scriptId": str(script_id)}
    release_hook = asyncio.Event()
    initialized = []

    @script.users.connect(kind="add")
    def prepare_account(_sender, event):
        @config_manager.on_commit
        async def initialize():
            initialized.append(str(event.uid))
            await release_hook.wait()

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


async def test_first_account_retry_after_post_commit_failure(editors):
    post, _ = editors
    script_id, script_entry = await Config.add_script("Demo15")
    script = cast("Demo15Config", script_entry)
    ids = {"scriptId": str(script_id), "firstOnly": True}

    @script.users.connect(kind="add")
    def prepare_account(_sender, _event):
        @config_manager.on_commit
        async def fail():
            raise RuntimeError("初始化账号失败")

    created = await post("scripts/user/add", **ids)
    (uid,) = script.users.keys()
    assert created["code"] == 200 and created["userId"] == str(uid)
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
    post, targets = editors
    _, script = targets["scripts"]
    _, user = targets["scripts/user"]
    script_uid, user_uid = script.uid, user.uid
    user.info.mode = "independent"
    await user.commit()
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
        user.info.mode = base
        await user.commit()

    async def restore(ctx, ts):
        assert user.info.mode == "shared"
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
    owner = Plugin.trigger_owner(script)
    assert owner is not None
    decl = Plugin.script_types[owner]
    monkeypatch.setitem(
        Plugin.script_types, owner, replace(decl, restore_pools=(pool,))
    )
    response = await post(
        "scripts/backup/restore",
        scriptId=str(script_uid),
        userId=str(user_uid),
        target="mas",
        time=snapshot.name,
    )
    files = {key: path.read_bytes() for key, path in archive.dir_files(live).items()}
    if failure:
        assert response["status"] == "error" and user.info.mode == "independent"
        assert files == original
    else:
        assert response["code"] == 200 and user.info.mode == "shared"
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
