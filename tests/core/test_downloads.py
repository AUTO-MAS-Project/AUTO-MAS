"""统一下载的共享、内容身份、缓存及真实取消收尾契约。"""

import asyncio
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio

from app.core import Config
from app.core import downloads as host
from app.core.background_tasks import BackgroundTaskRegistry
from app.core.downloads import DownloadManager
from app.models.config import GlobalConfig
from app.models.schema import DownloadRequest
from app.utils.common.fluxdown_cli import (
    FluxdownCancelConfirmed,
    FluxdownCancelUnconfirmed,
)
from tests.config_support import activate_config


@pytest_asyncio.fixture
async def manager(tmp_path, monkeypatch):
    """建立隔离缓存和背景任务组的真实下载管理器，测试结束后清理文件并关闭任务组。"""
    registry = BackgroundTaskRegistry()
    manager = DownloadManager()
    monkeypatch.setattr(Config, "setting", await activate_config(GlobalConfig.build()))

    async def transfer(request, path, progress):
        """把请求文件身份写入本地产物并报告完成进度，隔离真实网络而保留下载中心生命周期。"""
        path.write_text(request.rid or request.content_hash or "null")
        await progress(path.stat().st_size, path.stat().st_size, 1)

    manager.initialize(
        directory=tmp_path / "downloads",
        max_running=2,
        attempts=3,
        retry_delay=0,
        background=registry,
        transfer=transfer,
    )
    yield manager
    await manager.shutdown_all()
    assert await registry.shutdown(timeout=2)


@pytest.mark.asyncio
@pytest.mark.parametrize("key", [None, "shared-package"])
async def test_default_transfer_uses_host_download_and_prefetched_copy(
    monkeypatch, isolated_app_paths, tmp_path, key
):
    """通过下载中心默认传输取得文件，再由专项入口复制预下载产物；仅隔离 HTTP 传输和下载器工作目录。"""
    from app.services.common.update.prefetch import prefetch_paths

    monkeypatch.setattr(Config, "setting", await activate_config(GlobalConfig.build()))
    monkeypatch.setattr(
        host._utils_fluxdown_cli, "_server_data_dir", lambda _: tmp_path / "fluxdown"
    )

    transfers = []

    async def builtin(url, destination, *, timeout, proxy=None, progress=None):
        """代替远端 HTTP 将已知文件写入真实缓存路径，报告完成进度供下载中心保存结果。"""
        transfers.append(url)
        destination.write_bytes(b"downloaded package")
        if progress is not None:
            await progress(18, 18, 0)
        return 18

    monkeypatch.setattr(host._service_update_fluxdown, "_httpx_download", builtin)
    registry = BackgroundTaskRegistry()
    manager = DownloadManager()
    monkeypatch.setattr(host, "Downloads", manager)
    manager.initialize(
        directory=tmp_path / "downloads",
        max_running=1,
        attempts=1,
        retry_delay=0,
        background=registry,
    )
    request = DownloadRequest(
        url="https://example.test/package", key=key, rid="v1", downloader="builtin"
    )
    try:
        assert manager.request(request, owner="L2")
        result = await manager.wait(request)
        assert result.state == "succeeded", result
        assert result.downloaded == result.total == 18
        assert manager.transfer_method(request) == "httpx"
        destination = tmp_path / "script/package"
        token = prefetch_paths.set({request.cache_key: result.path})
        try:
            url = "https://example.test/new-address" if key else request.url
            assert (
                await host.download_file(
                    url, destination, timeout=10, key=key, rid="v1"
                )
                == 18
            )
            assert transfers == [request.url]
            if key is not None:
                # 同一资源换版不能复制本轮交付的旧文件，必须执行新的真实传输。
                await host.download_file(
                    url,
                    tmp_path / "other-version",
                    timeout=10,
                    key=key,
                    rid="v2",
                    downloader="builtin",
                )
                assert transfers == [request.url, url]
        finally:
            prefetch_paths.reset(token)
        assert (
            destination.read_bytes()
            == Path(result.path).read_bytes()
            == b"downloaded package"
        )
        from fastapi import FastAPI

        from app.api import downloads as downloads_api

        monkeypatch.setattr(downloads_api, "Downloads", manager)
        app = FastAPI()
        app.include_router(downloads_api.router)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            reference = {"key": key} if key else {"url": request.url}
            response = await client.post(
                "/api/download/release", json={"owner": "L2", **reference}
            )
            assert response.json()["code"] == 200
            assert manager.list(owner="L2") == []
            assert (
                await client.post("/api/download/release", json={"owner": "L2"})
            ).status_code == 422
        assert Path(result.path).is_file()
    finally:
        assert await manager.shutdown_all()
        assert await registry.shutdown(timeout=2)


@pytest.mark.asyncio
async def test_shared_reference_missing_file_and_identity_change(manager):
    """验证同一使用者重复申请不增加引用，多个使用者共享结果，身份变化或文件丢失会产生新下载轮次。"""
    old = DownloadRequest(url="https://example.test/file", key="resource", rid="one")
    assert manager.request(old, owner="A")
    assert manager.request(old, owner="A")
    alias = old.model_copy(update={"url": "https://example.test/rotated-address"})
    assert manager.request(alias, owner="B")
    first = await manager.wait(old)
    assert first.state == "succeeded", first
    assert manager.query(alias).generation == first.generation
    assert await manager.release(old.cache_key, owner="A")
    assert Path(first.path).is_file()
    changed = alias.model_copy(update={"rid": "two"})
    assert manager.request(changed, owner="B")
    second = await manager.wait(changed)
    assert second.path != first.path
    assert Path(first.path).read_text() == "one"
    assert manager.query(old).path == first.path
    Path(second.path).unlink()
    assert manager.query(changed).state in {"pending", "running"}
    third = await manager.wait(changed)
    assert third.state == "succeeded"
    assert third.generation != second.generation
    assert await manager.release(old.cache_key, owner="B")
    assert Path(third.path).is_file()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("first_version", "next_version", "expect_resume"),
    [("v1", "v1", True), ("v1", "v2", False), (None, None, False)],
)
async def test_cancelled_download_reuses_only_a_verified_matching_version(
    manager, monkeypatch, tmp_path, first_version, next_version, expect_resume
):
    started = asyncio.Event()
    paths = []
    discarded = []
    monkeypatch.setattr(
        host._utils_fluxdown_cli, "_server_data_dir", lambda _: tmp_path / "fluxdown"
    )
    monkeypatch.setattr(
        host._utils_fluxdown_cli,
        "fluxdown_server_discard",
        lambda _, path, search_dirs: discarded.append(path),
    )

    async def transfer(request, path, progress):
        paths.append(path)
        partial = path.with_suffix(".partial")
        if len(paths) == 1:
            partial.write_bytes(b"partial")
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                raise FluxdownCancelConfirmed() from None
        assert partial.exists() is expect_resume
        assert paths[0].with_suffix(".partial").exists() is expect_resume
        path.write_bytes(b"completed")

    manager._transfer = transfer
    original = DownloadRequest(url="https://example.test/package", rid=first_version)
    replacement = original.model_copy(update={"rid": next_version})
    assert manager.request(original, owner="first")
    await asyncio.wait_for(started.wait(), 2)
    assert await manager.release(original.cache_key, owner="first")
    assert manager.request(replacement, owner="second")
    result = await manager.wait(replacement)
    assert result.state == "succeeded", result
    assert (paths[0] == paths[1]) is expect_resume
    assert discarded == ([] if expect_resume else [paths[0]])


@pytest.mark.asyncio
@pytest.mark.parametrize("evict_completed", [False, True])
async def test_builtin_download_continues_when_paused_fluxdown_task_cannot_be_removed(
    manager, monkeypatch, tmp_path, evict_completed
):
    """已停写的旧任务删除失败时，内置下载写入新目录，并能在后续请求重试清理。"""
    cli = tmp_path / "fluxdown.exe"
    fluxdown = host._utils_fluxdown_cli
    monkeypatch.setattr(fluxdown, "_server_data_dir", lambda _: tmp_path / "fluxdown")
    monkeypatch.setattr(fluxdown, "fluxdown_find_cli", lambda *args, **kwargs: cli)
    monkeypatch.setattr(
        fluxdown,
        "fluxdown_server_ensure",
        lambda _: SimpleNamespace(gateway_port=1, token="test"),
    )
    remove_exit_code = 1
    monkeypatch.setattr(fluxdown, "_run_cli", lambda *args: (remove_exit_code, ""))
    started = asyncio.Event()
    original = DownloadRequest(
        url="https://example.test/package", rid="v1", downloader="fluxdown"
    )
    original_paths: list[Path] = []

    async def transfer(request, path, progress):
        if request.downloader == "fluxdown":
            original_paths.append(path)
            key = fluxdown._map_key(request.url, path)
            fluxdown._map_put(cli, key, "paused-task", request.url, path)
            path.with_suffix(".partial").write_bytes(b"paused")
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                raise FluxdownCancelConfirmed() from None
        path.write_bytes(b"completed")

    manager._transfer = transfer
    assert manager.request(original, owner="first")
    await asyncio.wait_for(started.wait(), 2)
    assert await manager.release(original.cache_key, owner="first")
    assert manager.query(original).state == "cancelled"

    builtin = original.model_copy(update={"downloader": "builtin"})
    assert manager.request(builtin, owner="builtin")
    result = await manager.wait(builtin)
    assert result.state == "succeeded", result
    old_path = original_paths[0]
    old_key = fluxdown._map_key(original.url, old_path)
    assert Path(result.path).parent != old_path.parent
    assert Path(result.path).read_bytes() == b"completed"
    assert old_path.with_suffix(".partial").read_bytes() == b"paused"
    assert fluxdown._load_task_map(cli)[old_key]["task_id"] == "paused-task"

    if evict_completed:
        with Path(result.path).open("r+b") as file:
            file.truncate(257 * 1024**2)
        Config.setting.download.cache_mb = 256
        await Config.setting.commit()
        assert await manager.release(builtin.cache_key, owner="builtin")
        assert not Path(result.path).exists()
        assert old_path.with_suffix(".partial").read_bytes() == b"paused"
        assert fluxdown._load_task_map(cli)[old_key]["task_id"] == "paused-task"

    remove_exit_code = 0
    next_version = builtin.model_copy(update={"rid": "v2"})
    assert manager.request(next_version, owner="builtin")
    assert (await manager.wait(next_version)).state == "succeeded"
    assert old_key not in fluxdown._load_task_map(cli)
    assert not old_path.parent.exists()
    if not evict_completed:
        assert Path(result.path).read_bytes() == b"completed"


@pytest.mark.asyncio
async def test_prefetch_automatically_falls_back_when_old_fluxdown_cli_is_missing(
    manager, monkeypatch, tmp_path
):
    """默认预下载换版时，旧任务确认停写且 CLI 已丢失，不阻塞新目录内的 httpx。"""
    cli = tmp_path / "fluxdown.exe"
    fluxdown = host._utils_fluxdown_cli
    monkeypatch.setattr(fluxdown, "_server_data_dir", lambda _: tmp_path / "fluxdown")
    cli_available = False
    monkeypatch.setattr(
        fluxdown,
        "fluxdown_find_cli",
        lambda *args, **kwargs: cli if cli_available else None,
    )
    monkeypatch.setattr(
        fluxdown,
        "fluxdown_server_ensure",
        lambda _: SimpleNamespace(gateway_port=1, token="test"),
    )
    monkeypatch.setattr(fluxdown, "_run_cli", lambda *args: (0, ""))

    async def builtin(url, destination, *, timeout, proxy=None, progress=None):
        destination.write_bytes(b"new version")
        return len(b"new version")

    monkeypatch.setattr(host._service_update_fluxdown, "_httpx_download", builtin)
    original = DownloadRequest(url="https://example.test/update", rid="v1")
    started = asyncio.Event()
    old_paths: list[Path] = []

    async def transfer(request, path, progress):
        if request.rid == "v1":
            old_paths.append(path)
            key = fluxdown._map_key(original.url, path)
            fluxdown._map_put(cli, key, "paused-v1", original.url, path)
            path.with_suffix(".partial").write_bytes(b"old version")
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                raise FluxdownCancelConfirmed() from None
        await host._transfer(request, path, progress)

    manager._transfer = transfer
    assert manager.request(original, owner="queue")
    await asyncio.wait_for(started.wait(), 2)
    assert await manager.release(original.cache_key, owner="queue")
    assert manager.query(original).state == "cancelled"

    updated = original.model_copy(update={"rid": "v2"})
    assert updated.downloader is None
    assert manager.request(updated, owner="queue")
    result = await manager.wait(updated)
    assert result.state == "succeeded", result
    assert manager.transfer_method(updated) == "httpx"
    old_path = old_paths[0]
    old_key = fluxdown._map_key(original.url, old_path)
    assert Path(result.path).parent != old_path.parent
    assert Path(result.path).read_bytes() == b"new version"
    assert old_path.with_suffix(".partial").read_bytes() == b"old version"
    assert fluxdown._load_task_map(cli)[old_key]["task_id"] == "paused-v1"

    cli_available = True
    latest = updated.model_copy(update={"rid": "v3", "downloader": "builtin"})
    assert manager.request(latest, owner="queue")
    assert (await manager.wait(latest)).state == "succeeded"
    assert old_key not in fluxdown._load_task_map(cli)
    assert not old_path.parent.exists()
    assert Path(result.path).read_bytes() == b"new version"


@pytest.mark.asyncio
async def test_null_identity_stable_and_cache_limit_only_removes_unused(manager):
    """验证空身份稳定复用，运行中调低配置容量后按新上限回收零引用文件，并保留使用中的产物。"""
    same = DownloadRequest(url="https://example.test/null")
    another = DownloadRequest(url="https://example.test/other")
    assert manager.request(same, owner="A")
    first = await manager.wait(same)
    assert manager.request(same, owner="A")
    assert (await manager.wait(same)).generation == first.generation
    assert manager.request(another, owner="B")
    second = await manager.wait(another)
    with Path(first.path).open("r+b") as file:
        file.truncate(256 * 1024**2)
    with Path(second.path).open("r+b") as file:
        file.truncate(1024**2)
    assert await manager.release(same.url, owner="A")
    assert Path(first.path).is_file()
    Config.setting.download.cache_mb = 256
    await Config.setting.commit()
    assert await manager.release(same.url, owner="A")
    assert not Path(first.path).exists()
    assert Path(second.path).is_file()
    assert manager.query(same).state == "not_found"


@pytest.mark.asyncio
async def test_last_release_waits_cleanup_and_waiter_cancel_does_not_cancel_download(
    manager,
):
    """验证取消等待者不会取消共享下载，最后一次释放会等待传输清理真正结束。"""
    started, stopped, finish_cleanup = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def transfer(request, path, progress):
        """模拟持续传输及受事件控制的取消清理，供检查最后一次释放是否等待停写。"""
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            await finish_cleanup.wait()
            stopped.set()

    manager._transfer = transfer
    request = DownloadRequest(
        url="https://example.test/pending", key="pending-resource"
    )
    assert manager.request(request, owner="A")
    alias = request.model_copy(
        update={"url": "https://example.test/new-pending-address"}
    )
    assert manager.request(alias, owner="B")
    await started.wait()
    waiter = asyncio.create_task(manager.wait(request))
    await asyncio.sleep(0)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    assert manager.query(request).state == "running"
    assert await manager.release(request.cache_key, owner="A")
    assert not stopped.is_set()
    cleanup = asyncio.create_task(manager.release(request.cache_key, owner="B"))
    await asyncio.sleep(0)
    assert not cleanup.done()
    assert manager.query(request).state == "cancelling"
    finish_cleanup.set()
    assert await cleanup
    assert stopped.is_set()
    assert manager.query(request).state == "cancelled"


@pytest.mark.asyncio
async def test_network_retry_permanent_failure_and_unconfirmed_writer(manager):
    """验证可恢复网络故障重试、永久错误终止，以及停写未确认时阻止释放和后续下载。"""
    calls = 0

    async def transfer(request, path, progress):
        """前两次调用模拟短暂连接故障，之后写入成功产物，供验证下载重试。"""
        nonlocal calls
        calls += 1
        if calls < 3:
            raise httpx.ConnectError("temporary")
        path.write_text("complete")

    manager._transfer = transfer
    request = DownloadRequest(url="https://example.test/retry", content_hash="abc")
    assert manager.request(request, owner="A")
    assert (await manager.wait(request)).state == "succeeded"
    assert calls == 3

    async def unsafe(request, path, progress):
        """模拟外部下载器无法确认停止写入的结果，验证中心保留阻断状态。"""
        raise FluxdownCancelUnconfirmed("still writing")

    manager._transfer = unsafe
    changed = request.model_copy(update={"content_hash": "def"})
    assert manager.request(changed, owner="A")
    result = await manager.wait(changed)
    assert result.state == "failed"
    assert result.path is None
    assert result.writer_unconfirmed
    assert not await manager.release(changed.url, owner="A")
    with pytest.raises(FluxdownCancelUnconfirmed):
        manager.request(changed.model_copy(update={"downloader": "builtin"}), owner="B")
    assert not await manager.shutdown_all()


@pytest.mark.asyncio
async def test_remote_download_owners_are_separate(manager, monkeypatch):
    """同一托管的不同执行轮次也只拥有各自登记的下载。"""
    import app.core as core
    from app.execution_session.errors import SessionUnavailable
    from app.execution_session.remote_runner import RemoteL3Runner

    monkeypatch.setattr(core, "Downloads", manager)
    script = SimpleNamespace(uid="same-script")
    entry = SimpleNamespace(_lock_x=None)
    first, second = RemoteL3Runner(script, entry), RemoteL3Runner(script, entry)
    a = DownloadRequest(url="https://example.invalid/a", key="a", rid="a")
    b = DownloadRequest(url="https://example.invalid/b", key="b", rid="b")
    other = a.model_copy(update={"url": b.url, "rid": "different"})

    async def invoke(runner, request, *, start=False):
        return await runner.dispatch(
            "download", {"start": start, "request": request.model_dump()}
        )

    async with second._cleanup:
        async with first._cleanup:
            await invoke(first, a, start=True)
            await invoke(second, b, start=True)
            with pytest.raises(SessionUnavailable):
                await invoke(second, a)
            with pytest.raises(SessionUnavailable):
                await invoke(second, other, start=True)
            with pytest.raises(SessionUnavailable):
                await invoke(first, other)
            with pytest.raises(PermissionError):
                manager.query(a, owner=second._download_owner)
            assert await manager.release(
                a.cache_key, owner=second._download_owner, scoped=True
            )
            assert (await invoke(first, a))["identity"] == "a"
        assert (await invoke(second, b))["identity"] == "b"
        with pytest.raises(PermissionError):
            manager.query(a, owner=first._download_owner)
