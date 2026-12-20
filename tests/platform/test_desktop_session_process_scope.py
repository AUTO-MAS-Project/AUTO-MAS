"""主后端通过桌面分身控制入口登记进程管理范围。"""

import asyncio
import os
import subprocess
import sys
from unittest.mock import AsyncMock, Mock

import psutil
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.desktop_session import install_control
from app.core import local_control_auth
from app.utils.common.process import operations, session


@pytest.mark.skipif(os.name != "nt", reason="桌面分身仅在 Windows 使用 WTS")
def test_parent_scope_protects_child_after_preview_disconnect(monkeypatch):

    monkeypatch.setattr(
        session, "process_session", lambda pid: 1 if pid == os.getpid() else 7
    )
    monkeypatch.setattr(local_control_auth, "_control_token", "test-control-token")

    app = FastAPI()
    install_control(app)
    path = "/internal/desktop-session/process-scope"
    assert path not in app.openapi()["paths"]
    headers = {local_control_auth.CONTROL_HEADER: "test-control-token"}
    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        assert not session.process_in_scope(100)
        assert (
            client.post(path, headers=headers, json={"sessionId": 7}).status_code == 404
        )
        assert (
            client.post("/internal/execution-session/temporary", json={}).status_code
            == 403
        )
        assert not session.process_in_scope(100)
        assert session.process_in_scope(os.getpid())


@pytest.mark.skipif(os.name != "nt", reason="桌面分身仅在 Windows 使用 WTS")
def test_process_operations_filter_and_recheck_scope(monkeypatch):

    process = Mock(pid=100)
    process.as_dict.return_value = {"pid": process.pid}
    monkeypatch.setattr(
        operations.psutil, "process_iter", lambda attrs=None: iter([process])
    )
    monkeypatch.setattr(session, "process_session", lambda pid: 7)
    assert list(operations.iter_processes(["pid"])) == [process]
    assert list(operations.iter_scoped_process_info(["pid"])) == [
        (process, {"pid": process.pid})
    ]

    monkeypatch.setattr(session, "restricted_session", lambda: 1)
    assert not operations.terminate_process(process, force=True)
    process.kill.assert_not_called()


@pytest.mark.skipif(os.name != "nt", reason="桌面分身仅在 Windows 使用 WTS")
def test_managed_process_separates_exited_from_out_of_scope(monkeypatch):

    monkeypatch.setattr(session, "process_session", lambda pid: 2)

    exited = Mock()
    exited.create_time.side_effect = psutil.NoSuchProcess(100)
    monkeypatch.setattr(operations.psutil, "Process", lambda pid: exited)
    # 自己退出：调用方按「无事可做」处理。
    assert operations.managed_process(100) is None

    alive = Mock(pid=100)
    alive.create_time.return_value = 20
    alive.is_running.return_value = True
    monkeypatch.setattr(operations.psutil, "Process", lambda pid: alive)
    monkeypatch.setattr(session, "restricted_session", lambda: 1)
    # 仍在运行但不归本会话管：不能当成已结束。
    with pytest.raises(ProcessLookupError):
        operations.managed_process(100)

    # PID 在另一会话被复用，旧快照对应的进程已退出。
    assert operations.managed_process(100, expected_create_time=10) is None

    # 打开进程后自然退出，WTS 已无法查询该 PID。
    def session_after_exit(pid):
        raise OSError(87, "进程已退出")

    monkeypatch.setattr(session, "process_session", session_after_exit)
    alive.is_running.return_value = False
    assert operations.managed_process(100, expected_create_time=20) is None


@pytest.mark.skipif(os.name != "nt", reason="需要 Windows 分身进程执行器")
@pytest.mark.asyncio
async def test_desktop_process_delivers_launcher_progress_before_completion(
    monkeypatch,
):
    import asyncio
    from threading import get_ident
    from unittest.mock import AsyncMock

    from app.execution_session.child_session import process_runner

    monkeypatch.setattr(
        process_runner,
        "_read",
        AsyncMock(side_effect=[{"log": "launcher progress"}, {"returnCode": 0}]),
    )
    monkeypatch.setattr(process_runner, "_wait_worker", lambda worker: None)
    loop = asyncio.get_running_loop()
    loop_thread = get_ident()
    reported = []

    async def report(line):
        reported.append(line)

    def on_log(line):
        assert get_ident() != loop_thread
        asyncio.run_coroutine_threadsafe(report(line), loop).result(timeout=5)

    process = process_runner.DesktopProcess(42, Mock(), Mock(), on_log)
    assert await process.wait() == (0, b"", b"")
    assert reported == ["launcher progress"]


@pytest.mark.skipif(os.name != "nt", reason="需要 Windows 分身进程执行器")
@pytest.mark.parametrize("exit_confirmed", [True, False])
@pytest.mark.asyncio
async def test_desktop_clear_after_control_pipe_break(monkeypatch, exit_confirmed):
    from pywintypes import error as Win32Error

    from app.execution_session.child_session import process_runner

    worker = Mock()
    monkeypatch.setattr(
        process_runner,
        "_read",
        AsyncMock(side_effect=Win32Error(109, "PeekNamedPipe", "管道已结束")),
    )
    finish = Mock(side_effect=None if exit_confirmed else TimeoutError("执行器未退出"))
    monkeypatch.setattr(process_runner, "_finish_worker", finish)
    process = process_runner.DesktopProcess(42, Mock(), worker)
    # 原始执行结果必须保持失败，只有清理操作能接受已确认的退出。
    with pytest.raises(Win32Error if exit_confirmed else TimeoutError):
        await process.wait()
    if not exit_confirmed:
        with pytest.raises(TimeoutError, match="执行器未退出"):
            await process.release()
        worker.Close.assert_not_called()
        finish.side_effect = None
    await process.release()
    worker.Close.assert_called_once()


@pytest.mark.skipif(os.name != "nt", reason="需要 Windows 分身进程执行器")
@pytest.mark.parametrize(
    "observe_failure,reap_timeout",
    [(False, True), (True, False), (True, True)],
)
@pytest.mark.asyncio
async def test_desktop_cleanup_retries_after_reap_timeout(
    monkeypatch, tmp_path, observe_failure, reap_timeout
):
    from app.execution_session.child_session import process_runner

    worker = Mock()
    root_handle = Mock()
    monkeypatch.setattr(
        process_runner,
        "_read",
        AsyncMock(
            side_effect=[{"restart": True}] if observe_failure else [{"returnCode": 0}]
        ),
    )
    finish = Mock(
        side_effect=TimeoutError("分身进程执行器未退出") if reap_timeout else None
    )
    monkeypatch.setattr(process_runner, "_finish_worker", finish)
    process = process_runner.DesktopProcess(
        42,
        Mock(),
        worker,
        on_restart=(
            AsyncMock(side_effect=RuntimeError("重启回调失败"))
            if observe_failure
            else None
        ),
        root_handle=root_handle,
    )

    if reap_timeout:
        with pytest.raises(TimeoutError, match="分身进程执行器未退出"):
            await process.wait()
        worker.Close.assert_not_called()
        root_handle.Close.assert_not_called()

        # 进程仍未退出时，再次清理继续失败并保留句柄等待重试。
        with pytest.raises(TimeoutError, match="分身进程执行器未退出"):
            await process.release()
        worker.Close.assert_not_called()
        root_handle.Close.assert_not_called()

        # 进程退出后再次清理应核对句柄并只释放一次。
        finish.side_effect = None
    else:
        with pytest.raises(RuntimeError, match="重启回调失败"):
            await process.wait()

    await process.stop()
    worker.Close.assert_called_once()
    root_handle.Close.assert_called_once()

    # 结果等待接口保留原执行结果，不影响管理器释放旧记录并启动下一轮。
    if observe_failure:
        with pytest.raises(RuntimeError, match="重启回调失败"):
            await process.wait()
        with pytest.raises(RuntimeError, match="重启回调失败"):
            _ = process.running
    else:
        assert await process.wait() == (0, b"", b"")
        assert not process.running


@pytest.mark.skipif(os.name != "nt", reason="需要 Windows 分身进程执行器")
@pytest.mark.asyncio
async def test_desktop_process_wait_preserves_cancellation_on_same_tick_completion(
    monkeypatch,
):
    from app.execution_session.child_session import process_runner

    release_read = asyncio.Event()

    async def delayed_read(_pipe):
        await release_read.wait()
        return {"returnCode": 0}

    async def inline_to_thread(func, *args, **kwargs):
        return func(*args, **kwargs)

    monkeypatch.setattr(process_runner, "_read", delayed_read)
    monkeypatch.setattr(process_runner, "_finish_worker", lambda *_: None)
    monkeypatch.setattr(process_runner.asyncio, "to_thread", inline_to_thread)

    worker = Mock()
    process = process_runner.DesktopProcess(42, Mock(), worker)
    waiter = asyncio.create_task(process.wait())
    await asyncio.sleep(0)
    assert not waiter.done()

    # 在后台完成收尾的同一轮事件循环内取消等待端，确认取消不会被退出码抵消。
    worker.Close.side_effect = waiter.cancel
    release_read.set()

    with pytest.raises(asyncio.CancelledError):
        await waiter
    assert await process.wait() == (0, b"", b"")
    worker.Close.assert_called_once()


@pytest.mark.skipif(os.name != "nt", reason="需要 Windows 分身进程执行器")
@pytest.mark.asyncio
async def test_pipe_break_does_not_prove_detached_game_exited(monkeypatch):
    from pywintypes import error as Win32Error

    from app.execution_session.child_session import process_runner

    monkeypatch.setattr(
        process_runner,
        "_read",
        AsyncMock(side_effect=Win32Error(109, "PeekNamedPipe", "管道已结束")),
    )
    monkeypatch.setattr(process_runner, "_wait_worker", lambda worker: None)
    worker = Mock()
    process = process_runner.DesktopProcess(42, Mock(), worker, owned=False)
    with pytest.raises(Win32Error):
        await process.wait()
    with pytest.raises(RuntimeError, match="无法确认受管进程退出"):
        await process.stop()
    worker.Close.assert_not_called()
    # 显式放弃跟踪允许游戏继续运行。
    await process.release()
    worker.Close.assert_called_once()


@pytest.mark.skipif(os.name != "nt", reason="需要 Windows 分身进程执行器")
@pytest.mark.asyncio
async def test_stop_after_timeout_observes_already_closed_worker(monkeypatch):
    from app.execution_session.child_session import process_runner

    monkeypatch.setattr(
        process_runner, "_read", AsyncMock(return_value={"returnCode": 0})
    )
    monkeypatch.setattr(process_runner, "_wait_worker", lambda _: None)
    monkeypatch.setattr(process_runner, "_write", AsyncMock())
    terminate = Mock(side_effect=AssertionError("执行器句柄已经关闭"))
    monkeypatch.setattr(process_runner, "_terminate_if_running", terminate)
    worker = Mock()
    process = process_runner.DesktopProcess(42, Mock(), worker)

    async def timeout_after_completion(tasks, *, timeout):
        await process.wait()
        return set(), tasks

    monkeypatch.setattr(process_runner.asyncio, "wait", timeout_after_completion)
    await process.stop()
    worker.Close.assert_called_once()
    terminate.assert_not_called()


@pytest.mark.skipif(os.name != "nt", reason="需要 Windows Job Object")
@pytest.mark.asyncio
async def test_broken_pipe_retains_job_until_stop_retry_confirms_exit(monkeypatch):
    import win32api
    import win32con
    from pywintypes import error as Win32Error

    from app.execution_session.child_session import process_runner
    from app.utils.windows import process as native_process

    monkeypatch.setattr(
        process_runner,
        "_read",
        AsyncMock(side_effect=Win32Error(109, "PeekNamedPipe", "管道已结束")),
    )
    job = native_process.WindowsTaskProcessJob()
    stop_job = process_runner._stop_job
    with (
        subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            creationflags=job.creation_flags,
        ) as game,
        subprocess.Popen([sys.executable, "-c", "pass"]) as worker,
    ):
        try:
            job.assign(game.pid, suspended=True, breakaway=False)
            retained = win32api.DuplicateHandle(
                win32api.GetCurrentProcess(),
                job.inherited_handle(),
                win32api.GetCurrentProcess(),
                0,
                False,
                win32con.DUPLICATE_SAME_ACCESS,
            )
            process = process_runner.DesktopProcess(
                game.pid,
                Mock(),
                win32api.OpenProcess(
                    win32con.SYNCHRONIZE | win32con.PROCESS_TERMINATE, False, worker.pid
                ),
                owned=False,
                job_handle=retained,
            )
            with pytest.raises(Win32Error):
                await process.wait()
            monkeypatch.setattr(
                process_runner,
                "_stop_job",
                Mock(side_effect=TimeoutError("受管进程仍在运行")),
            )
            with pytest.raises(TimeoutError, match="受管进程仍在运行"):
                await process.stop()
            assert game.poll() is None
            monkeypatch.setattr(process_runner, "_stop_job", stop_job)
            await process.stop()
            assert game.wait(timeout=5) is not None
        finally:
            if game.poll() is None:
                game.kill()
                game.wait(timeout=5)
            await process.release()
            job.close()


@pytest.mark.skipif(os.name != "nt", reason="需要 Windows Job Object")
@pytest.mark.parametrize(
    "owned,command,breakaway",
    [
        (True, "stop", False),
        (False, "stop", False),
        (False, "release", False),
        (True, "stop", True),
    ],
)
def test_desktop_job_keeps_game_after_launcher_exits(
    monkeypatch, tmp_path, owned, command, breakaway
):
    import sys
    from concurrent.futures import ThreadPoolExecutor
    from queue import Queue
    from threading import Event

    from app.execution_session.child_session import process_worker

    frames = Queue()
    controls = Queue()
    stop = Event()
    monkeypatch.setattr(process_worker, "send", lambda pipe, frame: frames.put(frame))
    monkeypatch.setattr(
        process_worker, "receive", lambda pipe: controls.get(timeout=10)
    )
    monkeypatch.setattr(
        process_worker.win32pipe,
        "PeekNamedPipe",
        lambda pipe, size: (b"", int(stop.is_set()), 0),
    )

    game_pid_file = tmp_path / "game.pid"
    launcher = (
        "import subprocess, sys; from pathlib import Path; "
        "game = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], "
        f"creationflags={subprocess.CREATE_BREAKAWAY_FROM_JOB if breakaway else 0}); "
        "Path(sys.argv[1]).write_text(str(game.pid))"
    )
    request = {
        "argv": [sys.executable, "-c", launcher, str(game_pid_file)],
        "cwd": str(tmp_path),
        "merge": False,
        "env": None,
        "retain": True,
        "owned": owned,
        "capture": False,
    }
    with ThreadPoolExecutor(max_workers=1) as thread_pool:
        worker = thread_pool.submit(
            process_worker.run_process,
            None,
            request,
            subprocess.DEVNULL,
            subprocess.DEVNULL,
        )
        try:
            launcher_pid = frames.get(timeout=10)["pid"]
            if not owned:
                assert not worker.done()
                controls.put({"jobHandleReceived": True})
            try:
                psutil.Process(launcher_pid).wait(timeout=10)
            except psutil.NoSuchProcess:
                pass
            game = psutil.Process(int(game_pid_file.read_text()))
            assert game.is_running()
            if not breakaway:
                assert not worker.done()
        finally:
            controls.put({command: True})
            stop.set()
        worker.result(timeout=10)
        while "returnCode" not in (frame := frames.get(timeout=1)):
            assert frame == {"exitCode": 0}
        assert frame["returnCode"] == 0
        try:
            if command == "stop" and not breakaway:
                game.wait(timeout=10)
            else:
                assert game.is_running()
        finally:
            if game.is_running():
                game.kill()
                game.wait(timeout=10)


@pytest.mark.skipif(os.name != "nt", reason="需要 Windows Job Object")
def test_desktop_command_termination_preserves_game(monkeypatch, tmp_path):
    import base64
    import sys
    from concurrent.futures import ThreadPoolExecutor
    from queue import Queue

    from app.execution_session.child_session import process_worker

    frames, controls = Queue(), Queue()
    monkeypatch.setattr(process_worker, "send", lambda _, frame: frames.put(frame))
    monkeypatch.setattr(process_worker, "receive", lambda _: controls.get(timeout=1))
    monkeypatch.setattr(
        process_worker.win32pipe,
        "PeekNamedPipe",
        lambda pipe, size: (b"", controls.qsize(), 0),
    )
    command = (
        "import subprocess, sys, time; "
        "game = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], "
        "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
        "print(game.pid, flush=True); time.sleep(60)"
    )
    request = {
        "argv": [sys.executable, "-u", "-c", command],
        "cwd": str(tmp_path),
        "merge": False,
        "env": None,
        "retain": True,
        "owned": False,
        "stream": True,
        "stop_root_only": True,
    }
    with ThreadPoolExecutor(max_workers=1) as pool:
        worker = pool.submit(
            process_worker.run_process,
            None,
            request,
            subprocess.PIPE,
            subprocess.DEVNULL,
        )
        game = None
        try:
            started = frames.get(timeout=10)
            assert started["pid"] > 0
            assert started["rootHandle"] > 0
            controls.put({"rootHandleReceived": True})
            pid_line = bytearray()
            while not pid_line.endswith(b"\n"):
                pid_line.extend(base64.b64decode(frames.get(timeout=10)["stdout"]))
            game = psutil.Process(int(pid_line))
            controls.put({"terminateRoot": True})
            while "exitCode" not in (frame := frames.get(timeout=10)):
                assert frame == {"eof": "stdout"}
            assert frame["exitCode"] != 0
            controls.put({"release": True})
            worker.result(timeout=10)
            assert game.is_running()
        finally:
            controls.put({"stop": True})
            if game is not None and game.is_running():
                game.kill()
                game.wait(timeout=10)


@pytest.mark.skipif(os.name != "nt", reason="需要 Windows 进程句柄")
@pytest.mark.asyncio
async def test_desktop_worker_exit_stops_only_the_owned_root(monkeypatch, tmp_path):

    import win32api
    import win32con

    from app.execution_session.child_session import process_runner

    game_pid_file = tmp_path / "game.pid"
    command = (
        "import subprocess, sys, time; from pathlib import Path; "
        "game = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
        "pid_file = Path(sys.argv[1]); temporary = pid_file.with_suffix('.tmp'); "
        "temporary.write_text(str(game.pid)); temporary.replace(pid_file); time.sleep(60)"
    )
    access = win32con.SYNCHRONIZE | win32con.PROCESS_TERMINATE
    with (
        subprocess.Popen([sys.executable, "-c", command, str(game_pid_file)]) as root,
        subprocess.Popen([sys.executable, "-c", "pass"]) as worker,
    ):
        game = None
        try:
            async with asyncio.timeout(10):
                while not game_pid_file.exists():
                    await asyncio.sleep(0.05)
            game = psutil.Process(int(game_pid_file.read_text()))
            monkeypatch.setattr(
                process_runner, "_read", AsyncMock(side_effect=OSError("pipe closed"))
            )
            process = process_runner.DesktopProcess(
                root.pid,
                Mock(),
                win32api.OpenProcess(access, False, worker.pid),
                owned=False,
                root_handle=win32api.OpenProcess(access, False, root.pid),
            )
            with pytest.raises(OSError, match="pipe closed"):
                await process.wait()
            assert root.poll() is not None
            assert game.is_running()
        finally:
            if root.poll() is None:
                root.kill()
            if game is not None and game.is_running():
                game.kill()
                game.wait(timeout=10)


@pytest.mark.asyncio
async def test_manual_start_uses_scheduler_without_legacy_desktop_retry(monkeypatch):
    from unittest.mock import AsyncMock
    from uuid import uuid4

    from pydantic import ValidationError

    from app.api import dispatch
    from app.models.task import TaskMode, TaskTriggerReason

    start = AsyncMock(return_value=uuid4())
    monkeypatch.setattr(dispatch.TaskManager, "start", start)
    body = {"mode": "AutoProxy", "tasks": {0: {"uid": str(uuid4())}}}
    task = dispatch.TaskCreateIn.model_validate(body)
    result = await dispatch.add_task(task)
    assert result.taskId == str(start.return_value)
    start.assert_awaited_once_with(
        TaskMode.AUTO_PROXY, task.tasks, trigger=TaskTriggerReason.MANUAL
    )
    with pytest.raises(ValidationError):
        dispatch.TaskCreateIn.model_validate({**body, "requireDesktopSession": True})


@pytest.mark.skipif(os.name != "nt", reason="桌面分身仅在 Windows 使用 WTS")
def test_desktop_inventory_ignores_mas_jobs_but_not_external_apps(monkeypatch):
    from app.execution_session.child_session import inventory

    rows = [
        (1, 20, "unrelated.exe", None),
        (7, 21, "executor.exe", None),
        (7, 22, "owned-game.exe", None),
        (7, 23, "explorer.exe", None),
    ]
    monkeypatch.setattr(inventory.win32ts, "WTSEnumerateProcesses", lambda *_: rows)
    monkeypatch.setattr(inventory, "supervised_processes", lambda _: {21, 22})
    monkeypatch.setattr(inventory, "process_session", lambda _: 7)
    monkeypatch.setattr(inventory, "_windows_shell", lambda pid, *_: pid == 23)
    assert inventory.has_unmanaged_processes(7) is False
    rows.append((7, 24, "user-app.exe", None))
    assert inventory.has_unmanaged_processes(7) is True


@pytest.mark.skipif(os.name != "nt", reason="需要 Windows 分身进程执行器")
@pytest.mark.parametrize("created", [None, 124.0, 123.0])
def test_desktop_window_operation_skips_gone_or_reused_process(monkeypatch, created):
    from app.execution_session.child_session import process_worker

    target = None if created is None else Mock(spec=psutil.Process, pid=101)
    if target is not None:
        target.create_time.return_value = created
        target.is_running.return_value = False
    monkeypatch.setattr(operations, "managed_process", lambda pid, **_: target)

    def exited(pid):
        if pid == 101:
            raise OSError(0, "ProcessIdToSessionId", None, 87)
        return 7

    session_lookup = Mock(side_effect=exited)
    monkeypatch.setattr(process_worker, "process_session", session_lookup)
    assert (
        process_worker.run_window_action(
            "close_process_window", {"pid": "101", "createTime": 123.0}
        )
        == 1
    )
    looked_up_target = any(args == (101,) for args, _ in session_lookup.call_args_list)
    assert looked_up_target is (created == 123.0)


@pytest.mark.skipif(os.name != "nt", reason="需要 Windows 分身宿主")
def test_desktop_host_disconnects_without_logging_off_on_eof(monkeypatch):
    from app.execution_session.child_session.host import Host

    host = Host.__new__(Host)
    host.dead = True
    host.viewer = None
    host.session_id = 7
    monkeypatch.setattr(host, "read_commands", lambda: None)
    monkeypatch.setattr(host, "report", Mock())
    close = Mock()
    monkeypatch.setattr(host, "close", close)
    host.run()
    close.assert_called_once_with()
