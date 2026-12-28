import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.services.common.custom_script import execute_script_task
from app.task.general.launch import launch_script, stop_previous_script
from app.utils import ProcessManager, process

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="macOS desktop")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "shell_shebang"),
    [(0o600, False), (0o700, False), (0o700, True)],
)
async def test_general_script_uses_its_own_directory_and_process(
    tmp_path, monkeypatch, mode, shell_shebang
):
    script = tmp_path / "示例 script.py"
    script.write_text(
        '#!/bin/sh\nprintf "%s" "${1:-hook}" > result'
        if shell_shebang
        else "import sys\nfrom pathlib import Path\nPath('result').write_text(sys.argv[1] if len(sys.argv) > 1 else 'hook')"
    )
    script.chmod(mode)
    monkeypatch.setattr(process, "kill_process", lambda path: pytest.fail(str(path)))
    await stop_previous_script(Path(sys.executable))
    manager = ProcessManager()
    await launch_script(manager, script, ["完整 参数"])
    try:
        assert await manager.launched_process.wait() == 0
        assert (tmp_path / "result").read_text() == "完整 参数"
    finally:
        await manager.kill()
    assert await execute_script_task(script, "前置")
    assert (tmp_path / "result").read_text() == "hook"


def test_desktop_parent_eof_reaps_backend_and_children():
    probe = """
import subprocess, sys, time
from app.utils.macos.desktop import watch_desktop_parent
watch_desktop_parent()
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
            # 孙进程仍持有 stdout，只有整个进程组退出后 communicate 才能完成。
            backend.communicate(input=b"Q", timeout=5)
            assert backend.returncode < 0
        finally:
            try:
                os.killpg(backend.pid, 9)
            except ProcessLookupError:
                pass


def test_macos_notification_keeps_user_text_out_of_script(monkeypatch):
    from app.core.notify.native import macos

    calls = []
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: calls.append((args, kw)))
    text = '脚本 "测试"\n第二行'
    macos.prepare_sender()(
        title="标题",
        message=text,
        app_name="AUTO-MAS",
        app_icon="",
        timeout=3,
        ticker="",
        toast=False,
    )
    args, options = calls[0]
    assert args == ["/usr/bin/osascript", "-", "标题", text]
    assert text not in options["input"]
    assert options["check"]
