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


@pytest.mark.skipif(os.name != "nt", reason="需要 Windows 子执行器模块")
def test_run_executor_preserves_launch_error_when_delete_task_fails(
    monkeypatch, tmp_path
):
    import sys

    from app.execution_session.child_session import launcher as launcher_mod

    events: list[tuple[str, dict]] = []

    class FakeRunError(RuntimeError):
        pass

    class FakeCleanupError(RuntimeError):
        pass

    class FakeAction:
        Path = ""
        WorkingDirectory = ""
        Arguments = ""

    class FakeActions:
        def Create(self, kind):
            return FakeAction()

    class FakeTask:
        RegistrationInfo = SimpleNamespace(Description="")
        Settings = SimpleNamespace(
            Hidden=False,
            AllowDemandStart=False,
            DisallowStartIfOnBatteries=False,
            StopIfGoingOnBatteries=False,
            ExecutionTimeLimit="",
            MultipleInstances=0,
        )
        Principal = SimpleNamespace(UserId="", LogonType=0, RunLevel=0)
        Actions = FakeActions()

    class FakeRegistration:
        def RunEx(self, *args):
            raise FakeRunError("run_ex failed")

    class FakeFolder:
        def __init__(self):
            self.deleted = []

        def RegisterTaskDefinition(self, *args):
            return FakeRegistration()

        def DeleteTask(self, name, flags):
            self.deleted.append((name, flags))
            raise FakeCleanupError("delete failed")

    folder = FakeFolder()

    class FakeService:
        def Connect(self):
            pass

        def GetFolder(self, path):
            return folder

        def NewTask(self, flags):
            return FakeTask()

    fake_pythoncom = SimpleNamespace(Empty=None)
    fake_win32com_client = SimpleNamespace(Dispatch=lambda prog_id: FakeService())
    monkeypatch.setitem(sys.modules, "pythoncom", fake_pythoncom)
    monkeypatch.setitem(
        sys.modules, "win32com", SimpleNamespace(client=fake_win32com_client)
    )
    monkeypatch.setitem(sys.modules, "win32com.client", fake_win32com_client)
    monkeypatch.setattr(launcher_mod, "process_session", lambda pid: 1)
    monkeypatch.setattr(launcher_mod, "child_session", lambda: 7)
    monkeypatch.setattr(launcher_mod, "session_state", lambda session_id: 0)
    monkeypatch.setattr(
        "app.execution_session.child_session.credentials.current_identity",
        lambda: ("user", "test-owner"),
    )
    monkeypatch.setattr(launcher_mod, "IS_ELEVATED", False, raising=False)

    with pytest.raises(FakeRunError, match="run_ex failed"):
        launcher_mod.run_executor(
            7,
            source=tmp_path,
            root=tmp_path,
            account="user",
            pipe_name=r"\\.\pipe\test",
            worker_module="app.execution_session.worker_entry",
            log=lambda event, **fields: events.append((event, fields)),
            correlation="corr-1",
        )

    assert len(folder.deleted) == 1
    assert folder.deleted[0][1] == 0
    by_event = {name: fields for name, fields in events}
    assert by_event["scheduled_task_registered"] == {}
    assert by_event["scheduler_cleanup_failed"]["stage"] == "scheduler_cleanup"
    assert by_event["scheduler_cleanup_failed"]["launchStage"] == "task_scheduler"
    assert by_event["scheduler_cleanup_failed"]["error"] == "FakeCleanupError"


@pytest.mark.skipif(os.name != "nt", reason="需要 Windows 启动器模块")
@pytest.mark.parametrize("is_admin,expected_run_level", [(True, 1), (False, 0)])
def test_run_executor_local_session_uses_admin_run_level_when_account_is_admin(
    monkeypatch, tmp_path, is_admin, expected_run_level
):
    import sys

    from app.execution_session import windows_session
    from app.execution_session.child_session import launcher as launcher_mod

    captured_tasks = []

    class FakeAction:
        Path = ""
        WorkingDirectory = ""
        Arguments = ""

    class FakeActions:
        def Create(self, kind):
            return FakeAction()

    class FakeTask:
        def __init__(self):
            self.RegistrationInfo = SimpleNamespace(Description="")
            self.Settings = SimpleNamespace(
                Hidden=False,
                AllowDemandStart=False,
                DisallowStartIfOnBatteries=False,
                StopIfGoingOnBatteries=False,
                ExecutionTimeLimit="",
                MultipleInstances=0,
            )
            self.Principal = SimpleNamespace(UserId="", LogonType=0, RunLevel=0)
            self.Actions = FakeActions()
            captured_tasks.append(self)

    class FakeRegistration:
        def RunEx(self, *args):
            return SimpleNamespace(State=4)

    class FakeFolder:
        def RegisterTaskDefinition(self, *args):
            return FakeRegistration()

    class FakeService:
        def Connect(self):
            pass

        def GetFolder(self, path):
            return FakeFolder()

        def NewTask(self, flags):
            return FakeTask()

    fake_pythoncom = SimpleNamespace(Empty=None)
    fake_win32com_client = SimpleNamespace(Dispatch=lambda prog_id: FakeService())
    monkeypatch.setitem(sys.modules, "pythoncom", fake_pythoncom)
    monkeypatch.setitem(
        sys.modules, "win32com", SimpleNamespace(client=fake_win32com_client)
    )
    monkeypatch.setitem(sys.modules, "win32com.client", fake_win32com_client)
    monkeypatch.setattr("app.utils.windows.host.IS_ELEVATED", True)
    monkeypatch.setattr(windows_session, "verify_local_login", lambda *args: None)
    monkeypatch.setattr(launcher_mod, "_is_local_admin_sid", lambda sid: is_admin)

    local_ready = ReadySession(
        ExecutionSessionSpec.resolve("local_user:user3"),
        9,
        "S-1-5-21-1-2-3-1010",
        9001,
    )
    launcher_mod.run_executor(
        9,
        source=tmp_path,
        root=tmp_path,
        account="S-1-5-21-1-2-3-1010",
        pipe_name=r"\\.\pipe\test",
        worker_module="app.execution_session.worker_entry",
        log=lambda event, **fields: None,
        local_session=local_ready,
    )
    assert len(captured_tasks) == 1
    assert captured_tasks[0].Principal.RunLevel == expected_run_level
