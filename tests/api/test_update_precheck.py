"""升级准入必须考虑仍安装在共享环境中的插件，不依赖插件能否导入。"""

import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import psutil
import pytest
from starlette.requests import Request

from app.api.update import CoreUpgradePrecheckIn, precheck_core_upgrade
from app.models.config import PluginRecord, PluginRegistryCollection
from app.plugin.types import PluginCodeDrift, PluginState
from app.plugin.uv import precheck


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "drift", [PluginCodeDrift.NORMAL, PluginCodeDrift.PACKAGE_REMOVED]
)
async def test_upgrade_precheck_keeps_import_failed_plugin_constraints(
    isolated_app_paths, monkeypatch, tmp_path, drift
):
    """导入失败但仍安装的插件与目标宿主冲突时，升级接口必须拒绝并返回原因。"""
    metadata = tmp_path / "broken_plugin-1.0.dist-info"
    metadata.mkdir()
    (metadata / "METADATA").write_text(
        "Name: broken-plugin\nVersion: 1.0\nRequires-Dist: shared-lib<2\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    registry = PluginRegistryCollection.build([PluginRecord])
    await registry.activate()
    registry.add(
        PluginRecord,
        payload={
            "info": {
                "plugin_name": "broken",
                "package_name": "broken-plugin",
                "version": "1.0",
                "source": "installed",
                "state": PluginState.FAULT_LOAD,
                "code_drift": drift,
                "last_error": "ImportError: missing dependency",
            }
        },
    )
    await registry.commit()
    monkeypatch.setattr(isolated_app_paths, "plugin_registry", registry)

    calls = []

    async def execute(*args, **kwargs):
        """仅替换 locked_dependencies 的 uv export；预检本身零联网、零 uv 求解。"""
        calls.append(args[1])
        assert args[1] == "export"
        return SimpleNamespace(returncode=0, stderr="", stdout="shared-lib==2\n")

    monkeypatch.setattr(precheck.ProcessRunner, "run_process", execute)
    monkeypatch.setattr(precheck, "ensure", lambda: "uv")
    result = await precheck_core_upgrade(
        CoreUpgradePrecheckIn(
            version="v5.9.0-beta.1",
            python_version="3.12.13",
            project='[project]\nname="auto-mas"\nversion="5.9.0b1"\nrequires-python=">=3.12"\ndependencies=["shared-lib==2"]\n',
            lockfile='version=1\nrequires-python=">=3.12"\n[[package]]\nname="auto-mas"\nversion="5.9.0b1"\n[package.metadata]\nrequires-dist=[{name="shared-lib",specifier="==2"}]\n',
        ),
        Request({"type": "http"}),
    )
    assert calls == ["export"]
    assert not result.compatible
    assert result.code == 200 and result.conflicts
    assert "shared-lib" in result.conflicts[0].message


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "requires_dist,invalid_target,expected",
    [
        ("Requires-Dist: shared-lib<2\n", False, False),
        ("Requires-Dist: shared-lib>=2\n", False, True),
        ("Requires-Dist: shared-lib<2\n", True, None),
    ],
)
async def test_precheck_distinguishes_incomplete_from_incompatible(
    isolated_app_paths, monkeypatch, tmp_path, requires_dist, invalid_target, expected
):
    """纯本地版本预检直接区分兼容、需要升级与目标信息无效（503），不调用 uv 求解。"""
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from app.api.update import router

    metadata = tmp_path / "sample_plugin-1.0.dist-info"
    metadata.mkdir()
    (metadata / "METADATA").write_text(
        f"Name: sample-plugin\nVersion: 1.0\n{requires_dist}",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    registry = PluginRegistryCollection.build([PluginRecord])
    await registry.activate()
    registry.add(
        PluginRecord,
        payload={
            "info": {
                "plugin_name": "sample",
                "package_name": "sample-plugin",
                "version": "1.0",
                "source": "installed",
                "state": PluginState.ENABLED,
            }
        },
    )
    await registry.commit()
    monkeypatch.setattr(isolated_app_paths, "plugin_registry", registry)
    calls = []

    async def execute(*args, **kwargs):
        calls.append(args[1])
        assert args[1] == "export"
        return SimpleNamespace(returncode=0, stdout="shared-lib==2\n", stderr="")

    monkeypatch.setattr(precheck.ProcessRunner, "run_process", execute)
    monkeypatch.setattr(precheck, "ensure", lambda: "uv")
    monkeypatch.setattr(precheck, "mark_ok", AsyncMock())
    body = {
        "version": "v5.9.0",
        "python_version": "3.12.13",
        "project": '[project]\nname="auto-mas"\nversion="5.9.0"\nrequires-python=">=3.12"\ndependencies=["shared-lib==2"]\n',
        "lockfile": 'version=1\nrequires-python=">=3.12"\n[[package]]\nname="auto-mas"\nversion="5.9.0"\n[package.metadata]\nrequires-dist=[{name="shared-lib",specifier="==2"}]\n',
    }
    if invalid_target:
        body["project"] = body["project"].replace('version="5.9.0"', 'version="5.8.0"')
    app = FastAPI()
    app.include_router(router)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post("/api/update/precheck", json=body)
    assert response.status_code == 200
    payload = response.json()
    assert payload["compatible"] is expected
    assert payload["code"] == (503 if expected is None else 200)
    assert payload["status"] == ("error" if expected is None else "success")
    assert bool(payload["conflicts"]) is (expected is False)
    assert "compile" not in calls


@pytest.mark.asyncio
async def test_disconnected_precheck_stops_solver_before_releasing_plugin_lock(
    isolated_app_paths, monkeypatch, tmp_path
):
    """取消升级请求后回收解析进程树并释放锁，不继续尝试下一镜像。"""
    from app.core import Plugin
    from app.utils.common.process import runner

    registry = PluginRegistryCollection.build([PluginRecord])
    await registry.activate()
    monkeypatch.setattr(isolated_app_paths, "plugin_registry", registry)
    disconnected = asyncio.Event()
    processes = []
    child_file = tmp_path / "child.pid"
    create = runner.create_subprocess

    async def execute(*args, **kwargs):
        """仅替换外部命令为本地进程树，仍运行真实解析、取消及进程回收代码。"""
        process = await create(
            sys.executable,
            "-I",
            "-c",
            "import subprocess, sys, time; from pathlib import Path; "
            "child = subprocess.Popen([sys.executable, '-I', '-c', 'import time; time.sleep(30)']); "
            f"child_file = Path({str(child_file)!r}); "
            "temp_file = child_file.with_suffix('.tmp'); "
            "temp_file.write_text(str(child.pid)); temp_file.replace(child_file); "
            "time.sleep(30)",
            **kwargs,
        )
        processes.append(process)
        return process

    async def receive():
        """通过 ASGI 连接状态模拟前端 AbortSignal 断开请求。"""
        return {"type": "http.disconnect" if disconnected.is_set() else "http.request"}

    monkeypatch.setattr(runner, "create_subprocess", execute)
    monkeypatch.setattr(precheck, "ensure", lambda: "uv")
    monkeypatch.setattr(precheck, "candidates", lambda: ["first", "second"])
    task = asyncio.create_task(
        precheck_core_upgrade(
            CoreUpgradePrecheckIn(
                version="v5.9.0",
                python_version="3.12.13",
                project='[project]\nname="auto-mas"\nversion="5.9.0"\nrequires-python=">=3.12"\ndependencies=["shared-lib==2"]\n',
                lockfile='version=1\nrequires-python=">=3.12"\n[[package]]\nname="auto-mas"\nversion="5.9.0"\n[package.metadata]\nrequires-dist=[{name="shared-lib",specifier="==2"}]\n',
            ),
            Request({"type": "http"}, receive),
        )
    )
    child_pid = None
    try:
        async with asyncio.timeout(5):
            while True:
                try:
                    child_pid = int(child_file.read_text())
                except (FileNotFoundError, ValueError):
                    await asyncio.sleep(0.01)
                else:
                    break
        assert Plugin._busy.locked()
        disconnected.set()
        done, _ = await asyncio.wait({task}, timeout=5)
        assert done, "请求断开后预检仍在运行"
        assert task.cancelled()
        assert len(processes) == 1
        assert processes[0].returncode is not None
        assert not psutil.pid_exists(child_pid)
        async with Plugin._hold():
            pass
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        # 失败时也回收测试创建的进程，不能把进程泄漏留给后续用例。
        for pid in [*(process.pid for process in processes), child_pid]:
            if pid is not None and psutil.pid_exists(pid):
                try:
                    psutil.Process(pid).kill()
                except psutil.NoSuchProcess:
                    pass
        for process in processes:
            await process.wait()
