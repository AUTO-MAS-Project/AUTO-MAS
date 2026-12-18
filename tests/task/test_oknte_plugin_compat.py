import json
import os
import uuid
from unittest.mock import AsyncMock

import pytest

from app.core import Config
from app.models.config.script import OkNteConfig, OkNteUserConfig
from app.models.schema import OkNtePlanKey
from app.task.OkNte import api_service
from app.task.OkNte.AutoProxy import AutoProxyTask
from app.task.OkNte.config_schema import (
    DAILY_ROUTINE_CONFIGS_FILE,
    DAILY_ROUTINE_TASK_FILE,
    _normalize_daily_routine_items,
    build_fields_for_config,
    ensure_oknte_daily_routine_configs,
    load_oknte_option_labels,
    merge_missing_routine_items,
)
from app.task.OkNte.ScriptConfig import ScriptConfigTask
from app.task.OkNte.tools.backup_archive import (
    ensure_quick_config_dir,
    mas_config_dir,
    quick_config_dir,
)
from app.task.OkNte.tools.native_config import (
    backfill_missing_plugin_configs,
    record_snapshot_safe_names,
)
from app.task.OkNte.tools.plan import apply_plan
from app.task.OkNte.tools.runtime import OkNteProcessManager
from app.utils import io, process
from tests.config_support import activate_config
from tests.support.scheduler import create_runtime_tree


def _write_json(path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


@pytest.mark.asyncio
async def test_shared_mode_backfills_new_plugin_json_and_routine_items_without_overwriting_existing(
    tmp_path, monkeypatch
):
    mas_root = tmp_path / "mas"
    mas_root.mkdir()
    monkeypatch.chdir(mas_root)

    script_root = tmp_path / "oknte"
    launcher = script_root / "ok-nte.exe"
    script_root.mkdir()
    launcher.touch()
    log = script_root / "runtime.log"
    log.touch()
    live = script_root / "working" / "configs"
    live.mkdir(parents=True)

    script_id = str(uuid.uuid4())
    uid = uuid.uuid4()
    _root, script, _user = await create_runtime_tree(
        script_id=script_id, user_id=str(uid)
    )

    # 模拟任务开始前由 manager.prepare 拍下的原生配置快照（含新装插件与框架文件）
    temp_snapshot = mas_root / "data" / script_id / "Temp"
    _write_json(temp_snapshot / "CityDeliveryTask.json", {"启用": True})
    _write_json(temp_snapshot / "ExistingPluginTask.json", {"值": "native"})
    _write_json(temp_snapshot / "ok-script.json", {"internal": 1})
    _write_json(temp_snapshot / ".hidden.json", {"hidden": True})
    _write_json(
        temp_snapshot / DAILY_ROUTINE_TASK_FILE,
        {
            "Routine Items": [
                {"id": "daily_anomaly", "enabled": True},
                {"id": "cultivation_goal", "enabled": True, "meta": "from-native"},
                {"id": "city_delivery", "enabled": False},
            ]
        },
    )
    io.write_native_config_snapshot(
        temp_snapshot,
        script_id=script_id,
        original_exists=True,
        baseline=io.dir_fingerprint(temp_snapshot),
    )

    # 共享配置副本早于插件安装初始化，只有旧配置与账号自定义插件值
    shared_dir = mas_root / "data" / script_id / "Default" / "ConfigFile"
    _write_json(shared_dir / "ExistingPluginTask.json", {"值": "account"})
    _write_json(
        shared_dir / DAILY_ROUTINE_TASK_FILE,
        {
            "Routine Items": [
                {"id": "daily_anomaly", "enabled": False},
                {"id": "daily_claim", "enabled": True},
            ]
        },
    )

    config = await activate_config(
        OkNteConfig(
            Info={"RootPath": script_root},
            Script={"ScriptPath": launcher, "ConfigPath": live, "LogPath": log},
        )
    )
    account = await activate_config(
        OkNteUserConfig(
            Info={"Mode": "shared", "IfQuickConfig": False},
            Task={"TaskIndex": "2"},
        )
    )
    task = AutoProxyTask(script, config, {uid: account}, None)
    assert await task.check() == "Pass"
    await task.prepare()
    monkeypatch.setattr(process, "kill_process", AsyncMock(return_value=True))
    monkeypatch.setattr(
        OkNteProcessManager, "confirm_stopped", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(
        "app.task.OkNte.AutoProxy.archive_mas_runtime_backup", lambda *_: None
    )

    await task.set_oknte()

    assert json.loads((live / "CityDeliveryTask.json").read_text(encoding="utf-8")) == {
        "启用": True
    }
    assert json.loads(
        (live / "ExistingPluginTask.json").read_text(encoding="utf-8")
    ) == {"值": "account"}
    assert not (live / "ok-script.json").exists()
    assert not (live / ".hidden.json").exists()

    routine = json.loads((live / DAILY_ROUTINE_TASK_FILE).read_text(encoding="utf-8"))
    by_id = {item["id"]: item for item in routine["Routine Items"]}
    assert by_id["daily_anomaly"]["enabled"] is False
    assert by_id["cultivation_goal"] == {
        "id": "cultivation_goal",
        "enabled": True,
        "meta": "from-native",
    }
    assert by_id["city_delivery"] == {"id": "city_delivery", "enabled": False}


@pytest.mark.asyncio
async def test_quick_config_syncs_native_plugin_routine_items_and_loads_plugin_labels(
    tmp_path, monkeypatch
):
    mas_root = tmp_path / "mas"
    mas_root.mkdir()
    monkeypatch.chdir(mas_root)

    script_root = tmp_path / "oknte"
    working = script_root / "data" / "apps" / "ok-nte" / "working"
    live = working / "configs"
    live.mkdir(parents=True)
    (script_root / "ok-nte.exe").touch()
    log = script_root / "runtime.log"
    log.touch()

    _write_json(
        working / "ok_import" / "cultivation_goal" / "manifest.json",
        {"file_name": "cultivation_goal", "script_name": "消耗体力培养角色"},
    )
    _write_json(
        working / "ok_import" / "city_delivery" / "manifest.json",
        {"file_name": "city_delivery", "script_name": "运通全城"},
    )
    _write_json(
        live / DAILY_ROUTINE_TASK_FILE,
        {
            "Routine Items": [
                {"id": "cultivation_goal", "enabled": True, "native_extra": 2},
                {"id": "daily_anomaly", "enabled": True},
                {"id": "city_delivery", "enabled": True},
            ]
        },
    )

    config = await activate_config(
        OkNteConfig(
            Info={"RootPath": script_root},
            Script={
                "ScriptPath": script_root / "ok-nte.exe",
                "ConfigPath": live,
                "LogPath": log,
            },
        )
    )
    uid = config.UserData.add(
        OkNteUserConfig,
        payload={
            "Info": {"Mode": "native", "IfQuickConfig": True},
            "Task": {"TaskIndex": "2"},
        },
    )
    await config.UserData.commit()
    script_id = str(config.uid)
    monkeypatch.setattr(Config, "ScriptConfig", {config.uid: config})

    # 预置旧 QuickConfig：账号侧显式关闭了 cultivation_goal，尚未包含新装的 city_delivery
    qdir = quick_config_dir(script_id, str(uid))
    _write_json(
        qdir / DAILY_ROUTINE_TASK_FILE,
        {
            "Routine Items": [
                {"id": "cultivation_goal", "enabled": False, "custom_flag": 1},
                {"id": "daily_anomaly", "enabled": True},
            ]
        },
    )

    files, option_labels, _ = api_service.list_configs(script_id, str(uid))
    assert option_labels["cultivation_goal"] == "消耗体力培养角色"
    assert option_labels["city_delivery"] == "运通全城"

    routine_file = next(
        item for item in files if item["filename"] == DAILY_ROUTINE_TASK_FILE
    )
    routine_field = next(
        field for field in routine_file["fields"] if field["name"] == "Routine Items"
    )
    defs_by_id = {
        item["id"]: item["label"] for item in routine_field["itemDefinitions"]
    }
    assert defs_by_id["cultivation_goal"] == "消耗体力培养角色"
    assert defs_by_id["city_delivery"] == "运通全城"

    vals_by_id = {item["id"]: item for item in routine_field["value"]}
    assert vals_by_id["cultivation_goal"]["enabled"] is False
    assert vals_by_id["cultivation_goal"]["custom_flag"] == 1
    assert vals_by_id["cultivation_goal"]["native_extra"] == 2
    assert vals_by_id["city_delivery"]["enabled"] is True

    # 面板保存（前端不回传扩展键）时应保留已有扩展键
    api_service.save_configs(
        script_id,
        str(uid),
        configs={
            DAILY_ROUTINE_TASK_FILE: {
                "Routine Items": [
                    {"id": "cultivation_goal", "enabled": True},
                    {"id": "city_delivery", "enabled": False},
                ]
            }
        },
    )
    saved = json.loads((qdir / DAILY_ROUTINE_TASK_FILE).read_text(encoding="utf-8"))
    saved_by_id = {item["id"]: item for item in saved["Routine Items"]}
    assert saved_by_id["cultivation_goal"]["enabled"] is True
    assert saved_by_id["cultivation_goal"]["custom_flag"] == 1
    assert saved_by_id["city_delivery"]["enabled"] is False

    # 未知插件子任务不得误套用内置子任务的 SELECT_OPTIONS
    plugin_subtask_fields = build_fields_for_config(
        DAILY_ROUTINE_CONFIGS_FILE,
        {"city_delivery": {"模式": "自定义文本"}},
        load_oknte_option_labels(script_root),
    )
    city_group = next(f for f in plugin_subtask_fields if f["name"] == "city_delivery")
    assert city_group["label"] == "运通全城"
    assert city_group["children"][0]["type"] == "string"
    assert city_group["children"][0]["options"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("view_only", [False, True])
async def test_script_config_gui_backfills_missing_plugin_json_except_view_only(
    tmp_path, monkeypatch, view_only
):
    mas_root = tmp_path / "mas"
    mas_root.mkdir()
    monkeypatch.chdir(mas_root)

    script_root = tmp_path / "oknte"
    script_root.mkdir()
    launcher = script_root / "ok-nte.exe"
    launcher.touch()
    live = script_root / "configs"
    _write_json(live / "CityDeliveryTask.json", {"启用": True})
    _write_json(live / "Basic Options.json", {"v": "native"})
    _write_json(
        live / DAILY_ROUTINE_TASK_FILE,
        {
            "Routine Items": [
                {"id": "daily_anomaly", "enabled": True},
                {"id": "city_delivery", "enabled": True},
            ]
        },
    )

    uid = uuid.uuid4()
    script_id = str(uuid.uuid4())
    _root, script, _user = await create_runtime_tree(
        script_id=script_id, user_id=str(uid)
    )
    config = await activate_config(
        OkNteConfig(
            Info={"RootPath": script_root},
            Script={"ScriptPath": launcher, "ConfigPath": live},
        )
    )
    account = await activate_config(
        OkNteUserConfig(Info={"Mode": "independent", "IfQuickConfig": True})
    )
    restored_quick = quick_config_dir(script_id, str(uid))
    _write_json(restored_quick / "Basic Options.json", {"v": "account"})
    old_routine_bytes = json.dumps(
        {"Routine Items": [{"id": "daily_anomaly", "enabled": False}]},
        ensure_ascii=False,
    ).encode("utf-8")
    restored_quick.mkdir(parents=True, exist_ok=True)
    (restored_quick / DAILY_ROUTINE_TASK_FILE).write_bytes(old_routine_bytes)

    task = ScriptConfigTask(script, config, {uid: account}, None, view_only=view_only)
    if view_only:
        # 构造阶段不得把 live 的新日常项写入已恢复备份的 QuickConfig
        assert (
            restored_quick / DAILY_ROUTINE_TASK_FILE
        ).read_bytes() == old_routine_bytes
    await task.prepare()

    monkeypatch.setattr(OkNteProcessManager, "kill", AsyncMock())
    monkeypatch.setattr(process, "kill_process", AsyncMock(return_value=True))
    monkeypatch.setattr(
        OkNteProcessManager, "confirm_stopped", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(
        "app.task.OkNte.ScriptConfig.archive_mas_runtime_backup", lambda *_: None
    )

    await task.set_oknte()

    assert json.loads((live / "Basic Options.json").read_text(encoding="utf-8")) == {
        "v": "account"
    }
    assert (live / "CityDeliveryTask.json").exists() is (not view_only)
    live_routine = json.loads(
        (live / DAILY_ROUTINE_TASK_FILE).read_text(encoding="utf-8")
    )
    live_ids = {item["id"] for item in live_routine["Routine Items"]}
    assert ("city_delivery" in live_ids) is (not view_only)
    if view_only:
        assert (
            restored_quick / DAILY_ROUTINE_TASK_FILE
        ).read_bytes() == old_routine_bytes


@pytest.mark.asyncio
async def test_committed_empty_snapshot_prevents_cross_account_plugin_leakage(
    tmp_path, monkeypatch
):
    mas_root = tmp_path / "mas"
    mas_root.mkdir()
    monkeypatch.chdir(mas_root)

    script_root = tmp_path / "oknte"
    script_root.mkdir()
    launcher = script_root / "ok-nte.exe"
    launcher.touch()
    log = script_root / "runtime.log"
    log.touch()
    live = script_root / "configs"

    script_id = str(uuid.uuid4())
    uid_a, uid_b = uuid.uuid4(), uuid.uuid4()
    _root, script, _user = await create_runtime_tree(
        script_id=script_id, user_id=str(uid_a)
    )

    # manager.prepare 拍下「任务前无原生配置」的已提交快照（original_exists=False）
    temp_snapshot = mas_root / "data" / script_id / "Temp"
    temp_snapshot.mkdir(parents=True)
    io.write_native_config_snapshot(
        temp_snapshot, script_id=script_id, original_exists=False, baseline=""
    )

    # 账号 A 拥有独有插件配置；账号 B 仅有独立基础配置
    dir_a = mas_root / "data" / script_id / str(uid_a) / "ConfigFile"
    _write_json(dir_a / "OnlyAPlugin.json", {"owner": "A"})
    _write_json(
        dir_a / DAILY_ROUTINE_TASK_FILE,
        {"Routine Items": [{"id": "only_a_plugin", "enabled": True}]},
    )
    dir_b = mas_root / "data" / script_id / str(uid_b) / "ConfigFile"
    _write_json(dir_b / "Basic Options.json", {"owner": "B"})
    _write_json(
        dir_b / DAILY_ROUTINE_TASK_FILE,
        {"Routine Items": [{"id": "daily_anomaly", "enabled": True}]},
    )

    config = await activate_config(
        OkNteConfig(
            Info={"RootPath": script_root},
            Script={"ScriptPath": launcher, "ConfigPath": live, "LogPath": log},
        )
    )
    acc_a = await activate_config(
        OkNteUserConfig(
            Info={"Mode": "independent", "IfQuickConfig": False},
            Task={"TaskIndex": "2"},
        )
    )
    acc_b = await activate_config(
        OkNteUserConfig(
            Info={"Mode": "independent", "IfQuickConfig": False},
            Task={"TaskIndex": "2"},
        )
    )
    monkeypatch.setattr(process, "kill_process", AsyncMock(return_value=True))
    monkeypatch.setattr(
        OkNteProcessManager, "confirm_stopped", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(
        "app.task.OkNte.AutoProxy.archive_mas_runtime_backup", lambda *_: None
    )

    # 账号 A 先下发，此时 live 含有 A 的插件文件
    task_a = AutoProxyTask(script, config, {uid_a: acc_a, uid_b: acc_b}, None)
    assert await task_a.check() == "Pass"
    await task_a.prepare()
    await task_a.set_oknte()
    assert (live / "OnlyAPlugin.json").is_file()

    # 账号 B 紧接着下发并回写，绝不能从 live 把 A 的插件文件或日常项吸进 B
    _root_b, script_b, _user_b = await create_runtime_tree(
        script_id=script_id, user_id=str(uid_b)
    )
    task_b = AutoProxyTask(script_b, config, {uid_a: acc_a, uid_b: acc_b}, None)
    assert await task_b.check() == "Pass"
    await task_b.prepare()
    await task_b.set_oknte()
    await task_b.update_config()

    assert not (live / "OnlyAPlugin.json").exists()
    assert not (dir_b / "OnlyAPlugin.json").exists()
    b_routine = json.loads(
        (dir_b / DAILY_ROUTINE_TASK_FILE).read_text(encoding="utf-8")
    )
    assert all(item["id"] != "only_a_plugin" for item in b_routine["Routine Items"])


@pytest.mark.asyncio
async def test_first_quick_init_and_non_native_quick_preserve_snapshot_and_plugin_subconfigs(
    tmp_path, monkeypatch
):
    mas_root = tmp_path / "mas"
    mas_root.mkdir()
    monkeypatch.chdir(mas_root)

    script_root = tmp_path / "oknte"
    script_root.mkdir()
    launcher = script_root / "ok-nte.exe"
    launcher.touch()
    log = script_root / "runtime.log"
    log.touch()
    live = script_root / "configs"
    # live 已被前一账号改写
    _write_json(live / "Basic Options.json", {"from": "account_a_live"})
    _write_json(
        live / DAILY_ROUTINE_TASK_FILE,
        {"Routine Items": [{"id": "account_a_only", "enabled": True}]},
    )

    script_id = str(uuid.uuid4())
    uid = uuid.uuid4()
    _root, script, _user = await create_runtime_tree(
        script_id=script_id, user_id=str(uid)
    )

    # Temp 快照保存了真正的任务前原生配置（含插件子配置）
    temp_snapshot = mas_root / "data" / script_id / "Temp"
    _write_json(temp_snapshot / "Basic Options.json", {"from": "native_temp"})
    _write_json(
        temp_snapshot / DAILY_ROUTINE_TASK_FILE,
        {"Routine Items": [{"id": "city_delivery", "enabled": True}]},
    )
    _write_json(
        temp_snapshot / DAILY_ROUTINE_CONFIGS_FILE,
        {"city_delivery": {"自动接单": True}},
    )
    io.write_native_config_snapshot(
        temp_snapshot,
        script_id=script_id,
        original_exists=True,
        baseline=io.dir_fingerprint(temp_snapshot),
    )

    config = await activate_config(
        OkNteConfig(
            Info={"RootPath": script_root},
            Script={"ScriptPath": launcher, "ConfigPath": live, "LogPath": log},
        )
    )
    account = await activate_config(
        OkNteUserConfig(
            Info={"Mode": "native", "IfQuickConfig": True},
            Task={"TaskIndex": "2"},
        )
    )
    monkeypatch.setattr(process, "kill_process", AsyncMock(return_value=True))
    monkeypatch.setattr(
        OkNteProcessManager, "confirm_stopped", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(
        "app.task.OkNte.AutoProxy.archive_mas_runtime_backup", lambda *_: None
    )

    task = AutoProxyTask(script, config, {uid: account}, None)
    assert await task.check() == "Pass"
    await task.prepare()
    await task.set_oknte()

    assert json.loads((live / "Basic Options.json").read_text(encoding="utf-8")) == {
        "from": "native_temp"
    }
    live_routine = json.loads(
        (live / DAILY_ROUTINE_TASK_FILE).read_text(encoding="utf-8")
    )
    live_ids = {item["id"] for item in live_routine["Routine Items"]}
    assert "city_delivery" in live_ids
    assert "account_a_only" not in live_ids
    live_subconfigs = json.loads(
        (live / DAILY_ROUTINE_CONFIGS_FILE).read_text(encoding="utf-8")
    )
    assert live_subconfigs["city_delivery"] == {"自动接单": True}


def test_normalize_preserves_exclusive_choice_duplicate_extras_plan_and_deep_manifest(
    tmp_path,
):
    # 1. 仅启用 daily_anomaly_hunter 时，补齐缺失的 daily_anomaly 不得抢占并关闭 hunter
    normalized = _normalize_daily_routine_items(
        [{"id": "daily_anomaly_hunter", "enabled": True}],
        extra_items=[{"id": "city_delivery", "enabled": True}],
    )
    by_id = {item["id"]: item for item in normalized}
    assert by_id["daily_anomaly_hunter"]["enabled"] is True
    assert by_id["daily_anomaly"]["enabled"] is False
    assert by_id["city_delivery"]["enabled"] is True

    # 2. 同 ID 未知插件重复出现时按出现次序分别保留各自扩展键
    dup_merged = _normalize_daily_routine_items(
        [
            {"id": "custom_step", "enabled": True},
            {"id": "custom_step", "enabled": False},
        ],
        extra_items=[
            {"id": "custom_step", "enabled": False, "slot": 1},
            {"id": "custom_step", "enabled": True, "slot": 2},
        ],
    )
    custom_entries = [item for item in dup_merged if item["id"] == "custom_step"]
    assert custom_entries == [
        {"id": "custom_step", "enabled": True, "slot": 1},
        {"id": "custom_step", "enabled": False, "slot": 2},
    ]

    # 3. 计划覆写 Routine Items 时保留已有项上的扩展字段
    plan_dir = tmp_path / "plan-cfg"
    _write_json(
        plan_dir / DAILY_ROUTINE_TASK_FILE,
        {
            "Routine Items": [
                {"id": "daily_anomaly", "enabled": True, "custom_tag": "keep"}
            ]
        },
    )
    apply_plan(
        plan_dir,
        OkNtePlanKey(
            Configs={
                DAILY_ROUTINE_TASK_FILE: {
                    "Routine Items": [{"id": "daily_anomaly", "enabled": False}]
                }
            }
        ),
    )
    planned = json.loads(
        (plan_dir / DAILY_ROUTINE_TASK_FILE).read_text(encoding="utf-8")
    )
    assert planned["Routine Items"] == [
        {"id": "daily_anomaly", "enabled": False, "custom_tag": "keep"}
    ]

    # 4. 超深嵌套损坏 manifest 触发 RecursionError 时不得中断标签加载
    root = tmp_path / "deep-oknte"
    bad_manifest = root / "ok_import" / "bad_plug" / "manifest.json"
    bad_manifest.parent.mkdir(parents=True)
    bad_manifest.write_text("[" * 5000 + "]" * 5000, encoding="utf-8")
    good_manifest = root / "ok_import" / "good_plug" / "manifest.json"
    _write_json(good_manifest, {"script_name": "正常插件"})
    labels = load_oknte_option_labels(root)
    assert labels["good_plug"] == "正常插件"


@pytest.mark.asyncio
async def test_file_mode_empty_snapshot_isolation_and_quick_init_target_name(
    tmp_path, monkeypatch
):
    mas_root = tmp_path / "mas"
    mas_root.mkdir()
    monkeypatch.chdir(mas_root)

    script_root = tmp_path / "oknte"
    script_root.mkdir()
    launcher = script_root / "ok-nte.exe"
    launcher.touch()
    log = script_root / "runtime.log"
    log.touch()
    live_file = script_root / "configs" / "DailyRoutineTask.json"

    script_id = str(uuid.uuid4())
    uid_a, uid_b = uuid.uuid4(), uuid.uuid4()
    _root_a, script_a, _ = await create_runtime_tree(
        script_id=script_id, user_id=str(uid_a)
    )
    _root_b, script_b, _ = await create_runtime_tree(
        script_id=script_id, user_id=str(uid_b)
    )

    # 1. File 模式 original_exists=False：A 下发写 live，空独立目录的 B 不得从 live 吸取 A 的配置
    temp_snapshot = mas_root / "data" / script_id / "Temp"
    temp_snapshot.mkdir(parents=True)
    io.write_native_config_snapshot(
        temp_snapshot, script_id=script_id, original_exists=False, baseline=""
    )
    dir_a = mas_root / "data" / script_id / str(uid_a) / "ConfigFile"
    _write_json(
        dir_a / live_file.name, {"Routine Items": [{"id": "only_a", "enabled": True}]}
    )

    config = await activate_config(
        OkNteConfig(
            Info={"RootPath": script_root},
            Script={
                "ScriptPath": launcher,
                "ConfigPath": live_file,
                "ConfigPathMode": "File",
                "LogPath": log,
            },
        )
    )
    acc_a = await activate_config(
        OkNteUserConfig(
            Info={"Mode": "independent", "IfQuickConfig": False},
            Task={"TaskIndex": "2"},
        )
    )
    acc_b = await activate_config(
        OkNteUserConfig(
            Info={"Mode": "independent", "IfQuickConfig": False},
            Task={"TaskIndex": "2"},
        )
    )
    monkeypatch.setattr(process, "kill_process", AsyncMock(return_value=True))
    monkeypatch.setattr(
        OkNteProcessManager, "confirm_stopped", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(
        "app.task.OkNte.AutoProxy.archive_mas_runtime_backup", lambda *_: None
    )

    task_a = AutoProxyTask(script_a, config, {uid_a: acc_a, uid_b: acc_b}, None)
    assert await task_a.check() == "Pass"
    await task_a.prepare()
    await task_a.set_oknte()
    assert live_file.is_file()

    task_b = AutoProxyTask(script_b, config, {uid_a: acc_a, uid_b: acc_b}, None)
    assert await task_b.check() == "Pass"
    await task_b.prepare()
    with pytest.raises(FileNotFoundError, match="未初始化"):
        await task_b.set_oknte()

    # 2. File 模式 native + quick 首次初始化：应从 Temp/config.temp 写为 QuickConfig/<live.name>
    script_id_2 = str(uuid.uuid4())
    uid_q = uuid.uuid4()
    _root_q, script_q, _ = await create_runtime_tree(
        script_id=script_id_2, user_id=str(uid_q)
    )
    snap2 = mas_root / "data" / script_id_2 / "Temp"
    _write_json(
        snap2 / "config.temp",
        {"Routine Items": [{"id": "from_temp", "enabled": True}]},
    )
    io.write_native_config_snapshot(
        snap2, script_id=script_id_2, original_exists=True, baseline="abc"
    )
    acc_q = await activate_config(
        OkNteUserConfig(
            Info={"Mode": "native", "IfQuickConfig": True},
            Task={"TaskIndex": "2"},
        )
    )
    task_q = AutoProxyTask(script_q, config, {uid_q: acc_q}, None)
    assert await task_q.check() == "Pass"
    await task_q.prepare()
    await task_q.set_oknte()

    qdir = quick_config_dir(script_id_2, str(uid_q))
    assert (qdir / live_file.name).is_file()
    assert not (qdir / "config.temp").exists()
    assert json.loads(live_file.read_text(encoding="utf-8")) == {
        "Routine Items": [{"id": "from_temp", "enabled": True}]
    }


@pytest.mark.asyncio
async def test_shared_mode_with_quick_config_preserves_plugin_json_and_subconfigs(
    tmp_path, monkeypatch
):
    mas_root = tmp_path / "mas"
    mas_root.mkdir()
    monkeypatch.chdir(mas_root)

    script_root = tmp_path / "oknte"
    script_root.mkdir()
    launcher = script_root / "ok-nte.exe"
    launcher.touch()
    log = script_root / "runtime.log"
    log.touch()
    live = script_root / "configs"
    live.mkdir(parents=True)

    script_id = str(uuid.uuid4())
    uid = uuid.uuid4()
    _root, script, _ = await create_runtime_tree(script_id=script_id, user_id=str(uid))

    # 共享基底含账号侧独有插件日常项与子配置；原生快照含新装插件 JSON；旧 QuickConfig 都不含这些插件
    shared_dir = mas_root / "data" / script_id / "Default" / "ConfigFile"
    _write_json(
        shared_dir / DAILY_ROUTINE_TASK_FILE,
        {"Routine Items": [{"id": "shared_plugin", "enabled": True}]},
    )
    _write_json(
        shared_dir / DAILY_ROUTINE_CONFIGS_FILE,
        {"shared_plugin": {"开关": True}},
    )
    temp_snapshot = mas_root / "data" / script_id / "Temp"
    _write_json(temp_snapshot / "CityDeliveryTask.json", {"启用": True})
    _write_json(
        temp_snapshot / DAILY_ROUTINE_TASK_FILE,
        {"Routine Items": [{"id": "city_delivery", "enabled": True}]},
    )
    io.write_native_config_snapshot(
        temp_snapshot,
        script_id=script_id,
        original_exists=True,
        baseline=io.dir_fingerprint(temp_snapshot),
    )

    qdir = quick_config_dir(script_id, str(uid))
    _write_json(
        qdir / DAILY_ROUTINE_TASK_FILE,
        {"Routine Items": [{"id": "daily_anomaly", "enabled": False}]},
    )
    _write_json(
        qdir / DAILY_ROUTINE_CONFIGS_FILE,
        {"daily_anomaly": {"目标消耗体力": 90}},
    )

    config = await activate_config(
        OkNteConfig(
            Info={"RootPath": script_root},
            Script={"ScriptPath": launcher, "ConfigPath": live, "LogPath": log},
        )
    )
    account = await activate_config(
        OkNteUserConfig(
            Info={"Mode": "shared", "IfQuickConfig": True},
            Task={"TaskIndex": "2"},
        )
    )
    monkeypatch.setattr(process, "kill_process", AsyncMock(return_value=True))
    monkeypatch.setattr(
        OkNteProcessManager, "confirm_stopped", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(
        "app.task.OkNte.AutoProxy.archive_mas_runtime_backup", lambda *_: None
    )

    task = AutoProxyTask(script, config, {uid: account}, None)
    assert await task.check() == "Pass"
    await task.prepare()
    await task.set_oknte()

    assert json.loads((live / "CityDeliveryTask.json").read_text(encoding="utf-8")) == {
        "启用": True
    }
    live_routine = json.loads(
        (live / DAILY_ROUTINE_TASK_FILE).read_text(encoding="utf-8")
    )
    by_id = {item["id"]: item["enabled"] for item in live_routine["Routine Items"]}
    assert by_id["daily_anomaly"] is False
    assert by_id["shared_plugin"] is True
    assert by_id["city_delivery"] is True

    live_sub = json.loads(
        (live / DAILY_ROUTINE_CONFIGS_FILE).read_text(encoding="utf-8")
    )
    assert live_sub["daily_anomaly"]["目标消耗体力"] == 90
    assert live_sub["shared_plugin"] == {"开关": True}


def test_null_routine_items_rejected_instead_of_reset_to_defaults(tmp_path):
    cfg_dir = tmp_path / "cfg"
    _write_json(cfg_dir / DAILY_ROUTINE_TASK_FILE, {"Routine Items": None})
    with pytest.raises(ValueError, match="Routine Items 必须是列表"):
        ensure_oknte_daily_routine_configs(cfg_dir)

    native_dir = tmp_path / "native"
    _write_json(
        native_dir / DAILY_ROUTINE_TASK_FILE,
        {"Routine Items": [{"id": "city_delivery", "enabled": True}]},
    )
    with pytest.raises(ValueError, match="Routine Items 必须是列表"):
        merge_missing_routine_items(
            cfg_dir / DAILY_ROUTINE_TASK_FILE,
            native_dir / DAILY_ROUTINE_TASK_FILE,
        )


@pytest.mark.asyncio
async def test_first_time_quick_and_mas_init_excludes_disallowed_native_routine_file(
    tmp_path, monkeypatch
):
    mas_root = tmp_path / "mas"
    mas_root.mkdir()
    monkeypatch.chdir(mas_root)

    script_root = tmp_path / "oknte"
    script_root.mkdir()
    launcher = script_root / "ok-nte.exe"
    launcher.touch()
    log = script_root / "runtime.log"
    log.touch()
    live = script_root / "configs"
    _write_json(live / "Basic Options.json", {"safe": True})

    script_id = str(uuid.uuid4())
    uid_q = uuid.uuid4()
    uid_ind = uuid.uuid4()

    # 模拟快照提交时 copy_tree(links="follow") 已将符号链接 DailyRoutineTask.json 实体化进 Temp，
    # 但快照提交前记录的安全清单排除了它，同时 Temp 中还存在隐藏文件与框架文件。
    temp_snapshot = mas_root / "data" / script_id / "Temp"
    _write_json(temp_snapshot / "Basic Options.json", {"safe": True})
    _write_json(temp_snapshot / ".hidden.json", {"secret": 1})
    _write_json(temp_snapshot / "ok-script.json", {"internal": 1})
    _write_json(
        temp_snapshot / DAILY_ROUTINE_TASK_FILE,
        {"Routine Items": [{"id": "leaked_symlink_plugin", "enabled": True}]},
    )
    io.write_native_config_snapshot(
        temp_snapshot,
        script_id=script_id,
        original_exists=True,
        baseline=io.dir_fingerprint(temp_snapshot),
    )
    record_snapshot_safe_names(
        temp_snapshot,
        script_id=script_id,
        safe_names=frozenset({"basic options.json"}),
    )

    config = await activate_config(
        OkNteConfig(
            Info={"RootPath": script_root},
            Script={"ScriptPath": launcher, "ConfigPath": live, "LogPath": log},
        )
    )

    # 1. 无旧账号/Default 副本时首次初始化 QuickConfig，并继续执行 native+Quick set_oknte + update_config：
    #    live 与 QuickConfig 都不得回流被安全清单排除的 leaked_symlink_plugin
    qdir = ensure_quick_config_dir(
        script_id, str(uid_q), config, native_config_dir=temp_snapshot
    )
    assert json.loads((qdir / "Basic Options.json").read_text(encoding="utf-8")) == {
        "safe": True
    }
    assert not (qdir / ".hidden.json").exists()
    assert not (qdir / "ok-script.json").exists()
    quick_routine = json.loads(
        (qdir / DAILY_ROUTINE_TASK_FILE).read_text(encoding="utf-8")
    )
    quick_ids = {item["id"] for item in quick_routine["Routine Items"]}
    assert "leaked_symlink_plugin" not in quick_ids

    monkeypatch.setattr(process, "kill_process", AsyncMock(return_value=True))
    monkeypatch.setattr(
        OkNteProcessManager, "confirm_stopped", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(
        "app.task.OkNte.AutoProxy.archive_mas_runtime_backup", lambda *_: None
    )
    _root_q, script_q, _ = await create_runtime_tree(
        script_id=script_id, user_id=str(uid_q)
    )
    acc_q = await activate_config(
        OkNteUserConfig(
            Info={"Mode": "native", "IfQuickConfig": True},
            Task={"TaskIndex": "2"},
        )
    )
    task_q = AutoProxyTask(script_q, config, {uid_q: acc_q}, None)
    assert await task_q.check() == "Pass"
    await task_q.prepare()
    await task_q.set_oknte()
    await task_q.update_config()

    live_routine = json.loads(
        (live / DAILY_ROUTINE_TASK_FILE).read_text(encoding="utf-8")
    )
    assert "leaked_symlink_plugin" not in {
        item["id"] for item in live_routine["Routine Items"]
    }
    quick_after = json.loads(
        (qdir / DAILY_ROUTINE_TASK_FILE).read_text(encoding="utf-8")
    )
    assert "leaked_symlink_plugin" not in {
        item["id"] for item in quick_after["Routine Items"]
    }

    # 2. 无旧账号副本时首次从 Temp 初始化 independent 账号目录：同样按安全清单过滤
    _root, script_ind, _ = await create_runtime_tree(
        script_id=script_id, user_id=str(uid_ind)
    )
    acc_ind = await activate_config(
        OkNteUserConfig(
            Info={"Mode": "independent", "IfQuickConfig": False},
            Task={"TaskIndex": "2"},
        )
    )
    task = AutoProxyTask(script_ind, config, {uid_ind: acc_ind}, None)
    assert await task.check() == "Pass"
    await task.prepare()
    initialized_dir = task._ensure_oknte_mas_config_dir()
    assert initialized_dir == mas_config_dir(script_id, str(uid_ind))
    assert json.loads(
        (initialized_dir / "Basic Options.json").read_text(encoding="utf-8")
    ) == {"safe": True}
    assert not (initialized_dir / DAILY_ROUTINE_TASK_FILE).exists()
    assert not (initialized_dir / ".hidden.json").exists()
    assert not (initialized_dir / "ok-script.json").exists()


@pytest.mark.asyncio
async def test_api_save_and_staged_runtime_reject_null_routine_items_without_mutating(
    tmp_path, monkeypatch
):
    mas_root = tmp_path / "mas"
    mas_root.mkdir()
    monkeypatch.chdir(mas_root)

    script_root = tmp_path / "oknte"
    script_root.mkdir()
    launcher = script_root / "ok-nte.exe"
    launcher.touch()
    log = script_root / "runtime.log"
    log.touch()
    live = script_root / "configs"
    _write_json(live / "Basic Options.json", {"v": 1})

    config = await activate_config(
        OkNteConfig(
            Info={"RootPath": script_root},
            Script={"ScriptPath": launcher, "ConfigPath": live, "LogPath": log},
        )
    )
    uid = config.UserData.add(
        OkNteUserConfig,
        payload={
            "Info": {"Mode": "native", "IfQuickConfig": True},
            "Task": {"TaskIndex": "2"},
        },
    )
    await config.UserData.commit()
    script_id = str(config.uid)
    monkeypatch.setattr(Config, "ScriptConfig", {config.uid: config})

    qdir = quick_config_dir(script_id, str(uid))
    routine_path = qdir / DAILY_ROUTINE_TASK_FILE
    _write_json(
        routine_path,
        {"Routine Items": [{"id": "daily_anomaly", "enabled": True}]},
    )
    api_service.list_configs(script_id, str(uid))
    original_bytes = routine_path.read_bytes()

    # 1. API 提交 Routine Items: null 必须被拒绝且原文件字节不变，面板不自锁
    with pytest.raises(ValueError, match="Routine Items 必须是列表"):
        api_service.save_configs(
            script_id,
            str(uid),
            configs={DAILY_ROUTINE_TASK_FILE: {"Routine Items": None}},
        )
    assert routine_path.read_bytes() == original_bytes
    files, _, _ = api_service.list_configs(script_id, str(uid))
    assert any(item["filename"] == DAILY_ROUTINE_TASK_FILE for item in files)

    # 2. 原生无安全日常文件（或无原生基线）时，暂存中损坏的 Routine Items: null 仍须报错
    staged_corrupt = tmp_path / "staged-corrupt"
    _write_json(staged_corrupt / DAILY_ROUTINE_TASK_FILE, {"Routine Items": None})
    with pytest.raises(ValueError, match="Routine Items 必须是列表"):
        backfill_missing_plugin_configs(staged_corrupt, live)
    with pytest.raises(ValueError, match="Routine Items 必须是列表"):
        backfill_missing_plugin_configs(staged_corrupt, None)

    # 3. 非原生来源 + QuickConfig 覆盖前对暂存 Routine Items: null 同样报错，不静默覆盖
    uid_shared = config.UserData.add(
        OkNteUserConfig,
        payload={
            "Info": {"Mode": "shared", "IfQuickConfig": True},
            "Task": {"TaskIndex": "2"},
        },
    )
    await config.UserData.commit()
    _root, script_item, _ = await create_runtime_tree(
        script_id=script_id, user_id=str(uid_shared)
    )
    task = AutoProxyTask(
        script_item, config, {uid_shared: config.UserData[uid_shared]}, None
    )
    assert await task.check() == "Pass"
    await task.prepare()
    with pytest.raises(ValueError, match="Routine Items 必须是列表"):
        task._apply_oknte_quick_config(staged_corrupt, native_baseline=live)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["native", "shared"])
async def test_gui_saved_plugin_json_in_quick_config_survives_proxy_and_writeback(
    tmp_path, monkeypatch, mode
):
    mas_root = tmp_path / "mas"
    mas_root.mkdir()
    monkeypatch.chdir(mas_root)

    script_root = tmp_path / "oknte"
    script_root.mkdir()
    launcher = script_root / "ok-nte.exe"
    launcher.touch()
    log = script_root / "runtime.log"
    log.touch()
    live = script_root / "configs"
    _write_json(live / "Basic Options.json", {"v": "base"})
    _write_json(live / "CityDeliveryTask.json", {"路线": "旧路线"})
    _write_json(live / "ok-script.json", {"framework": "native_old"})
    _write_json(
        live / DAILY_ROUTINE_TASK_FILE,
        {
            "Routine Items": [
                {"id": "daily_anomaly", "enabled": True},
                {"id": "city_delivery", "enabled": True},
            ]
        },
    )

    script_id = str(uuid.uuid4())
    uid = uuid.uuid4()
    if mode == "shared":
        shared_dir = mas_config_dir(script_id, "Default")
        _write_json(shared_dir / "Basic Options.json", {"v": "shared"})
        _write_json(shared_dir / "CityDeliveryTask.json", {"路线": "共享旧路线"})

    config = await activate_config(
        OkNteConfig(
            Info={"RootPath": script_root},
            Script={"ScriptPath": launcher, "ConfigPath": live, "LogPath": log},
        )
    )
    account = await activate_config(
        OkNteUserConfig(
            Info={"Mode": mode, "IfQuickConfig": True},
            Task={"TaskIndex": "2"},
        )
    )

    monkeypatch.setattr(process, "kill_process", AsyncMock(return_value=True))
    monkeypatch.setattr(
        OkNteProcessManager, "confirm_stopped", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(
        "app.task.OkNte.ScriptConfig.archive_mas_runtime_backup", lambda *_: None
    )
    monkeypatch.setattr(
        "app.task.OkNte.AutoProxy.archive_mas_runtime_backup", lambda *_: None
    )

    # 1. GUI 会话加载配置后，用户在 OK-NTE 窗口修改独立插件 JSON（含自定义原始格式字节）并保存回 QuickConfig，
    #    同时 QuickConfig 里留有一份旧的面板外内置文件 AutoLoginTask.json
    _root_gui, script_gui, _ = await create_runtime_tree(
        script_id=script_id, user_id=str(uid)
    )
    gui_task = ScriptConfigTask(script_gui, config, {uid: account}, None)
    await gui_task.set_oknte()
    gui_task._gui_started = True
    raw_plugin_bytes = b'{\n    "route": "GUI-new",\n    "keep_raw_format": true\n}\n'
    (live / "CityDeliveryTask.json").write_bytes(raw_plugin_bytes)
    _write_json(live / "AutoLoginTask.json", {"account": "stale_quick_builtin"})
    _write_json(live / "ok-script.json", {"framework": "gui_stale"})
    _write_json(live / ".hidden.json", {"secret": "gui_hidden"})
    await gui_task.final_task()

    qdir = quick_config_dir(script_id, str(uid))
    assert (qdir / "CityDeliveryTask.json").read_bytes() == raw_plugin_bytes

    # 2. 模拟任务前原生/共享基底仍为旧插件值（含小写变体名）且更新了内置 AutoLoginTask.json：
    #    下轮托管应原样读到 GUI 新插件字节，不让 Quick 中旧内置 AutoLoginTask.json 盖掉新基底，
    #    不覆写原生 ok-script.json / .hidden.json，且回写后 QuickConfig 仍保持原字节。
    temp_snapshot = mas_root / "data" / script_id / "Temp"
    _write_json(temp_snapshot / "Basic Options.json", {"v": "base"})
    _write_json(temp_snapshot / "citydeliverytask.json", {"route": "native_old"})
    _write_json(temp_snapshot / "AutoLoginTask.json", {"account": "fresh_base_builtin"})
    _write_json(temp_snapshot / "ok-script.json", {"framework": "native_fresh"})
    _write_json(
        temp_snapshot / DAILY_ROUTINE_TASK_FILE,
        {
            "Routine Items": [
                {"id": "daily_anomaly", "enabled": True},
                {"id": "city_delivery", "enabled": True},
            ]
        },
    )
    io.write_native_config_snapshot(
        temp_snapshot,
        script_id=script_id,
        original_exists=True,
        baseline=io.dir_fingerprint(temp_snapshot),
    )
    if mode == "shared":
        shared_dir = mas_config_dir(script_id, "Default")
        _write_json(
            shared_dir / "AutoLoginTask.json", {"account": "fresh_base_builtin"}
        )

    _root_run, script_run, _ = await create_runtime_tree(
        script_id=script_id, user_id=str(uid)
    )
    proxy_task = AutoProxyTask(script_run, config, {uid: account}, None)
    assert await proxy_task.check() == "Pass"
    await proxy_task.prepare()
    await proxy_task.set_oknte()

    assert (live / "CityDeliveryTask.json").read_bytes() == raw_plugin_bytes
    assert json.loads((live / "AutoLoginTask.json").read_text(encoding="utf-8")) == {
        "account": "fresh_base_builtin"
    }
    if mode == "native":
        assert json.loads((live / "ok-script.json").read_text(encoding="utf-8")) == {
            "framework": "native_fresh"
        }
    assert not (live / ".hidden.json").exists()

    await proxy_task.update_config()
    assert (qdir / "CityDeliveryTask.json").read_bytes() == raw_plugin_bytes


@pytest.mark.asyncio
async def test_quick_config_plugin_override_aborts_on_scan_error_without_clobbering(
    tmp_path, monkeypatch
):
    mas_root = tmp_path / "mas"
    mas_root.mkdir()
    monkeypatch.chdir(mas_root)

    script_root = tmp_path / "oknte"
    script_root.mkdir()
    launcher = script_root / "ok-nte.exe"
    launcher.touch()
    log = script_root / "runtime.log"
    log.touch()
    live = script_root / "configs"
    live_plugin_bytes = b'{"route": "live_original"}\n'
    _write_json(live / "Basic Options.json", {"v": "base"})
    (live / "CityDeliveryTask.json").write_bytes(live_plugin_bytes)
    _write_json(
        live / DAILY_ROUTINE_TASK_FILE,
        {"Routine Items": [{"id": "daily_anomaly", "enabled": True}]},
    )

    script_id = str(uuid.uuid4())
    uid = uuid.uuid4()
    qdir = quick_config_dir(script_id, str(uid))
    quick_plugin_bytes = b'{"route": "gui_saved_new"}\n'
    _write_json(qdir / "Basic Options.json", {"v": "quick"})
    (qdir / "CityDeliveryTask.json").write_bytes(quick_plugin_bytes)
    _write_json(
        qdir / DAILY_ROUTINE_TASK_FILE,
        {"Routine Items": [{"id": "daily_anomaly", "enabled": True}]},
    )

    temp_snapshot = mas_root / "data" / script_id / "Temp"
    _write_json(temp_snapshot / "Basic Options.json", {"v": "base"})
    (temp_snapshot / "CityDeliveryTask.json").write_bytes(live_plugin_bytes)
    _write_json(
        temp_snapshot / DAILY_ROUTINE_TASK_FILE,
        {"Routine Items": [{"id": "daily_anomaly", "enabled": True}]},
    )
    io.write_native_config_snapshot(
        temp_snapshot,
        script_id=script_id,
        original_exists=True,
        baseline=io.dir_fingerprint(temp_snapshot),
    )

    config = await activate_config(
        OkNteConfig(
            Info={"RootPath": script_root},
            Script={"ScriptPath": launcher, "ConfigPath": live, "LogPath": log},
        )
    )
    account = await activate_config(
        OkNteUserConfig(
            Info={"Mode": "native", "IfQuickConfig": True},
            Task={"TaskIndex": "2"},
        )
    )
    monkeypatch.setattr(process, "kill_process", AsyncMock(return_value=True))
    monkeypatch.setattr(
        OkNteProcessManager, "confirm_stopped", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(
        "app.task.OkNte.AutoProxy.archive_mas_runtime_backup", lambda *_: None
    )

    _root, script_run, _ = await create_runtime_tree(
        script_id=script_id, user_id=str(uid)
    )
    proxy_task = AutoProxyTask(script_run, config, {uid: account}, None)
    assert await proxy_task.check() == "Pass"
    await proxy_task.prepare()

    real_scandir = os.scandir
    qdir_resolved = str(qdir.resolve()).casefold()

    def failing_scandir(path="."):
        text = str(path).removeprefix("\\\\?\\").casefold()
        if text == qdir_resolved:
            raise OSError("transient scandir failure")
        return real_scandir(path)

    monkeypatch.setattr(
        "app.task.OkNte.tools.native_config.os.scandir", failing_scandir
    )
    with pytest.raises(OSError, match="transient scandir failure"):
        await proxy_task.set_oknte()

    assert (live / "CityDeliveryTask.json").read_bytes() == live_plugin_bytes
    assert (qdir / "CityDeliveryTask.json").read_bytes() == quick_plugin_bytes
