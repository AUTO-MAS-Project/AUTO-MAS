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
    received = asyncio.Event()

    async def observe(message):
        if "installer stage" in message:
            received.set()

    progress.side_effect = observe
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
        await asyncio.wait_for(received.wait(), timeout=10)
        progress.assert_awaited()


@pytest.mark.asyncio
async def test_console_cleanup_retries_without_blocking_capture(tmp_path, monkeypatch):
    monkeypatch.setattr(script_install, "_console_directory", lambda: tmp_path)
    original = script_install._remove_console_file
    released = asyncio.Event()

    def remove(path):
        return original(path) if released.is_set() else False

    monkeypatch.setattr(script_install, "_remove_console_file", remove)
    monkeypatch.setattr(script_install, "_CONSOLE_CLEANUP_INTERVAL", 0.01)
    async with script_install.capture_installer_console("测试安装器") as output:
        output.write(b"test\n")
    paths = list(tmp_path.glob("installer-*.log"))
    assert len(paths) == 1
    released.set()
    async with asyncio.timeout(10):
        while paths[0].exists():
            await asyncio.sleep(0.01)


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


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 文件句柄删除语义")
@pytest.mark.asyncio
async def test_windows_descendant_holding_console_does_not_block_exit(
    tmp_path, monkeypatch
):
    """真实启动父进程及继承重定向句柄的后代，不模拟文件占用。"""
    directory = tmp_path / "console"
    monkeypatch.setattr(script_install, "_console_directory", lambda: directory)
    monkeypatch.setattr(script_install, "_CONSOLE_CLEANUP_INTERVAL", 0.05)
    ready = tmp_path / "ready"
    release = tmp_path / "release"
    child_code = (
        "import sys, time; from pathlib import Path\n"
        "ready, release = map(Path, sys.argv[1:])\n"
        "print('child holds redirected stdout', flush=True)\n"
        "ready.touch()\n"
        "deadline = time.monotonic() + 30\n"
        "while not release.exists() and time.monotonic() < deadline:\n"
        "    time.sleep(0.05)\n"
    )
    parent_code = (
        "import subprocess, sys\n"
        "subprocess.Popen([sys.executable, '-c', sys.argv[1], *sys.argv[2:]], "
        "stdin=subprocess.DEVNULL, stdout=sys.stdout, stderr=sys.stderr)\n"
    )
    try:
        # 后代不退出，父进程及采集上下文也必须按时结束。
        async with asyncio.timeout(15):
            async with script_install.capture_installer_console("测试安装器") as output:
                parent = await asyncio.create_subprocess_exec(
                    sys.executable,
                    "-c",
                    parent_code,
                    child_code,
                    str(ready),
                    str(release),
                    stdout=output,
                    stderr=output,
                )
                assert await parent.wait() == 0
                while not ready.exists():
                    await asyncio.sleep(0.05)
            paths = list(directory.glob("installer-*.log"))
            assert len(paths) == 1, "后代仍持有句柄，原始文件应交给延迟回收"
    finally:
        release.touch()

    async with asyncio.timeout(10):
        while paths[0].exists():
            await asyncio.sleep(0.05)
