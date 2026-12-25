"""已有 v2.5 的内置通用脚本首次接手和再次启动，使用当前批次的真实 wheel。"""

import asyncio
import os
import shutil
import sqlite3
import subprocess
import sys
from importlib import metadata
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import UUID


def test_existing_general_upgrades_once(tmp_path):
    source = Path(__file__).resolve().parents[2]
    for phase in ("first", "repeat", "disabled"):
        result = subprocess.run(
            [sys.executable, __file__, str(source / ".test-plugins"), phase],
            cwd=tmp_path,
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
    # 只替换包下载和环境准备，不依赖开发者源码插件或预先导入的 Python 模块。
    from app.config import config_manager
    from app.core import Config, Plugin
    from app.core.business_readiness import BusinessStartupError
    from app.plugin import uv
    from app.plugin.runtime import discover
    from app.utils import io

    sid, uid, pid, qid, iid = [str(UUID(int=n)) for n in range(1, 6)]

    def indexed(*entries):
        return {
            "order": [{"uid": key, "type": kind} for key, kind, _ in entries],
            "data": {key: value for key, kind, value in entries},
        }

    if phase == "first":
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
    attempts = []

    async def install(spec, *, plugin_name, **kwargs):
        attempts.append((spec, plugin_name))
        assert (spec, plugin_name) == ("auto-mas-general-adapter", "general_adapter")
        store = uv.site_dir()
        dist = next(
            x
            for x in metadata.distributions(path=[str(site)])
            if x.metadata["Name"] == spec
        )
        for name in (
            "auto_mas_general_adapter",
            f"auto_mas_general_adapter-{dist.version}.dist-info",
        ):
            shutil.copytree(site / name, store / name)
        return False

    async def run():
        with (
            patch.object(Config, "VERSION", "v5.10.0-beta.2"),
            patch.object(uv, "install", install),
            patch.object(uv, "prepare_environment", AsyncMock()),
        ):
            try:
                try:
                    await Config.check_data(prepare_plugins=Plugin.initialize)
                except BusinessStartupError as error:
                    if phase != "disabled":
                        raise
                    assert not attempts
                    assert [
                        (item.plugin_name, item.reason) for item in error.missing
                    ] == [("general_adapter", "disabled")]
                    assert not Config.plugin_registry.by_name(
                        "general_adapter"
                    ).info.enabled
                    for name in ("scripts.yaml", "plans.yaml", "queues.yaml"):
                        assert (Config.config_path / name).read_bytes() == (
                            Config.work_path / name
                        ).read_bytes()
                    return
                assert phase != "disabled", "用户停用的专项不能自动启用"
                assert attempts == (
                    [("auto-mas-general-adapter", "general_adapter")]
                    if phase == "first"
                    else []
                )
                record = Config.plugin_registry.by_name("general_adapter")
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
                assert (
                    account.info.name == "旧通用账号" and account.info.mode == "native"
                )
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
                await config_manager.flush()
                for name in ("scripts.yaml", "plans.yaml", "queues.yaml"):
                    assert (
                        Config.config_path / "legacy-general-plugin" / name
                    ).read_bytes() == (Config.work_path / name).read_bytes()
                saved = io.read_dict_file(Config.config_path / "scripts.yaml")["data"][
                    sid
                ]
                assert saved["info"]["name"] == "旧通用托管"
                assert saved["users"]["data"][uid]["info"]["enabled"] is False
            finally:
                await Plugin.shutdown()

    await run()


if __name__ == "__main__":
    asyncio.run(_start(Path(sys.argv[1]), sys.argv[2]))
