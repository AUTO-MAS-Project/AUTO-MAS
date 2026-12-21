"""验证子执行器启动失败时的任务清理异常隔离，不触及真实 Windows 会话。"""

import os
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.execution_session.types import (
    ExecutionSessionSpec,
    ReadySession,
    WorkerLaunchSpec,
)

_TARGET = ExecutionSessionSpec.resolve("child_session")
_READY = ReadySession(_TARGET, 7, "test-owner", 42)


@pytest.mark.skipif(os.name != "nt", reason="需要 Windows 子执行器模块")
@pytest.mark.asyncio
async def test_spawn_preserves_wait_for_pipe_error_when_delete_task_fails(
    monkeypatch, tmp_path
):
    from app.execution_session.child_session import worker as worker_mod

    events: list[tuple[str, dict]] = []

    class FakeLog:
        def __init__(self, *args, **kwargs):
            pass

        def __call__(self, event, **fields):
            events.append((event, fields))

    class FakeQueueLog:
        def __init__(self, sink):
            self.sink = sink

        def __call__(self, event, **fields):
            self.sink(event, **fields)

    class FakePipe:
        def __init__(self):
            self.closed = False

        def Close(self):
            self.closed = True

    class FakeComError(worker_mod.pywintypes.error):
        pass

    pipe = FakePipe()
    folder = SimpleNamespace(
        DeleteTask=Mock(side_effect=FakeComError(-2147352567, "mock", "com error"))
    )
    monkeypatch.setattr(worker_mod, "DesktopLog", FakeLog)
    monkeypatch.setattr(worker_mod, "QueuedWorkerLog", FakeQueueLog)
    monkeypatch.setattr(
        worker_mod,
        "identity",
        lambda target, session_id: replace(_READY, adopted=False),
    )
    monkeypatch.setattr(worker_mod, "create_executor_pipe", lambda: ("pipe", pipe))
    monkeypatch.setattr(worker_mod, "current_identity", lambda: ("user", "test-owner"))
    monkeypatch.setattr(worker_mod.pythoncom, "CoInitialize", Mock())
    monkeypatch.setattr(worker_mod.pythoncom, "CoUninitialize", Mock())
    monkeypatch.setattr(
        worker_mod, "run_executor", lambda *args, **kwargs: (folder, "task-name")
    )
    monkeypatch.setattr(
        worker_mod.win32pipe,
        "ConnectNamedPipe",
        Mock(side_effect=TimeoutError("pipe timeout")),
    )

    spec = WorkerLaunchSpec(
        python=tmp_path / "python.exe",
        source_root=tmp_path,
        work_path=tmp_path,
        data_path=tmp_path,
        cwd=tmp_path,
    )
    with pytest.raises(TimeoutError, match="pipe timeout"):
        await worker_mod.spawn(_READY, spec)

    assert pipe.closed
    folder.DeleteTask.assert_called_once_with("task-name", 0)
    by_event = {name: fields for name, fields in events}
    assert by_event["scheduler_cleanup_failed"]["stage"] == "scheduler_cleanup"
    assert by_event["scheduler_cleanup_failed"]["launchStage"] == "wait_for_pipe"
    assert by_event["scheduler_cleanup_failed"]["error"] == "FakeComError"
    assert by_event["worker_launch_failed"]["stage"] == "wait_for_pipe"
    assert by_event["worker_launch_failed"]["error"] == "TimeoutError"


@pytest.mark.skipif(os.name != "nt", reason="需要 Windows 子执行器模块")
@pytest.mark.asyncio
async def test_spawn_reports_scheduler_cleanup_stage_when_delete_task_fails_after_verify(
    monkeypatch, tmp_path
):
    from app.execution_session.child_session import worker as worker_mod

    events: list[tuple[str, dict]] = []

    class FakeLog:
        def __init__(self, *args, **kwargs):
            pass

        def __call__(self, event, **fields):
            events.append((event, fields))

    class FakeQueueLog:
        def __init__(self, sink):
            self.sink = sink

        def __call__(self, event, **fields):
            self.sink(event, **fields)

    class FakePipe:
        def __init__(self):
            self.closed = False

        def Close(self):
            self.closed = True

    class FakeComError(worker_mod.pywintypes.error):
        pass

    pipe = FakePipe()
    cleanup_error = FakeComError(-2147352567, "mock", "com error")
    folder = SimpleNamespace(DeleteTask=Mock(side_effect=cleanup_error))
    monkeypatch.setattr(worker_mod, "DesktopLog", FakeLog)
    monkeypatch.setattr(worker_mod, "QueuedWorkerLog", FakeQueueLog)
    monkeypatch.setattr(
        worker_mod,
        "identity",
        lambda target, session_id: replace(_READY, adopted=False),
    )
    monkeypatch.setattr(worker_mod, "create_executor_pipe", lambda: ("pipe", pipe))
    monkeypatch.setattr(worker_mod, "current_identity", lambda: ("user", "test-owner"))
    monkeypatch.setattr(worker_mod.pythoncom, "CoInitialize", Mock())
    monkeypatch.setattr(worker_mod.pythoncom, "CoUninitialize", Mock())
    monkeypatch.setattr(
        worker_mod, "run_executor", lambda *args, **kwargs: (folder, "task-name")
    )
    monkeypatch.setattr(worker_mod.win32pipe, "ConnectNamedPipe", Mock())
    monkeypatch.setattr(worker_mod, "client_pid", lambda pipe, session_id: 1234)

    spec = WorkerLaunchSpec(
        python=tmp_path / "python.exe",
        source_root=tmp_path,
        work_path=tmp_path,
        data_path=tmp_path,
        cwd=tmp_path,
    )
    with pytest.raises(FakeComError):
        await worker_mod.spawn(_READY, spec)

    assert pipe.closed
    by_event = {name: fields for name, fields in events}
    assert by_event["scheduler_cleanup_failed"]["stage"] == "scheduler_cleanup"
    assert by_event["scheduler_cleanup_failed"]["launchStage"] is None
    assert by_event["worker_launch_failed"]["stage"] == "scheduler_cleanup"
    assert by_event["worker_launch_failed"]["error"] == "FakeComError"
