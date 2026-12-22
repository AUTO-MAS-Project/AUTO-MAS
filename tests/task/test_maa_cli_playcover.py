"""从源码插件发现、公共托管配置到真实子进程的 macOS 调度回归。"""

import asyncio
import json
import os
import shutil
import sys
from pathlib import Path
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api import dispatch, plugin, scripts
from app.core import Config, Plugin
from app.core.plugin.manager import _mount_local_libraries
from app.models.config import PluginRegistryCollection
from app.plugin.runtime import discover
from tests.support.history import store as store
from tests.support.scheduler import scheduler as scheduler


@pytest.fixture
def isolated_example_imports(monkeypatch):
    # 其他测试可能已从示例目录导入适配器，连同它绑定的共享库一起隔离。
    def loaded():
        return [
            name
            for name in sys.modules.copy()
            if name.partition(".")[0] in {"maa_cli_adapter", "maa_mac_common"}
        ]

    monkeypatch.setattr(sys, "path", sys.path.copy())
    for name in loaded():
        monkeypatch.delitem(sys.modules, name)
    yield
    for name in loaded():
        sys.modules.pop(name, None)


@pytest.mark.usefixtures("isolated_example_imports")
@pytest.mark.skipif(sys.platform != "darwin", reason="macOS PlayCover 专项")
@pytest.mark.asyncio
async def test_dispatch_native_maa_and_stop(
    scheduler, isolated_app_paths, monkeypatch, tmp_path_factory, store
):
    manager, _, _, _ = scheduler
    manager.plugin_expander = Plugin.resolve_script_expander
    monkeypatch.setattr("app.core.TaskManager", manager)
    monkeypatch.setattr(dispatch, "TaskManager", manager)
    monkeypatch.setattr(Plugin, "script_types", {})
    registry = PluginRegistryCollection.build()
    await registry.activate()
    monkeypatch.setattr(Config, "plugin_registry", registry)
    bundle = tmp_path_factory.mktemp("backend")
    for name in ("maa_cli_adapter", "maa_mac_common"):
        shutil.copytree(
            Config.source_path / "examples/macos-plugins" / name,
            bundle / "plugins" / name,
        )
    monkeypatch.setattr(Config, "source_path", bundle)
    monkeypatch.chdir(Config.work_path)
    await discover.refresh()
    library = (bundle / "plugins/maa_mac_common").resolve()
    assert library in discover.local_libraries()
    _mount_local_libraries()
    import maa_mac_common

    assert Path(maa_mac_common.__file__).resolve().is_relative_to(library / "src")
    monkeypatch.setattr(maa_mac_common, "History", store)
    record = registry.by_name("maa_cli_adapter")
    assert record is not None
    await Plugin.load(record)
    await Plugin.enable(record)

    # The CLI double checks argv and configuration ownership from inside the process.
    root = tmp_path_factory.mktemp("native-maa")
    cli = root / "maa"
    cli.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys, time\n"
        "from pathlib import Path\n"
        "root = Path(os.environ['MAA_CONFIG_DIR'])\n"
        "(root / 'argv').write_text(json.dumps(sys.argv[1:]))\n"
        "if sys.argv[2] == 'wait':\n"
        "    (root / 'pid').write_text(str(os.getpid()))\n"
        "    time.sleep(90)\n"
        "print('Summary')\n"
        "print('-' * 40)\n"
        "if sys.argv[2] == 'unstarted':\n"
        "    print('[Fight] Unstarted')\n"
        "elif sys.argv[2] == 'exit':\n"
        "    sys.exit(17)\n"
        "else:\n"
        "    print('[Award] 12:00:00 - 12:00:01 (1s) Completed')\n"
    )
    cli.chmod(0o700)
    app = FastAPI()
    for router in (plugin.router, scripts.router, dispatch.router):
        app.include_router(router)
    try:
        async with AsyncClient(
            transport=ASGITransport(app), base_url="http://test"
        ) as client:

            async def post(url, **body):
                res = await client.post("/api/" + url, json=body)
                res.raise_for_status()
                response = res.json()
                assert response["code"] == 200, response
                return response

            assert "MaaCli" in (await client.get("/api/scripts/types")).json()["types"]
            sid = (await post("scripts/add", type="MaaCli"))["scriptId"]
            user = (await post("scripts/user/add", scriptId=sid))["userId"]
            editor = await post("scripts/get", scriptId=sid)
            fields = {
                hint["field"]: hint
                for hint in editor["data"][sid]["ui"]["hints"]["cli"]
            }
            assert fields["directory"]["component"] == "path"
            assert fields["directory"]["action_ref"] == "cli.open_directory"
            assert fields["open_directory"]["component"] == "button"

            async def options(group):
                response = await client.get(
                    f"/api/plugin/maa_cli_adapter/options/{group}",
                    params={"configUid": user},
                )
                response.raise_for_status()
                return [item["value"] for item in response.json()["data"]]

            assert await options("tasks") == ["award"]
            assert await options("profiles") == ["playcover"]
            script = Config.ScriptConfig[UUID(sid)]
            bundled = script.config_directory()
            with monkeypatch.context() as isolated:
                from types import SimpleNamespace
                from unittest.mock import AsyncMock

                from auto_mas_core.host.utils_common_process_runner import ProcessRunner

                opened = AsyncMock(return_value=SimpleNamespace(returncode=0))
                isolated.setattr(ProcessRunner, "run_process", opened)
                await script.open_directory()
                private = script.config_directory()
                opened.assert_awaited_once_with(
                    "/usr/bin/open", "-a", "Finder", str(private), timeout=10
                )
                assert private != bundled
                assert (private / "tasks/award.toml").read_bytes() == (
                    bundled / "tasks/award.toml"
                ).read_bytes()
                (private / "tasks/award.toml").write_text("# saved by user\n")
                await script.open_directory()
                assert (private / "tasks/award.toml").read_text() == "# saved by user\n"
                assert (bundled / "tasks/award.toml").read_text() != "# saved by user\n"

            await post(
                "scripts/update",
                scriptId=sid,
                data={
                    "cli": {
                        "executable": str(cli),
                        "directory": str(root),
                    }
                },
            )
            for group, files in (
                ("tasks", ["daily task.yaml", "daily task.json", "not.an.alias.toml"]),
                ("profiles", ["test profile.yml", "notes.txt"]),
            ):
                (root / group).mkdir()
                for file in files:
                    (root / group / file).touch()
            assert await options("tasks") == ["daily task"]
            assert await options("profiles") == ["test profile"]

            async def run(name, dry_run=False):
                await post(
                    "scripts/user/update",
                    scriptId=sid,
                    userId=user,
                    data={
                        "task": {
                            "name": name,
                            "profile": "test profile",
                            "dry_run": dry_run,
                        }
                    },
                )
                task = await post(
                    "dispatch/start",
                    mode="AutoProxy",
                    tasks={0: {"uid": "-", "children": {0: {"uid": sid}}}},
                )
                return manager.task_handler[UUID(task["taskId"])]

            for name, dry_run, expected in (
                ("daily task", False, "完成"),
                ("validate", True, "完成"),
                ("unstarted", False, "异常"),
                ("exit", False, "异常"),
            ):
                run_item = await run(name, dry_run)
                await asyncio.wait_for(run_item.accomplish.wait(), 10)
                script_run = run_item.task_info.script_list[0]
                assert script_run.user_list[0].status == expected, (
                    run_item.error,
                    run_item.task_info.status,
                    script_run.status,
                    script_run.log,
                )
                latest = await store.get_latest_script_results(
                    script_names=[script_run.info.name]
                )
                assert latest[script_run.info.name][1] == (
                    "success" if expected == "完成" else "error"
                )
                args = ["run", name, "--profile", "test profile", "--batch"]
                assert json.loads((root / "argv").read_text()) == args + (
                    ["--dry-run"] if dry_run else []
                )

            run_item = await run("wait")
            async with asyncio.timeout(8):
                while not (root / "pid").exists():
                    await asyncio.sleep(0.05)
            pid = int((root / "pid").read_text())
            await post("dispatch/stop", taskId=run_item.task_info.task_id)
            await asyncio.wait_for(run_item.accomplish.wait(), 10)
            assert run_item.task_info.script_list[0].user_list[0].status == "已取消"
            latest = await store.get_latest_script_results(
                script_names=[script_run.info.name]
            )
            assert latest[script_run.info.name][1] == "cancelled"
            with pytest.raises(ProcessLookupError):
                os.kill(pid, 0)
    finally:
        await Plugin.disable(record)
