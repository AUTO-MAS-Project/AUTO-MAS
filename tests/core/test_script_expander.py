"""队列附加脚本顺序和执行作用域。"""

import asyncio
from unittest.mock import AsyncMock

import pytest

from app.config import ConfigCollection, config_manager
from app.core import Config
from app.models.config import QueueConfig, QueueItem, ScriptEntry
from app.models.task import TaskMode
from app.services.common.custom_script import custom_script_scope
from app.task.script_expander import ScriptExpander
from tests.support.scheduler import scheduler as scheduler


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [None, "before", "after"])
async def test_child_queue_runs_extra_scripts_in_order(
    scheduler, monkeypatch, tmp_path, extra
):
    from tests.support.session_admission import (
        mock_adapter_capability,
        mock_session_catalog,
    )

    mock_session_catalog(monkeypatch)
    mock_adapter_capability(monkeypatch)
    manager, _, queues, _ = scheduler
    monkeypatch.setattr("app.core.TaskManager", manager)
    scripts = ConfigCollection.build([ScriptEntry])
    monkeypatch.setitem(config_manager._collections, "ScriptConfig", scripts)
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    await scripts.activate()
    sid = scripts.add(
        ScriptEntry, payload={"execution_session": {"target": "child_session"}}
    )
    await scripts.commit()
    execution = {}
    path = tmp_path / "extra.py"
    if extra:
        path.touch()
        field = "Before" if extra == "before" else "After"
        execution = {f"IfScript{field}Task": True, f"Script{field}Task": path}
    qid = queues.add(QueueConfig, payload={"Info": execution})
    await queues.commit()
    items = queues[qid].QueueItem
    items.add(QueueItem, payload={"Info": {"ScriptId": str(sid)}})
    await items.commit()
    stages = []

    async def run_extra(actual_path, label):
        assert actual_path == path
        stages.append(extra)

    async def run_child(self, script):
        assert script.info.execution_session.kind == "child_session"
        stages.append("child")

    monkeypatch.setattr("app.task.script_expander.execute_script_task", run_extra)
    monkeypatch.setattr(ScriptExpander, "_run_script", run_child)
    uid = await manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(qid)}})
    run = manager.task_handler[uid]
    await asyncio.wait_for(run.accomplish.wait(), 3)
    assert run.task_info.status == "success"
    assert stages == (
        ["before", "child"]
        if extra == "before"
        else ["child", "after"]
        if extra == "after"
        else ["child"]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("cancelled", [False, True])
async def test_extra_script_resets_scope_on_failure(
    scheduler, monkeypatch, tmp_path, cancelled
):
    from app.models.task import TaskItem

    manager = scheduler[0]
    monkeypatch.setattr("app.core.TaskManager", manager)
    info = TaskItem.build()
    await info.activate()
    run = ScriptExpander(info, manager)
    manager._running[info.task_id] = run

    async def fail(*args):
        assert custom_script_scope.get() == "queue"
        raise asyncio.CancelledError if cancelled else RuntimeError("脚本失败")

    monkeypatch.setattr("app.task.script_expander.execute_script_task", fail)
    try:
        with pytest.raises(asyncio.CancelledError if cancelled else RuntimeError):
            await run._run_extra_script(tmp_path / "extra.py", "队列运行前脚本")
        assert custom_script_scope.get() is None
    finally:
        manager._running.pop(info.task_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("needs_wakeup", [False, True])
async def test_remote_stop_waits_for_publication_unless_writer_needs_wakeup(
    scheduler, monkeypatch, needs_wakeup
):
    from tests.support.scheduler import create_runtime_tree

    task, _, _ = await create_runtime_tree()
    run = ScriptExpander(task, scheduler[0])
    if needs_wakeup:
        monkeypatch.setattr("app.task.script_expander.STOP_GRACE_SECONDS", 0)
    async with config_manager.transaction():
        stopping = asyncio.create_task(run.stop())
        await asyncio.sleep(0)
        assert run.stop_requested and not stopping.done()
        if needs_wakeup:
            await asyncio.wait_for(run._remote_stop.wait(), 2)
        else:
            # 现场停写检查的超时预算不能耗在尚未发布的事务上。
            assert not run._remote_stop.is_set()
    await asyncio.wait_for(stopping, 2)
    assert task.status == "cancelled" and run._remote_stop.is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("target", "outcome"),
    [("main", value) for value in ("success", "error", "cancel", "stopping")]
    + [("child_session", "success")],
)
async def test_prefetch_follows_plugin_lifetime_under_script_lock(
    scheduler, monkeypatch, tmp_path, isolated_app_paths, outcome, target
):
    import hashlib
    from contextlib import nullcontext
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import Mock

    from app.core import Plugin, downloads
    from app.core.background_tasks import BackgroundTaskRegistry
    from app.execution_session import ExecutionSessionSpec
    from app.models.config import GlobalConfig, UserEntry
    from app.models.schema import DownloadRequest
    from app.plugin.base.script import ScriptTypeDecl
    from app.services.common.update.prefetch import prefetch_paths
    from app.task.user_expander import UserExpander
    from app.utils.common.process.scope import current_process_scope
    from tests.config_support import activate_config
    from tests.support.scheduler import create_runtime_tree

    manager = scheduler[0]
    scripts = ConfigCollection.build([ScriptEntry])
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    monkeypatch.setitem(config_manager._collections, "ScriptConfig", scripts)
    await scripts.activate()
    sid = scripts.add(ScriptEntry)
    await scripts.commit()
    entry = scripts[sid]
    info, script, _ = await create_runtime_tree(script_id=str(sid))
    script.info.execution_session = ExecutionSessionSpec.resolve(target)
    await script.commit()
    run = ScriptExpander(info, manager)
    manager.plugin_expander = Mock()
    lease = SimpleNamespace(release=Mock())
    monkeypatch.setattr(
        "app.task.script_expander.sessions.acquire_session_lease",
        AsyncMock(return_value=lease),
    )
    monkeypatch.setattr(Config, "setting", await activate_config(GlobalConfig.build()))
    package = b"verified test package"
    request = DownloadRequest(
        url="https://example.invalid/adapter.zip",
        content_hash=hashlib.sha256(package).hexdigest(),
    )
    transfers = []
    registry = BackgroundTaskRegistry()
    cache = downloads.DownloadManager()
    monkeypatch.setattr(downloads, "Downloads", cache)

    async def prefetch_transfer(actual, path, progress):
        assert actual == request
        transfers.append(actual.url)
        path.write_bytes(package)
        await progress(len(package), len(package), 0)

    cache.initialize(
        directory=tmp_path / "downloads",
        max_running=1,
        attempts=1,
        retry_delay=0,
        background=registry,
        transfer=prefetch_transfer,
    )
    run._prefetch.downloads = cache
    monkeypatch.setattr(run._prefetch, "check", AsyncMock(return_value=[request]))
    direct = AsyncMock(side_effect=AssertionError("duplicate network download"))
    monkeypatch.setattr(downloads._service_update_fluxdown, "download_file", direct)
    outer_scope = {"outer": str(tmp_path / "unrelated.zip")}
    stages, scopes = [], []
    preparing = asyncio.Event()

    async def check_download():
        assert entry.is_locked
        scope = current_process_scope.get()
        assert scope is run._plugin_process_scope
        assert not scope.finished.is_set()
        scopes.append(scope)
        stages.append("prepare")
        result = cache.query(request)
        assert result.state == "succeeded" and result.path
        assert cache.list(owner=run._prefetch.owner) == [result]
        copied = tmp_path / "script" / "private-copy.zip"
        assert await downloads.download_file(
            request.url, copied, timeout=1, content_hash=request.content_hash
        ) == len(package)
        assert copied.read_bytes() == package
        assert prefetch_paths.get() == {request.cache_key: result.path}
        if outcome == "error":
            raise RuntimeError("prepare failed")
        if outcome == "cancel":
            raise asyncio.CancelledError
        if outcome == "stopping":

            async def save():
                entry.info.name = "停止时保存"
                await entry.commit()

            scope.add_check("save", save, timeout=3)
            preparing.set()
            await asyncio.Event().wait()

    async def remote(*args, stop):
        assert entry.is_locked
        scopes.append(current_process_scope.get())
        assert prefetch_paths.get() is outer_scope
        snapshot = cache.query(request)
        assert args[-1].downloads == (Path(snapshot.path),)
        stages.append("remote")

    class LocalExpander(UserExpander):
        async def prepare(self):
            assert self.script_info is script and self.script_config is entry
            await check_download()

        def build_worker(self, *args, **kwargs):
            raise AssertionError("no accounts")

        async def finish(self):
            assert entry.is_locked and current_process_scope.get() is scopes[0]
            assert prefetch_paths.get() == {
                request.cache_key: cache.query(request).path
            }
            stages.append("finish")

    decl = ScriptTypeDecl(ScriptEntry, UserEntry, LocalExpander)
    monkeypatch.setattr(
        Plugin, "execution_adapter", lambda _: nullcontext((decl, "test"))
    )
    monkeypatch.setattr(Plugin, "script_decl", lambda _: decl)
    if target == "main":
        script.users.remove(script.user_list[0].uid)
        await script.users.commit()
        manager.plugin_expander = LocalExpander
    monkeypatch.setattr("app.task.script_expander.run_remote_script", remote)
    token = prefetch_paths.set(outer_scope)
    try:
        if outcome == "stopping":
            # 外层停止请求没有托管锁。停止检查仍应使用本轮插件的写票。
            run.start()
            try:
                await asyncio.wait_for(preparing.wait(), 3)
            finally:
                await asyncio.wait_for(run.stop(), 3)
            assert script.status == "已取消"
        elif outcome == "cancel":
            with pytest.raises(asyncio.CancelledError):
                await run._run_script(script)
        else:
            await run._run_script(script)
        assert prefetch_paths.get() is outer_scope
        direct.assert_not_awaited()
        assert transfers == [request.url]
    finally:
        prefetch_paths.reset(token)
        await run._prefetch.close()
        assert await cache.shutdown_all()
        assert await registry.shutdown(timeout=2)
    assert stages, script.current.log
    assert stages == (["prepare", "finish"] if target == "main" else ["remote"])
    assert scopes[0].closed and scopes[0].finished.is_set()
    assert run._plugin_process_scope is None
    assert current_process_scope.get() is None
    assert not entry.is_locked
    if outcome == "stopping":
        assert entry.info.name == "停止时保存"
    if target == "main":
        lease.release.assert_not_called()
    else:
        lease.release.assert_called_once()
    if outcome == "error":
        assert script.status == "异常" and "prepare failed" in script.current.log
    elif outcome == "success" and target == "main":
        assert script.status == "完成"
