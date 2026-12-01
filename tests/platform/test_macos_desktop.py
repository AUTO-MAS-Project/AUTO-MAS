import os
import subprocess
import sys
from contextlib import suppress
from pathlib import Path

import pytest


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS desktop")
def test_desktop_parent_eof_reaps_backend_and_children():
    probe = """
import asyncio, subprocess, sys, time
from app.utils.macos.desktop import watch_desktop_parent
bind = watch_desktop_parent()
async def bind_commands():
    bind(lambda commands: None)
asyncio.run(bind_commands())
subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
print("ready", flush=True)
time.sleep(60)
"""
    with subprocess.Popen(
        [sys.executable, "-c", probe],
        cwd=Path(__file__).resolve().parents[2],
        start_new_session=True,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as backend:
        try:
            assert backend.stdout.readline() == b"ready\n"
            # ASGI 循环已关闭。若迟到的命令中断了 EOF 监听，孙进程仍持有 stdout。
            backend.communicate(input=b"Q", timeout=5)
            assert backend.returncode < 0
        except BaseException:
            with suppress(ProcessLookupError):
                os.killpg(backend.pid, 9)
            raise


@pytest.mark.asyncio
async def test_desktop_owner_controls_activation_and_shutdown(monkeypatch):
    import httpx
    from fastapi import FastAPI

    from app.api import core
    from app.core import ShutdownCoordinator

    app = FastAPI()
    app.include_router(core.router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        health = await client.get("/api/core/health")
        assert health.status_code == 200
        assert "X-Auto-Mas-Instance" not in health.headers
        monkeypatch.setattr(ShutdownCoordinator, "desktop_instance", "test-desktop")
        health = await client.get("/api/core/health")
        assert health.status_code == 200
        assert health.headers["X-Auto-Mas-Instance"] == "test-desktop"
        assert (await client.post("/api/core/startup/activate")).status_code == 403
        assert (await client.post("/api/core/close")).status_code == 403
        assert (await core.close_command()).code == 403
