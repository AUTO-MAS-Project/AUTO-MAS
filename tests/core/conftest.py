"""核心流程测试的跨线程通信夹具。"""

import asyncio
import json
import runpy
from functools import partial
from pathlib import Path

import pytest
from anyio.from_thread import start_blocking_portal


@pytest.fixture
def config_loopback(monkeypatch):
    """同进程测试也将配置服务放在独立循环，允许专项同步调用真实的宿主方法。"""
    with start_blocking_portal() as portal:
        loop = portal.call(asyncio.get_running_loop)
        sessions = set()

        def on_host(method):
            async def dispatch(*args):
                if asyncio.get_running_loop() is loop:
                    return await method(*args)
                return await asyncio.wrap_future(portal.start_task_soon(method, *args))

            return dispatch

        def connect(bridge, runner):
            service = runner.config
            if service not in sessions:
                sessions.add(service)
                for name in ("dispatch", "detach", "close"):
                    monkeypatch.setattr(service, name, on_host(getattr(service, name)))

            def call_sync(method, data):
                return portal.call(partial(bridge.call, method, **data))

            bridge.call_sync = call_sync
            return bridge

        yield connect
        for service in sessions:
            portal.call(service.close)


@pytest.fixture
def released_host_manifest(monkeypatch, tmp_path):
    """用仓库实际的打包流程为成功路径构造已封版清单。"""
    from app.plugin.runtime import solver_input

    root = Path(__file__).resolve().parents[2]
    read_file = solver_input._read_repo_file
    release = runpy.run_path(str(root / "scripts/changelog.py"))["release_plugin_table"]

    def read_release(repo_root, relative, *, commit=None):
        data = read_file(repo_root, relative, commit=commit)
        if repo_root == root and relative == Path("res/version-plugins.json") and data:
            table = json.loads(data)
            if table.get("pending"):
                # 保留同一份源码的节点和归属，按发布脚本生成求解器要求的封版格式。
                manifest = tmp_path / "version-plugins.json"
                manifest.write_text(data, encoding="utf-8")
                return release(manifest, table["targetVersion"])
        return data

    monkeypatch.setattr(solver_input, "_read_repo_file", read_release)
