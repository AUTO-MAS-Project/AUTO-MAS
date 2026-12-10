"""需求复查、L2 引用和只向托管节点发布成功路径。"""

import asyncio
from pathlib import Path

import pytest
from maa_adapter.config.script import MaaConfig

from app.core import Config
from app.core.background_tasks import BackgroundTaskRegistry
from app.core.downloads import DownloadManager
from app.models.schema import DownloadRequest
from app.models.task import WSTaskPrefetchData
from app.task.prefetch import PREFETCH_PATHS_KEY, PrefetchSession
from app.utils.common.process.session import (
    DesktopProcessTarget,
    desktop_process_target,
)
from tests.config_support import activate_config
from tests.support.scheduler import create_runtime_tree


@pytest.mark.asyncio
async def test_l2_progress_does_not_replace_logs_or_advance_log_sequence(monkeypatch):
    """新 L2 进度仍使用独立字段，大段日志及后续日志增量不受进度更新和清空影响。"""
    from unittest.mock import AsyncMock

    from app.core import Publisher
    from app.core.task_manager import _TaskManager
    from app.core.ws import protocol
    from app.models.task import WSTaskPrefetchData
    from app.task.script_expander import ScriptExpander

    root, script, _ = await create_runtime_tree()
    registry = _TaskManager()
    registry._running[root.uid] = ScriptExpander(root, registry)
    monkeypatch.setattr("app.core.task_manager.TaskManager", registry)
    sent = AsyncMock(return_value=True)
    monkeypatch.setattr(Publisher, "send", sent)
    session = PrefetchSession(root, {})
    await script.set_log("x" * 200_010 + "\n")
    baseline = root.get_log_snapshot()["logSeq"]
    sent.reset_mock()
    progress = WSTaskPrefetchData(target="本轮托管", progress="50%")
    await session._set_progress(progress)
    snapshot = registry.get_runtime_snapshot().tasks[0]
    assert snapshot.task.current.prefetch == progress
    assert snapshot.logSeq == baseline
    assert snapshot.log == script.current.log
    await script.append_log("next\n")
    await session._set_progress(None)
    logs = [
        call.kwargs["data"]
        for call in sent.await_args_list
        if call.kwargs["type"] == protocol.TASK_LOG_UPDATED
    ]
    assert len(logs) == 1 and logs[0].append and logs[0].log == "next\n"
    assert root.current.prefetch is None
    assert root.get_log_snapshot()["logSeq"] == baseline + 1


@pytest.mark.asyncio
async def test_recheck_retains_old_urls_and_updates_identity_under_lock(
    monkeypatch, tmp_path
):
    """验证配置锁内复查可增加新需求和文件身份，旧 URL 保留到统一收尾，成功路径按最新需求传递。"""
    entry = await activate_config(MaaConfig.build())
    root, script, user = await create_runtime_tree(script_id=str(entry.uid))
    monkeypatch.setattr(Config, "ScriptConfig", {entry.uid: entry})
    registry = BackgroundTaskRegistry()
    downloads = DownloadManager()
    calls = []
    writing = asyncio.Event()
    continue_download = asyncio.Event()

    async def transfer(request, path, progress):
        """记录下载请求并控制旧身份传输进度，生成带身份内容的本地测试产物。"""
        calls.append(request)
        if request.rid == "v1":
            await progress(1024**2, 2 * 1024**2, 1024**2)
            writing.set()
            await continue_download.wait()
        path.write_text(request.rid or "none")

    downloads.initialize(
        directory=tmp_path / "cache",
        max_running=3,
        attempts=1,
        retry_delay=0,
        background=registry,
        transfer=transfer,
    )
    old = DownloadRequest(url="https://example.test/old", key="update", rid="v1")
    changed = old.model_copy(
        update={"url": "https://example.test/rotated", "rid": "v2"}
    )
    added = DownloadRequest(url="https://example.test/new")
    requirements = [old]

    async def check(config):
        """确认预下载检查收到实际配置对象，并返回当前可变需求列表。"""
        assert config is entry
        return list(requirements)

    session = PrefetchSession(root, {}, downloads=downloads, check=check)
    try:
        await session.start()
        await writing.wait()

        async def progress_visible():
            """等待任务快照显示预期的下载百分比，供验证进度汇总已发布。"""
            while (
                root.current.prefetch is None
                or root.current.prefetch.progress != "50.0%"
            ):
                await asyncio.sleep(0.01)

        await asyncio.wait_for(progress_visible(), timeout=3)
        assert root.current.prefetch.status == "下载中"
        assert root.current.prefetch.package == "0/1 个文件"
        continue_download.set()
        original = await downloads.wait(old)
        requirements[:] = [old.model_copy(update={"url": "https://example.test/alias"})]
        ticket = await entry.try_lock_x()
        assert ticket is not None
        try:
            reused = await session.prepare(script, entry)
            assert reused[old.cache_key] == original.path
            requirements[:] = [changed, added]
            paths = await session.prepare(script, entry)
            assert entry.is_locked
            requirements.clear()
            assert await session.prepare(script, entry) == {}
        finally:
            await entry.unlock(ticket)
        assert Path(paths[old.cache_key]).read_text() == "v2"
        assert Path(original.path).read_text() == "v1"
        assert set(paths) == {old.cache_key, added.cache_key}
        assert script.info.params[PREFETCH_PATHS_KEY] == {}
        assert PREFETCH_PATHS_KEY not in user.info.params
        assert set(session.requests) == {old.cache_key, added.cache_key}
        await session.close()
        assert root.current.prefetch is None
        assert not downloads.list(owner=session.owner)
    finally:
        continue_download.set()
        await session.close()
        await downloads.shutdown_all()
        await registry.shutdown(timeout=2)


@pytest.mark.asyncio
async def test_failed_download_publishes_no_path(monkeypatch, tmp_path):
    """验证永久失败的预下载不会向后续专项传入文件路径。"""
    entry = await activate_config(MaaConfig.build())
    root, script, _ = await create_runtime_tree(script_id=str(entry.uid))
    monkeypatch.setattr(Config, "ScriptConfig", {entry.uid: entry})
    registry = BackgroundTaskRegistry()
    downloads = DownloadManager()

    async def transfer(*args):
        """模拟不可恢复的下载产物错误，驱动预下载失败分支。"""
        raise ValueError("invalid artifact")

    downloads.initialize(
        directory=tmp_path / "cache",
        max_running=1,
        attempts=1,
        retry_delay=0,
        background=registry,
        transfer=transfer,
    )

    async def check(_):
        """返回一个固定失败文件需求，供验证路径映射的失败隔离。"""
        return [DownloadRequest(url="https://example.test/fails")]

    session = PrefetchSession(root, {}, downloads=downloads, check=check)
    try:
        await session.start()
        assert await session.prepare(script, entry) == {}
        assert script.info.params[PREFETCH_PATHS_KEY] == {}
        await session.close()
    finally:
        await downloads.shutdown_all()
        await registry.shutdown(timeout=2)


@pytest.mark.asyncio
async def test_desktop_prefetch_keeps_admission_day_and_restores_session(
    monkeypatch, tmp_path
):
    """模拟受理后跨日，两轮预下载检查都在主桌面，取消后恢复分身上下文。"""
    entry = await activate_config(MaaConfig.build())
    root, script, _ = await create_runtime_tree(script_id=str(entry.uid))
    monkeypatch.setattr(Config, "ScriptConfig", {entry.uid: entry})
    root._schedule_day = "Tuesday" if root._schedule_day == "Monday" else "Monday"
    script._run_days = (root._schedule_day,)
    target = DesktopProcessTarget(7, tmp_path, tmp_path)
    seen = []

    async def check(config):
        seen.append(desktop_process_target.get())
        if len(seen) == 2:
            raise asyncio.CancelledError
        return []

    session = PrefetchSession(root, {}, check=check)
    token = desktop_process_target.set(target)
    try:
        await session.start()
        assert desktop_process_target.get() is target
        with pytest.raises(asyncio.CancelledError):
            await session.prepare(script, entry)
        assert seen == [None, None]
        assert desktop_process_target.get() is target
    finally:
        desktop_process_target.reset(token)
        await session.close()


@pytest.mark.asyncio
async def test_runtime_prefetch_override_prevents_clobber_and_restores_session():
    """验证运行期更新进度不被 L2 预下载轮询覆盖，结束时恢复 L2 进度并拒绝过期会话写入。"""
    root, _, _ = await create_runtime_tree()
    bg_progress = WSTaskPrefetchData(
        target="HSR",
        method="FluxDown",
        status="下载中",
        package="0/1 个文件",
        progress="25.0%",
        size="50.0/200.0 MiB",
        rate="5.0 MiB/s",
    )
    bg_updated = bg_progress.model_copy(
        update={"progress": "60.0%", "size": "120.0/200.0 MiB"}
    )
    runtime_progress = WSTaskPrefetchData(
        target="MaaEnd",
        method="GitHub 增量",
        status="下载中",
        package="MaaEnd-win-x86_64-v3.2.0.zip",
        progress="40.0%",
        size="34.3/85.8 MiB",
        rate="1.2 MiB/s",
    )

    await root.set_prefetch_progress(bg_progress)
    assert root.current.prefetch == bg_progress

    session_id = root.begin_runtime_prefetch()
    await root.update_runtime_prefetch(session_id, runtime_progress)
    assert root.current.prefetch == runtime_progress

    await root.set_prefetch_progress(bg_updated)
    assert root.current.prefetch == runtime_progress

    await root.finish_runtime_prefetch(session_id)
    assert root.current.prefetch == bg_updated

    await root.update_runtime_prefetch(session_id, runtime_progress)
    assert root.current.prefetch == bg_updated

    dangling = root.begin_runtime_prefetch()
    await root.update_runtime_prefetch(dangling, runtime_progress)
    assert root.current.prefetch == runtime_progress
    session = PrefetchSession(root, {})
    await session.close()
    assert root.current.prefetch is None
