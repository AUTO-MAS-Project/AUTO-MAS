"""已有 v2.5 的内置通用脚本首次接手和再次启动，使用当前批次的真实 wheel。"""

import asyncio
import os
import shutil
import sqlite3
import subprocess
import sys
from importlib import metadata
from pathlib import Path
from unittest.mock import patch
from uuid import UUID


def test_existing_general_upgrades_once(tmp_path):
    source = Path(__file__).resolve().parents[2]
    for phase in ("missing", "first", "repeat", "disabled", "mixed"):
        work = tmp_path / "mixed" if phase == "mixed" else tmp_path
        work.mkdir(exist_ok=True)
        result = subprocess.run(
            [sys.executable, __file__, str(source / ".test-plugins"), phase],
            cwd=work,
            env={
                **os.environ,
                "PYTHONPATH": str(source),
                "AUTO_MAS_ENV": "development",
                "PYTHONIOENCODING": "utf-8",
            },
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=45,
        )
        assert result.returncode == 0, f"{phase}: {result.stdout}{result.stderr}"


async def _start(site: Path, phase: str):
    # 只替换插件发现目录，不依赖开发者源码插件或已安装的发行包。
    from app.config import config_manager
    from app.core import Config, Plugin
    from app.core.business_readiness import BusinessStartupError
    from app.plugin.runtime import discover
    from app.utils import io

    sid, uid, pid, qid, iid = [str(UUID(int=n)) for n in range(1, 6)]

    def indexed(*entries):
        return {
            "order": [{"uid": key, "type": kind} for key, kind, _ in entries],
            "data": {key: value for key, kind, value in entries},
        }

    if phase in ("missing", "mixed"):
        doc = indexed(
            (
                sid,
                "GeneralConfig",
                {
                    "Info": {"Name": "旧通用托管"},
                    "Script": {
                        "Arguments": "--demo",
                        "IfTrackProcess": False,
                        "LogTimeStart": 1,
                        "PushLogEnabled": False,
                        "ConfigPathMode": "File",
                    },
                    "Run": {
                        "ProxyTimesLimit": 0,
                        "RunTimesLimit": 2,
                        "ExecutionSession": "main",
                    },
                    "Game": {"Enabled": False, "WaitTime": 0},
                    "UserData": indexed(
                        (
                            uid,
                            "GeneralUserConfig",
                            {
                                "Info": {
                                    "Name": "旧通用账号",
                                    "Status": False,
                                    "RemainedDay": 0,
                                    "Base": "native",
                                    "PlanMode": pid,
                                }
                            },
                        )
                    ),
                },
            )
        )
        if phase == "mixed":
            # 两个专项同时缺失，修复页必须在一次启动中收到完整清单。
            other = str(UUID(int=6))
            doc["order"].append({"uid": other, "type": "MaaConfig"})
            doc["data"][other] = {}
        docs = {
            "scripts.yaml": doc,
            "plans.yaml": indexed(
                (
                    pid,
                    "UniversalPlanConfig",
                    {
                        "Info": {
                            "Name": "旧计划",
                            "Mode": "Weekly",
                            "ScriptId": sid,
                            "ResetHour": 0,
                            "ResetMinute": 0,
                        }
                    },
                )
            ),
            "queues.yaml": indexed(
                (
                    qid,
                    "QueueConfig",
                    {
                        "QueueItem": indexed(
                            (iid, "QueueItem", {"Info": {"ScriptId": sid}})
                        )
                    },
                )
            ),
        }
        for name, body in docs.items():
            path = Config.config_path / name
            io.write_file(path, body)
            (Config.work_path / name).write_bytes(path.read_bytes())
        with sqlite3.connect(Config.database_path) as db:
            db.execute("CREATE TABLE version(v text)")
            db.execute("INSERT INTO version VALUES (?)", ("v2.5",))
        db.close()

    if phase == "disabled":
        # 已明确停用的插件不能被首次接手逻辑重新启用，即使恢复了一份旧托管存档。
        registry_path = Config.config_path / "plugin_registry.yaml"
        registry = io.read_dict_file(registry_path)
        record = next(
            body["info"]
            for body in registry["data"].values()
            if body["info"]["plugin_name"] == "general_adapter"
        )
        record.update(enabled=False, auto_registered=False, state="disabled")
        io.write_file(registry_path, registry)
        for name in ("scripts.yaml", "plans.yaml", "queues.yaml"):
            shutil.copyfile(Config.work_path / name, Config.config_path / name)

    source_projects = discover._source_projects
    checkout_plugins = (Config.source_path / "plugins").resolve()
    discover._source_projects = lambda: {
        project
        for project in source_projects()
        if project.parent != checkout_plugins or project.name == "auto_mas_core"
    }
    # 仅暴露本次验收批次中的通用专项，防止源码目录或其他已安装包替代 wheel。
    store = Path.cwd() / "test-environment"
    dist = next(
        x
        for x in metadata.distributions(path=[str(site)])
        if x.metadata["Name"] == "auto-mas-general-adapter"
    )
    if phase == "first":
        for name in (
            "auto_mas_general_adapter",
            f"auto_mas_general_adapter-{dist.version}.dist-info",
        ):
            shutil.copytree(site / name, store / name)
    sys.path.insert(0, str(store))

    with patch.object(discover.site, "getsitepackages", return_value=[str(store)]):
        try:
            try:
                await Config.check_data(prepare_plugins=Plugin.initialize)
            except BusinessStartupError as error:
                if phase not in ("missing", "disabled", "mixed"):
                    raise
                reason = "disabled" if phase == "disabled" else "not_installed"
                expected = {"general_adapter": reason}
                if phase == "mixed":
                    expected["maa_adapter"] = "not_installed"
                assert {
                    item.plugin_name: item.reason for item in error.missing
                } == expected, error.missing
                if phase == "disabled":
                    assert not Config.plugin_registry.by_name(
                        "general_adapter"
                    ).info.enabled
                for name in ("scripts.yaml", "plans.yaml", "queues.yaml"):
                    assert (Config.config_path / name).read_bytes() == (
                        Config.work_path / name
                    ).read_bytes()
                return
            assert phase in ("first", "repeat"), "缺包或用户停用时不能自动接手"
            record = Config.plugin_registry.by_name("general_adapter")
            assert record.info.version == dist.version
            assert record.info.enabled
            script = Config.ScriptConfig[sid]
            assert type(script).__module__.startswith("auto_mas_general_adapter.")
            account = script.users[uid]
            plan = Config.PlanConfig[pid]
            assert script.info.name == "旧通用托管"
            assert (
                script.script.arguments == "--demo"
                and script.run.proxy_times_limit == 0
            )
            assert not account.info.enabled and account.info.remained_day == 0
            assert account.info.name == "旧通用账号" and account.info.mode == "native"
            assert str(account.info.plan_id) == pid
            assert str(plan.info.script_id) == sid
            assert plan.info.reset_hour == 0 and plan.info.reset_minute == 0
            assert str(Config.QueueConfig[qid].QueueItem[iid].Info.ScriptId) == sid
            for item, kind in (
                (script, "script"),
                (account, "user"),
                (plan, "plan"),
            ):
                binding = Plugin.resolve_frontend_surfaces(item)
                assert kind in binding, binding
            for invalid in (None, [], "bad"):
                try:
                    await Config.add_plan(
                        "UniversalPlan", script_id=sid, payload={"info": invalid}
                    )
                except ValueError:
                    pass
                else:
                    raise AssertionError("非对象的 info 不能被当成空配置")
            for alias in ("UniversalPlan", "UniversalPlanConfig"):
                for owner in (None, uid):
                    try:
                        await Config.add_plan(alias, script_id=owner)
                    except ValueError:
                        pass
                    else:
                        raise AssertionError("创建计划必须指定有效托管")
                added, extra = await Config.add_plan(
                    alias,
                    script_id=sid,
                    payload={
                        "info": {
                            "name": "新计划",
                            "script_id": uid,
                            "reset_hour": 0,
                        }
                    },
                )
                assert str(extra.info.script_id) == sid
                assert extra.info.name == "新计划" and extra.info.reset_hour == 0
                await Config.del_plan(str(added))
            if phase == "repeat":
                await _check_compatibility_routes(script, account, plan)
            await config_manager.flush()
            for name in ("scripts.yaml", "plans.yaml", "queues.yaml"):
                assert (
                    Config.backup_path / "migrations" / "legacy-general-plugin" / name
                ).read_bytes() == (Config.work_path / name).read_bytes()
            saved = io.read_dict_file(Config.config_path / "scripts.yaml")["data"][sid]
            assert saved["info"]["name"] == "旧通用托管"
            assert saved["users"]["data"][uid]["info"]["enabled"] is False
        finally:
            await Plugin.shutdown()


async def _check_compatibility_routes(script, user, plan):
    """通过旧宿主 API 进入真实插件服务，仅替换配置中心的网络请求。"""
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from app.api import plan as plan_api
    from app.api._config_editors import config_read_data
    from app.api.scripts import router as scripts_router
    from app.services import ConfigCenter

    app = FastAPI()
    app.include_router(scripts_router)
    app.include_router(plan_api.router)
    # 标签尚未计算时不能把 JSON null 作为字符串交给旧版列表。
    for tags, expected in ((None, None), ([], "[]")):
        data = config_read_data(user, {"info": {"tags": tags}}).model_dump()
        assert data["info"]["tags"] == tags
        assert data.get("Info", {}).get("Tag") == expected

    sid = str(script.uid)
    async with AsyncClient(
        transport=ASGITransport(app), base_url="http://localhost"
    ) as client:

        async def post(path, **data):
            response = await client.post("/api/" + path, json=data)
            assert response.status_code == 200, response.text
            assert response.json()["code"] == 200, response.text
            return response.json()

        await _check_public_documents(client, post, sid, str(user.uid), str(plan.uid))
        state = await post("plan/universal-state", planId=str(plan.uid))
        assert state["configuredDays"] == []
        template = {"Script": {"Arguments": "--imported"}, "UserData": {}}
        with patch.object(
            ConfigCenter, "download_template", return_value=template
        ) as download:
            await post(
                "scripts/import/web", scriptId=sid, configKey="example", versionNo=3
            )
            download.assert_awaited_once_with("example", 3)
        assert script.script.arguments == "--imported"
        assert script.users[user.uid] is user and user.info.plan_id == plan.uid
        await post("scripts/share/inspect", scriptId=sid, config_name="demo")
        with patch.object(ConfigCenter, "upload_config") as upload:
            await post(
                "scripts/Upload/web",
                scriptId=sid,
                config_name="demo",
                description="test",
                acknowledged=True,
            )
            shared = upload.await_args.kwargs["config"]
            assert shared["Script"]["Arguments"] == "--imported"
            assert "UserData" not in shared and "users" not in shared


async def _check_public_documents(client, post, sid, uid, pid):
    """从同一已安装配置读取新旧两种字段。检查整个 HTTP 响应，避免序列化时丢失旧键。"""
    import json

    from app.config import config_manager
    from app.core import Config
    from app.utils import io

    for detail in (False, True):
        scripts = await post("scripts/get", **({"scriptId": sid} if detail else {}))
        script = scripts["data"][sid]
        assert script["Info"]["Name"] == script["info"]["name"] == "旧通用托管"
        assert (
            script["Script"]["Arguments"] == script["script"]["arguments"] == "--demo"
        )
        assert script["Game"]["Enabled"] is script["game_options"]["enabled"] is False
        assert (
            script["Run"]["ProxyTimesLimit"] == script["run"]["proxy_times_limit"] == 0
        )
        assert "ExecutionSession" not in script["Run"]
        assert "UserData" not in script and "users" not in script

        users = await post(
            "scripts/user/get", scriptId=sid, **({"userId": uid} if detail else {})
        )
        user = users["data"][uid]
        assert user["Info"]["Name"] == user["info"]["name"] == "旧通用账号"
        assert user["Info"]["Status"] is user["info"]["enabled"] is False
        assert user["Info"]["Base"] == user["info"]["mode"] == "native"
        assert user["Info"]["PlanMode"] == user["info"]["plan_id"] == pid
        assert user["Info"]["RemainedDay"] == user["info"]["remained_day"] == 0
        assert json.loads(user["Info"]["Tag"]) == user["info"]["tags"]
        assert user["Notify"]["Enabled"] is user["notify"]["enabled"]
        assert user["Data"]["ProxyTimes"] == user["data"]["proxy_times"]

        plans = await post("plan/get", **({"planId": pid} if detail else {}))
        plan = plans["data"][pid]
        assert plan["Info"]["Name"] == plan["info"]["name"] == "旧计划"
        assert plan["Info"]["ScriptId"] == plan["info"]["script_id"] == sid
        assert plan["Info"]["ResetHour"] == plan["info"]["reset_hour"] == 0

    script = await post("scripts/add", type="General")
    new_sid = script["scriptId"]
    assert script["data"]["Info"]["Name"] == script["data"]["info"]["name"]
    added_user = await post("scripts/user/add", scriptId=new_sid)
    new_uid, user = added_user["userId"], added_user["data"]
    assert user["Info"]["PlanMode"] == "Fixed" and user["info"]["plan_id"] == "-"
    added_plan = await post("plan/add", type="UniversalPlan", scriptId=new_sid)
    new_pid, plan = added_plan["planId"], added_plan["data"]
    assert plan["Info"]["ScriptId"] == plan["info"]["script_id"] == new_sid

    await post("scripts/update", scriptId=new_sid, data={"Info": {"Name": "旧写入"}})
    await post(
        "plan/update",
        planId=new_pid,
        data={"Info": {"Mode": "Rotate", "RotateDays": 3}},
    )
    await post(
        "scripts/user/update",
        scriptId=new_sid,
        userId=new_uid,
        data={"Info": {"PlanMode": new_pid, "Status": False}},
    )
    updated = (await post("scripts/get", scriptId=new_sid))["data"][new_sid]
    assert updated["Info"]["Name"] == updated["info"]["name"] == "旧写入"
    user = (await post("scripts/user/get", scriptId=new_sid, userId=new_uid))["data"][
        new_uid
    ]
    assert user["Info"]["PlanMode"] == user["info"]["plan_id"] == new_pid
    assert user["Info"]["Status"] is user["info"]["enabled"] is False
    plan = (await post("plan/get", planId=new_pid))["data"][new_pid]
    assert plan["Info"]["Mode"] == plan["info"]["mode"] == "Rotate"
    assert plan["Info"]["RotateDays"] == plan["info"]["rotate_days"] == 3

    # 旧请求也只写入插件字段，读取时附加的兼容分组不能成为第二份存档。
    await config_manager.flush()
    saved = io.read_dict_file(Config.config_path / "scripts.yaml")["data"][new_sid]
    saved_user = saved["users"]["data"][new_uid]
    saved_plan = io.read_dict_file(Config.config_path / "plans.yaml")["data"][new_pid]
    assert saved["info"]["name"] == "旧写入" and "Info" not in saved
    assert saved_user["info"]["plan_id"] == new_pid and "Info" not in saved_user
    assert saved_plan["info"]["rotate_days"] == 3 and "Info" not in saved_plan

    for old, current in (
        ("LogPathFormat", "log_path_format"),
        ("LogTimeFormat", "log_time_format"),
    ):
        codes = []
        for data in ({"Script": {old: "%Q"}}, {"script": {current: "%Q"}}):
            invalid = await client.post(
                "/api/scripts/update", json={"scriptId": new_sid, "data": data}
            )
            codes.append(invalid.json()["code"])
        assert codes[0] == codes[1] and codes[0] in (400, 422), codes


if __name__ == "__main__":
    asyncio.run(_start(Path(sys.argv[1]), sys.argv[2]))
