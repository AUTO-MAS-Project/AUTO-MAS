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
