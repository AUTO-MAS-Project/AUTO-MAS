"""历史附件的文件所有权、故障恢复和取消边界。"""

import asyncio
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

import app.core.history as history_module
from app.models.schema import HistoryAttachmentInput, HistoryWrite
from tests.support.history import store as store


@pytest.mark.asyncio
async def test_failed_worker_start_does_not_delay_later_query_or_shutdown(
    store, monkeypatch
):
    start_error = RuntimeError("can't start new thread")

    def reject_start(_thread):
        raise start_error

    with monkeypatch.context() as fault:
        fault.setattr(history_module.threading.Thread, "start", reject_start)
        with pytest.raises(RuntimeError) as failed:
            await store.get_latest_script_results(script_names=["synthetic-script"])
    assert failed.value is start_error
    assert (
        await store.get_latest_script_results(script_names=["synthetic-script"]) == {}
    )

    # No live workers remain: shutdown must return without yielding to a deadline.
    async with asyncio.timeout(0):
        await store.close()


def record_for(path, mode="move", *, kind="image"):
    return HistoryWrite(
        time=datetime.now(timezone.utc),
        username="synthetic-user",
        script_name="synthetic-script",
        status="error",
        message="synthetic failure",
        logs="synthetic log",
        attachments=[
            HistoryAttachmentInput(
                path=path,
                kind=kind,
                role="failure_replay" if kind == "video" else "failure_screenshot",
                display_name="screenshot",
                archive_mode=mode,
            )
        ],
    )


@pytest.mark.asyncio
async def test_cross_drive_fallback_is_success_and_retains_diagnostic(
    store, tmp_path, monkeypatch
):
    source = tmp_path / "temporary.png"
    source.write_bytes(b"original bytes")
    rename = Path.rename

    def cross_drive(path, target):
        if path == source:
            raise OSError(0, "cross-drive move", str(source), 17)
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", cross_drive)
    result = await store.record(record_for(source))
    assert result.attachments[0].available
    assert result.attachments[0].saved_via == "copy"
    assert len(result.storage_errors) == 1
    assert result.storage_errors[0].stage == "move"
    assert result.storage_errors[0].recovered
    detail = await store.get_detail(record_id=result.id)
    assert detail.storage_errors[0].recovered
    assert (
        store.root / detail.attachments[0].relative_path
    ).read_bytes() == source.read_bytes()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode,fault",
    [
        ("copy", None),
        ("move", None),
        *[("copy", fault) for fault in ("read", "write", "fsync", "rename")],
    ],
)
async def test_attachment_archive_preserves_content_and_reports_incomplete_writes(
    store, tmp_path, monkeypatch, mode, fault
):
    source = tmp_path / "original.png"
    source.write_bytes(b"keep original")
    open_file, rename, fsync = Path.open, Path.rename, os.fsync

    def broken_open(path, mode="r", *args, **kwargs):
        if (fault == "read" and path == source and mode == "rb") or (
            fault == "write" and path.name.endswith(".temp") and mode == "xb"
        ):
            raise OSError("injected copy failure")
        return open_file(path, mode, *args, **kwargs)

    def broken_rename(path, target):
        if fault == "rename" and path.name.endswith(".temp"):
            raise OSError("injected rename failure")
        return rename(path, target)

    def broken_fsync(fd):
        if fault == "fsync":
            raise OSError("injected flush failure")
        return fsync(fd)

    with monkeypatch.context() as filesystem:
        filesystem.setattr(Path, "open", broken_open)
        filesystem.setattr(Path, "rename", broken_rename)
        filesystem.setattr(os, "fsync", broken_fsync)
        if fault is not None:
            with pytest.raises(history_module.HistorySaveError) as raised:
                await store.record(record_for(source, mode))
            error = raised.value
            assert error.record_saved
            assert any(
                issue.stage == "copy" and not issue.recovered for issue in error.errors
            )
            assert not any(issue.stage == "move" for issue in error.errors)
            record_id = error.record_id
        else:
            result = await store.record(record_for(source, mode))
            assert result.attachments[0].available
            assert result.attachments[0].saved_via == mode
            assert not result.storage_errors
            record_id = result.id
    detail = await store.get_detail(record_id=record_id)
    if fault is not None:
        assert not detail.attachments[0].available
        assert source.read_bytes() == b"keep original"
    else:
        assert detail.attachments[0].available
        assert not detail.storage_errors
        assert source.exists() == (mode == "copy")
        assert (
            store.root / detail.attachments[0].relative_path
        ).read_bytes() == b"keep original"
    assert not list(store.root.rglob("*.temp"))


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["copy", "move"])
async def test_video_ownership_after_commit(store, tmp_path, mode):
    source = tmp_path / "capture.mp4"
    source.write_bytes(b"original")
    saved = await store.record(record_for(source, mode, kind="video"))
    assert source.exists() == (mode == "copy")
    assert (store.root / saved.attachments[0].relative_path).read_bytes() == b"original"


@pytest.mark.asyncio
async def test_video_move_keeps_original_on_database_failure(store, tmp_path):
    source = tmp_path / "capture.mp4"
    source.write_bytes(b"original")
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(store.database)) as db:
        db.execute(
            "CREATE TRIGGER reject_record BEFORE INSERT ON records BEGIN SELECT RAISE(ABORT,'reject'); END"
        )
    with pytest.raises(history_module.HistorySaveError) as raised:
        await store.record(record_for(source, "move", kind="video"))
    assert not raised.value.record_saved
    assert source.read_bytes() == b"original"


@pytest.mark.asyncio
async def test_quota_refusal_keeps_video_and_single_history(store, tmp_path):
    source = tmp_path / "large.mp4"
    source.write_bytes(b"video")
    await store.set_video_limit(limit_bytes=1)
    with pytest.raises(history_module.HistorySaveError) as raised:
        await store.record(record_for(source, "move", kind="video"))
    assert raised.value.record_saved and source.read_bytes() == b"video"
    detail = await store.get_detail(record_id=raised.value.record_id)
    assert (
        detail.attachments[0].unavailable_reason == "quota"
        and detail.log_content == "synthetic log"
    )


@pytest.mark.asyncio
async def test_video_move_keeps_locked_source(store, tmp_path, monkeypatch):
    source = tmp_path / "locked.mp4"
    source.write_bytes(b"video")
    unlink = Path.unlink

    def locked(path, *args, **kwargs):
        if path == source:
            raise PermissionError("locked by recorder")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", locked)
    saved = await store.record(record_for(source, "move", kind="video"))
    assert (
        store.root / saved.attachments[0].relative_path
    ).read_bytes() == source.read_bytes()
    assert saved.attachments[0].saved_via == "copy"
    assert (await store.get_detail(record_id=saved.id)).attachments[
        0
    ].saved_via == "copy"
