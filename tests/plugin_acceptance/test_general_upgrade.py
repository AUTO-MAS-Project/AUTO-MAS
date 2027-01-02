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
            assert Config.PlanConfig.get(pid) is None
            assert script.info.name == "旧通用托管"
            assert (
                script.script.arguments == "--demo"
                and script.run.proxy_times_limit == 0
            )
            assert not account.info.enabled and account.info.remained_day == 0
            assert account.info.name == "旧通用账号" and account.info.mode == "native"
            assert account.weekly.enabled
            assert account.weekly.reset_hour == 0 and account.weekly.reset_minute == 0
            assert str(Config.QueueConfig[qid].QueueItem[iid].Info.ScriptId) == sid
            for item, kind in (
                (script, "script"),
                (script, "setup"),
                (account, "user"),
            ):
                binding = Plugin.resolve_frontend_surfaces(item)
                assert kind in binding, binding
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


if __name__ == "__main__":
    asyncio.run(_start(Path(sys.argv[1]), sys.argv[2]))
