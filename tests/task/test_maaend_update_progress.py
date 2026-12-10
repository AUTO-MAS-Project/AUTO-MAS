"""验证内置 MaaEnd GitHub Range 增量重建进度回调及日志上方进度栏展示。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app.core.downloads import download_method, download_observer
from app.models.config import MaaEndConfig
from app.models.task import (
    TaskItem,
    TaskMode,
    TaskScriptItem,
    WSTaskPrefetchData,
)
from app.services import script_install
from app.task.MaaEnd import manager as maaend_manager
from app.task.MaaEnd.tools import package_download, script_update

_REAL_HTTPX_CLIENT = httpx.Client


def _make_zip(path: Path, entries: dict[str, bytes]) -> tuple[bytes, str]:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    raw = path.read_bytes()
    return raw, hashlib.sha256(raw).hexdigest()


def _make_range_client(
    payload: bytes,
    *,
    chunk_size: int = 8192,
    on_chunk_yield: callable | None = None,
) -> httpx.Client:
    class _ChunkedStream(httpx.SyncByteStream):
        def __init__(self, body: bytes) -> None:
            self._body = body

        def __iter__(self):
            for offset in range(0, len(self._body), chunk_size):
                if on_chunk_yield is not None:
                    on_chunk_yield()
                yield self._body[offset : offset + chunk_size]

    def handler(request: httpx.Request) -> httpx.Response:
        range_header = request.headers.get("Range", "")
        assert range_header.startswith("bytes=")
        start_s, end_s = range_header[6:].split("-", 1)
        start = int(start_s)
        end = min(int(end_s), len(payload) - 1)
        body = payload[start : end + 1]
        return httpx.Response(
            206,
            headers={"Content-Range": f"bytes {start}-{end}/{len(payload)}"},
            stream=_ChunkedStream(body),
            request=request,
        )

    return _REAL_HTTPX_CLIENT(transport=httpx.MockTransport(handler))


def test_rebuild_remote_reports_throttled_progress_and_forgets_blocks(
    monkeypatch, tmp_path
):
    baseline = tmp_path / "baseline.zip"
    target = tmp_path / "target.zip"
    destination = tmp_path / "rebuilt.zip"

    unchanged = b"A" * (512 * 1024)
    old_changed = b"B" * (32 * 1024)
    new_changed = b"C" * (32 * 1024)
    _make_zip(baseline, {"same.bin": unchanged, "changed.bin": old_changed})
    target_bytes, target_digest = _make_zip(
        target, {"same.bin": unchanged, "changed.bin": new_changed}
    )

    clock = [100.0]

    def advance_clock() -> None:
        clock[0] += 0.6

    monkeypatch.setattr(package_download.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        package_download.httpx,
        "Client",
        lambda **_: _make_range_client(
            target_bytes, chunk_size=8192, on_chunk_yield=advance_clock
        ),
    )

    forget_calls: list[int] = []
    original_forget = package_download.RangeHTTPReader.forget

    def spy_forget(self, before: int) -> None:
        forget_calls.append(before)
        original_forget(self, before)

    monkeypatch.setattr(package_download.RangeHTTPReader, "forget", spy_forget)

    events: list[tuple[int, int, float]] = []
    cancelled = threading.Event()
    received = package_download._rebuild_remote(
        baseline,
        "https://github.com/MaaEnd/MaaEnd/releases/download/v3.2.0/MaaEnd-win-x86_64-v3.2.0.zip",
        destination,
        len(target_bytes),
        target_digest,
        None,
        False,
        cancelled,
        progress=lambda done, total, speed: events.append((done, total, speed)),
    )

    assert destination.read_bytes() == target_bytes
    assert received > 0
    assert forget_calls, "rebuild_zip 仍须调用 reader.forget 释放已读缓存"
    assert len(events) >= 2
    expected_budget = int(len(target_bytes) * 0.4)
    assert all(total == expected_budget for _, total, _ in events)
    assert [done for done, _, _ in events] == sorted(done for done, _, _ in events)
    assert any(speed > 0 for _, _, speed in events[1:])


def test_rebuild_remote_preserves_speed_guard_and_cancel(monkeypatch, tmp_path):
    baseline = tmp_path / "baseline.zip"
    target = tmp_path / "target.zip"
    destination = tmp_path / "rebuilt.zip"
    unchanged = b"A" * (512 * 1024)
    _make_zip(baseline, {"same.bin": unchanged, "changed.bin": b"B" * (64 * 1024)})
    target_bytes, target_digest = _make_zip(
        target, {"same.bin": unchanged, "changed.bin": b"C" * (64 * 1024)}
    )

    monkeypatch.setattr(
        package_download.httpx,
        "Client",
        lambda **_: _make_range_client(target_bytes, chunk_size=8192),
    )

    guard_calls: list[int] = []

    def abort_on_second(self, reader) -> None:
        guard_calls.append(reader.received)
        if len(guard_calls) >= 2:
            raise RuntimeError("speed_guard_triggered")

    monkeypatch.setattr(package_download.RangeSpeedGuard, "observe", abort_on_second)
    events: list[tuple[int, int, float]] = []
    with pytest.raises(RuntimeError, match="speed_guard_triggered"):
        package_download._rebuild_remote(
            baseline,
            "https://github.com/MaaEnd/MaaEnd/releases/download/v3.2.0/MaaEnd.zip",
            destination,
            len(target_bytes),
            target_digest,
            None,
            True,
            threading.Event(),
            progress=lambda done, total, speed: events.append((done, total, speed)),
        )
    assert len(guard_calls) == 2

    cancelled = threading.Event()
    cancel_events: list[tuple[int, int, float]] = []

    def cancel_after_first() -> None:
        if cancel_events:
            cancelled.set()

    monkeypatch.setattr(
        package_download.httpx,
        "Client",
        lambda **_: _make_range_client(
            target_bytes, chunk_size=8192, on_chunk_yield=cancel_after_first
        ),
    )
    with pytest.raises(Exception):
        package_download._rebuild_remote(
            baseline,
            "https://github.com/MaaEnd/MaaEnd/releases/download/v3.2.0/MaaEnd.zip",
            tmp_path / "cancelled.zip",
            len(target_bytes),
            target_digest,
            None,
            False,
            cancelled,
            progress=lambda done, total, speed: cancel_events.append(
                (done, total, speed)
            ),
        )
    assert len(cancel_events) <= 1


@pytest.mark.asyncio
async def test_download_incremental_reports_github_range_and_mas_delta_stages(
    monkeypatch, tmp_path
):
    data_root = tmp_path / "data"
    install_root = tmp_path / "maaend"
    install_root.mkdir()
    monkeypatch.setattr(
        package_download,
        "Config",
        SimpleNamespace(data_path=data_root),
    )
    cache_dir = (
        data_root
        / "maaend_package_cache"
        / script_install.record_directory(install_root).name
    )
    cache_dir.mkdir(parents=True)
    baseline = cache_dir / "baseline.zip"
    target = tmp_path / "target.zip"
    unchanged = b"A" * (512 * 1024)
    base_bytes, base_digest = _make_zip(
        baseline, {"same.bin": unchanged, "changed.bin": b"B" * (32 * 1024)}
    )
    (cache_dir / "baseline.json").write_text(
        json.dumps(
            {"size": len(base_bytes), "sha256": base_digest, "version": "3.1.0"}
        ),
        encoding="utf-8",
    )
    target_bytes, target_digest = _make_zip(
        target, {"same.bin": unchanged, "changed.bin": b"C" * (32 * 1024)}
    )

    monkeypatch.setattr(
        package_download.httpx,
        "Client",
        lambda **_: _make_range_client(target_bytes, chunk_size=8192),
    )
    stages: list[tuple[str, str]] = []
    progress_events: list[tuple[int, int, float]] = []

    async def on_stage(method: str, status: str) -> None:
        stages.append((method, status))

    async def on_progress(downloaded: int, total: int, speed: float) -> None:
        progress_events.append((downloaded, total, speed))

    destination = tmp_path / "out-github.zip"
    ok = await package_download.download_incremental(
        install_root,
        destination,
        len(target_bytes),
        target_digest,
        arch="x86_64",
        channel="stable",
        current_version="3.1.0",
        target_version="3.2.0",
        official_url="https://github.com/MaaEnd/MaaEnd/releases/download/v3.2.0/MaaEnd.zip",
        progress=on_progress,
        on_stage=on_stage,
    )
    assert ok is True
    assert destination.read_bytes() == target_bytes
    assert stages == [("GitHub 增量", "下载中")]
    assert progress_events
    assert progress_events[-1][0] == progress_events[-1][1]
    assert progress_events[-1][0] > 0

    stages.clear()
    progress_events.clear()
    monkeypatch.setattr(
        package_download,
        "_rebuild_remote",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("range blocked")),
    )

    async def fake_delta_download(url, dest, *, progress=None, **kwargs):
        if progress is not None:
            await progress(512 * 1024, 1024 * 1024, 256 * 1024.0)
            await progress(1024 * 1024, 1024 * 1024, 512 * 1024.0)
        dest.write_bytes(b"delta")
        return 5

    monkeypatch.setattr(package_download, "download_file", fake_delta_download)
    monkeypatch.setattr(package_download, "read_policy", lambda *args: True)
    monkeypatch.setattr(
        package_download,
        "apply_patch",
        lambda baseline_path, patch_path, out_path, size, digest, cancelled: (
            out_path.write_bytes(target_bytes)
        ),
    )

    destination_delta = tmp_path / "out-delta.zip"
    ok_delta = await package_download.download_incremental(
        install_root,
        destination_delta,
        len(target_bytes),
        target_digest,
        arch="x86_64",
        channel="stable",
        current_version="3.1.0",
        target_version="3.2.0",
        official_url="https://github.com/MaaEnd/MaaEnd/releases/download/v3.2.0/MaaEnd.zip",
        progress=on_progress,
        on_stage=on_stage,
    )
    assert ok_delta is True
    assert stages == [
        ("GitHub 增量", "下载中"),
        ("MAS 增量", "下载中"),
        ("MAS 增量", "正在重建更新包"),
    ]
    assert progress_events == [
        (512 * 1024, 1024 * 1024, 256 * 1024.0),
        (1024 * 1024, 1024 * 1024, 512 * 1024.0),
    ]


async def _make_manager(
    tmp_path: Path,
) -> tuple[TaskItem, maaend_manager.MaaEndManager]:
    root = tmp_path / "maaend"
    root.mkdir(exist_ok=True)
    config = MaaEndConfig.build(
        payload={
            "Info": {"Name": "终末地主号", "Path": str(root)},
            "Update": {"TakeoverEnabled": True, "PackageMode": "incremental"},
        }
    )
    await config.activate()
    task = TaskItem(info={"mode": TaskMode.AUTO_PROXY})
    await task.activate()
    script_uid = task.scripts.add(
        TaskScriptItem,
        payload={"info": {"script_id": str(config.uid), "name": "终末地主号"}},
    )
    await task.scripts.commit()
    mgr = maaend_manager.MaaEndManager(task.scripts[script_uid])
    mgr.script_config = config
    return task, mgr


@pytest.mark.asyncio
async def test_prepare_script_update_publishes_to_header_prefetch_bar_and_restores(
    monkeypatch, tmp_path
):
    task, mgr = await _make_manager(tmp_path)
    bg_prefetch = WSTaskPrefetchData(
        target="HSR",
        method="FluxDown",
        status="下载中",
        package="0/1 个文件",
        progress="30.0%",
        size="60.0/200.0 MiB",
        rate="4.0 MiB/s",
    )
    await task.set_prefetch_progress(bg_prefetch)

    observed_bar: list[WSTaskPrefetchData | None] = []

    async def fake_update_before_run(
        root, config, *, progress=None, on_stage=None, **kwargs
    ):
        observed_bar.append(task.current.prefetch)
        assert on_stage is not None and progress is not None
        await on_stage("GitHub 增量", "下载中", "MaaEnd-win-x86_64-v3.2.0.zip")
        await progress(40 * 1024**2, 100 * 1024**2, 2 * 1024**2)
        observed_bar.append(task.current.prefetch)
        await task.set_prefetch_progress(
            bg_prefetch.model_copy(update={"progress": "80.0%"})
        )
        assert task.current.prefetch == observed_bar[-1]
        await on_stage("FluxDown", "下载中", "MaaEnd-win-x86_64-v3.2.0.zip")
        observer = download_observer.get()
        assert observer is not None
        token = download_method.set("httpx")
        try:
            observer(tmp_path / "pkg.zip", 0, 0, 0.0)
        finally:
            download_method.reset(token)
        await progress(100 * 1024**2, 200 * 1024**2, 5 * 1024**2)
        observed_bar.append(task.current.prefetch)
        await on_stage("", "正在校验并安装", "MaaEnd-win-x86_64-v3.2.0.zip")
        observed_bar.append(task.current.prefetch)
        return "MaaEnd 已更新至 3.2.0，完整性校验通过"

    monkeypatch.setattr(script_update, "update_before_run", fake_update_before_run)
    monkeypatch.setattr(
        mgr, "_refresh_after_program_install", AsyncMock(return_value=None)
    )

    await mgr._prepare_script_update(tmp_path / "maaend")

    assert observed_bar[0] == WSTaskPrefetchData(
        target="终末地主号", status="正在检查更新"
    )
    assert observed_bar[1] == WSTaskPrefetchData(
        target="终末地主号",
        method="GitHub 增量",
        status="下载中",
        package="MaaEnd-win-x86_64-v3.2.0.zip",
        progress="40.0%",
        size="40.0/100.0 MiB",
        rate="2.0 MiB/s",
    )
    assert observed_bar[2] == WSTaskPrefetchData(
        target="终末地主号",
        method="httpx",
        status="下载中",
        package="MaaEnd-win-x86_64-v3.2.0.zip",
        progress="50.0%",
        size="100.0/200.0 MiB",
        rate="5.0 MiB/s",
    )
    assert observed_bar[3] == WSTaskPrefetchData(
        target="终末地主号",
        method="",
        status="正在校验并安装",
        package="MaaEnd-win-x86_64-v3.2.0.zip",
    )
    assert task.current.prefetch == bg_prefetch.model_copy(update={"progress": "80.0%"})
    assert "正在检查 MaaEnd 程序更新…" in mgr.script_info.log
    assert "MaaEnd 已更新至 3.2.0" in mgr.script_info.log
    assert "MaaEnd 更新下载：" not in mgr.script_info.log


@pytest.mark.asyncio
async def test_prepare_script_update_clears_header_bar_on_cancel_and_error(
    monkeypatch, tmp_path
):
    task, mgr = await _make_manager(tmp_path)

    async def cancelled_update(*args, progress=None, on_stage=None, **kwargs):
        assert on_stage is not None and progress is not None
        await on_stage("GitHub 增量", "下载中", "MaaEnd-win-x86_64-v3.2.0.zip")
        await progress(10 * 1024**2, 80 * 1024**2, 1024**2)
        assert task.current.prefetch is not None
        raise asyncio.CancelledError

    monkeypatch.setattr(script_update, "update_before_run", cancelled_update)
    with pytest.raises(asyncio.CancelledError):
        await mgr._prepare_script_update(tmp_path / "maaend")
    assert task.current.prefetch is None

    async def failing_update(*args, on_stage=None, **kwargs):
        assert on_stage is not None
        await on_stage("MAS 增量", "下载中", "MaaEnd-win-x86_64-v3.2.0.zip")
        assert task.current.prefetch is not None
        raise RuntimeError("network_down")

    monkeypatch.setattr(script_update, "update_before_run", failing_update)
    monkeypatch.setattr(
        script_update, "confirm_current_install", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(maaend_manager.Publisher, "send", AsyncMock(return_value=None))
    monkeypatch.setattr(
        mgr, "_refresh_after_program_install", AsyncMock(return_value=None)
    )
    await mgr._prepare_script_update(tmp_path / "maaend")
    assert task.current.prefetch is None
