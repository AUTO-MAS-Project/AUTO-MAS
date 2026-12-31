"""验证子执行器启动失败时的任务清理异常隔离，不触及真实 Windows 会话。"""

import os
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.execution_session.errors import SessionCleanupUnconfirmed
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
    remove = Mock(side_effect=FakeComError(-2147352567, "mock", "com error"))
    monkeypatch.setattr(worker_mod, "DesktopLog", FakeLog)
    monkeypatch.setattr(worker_mod, "QueuedWorkerLog", FakeQueueLog)
    monkeypatch.setattr(
        worker_mod,
        "identity",
        lambda target, session_id: replace(_READY, adopted=False),
    )
    monkeypatch.setattr(worker_mod, "create_executor_pipe", lambda: ("pipe", pipe))
    monkeypatch.setattr(worker_mod, "current_identity", lambda: ("user", "test-owner"))
    receipt = SimpleNamespace(name="task-name", rollback=remove)
    monkeypatch.setattr(worker_mod, "remove_registration", remove)
    monkeypatch.setattr(worker_mod, "run_executor", lambda *args, **kwargs: receipt)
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
    with pytest.raises(SessionCleanupUnconfirmed) as exc:
        await worker_mod.spawn(_READY, spec)
    assert isinstance(exc.value.__cause__, TimeoutError)

    assert pipe.closed
    remove.assert_called_once_with()
    by_event = {name: fields for name, fields in events}
    assert by_event["scheduler_cleanup_failed"]["stage"] == "scheduler_cleanup"
    assert by_event["scheduler_cleanup_failed"]["launchStage"] == "wait_for_pipe"
    assert by_event["scheduler_cleanup_failed"]["error"] == "FakeComError"
    assert by_event["worker_launch_failed"]["stage"] == "scheduler_cleanup"
    assert by_event["worker_launch_failed"]["error"] == "SessionCleanupUnconfirmed"


@pytest.mark.skipif(os.name != "nt", reason="需要 Windows 子执行器模块")
@pytest.mark.asyncio
@pytest.mark.parametrize("local,cancel", [(False, False), (True, False), (True, True)])
async def test_spawn_reports_scheduler_cleanup_stage_when_delete_task_fails_after_verify(
    monkeypatch, tmp_path, local, cancel
):
    import asyncio

    from app.execution_session import windows_session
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
    remove = Mock(side_effect=cleanup_error)
    monkeypatch.setattr(worker_mod, "DesktopLog", FakeLog)
    monkeypatch.setattr(worker_mod, "QueuedWorkerLog", FakeQueueLog)
    monkeypatch.setattr(
        worker_mod,
        "identity",
        lambda target, session_id: replace(_READY, adopted=False),
    )
    monkeypatch.setattr(worker_mod, "create_executor_pipe", lambda: ("pipe", pipe))
    monkeypatch.setattr(worker_mod, "current_identity", lambda: ("user", "test-owner"))
    receipt = SimpleNamespace(name="task-name", rollback=remove)
    monkeypatch.setattr(worker_mod, "remove_registration", remove)
    monkeypatch.setattr(worker_mod, "run_executor", lambda *args, **kwargs: receipt)
    monkeypatch.setattr(worker_mod.win32pipe, "ConnectNamedPipe", Mock())
    monkeypatch.setattr(worker_mod, "client_pid", lambda pipe, session_id: 1234)

    spec = WorkerLaunchSpec(
        python=tmp_path / "python.exe",
        source_root=tmp_path,
        work_path=tmp_path,
        data_path=tmp_path,
        cwd=tmp_path,
    )
    if local:
        # Local workers already own a Job before the registration is removed.
        monkeypatch.setattr(windows_session, "verify_local_login", Mock())
        monkeypatch.setattr(
            worker_mod, "create_executor_pipe", lambda sid: ("pipe", pipe)
        )
        monkeypatch.setattr(worker_mod, "client_pid", lambda *args: 1234)

    async def wait():
        if cancel:
            # 删除注册已失败，停止 Job 时的第二个取消请求不能掩盖隔离信号。
            task.cancel()
            await asyncio.sleep(0)
        elif local:
            raise TimeoutError

    worker = SimpleNamespace(
        terminate=AsyncMock(), wait=AsyncMock(side_effect=wait), _close_handles=Mock()
    )
    monkeypatch.setattr(worker_mod, "Worker", Mock(return_value=worker))
    task = asyncio.create_task(
        worker_mod.spawn(_READY, spec, local_worker_sid="test-owner" if local else None)
    )
    with pytest.raises(SessionCleanupUnconfirmed):
        await task
    worker.terminate.assert_awaited_once()
    worker.wait.assert_awaited_once()
    worker._close_handles.assert_called_once_with()
    remove.assert_called_once_with("task-name")

    assert pipe.closed
    by_event = {name: fields for name, fields in events}
    assert by_event["scheduler_cleanup_failed"]["stage"] == "scheduler_cleanup"
    assert by_event["scheduler_cleanup_failed"]["launchStage"] is None
    assert by_event["worker_launch_failed"]["stage"] == "scheduler_cleanup"
    assert by_event["worker_launch_failed"]["error"] == "SessionCleanupUnconfirmed"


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
        def RegisterTaskDefinition(self, name, *args):
            self.registered = name
            return FakeRegistration()

    folder = FakeFolder()
    remove = Mock(side_effect=FakeCleanupError("delete failed"))
    monkeypatch.setattr(launcher_mod, "remove_registration", remove)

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

    monkeypatch.setattr(
        launcher_mod.RunningInstance, "inspect", lambda *args, **kwargs: 3
    )
    with pytest.raises(SessionCleanupUnconfirmed) as exc:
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

    assert isinstance(exc.value.__cause__, FakeRunError)
    remove.assert_called_once_with(folder.registered)
    by_event = {name: fields for name, fields in events}
    assert by_event["scheduled_task_registered"] == {}
    assert by_event["scheduler_cleanup_failed"]["stage"] == "scheduler_cleanup"
    assert by_event["scheduler_cleanup_failed"]["launchStage"] == "task_scheduler"
    assert by_event["scheduler_cleanup_failed"]["error"] == "SessionCleanupUnconfirmed"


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
            return SimpleNamespace(
                State=4, InstanceGuid="{b7abcb4e-f29b-4776-9160-aa0e39cb995d}"
            )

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


@pytest.mark.skipif(os.name != "nt", reason="需要 Windows 桌面动作执行器")
@pytest.mark.asyncio
async def test_desktop_action_pipe_failure_cleans_exact_registration(
    monkeypatch, tmp_path
):
    from app.execution_session.child_session import process_runner as runner

    desktop = SimpleNamespace(root=tmp_path, source=tmp_path, session_id=7)
    pipe = Mock()
    log = Mock()
    log.context = {}
    rollback = Mock(side_effect=OSError("cleanup unavailable"))
    receipt = SimpleNamespace(name="task-id", rollback=rollback)
    monkeypatch.setattr(runner, "DesktopLog", Mock(return_value=log))
    monkeypatch.setattr(runner, "create_executor_pipe", lambda: ("pipe", pipe))
    monkeypatch.setattr(runner, "current_identity", lambda: ("user", "sid"))
    monkeypatch.setattr(runner, "run_executor", Mock(return_value=receipt))
    monkeypatch.setattr(
        runner.win32pipe, "ConnectNamedPipe", Mock(side_effect=TimeoutError("pipe"))
    )
    with pytest.raises(SessionCleanupUnconfirmed) as exc:
        await runner._launch(desktop, {"action": "test"})
    assert isinstance(exc.value.__cause__, TimeoutError)
    rollback.assert_called_once_with()
    pipe.Close.assert_called_once()
    assert any(
        call.args[0] == "scheduler_cleanup_failed" for call in log.call_args_list
    )


@pytest.mark.skipif(os.name != "nt", reason="需要 Windows 计划任务接口")
def test_local_worker_stop_uses_only_this_run_guid(monkeypatch):
    import win32com.client

    from app.execution_session.child_session.launcher import RunningInstance

    wrong = Mock(InstanceGuid="other", State=4)
    right = Mock(InstanceGuid="right", State=4)
    items = [wrong, right]
    collection = SimpleNamespace(Count=2, Item=lambda i: items[i - 1])
    task = Mock(State=4)
    task.GetInstances.return_value = collection
    service = Mock()
    service.GetFolder.return_value.GetTask.return_value = task
    monkeypatch.setattr(win32com.client, "Dispatch", Mock(return_value=service))
    instance = RunningInstance("this-task", "Right")
    assert instance.inspect() == 4
    instance.inspect(stop=True)
    right.Stop.assert_called_once()
    wrong.Stop.assert_not_called()
    collection.Count = 1
    assert instance.inspect() is None
    assert instance.inspect(stop=True) is None
    wrong.Stop.assert_not_called()
    collection.Count = 0
    task.State = 0
    assert instance.inspect() is None
    task.State = 3
    assert instance.inspect() == 3


@pytest.mark.skipif(os.name != "nt", reason="需要 Windows COM 依赖")
@pytest.mark.parametrize("hr,paired", [(0, True), (1, True), (0x80010106, False)])
def test_failed_com_scope_releases_frame_proxies_before_uninitialize(
    monkeypatch, hr, paired
):
    import weakref

    from app.execution_session.child_session import launcher

    class Proxy:
        pass

    ref = None
    events = []

    def done():
        events.append(ref() is None)

    monkeypatch.setattr(launcher.C, "WinDLL", lambda *a, **kw: object())
    monkeypatch.setattr(
        launcher,
        "bind",
        lambda _, name, *args: done if name == "CoUninitialize" else lambda *_: hr,
    )

    @launcher._com_scope()
    def fail():
        nonlocal ref
        proxy = Proxy()
        ref = weakref.ref(proxy)
        raise OSError("test")

    with pytest.raises(OSError):
        fail()
    assert events == ([True] if paired else [])
    assert ref() is None


@pytest.mark.skipif(os.name != "nt", reason="需要 Windows 桌面执行器模块")
@pytest.mark.asyncio
async def test_cancelling_failed_launch_joins_helper_before_close(
    monkeypatch, tmp_path
):
    import asyncio
    import threading

    from app.execution_session.child_session import process_runner as runner
    from app.execution_session.child_session import worker as worker_mod

    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = threading.Event()
    events = []
    receipt = SimpleNamespace(
        name="task-id", rollback=lambda: events.append("rollback")
    )
    handle = Mock()
    handle.Close.side_effect = lambda: events.append("close")

    def finish(worker, root):
        assert worker is handle
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(5)
        events.append("done")

    log = Mock()
    log.context = {}
    monkeypatch.setattr(runner, "DesktopLog", Mock(return_value=log))
    monkeypatch.setattr(runner, "create_executor_pipe", lambda: ("pipe", Mock()))
    monkeypatch.setattr(runner, "current_identity", lambda: ("user", "sid"))
    monkeypatch.setattr(runner, "run_executor", Mock(return_value=receipt))
    monkeypatch.setattr(runner.win32pipe, "ConnectNamedPipe", Mock())
    monkeypatch.setattr(runner, "client_pid", Mock(return_value=701))
    monkeypatch.setattr(runner.win32api, "OpenProcess", Mock(return_value=handle))
    monkeypatch.setattr(worker_mod, "_launcher_stub_pid", Mock(return_value=None))
    monkeypatch.setattr(runner, "_write", AsyncMock(side_effect=OSError("pipe lost")))
    monkeypatch.setattr(runner, "_finish_worker", finish)
    desktop = SimpleNamespace(root=tmp_path, source=tmp_path, session_id=7)
    task = asyncio.create_task(runner._launch(desktop, {"action": "test"}))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        assert not events
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert events == ["done", "rollback", "close"]


@pytest.mark.skipif(os.name != "nt", reason="需要 Windows 桌面执行器模块")
@pytest.mark.asyncio
@pytest.mark.parametrize("fail_rollback", [False, True])
async def test_cancellation_during_registration_reaps_only_its_own_launch(
    monkeypatch, tmp_path, fail_rollback
):
    import asyncio
    import threading

    from app.execution_session.child_session import process_runner as runner

    loop = asyncio.get_running_loop()
    owner = threading.get_ident()
    entered = asyncio.Event()
    release = threading.Event()
    events = []

    def rollback():
        events.append("rollback")
        if fail_rollback:
            raise SessionCleanupUnconfirmed("unverified")

    def launch(*args, **kwargs):
        if threading.get_ident() == owner:
            raise AssertionError("scheduler blocked event loop")
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(5)
        events.append("registered")
        return SimpleNamespace(name="task-id", rollback=rollback)

    pipe = Mock()
    pipe.Close.side_effect = lambda: events.append("close")
    monkeypatch.setattr(runner, "DesktopLog", Mock())
    monkeypatch.setattr(runner, "create_executor_pipe", lambda: ("pipe", pipe))
    monkeypatch.setattr(runner, "current_identity", lambda: ("user", "sid"))
    monkeypatch.setattr(runner, "run_executor", launch)
    desktop = SimpleNamespace(root=tmp_path, source=tmp_path, session_id=7)
    task = asyncio.create_task(runner._launch(desktop, {"action": "test"}))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        for _ in range(2):
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
        assert not events
    finally:
        release.set()
        with pytest.raises(
            SessionCleanupUnconfirmed if fail_rollback else asyncio.CancelledError
        ):
            await task
    assert events == ["registered", "rollback", "close"]


@pytest.mark.skipif(os.name != "nt", reason="需要 Windows 计划任务接口")
@pytest.mark.asyncio
async def test_concurrent_executor_cancellation_does_not_stop_other_registration():
    import asyncio
    import threading

    from app.execution_session.child_session.launcher import schedule_executor

    first = Mock()
    other = Mock()
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = threading.Event()

    def start():
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(5)
        return first

    pending = asyncio.create_task(schedule_executor(start))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        pending.cancel()
        assert await asyncio.wait_for(schedule_executor(lambda: other), 3) is other
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await pending
    first.rollback.assert_called_once_with()
    other.rollback.assert_not_called()
