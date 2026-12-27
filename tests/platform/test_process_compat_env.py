"""宿主启动环境清理、子进程兼容层隔离与目标程序兼容层告警测试。"""

import os
import subprocess
import sys
from unittest.mock import MagicMock

import pytest

from app.utils.common import process_env
from app.utils.common.process import manager as process_manager
from app.utils.common.process import runner as process_runner


def test_sanitize_startup_environment_cleans_leaked_vars_and_respects_case_mode():
    warnings: list[str] = []
    infos: list[str] = []
    fake_logger = MagicMock()
    fake_logger.warning.side_effect = warnings.append
    fake_logger.info.side_effect = infos.append

    venv_dir = r"C:\fake\runtime\.venv" if os.name == "nt" else "/fake/runtime/.venv"
    venv_bin = os.path.join(venv_dir, "Scripts" if os.name == "nt" else "bin")
    other_bin = r"C:\Windows\System32" if os.name == "nt" else "/usr/bin"
    win_env = {
        "VIRTUAL_ENV": venv_dir,
        "UV": "uv",
        "UV_PROJECT_ENVIRONMENT": venv_dir,
        "UV_RUN_RECURSION_DEPTH": "1",
        "PATH": os.pathsep.join([venv_bin, other_bin]),
        "__compat_layer": "GDIDPISCALING DPIUNAWARE",
        "ELECTRON_RUN_AS_NODE": "1",
        "NODE_OPTIONS": "--max-old-space-size=4096",
        "KEEP_ME": "yes",
    }

    process_env.sanitize_startup_environment(
        win_env, logger=fake_logger, case_insensitive=True
    )

    for key in (
        "VIRTUAL_ENV",
        "UV",
        "UV_PROJECT_ENVIRONMENT",
        "UV_RUN_RECURSION_DEPTH",
        "__compat_layer",
        "__COMPAT_LAYER",
        "ELECTRON_RUN_AS_NODE",
        "NODE_OPTIONS",
    ):
        assert key not in win_env
    assert win_env["PATH"] == other_bin
    assert win_env["KEEP_ME"] == "yes"
    assert any(
        "__COMPAT_LAYER=GDIDPISCALING DPIUNAWARE" in message for message in warnings
    )
    assert any("ELECTRON_RUN_AS_NODE" in message for message in infos)

    # POSIX 区分大小写：只删标准大写键，保留同名小写自定义变量
    posix_env = {
        "UV": "uv",
        "uv": "custom-uv",
        "PATH": os.pathsep.join([venv_bin, other_bin]),
        "path": "/custom/lower/path",
        "VIRTUAL_ENV": venv_dir,
    }
    process_env.sanitize_startup_environment(posix_env, case_insensitive=False)
    assert "UV" not in posix_env
    assert posix_env["uv"] == "custom-uv"
    assert posix_env["path"] == "/custom/lower/path"
    assert posix_env["PATH"] == other_bin

    # 独立 Worker 清理仅移除兼容层与 Electron/Node 泄漏，不触碰 Worker 自身的 VIRTUAL_ENV
    worker_env = {
        "VIRTUAL_ENV": venv_dir,
        "__COMPAT_LAYER": "WIN8RTM",
        "NODE_OPTIONS": "--inspect",
    }
    process_env.sanitize_child_runtime_environment(worker_env, case_insensitive=True)
    assert worker_env == {"VIRTUAL_ENV": venv_dir}


def test_process_env_imports_and_sanitizes_without_stdio_or_logger():
    """模拟 pythonw 无标准流启动：导入 process_env 不得触发日志/进程包初始化。"""
    env = os.environ.copy()
    env["__COMPAT_LAYER"] = "GDIDPISCALING DPIUNAWARE"
    env["NODE_OPTIONS"] = "--inspect"
    code = (
        "import os, sys; "
        "sys.stderr = None; "
        "from app.utils.common.process_env import sanitize_child_runtime_environment; "
        "sanitize_child_runtime_environment(); "
        "assert '__COMPAT_LAYER' not in os.environ; "
        "assert 'NODE_OPTIONS' not in os.environ; "
        "assert 'app.utils.common.log.logger' not in sys.modules; "
        "assert 'app.utils.common.process' not in sys.modules; "
        "print('OK')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "OK"


def test_strip_compat_layer_env_handles_inherited_and_explicit_env(monkeypatch):
    monkeypatch.delenv("__COMPAT_LAYER", raising=False)
    assert process_runner.strip_compat_layer_env(None) is None

    monkeypatch.setenv("__COMPAT_LAYER", "GDIDPISCALING DPIUNAWARE")
    monkeypatch.setenv("AUTO_MAS_KEEP_TEST", "1")
    inherited = process_runner.strip_compat_layer_env(None)
    assert inherited is not None
    assert all(key.upper() != "__COMPAT_LAYER" for key in inherited)
    assert inherited["AUTO_MAS_KEEP_TEST"] == "1"

    caller_env = {"__compat_layer": "WIN8RTM", "FOO": "bar"}
    cleaned = process_runner.strip_compat_layer_env(caller_env)
    assert cleaned == {"FOO": "bar"}
    assert "__compat_layer" in caller_env

    clean_env = {"FOO": "bar"}
    assert process_runner.strip_compat_layer_env(clean_env) is clean_env


@pytest.mark.asyncio
async def test_create_subprocess_strips_compat_layer_from_child_env(monkeypatch):
    captured_kwargs: list[dict] = []

    async def fake_exec(*args, **kwargs):
        captured_kwargs.append(kwargs)
        proc = MagicMock()
        proc.pid = 12345
        proc.returncode = None
        return proc

    monkeypatch.setattr(process_runner.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setenv("__COMPAT_LAYER", "GDIDPISCALING DPIUNAWARE")

    await process_runner.create_subprocess("dummy.exe")
    await process_runner.create_subprocess(
        "dummy.exe",
        env={"__compat_layer": "RUNASADMIN", "CUSTOM": "ok"},
    )

    assert len(captured_kwargs) == 2
    inherited_env = captured_kwargs[0]["env"]
    assert inherited_env is not None
    assert all(key.upper() != "__COMPAT_LAYER" for key in inherited_env)
    assert captured_kwargs[1]["env"] == {"CUSTOM": "ok"}


@pytest.mark.skipif(sys.platform != "win32", reason="分身执行器仅在 win32 可用")
@pytest.mark.asyncio
async def test_desktop_child_session_preserves_none_env_across_ipc_and_filters_explicit(
    monkeypatch,
):
    from app.execution_session.child_session import (
        process_runner as child_process_runner,
    )

    sent_payloads: list[dict] = []

    async def fake_launch(desktop, payload, *, stream_limit=None):
        sent_payloads.append(payload)
        return MagicMock()

    monkeypatch.setattr(child_process_runner, "_launch", fake_launch)
    monkeypatch.setenv("__COMPAT_LAYER", "GDIDPISCALING DPIUNAWARE")

    desktop = MagicMock()
    await child_process_runner.launch_desktop_process(
        desktop, argv=["game.exe"], cwd=None, env=None
    )
    await child_process_runner.launch_desktop_process(
        desktop,
        argv=["game.exe"],
        cwd=None,
        env={"__compat_layer": "WIN8RTM", "KEEP": "1"},
    )

    # 控制端有 __COMPAT_LAYER 时，env=None 仍必须以 None 跨 IPC 传递，由分身侧继承分身环境
    assert sent_payloads[0]["env"] is None
    assert sent_payloads[1]["env"] == {"KEEP": "1"}


@pytest.mark.skipif(sys.platform != "win32", reason="分身执行器仅在 win32 可用")
def test_desktop_process_worker_strips_worker_compat_layer_when_env_is_none(
    monkeypatch,
):
    from app.execution_session.child_session import (
        process_worker as child_process_worker,
    )
    from app.utils.windows import process as windows_process

    captured_env: list[object] = []

    class FakeJob:
        creation_flags = 0

        def __init__(self, *, kill_on_close: bool = False) -> None:
            pass

        def assign(self, pid: int, *, suspended: bool, breakaway: bool) -> None:
            pass

        def inherited_handle(self) -> int:
            return 1

        def kill(self) -> None:
            pass

        def close(self) -> None:
            pass

    class FakePopen:
        def __init__(self, *args, **kwargs) -> None:
            captured_env.append(kwargs.get("env"))
            self.pid = 43210
            self.stdin = None
            self.stdout = None
            self.stderr = None

        def poll(self) -> int:
            return 0

        def wait(self) -> int:
            return 0

    monkeypatch.setenv("__COMPAT_LAYER", "GDIDPISCALING DPIUNAWARE")
    monkeypatch.setenv("WORKER_LOCAL_VAR", "from-worker")
    monkeypatch.setattr(windows_process, "WindowsTaskProcessJob", FakeJob)
    monkeypatch.setattr(child_process_worker.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(
        child_process_worker.psutil,
        "Process",
        lambda pid: MagicMock(create_time=lambda: 123.0),
    )
    monkeypatch.setattr(child_process_worker, "send", lambda pipe, payload: None)

    child_process_worker.run_process(
        pipe=object(),
        launch={
            "argv": ["dummy.exe"],
            "cwd": None,
            "env": None,
            "merge": False,
            "retain": False,
            "capture": False,
        },
        stdout=child_process_worker.subprocess.DEVNULL,
        stderr=child_process_worker.subprocess.DEVNULL,
    )

    assert len(captured_env) == 1
    passed_env = captured_env[0]
    assert isinstance(passed_env, dict)
    assert all(key.upper() != "__COMPAT_LAYER" for key in passed_env)
    assert passed_env["WORKER_LOCAL_VAR"] == "from-worker"


@pytest.mark.asyncio
@pytest.mark.parametrize("elevated", [False, True])
async def test_open_process_warns_when_target_has_windows_compat_layers(
    monkeypatch, tmp_path, elevated
):
    warnings: list[str] = []
    monkeypatch.setattr(process_manager.logger, "warning", warnings.append)

    elevated_calls: list[tuple] = []
    normal_calls: list[tuple] = []

    fake_platform = MagicMock()
    fake_platform.supports_elevation = True
    fake_platform.app_compat_layers.return_value = (
        ("HKLM", "~ GDIDPISCALING DPIUNAWARE RUNASADMIN"),
    )
    fake_platform.prepare_elevated.return_value = lambda *args: elevated_calls.append(
        args
    )
    monkeypatch.setattr(
        process_manager.process_platform, "platform_process", fake_platform
    )

    async def fake_create_subprocess(*args, **kwargs):
        normal_calls.append(args)
        proc = MagicMock()
        proc.pid = 23456
        proc.returncode = None
        return proc

    monkeypatch.setattr(process_manager, "create_subprocess", fake_create_subprocess)

    target = tmp_path / "OneDragon-RuntimeLauncher.exe"
    target.write_bytes(b"")
    manager = process_manager.ProcessManager()
    await manager.open_process(target, elevated=elevated)

    fake_platform.app_compat_layers.assert_called_once_with(target)
    compat_warnings = [
        message
        for message in warnings
        if "Windows 兼容层" in message and str(target) in message
    ]
    assert len(compat_warnings) == 1
    assert "HKLM=~ GDIDPISCALING DPIUNAWARE RUNASADMIN" in compat_warnings[0]
    if elevated:
        assert len(elevated_calls) == 1
        assert len(normal_calls) == 0
    else:
        assert len(normal_calls) == 1
        assert len(elevated_calls) == 0


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 注册表仅在 win32 可用")
def test_windows_registry_app_compat_layers_reads_hkcu_and_hklm(monkeypatch, tmp_path):
    import winreg

    from app.utils.windows import registry

    target = tmp_path / "OneDragon-RuntimeLauncher.exe"
    target.write_bytes(b"")
    expected_path = os.path.abspath(str(target))
    expected_subkey = (
        r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\AppCompatFlags\Layers"
    )
    opened: list[tuple[int, int]] = []

    class FakeKey:
        def __init__(self, hive: int) -> None:
            self.hive = hive

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    def fake_open_key(hive, sub_key, reserved=0, access=0):
        assert sub_key == expected_subkey
        assert access == (winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0))
        assert not (access & winreg.KEY_SET_VALUE)
        opened.append((hive, access))
        return FakeKey(hive)

    def fake_query_value_ex(key, value_name):
        assert value_name == expected_path
        if key.hive == winreg.HKEY_CURRENT_USER:
            return ("HIGHDPIAWARE", winreg.REG_SZ)
        if key.hive == winreg.HKEY_LOCAL_MACHINE:
            return ("~ GDIDPISCALING DPIUNAWARE RUNASADMIN", winreg.REG_SZ)
        raise AssertionError(f"unexpected hive: {key.hive}")

    monkeypatch.setattr(winreg, "OpenKey", fake_open_key)
    monkeypatch.setattr(winreg, "QueryValueEx", fake_query_value_ex)

    assert registry.app_compat_layers(target) == (
        ("HKCU", "HIGHDPIAWARE"),
        ("HKLM", "~ GDIDPISCALING DPIUNAWARE RUNASADMIN"),
    )
    assert [hive for hive, _ in opened] == [
        winreg.HKEY_CURRENT_USER,
        winreg.HKEY_LOCAL_MACHINE,
    ]

    # 单侧无权限或缺失不抛错
    def fake_open_denied(hive, sub_key, reserved=0, access=0):
        if hive == winreg.HKEY_LOCAL_MACHINE:
            raise PermissionError("access denied")
        return FakeKey(hive)

    monkeypatch.setattr(winreg, "OpenKey", fake_open_denied)
    assert registry.app_compat_layers(target) == (("HKCU", "HIGHDPIAWARE"),)
