import asyncio
import sys
from unittest.mock import AsyncMock

import pytest

from app.services import script_install


def test_native_installer_console_redacts_credentials():
    line = script_install.sanitize_installer_output(
        "\x1b[32mversion=0.68.0 https://example.test/a?token=private cdk=secret\x1b[0m"
    )
    assert "0.68.0" in line
    assert "private" not in line
    assert "secret" not in line
    assert "\x1b" not in line


@pytest.mark.asyncio
async def test_native_installer_console_reports_stage_without_pipe():
    progress = AsyncMock()
    async with script_install.capture_installer_console(
        "测试安装器", on_progress=progress
    ) as output:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            "import sys; print('version=0.68.0', flush=True); "
            "print('installer stage', file=sys.stderr, flush=True)",
            stdout=output,
            stderr=output,
        )
        assert await process.wait() == 0
        await asyncio.sleep(1.1)
        assert any(
            "installer stage" in call.args[0]
            for call in progress.await_args_list
        )


@pytest.mark.asyncio
async def test_console_cleanup_retries_without_blocking_capture(tmp_path, monkeypatch):
    monkeypatch.setattr(script_install, "_console_directory", lambda: tmp_path)
    original = script_install._remove_console_file
    released = asyncio.Event()
    real_sleep = asyncio.sleep

    def remove(path):
        return original(path) if released.is_set() else False

    async def retry_sleep(seconds):
        await released.wait()

    monkeypatch.setattr(script_install, "_remove_console_file", remove)
    monkeypatch.setattr(script_install.asyncio, "sleep", retry_sleep)
    async with script_install.capture_installer_console("测试安装器") as output:
        output.write(b"test\n")
    paths = list(tmp_path.glob("installer-*.log"))
    assert len(paths) == 1
    released.set()
    for _ in range(10):
        await real_sleep(0)
        if not paths[0].exists():
            break
    assert not paths[0].exists()


@pytest.mark.asyncio
async def test_startup_cleanup_skips_live_host(tmp_path, monkeypatch):
    import os

    import psutil

    monkeypatch.setattr(script_install, "_console_directory", lambda: tmp_path)
    active = tmp_path / f"installer-{os.getpid()}-active.log"
    stale = tmp_path / "installer-999999999-stale.log"
    unrelated = tmp_path / "other.log"
    for path in (active, stale, unrelated):
        path.write_text("test")
    monkeypatch.setattr(psutil, "pid_exists", lambda pid: pid == os.getpid())
    script_install.recover_installer_console_files()
    assert active.exists()
    assert unrelated.exists()
    assert not stale.exists()
