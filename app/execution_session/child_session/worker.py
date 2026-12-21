"""复用 Windows 同账户分身启动器，派发前后核对登录代次。"""

import asyncio
import threading
from dataclasses import replace
from typing import Any
from uuid import uuid4

import psutil
import pythoncom
import pywintypes
import win32api
import win32con
import win32event
import win32job
import win32pipe
import win32process

from app.execution_session.child_session.credentials import current_identity
from app.execution_session.child_session.diagnostics import DesktopLog, error_fields
from app.execution_session.child_session.launcher import (
    client_pid,
    create_executor_pipe,
    run_executor,
)
from app.execution_session.child_session.native import process_session

from ..errors import SessionCleanupUnconfirmed, SessionUnavailable
from ..types import ReadySession, WorkerLaunchSpec
from .session_identity import identity
from .stream import PipeStream
from .worker_diagnostics import QueuedWorkerLog

_workers_lock = threading.Lock()
_workers: set["Worker"] = set()


def _terminate_pid(pid: int) -> None:
    try:
        handle = win32api.OpenProcess(win32con.PROCESS_TERMINATE, False, pid)
    except pywintypes.error:
        return
    try:
        win32process.TerminateProcess(handle, 1)
    except pywintypes.error:
        pass
    finally:
        handle.Close()


def _launcher_stub_pid(pid: int, session_id: int) -> int | None:
    # Windows venv 启动器（pythonw.exe/python.exe）会留在同一会话等待实际解释器退出。
    try:
        parent = psutil.Process(pid).parent()
        if (
            parent is not None
            and process_session(parent.pid) == session_id
            and parent.name().lower() in {"python.exe", "pythonw.exe"}
        ):
            return parent.pid
    except (OSError, psutil.Error):
        return None
    return None


def supervised_workers(session_id: int) -> set[int]:
    pids: set[int] = set()
    with _workers_lock:
        for worker in tuple(_workers):
            if worker._closed or worker.session.session_id != session_id:
                continue
            try:
                pids.update(
                    win32job.QueryInformationJobObject(
                        worker.job, win32job.JobObjectBasicProcessIdList
                    )
                )
            except pywintypes.error:
                continue
            if worker._launcher_pid is not None:
                pids.add(worker._launcher_pid)
    return pids


class Worker:
    def __init__(
        self,
        session: ReadySession,
        pid: int,
        pipe: Any,
        log: QueuedWorkerLog | None = None,
    ):
        self.session = session
        self.pid = pid
        self.log = log
        self.stdin = self.stdout = PipeStream(pipe)
        self.handle = win32api.OpenProcess(
            win32con.SYNCHRONIZE
            | win32con.PROCESS_TERMINATE
            | win32con.PROCESS_SET_QUOTA
            | 0x1000,
            False,
            pid,
        )

        # 握手前即纳入宿主持有的匿名 Job。执行器不能继承该句柄。
        self.exit_code: int | None = None
        self._closed = False
        try:
            self.job = win32job.CreateJobObject(None, "")
            try:
                kind = win32job.JobObjectExtendedLimitInformation
                limits = win32job.QueryInformationJobObject(self.job, kind)
                limits["BasicLimitInformation"]["LimitFlags"] |= (
                    win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                )
                win32job.SetInformationJobObject(self.job, kind, limits)
                win32job.AssignProcessToJobObject(self.job, self.handle)
            except BaseException:
                self.job.Close()
                raise
        except BaseException:
            try:
                win32process.TerminateProcess(self.handle, 1)
            except pywintypes.error:
                pass
            self.handle.Close()
            raise
        self._launcher_pid = _launcher_stub_pid(pid, session.session_id)
        with _workers_lock:
            _workers.add(self)

    def _close_handles(self) -> None:
        with _workers_lock:
            if self._closed:
                return
            self._closed = True
            _workers.discard(self)
            job, handle = self.job, self.handle
        try:
            job.Close()
        except pywintypes.error:
            pass
        try:
            handle.Close()
        except pywintypes.error:
            pass

    async def wait(self) -> int:
        if self.exit_code is not None:
            return self.exit_code
        while True:
            with _workers_lock:
                if self.exit_code is not None:
                    return self.exit_code
                if self._closed:
                    return 1
                state = win32event.WaitForSingleObject(self.handle, 0)
                if state != win32event.WAIT_TIMEOUT:
                    # 取消等待不能释放句柄，调用方还需要终止并再次等待。
                    self.exit_code = int(win32process.GetExitCodeProcess(self.handle))
                    code = self.exit_code
                    break
            await asyncio.sleep(0.05)
        self._close_handles()
        if self.log is not None:
            self.log("worker_process_exited", workerPid=self.pid, exitCode=code)
        return code

    async def terminate(self) -> None:
        with _workers_lock:
            if self._closed or self.exit_code is not None:
                return
            try:
                win32job.TerminateJobObject(self.job, 1)
            except pywintypes.error:
                pass


async def spawn(
    session: ReadySession,
    spec: WorkerLaunchSpec,
    *,
    local_worker_sid: str | None = None,
) -> Worker:
    def verify_identity() -> None:
        if local_worker_sid is not None:
            from ..windows_session import verify_local_login

            verify_local_login(session, local_worker_sid)
        elif identity(session.target, session.session_id) != replace(
            session, adopted=False
        ):
            raise SessionUnavailable("桌面分身登录已变化")

    # 每次启动使用独立的本地标识，不记录任务、账号或管道名。
    correlation = uuid4().hex
    launcher_log = DesktopLog(
        spec.work_path / "debug" / "desktop-session" / "executor-start.log",
        role="business-launcher",
        correlation=correlation,
        sessionId=session.session_id,
    )
    log = QueuedWorkerLog(launcher_log)
    stage = "session_identity"
    pipe = None
    log("worker_launch_requested")
    try:
        verify_identity()
        stage = "pipe_create"
        name, pipe = (
            create_executor_pipe()
            if local_worker_sid is None
            else create_executor_pipe(local_worker_sid)
        )
        stage = "task_scheduler"
        pythoncom.CoInitialize()
        running: list[Any] = []
        handed_off = False
        try:
            folder, registration = run_executor(
                session.session_id,
                source=spec.source_root,
                root=spec.work_path,
                account=local_worker_sid or current_identity()[0],
                pipe_name=name,
                worker_module="app.execution_session.worker_entry",
                log=launcher_log,
                correlation=correlation,
                **(
                    {"local_session": session, "record_running": running.append}
                    if local_worker_sid is not None
                    else {}
                ),
            )
            launch_error: BaseException | None = None
            try:
                stage = "wait_for_pipe"
                async with asyncio.timeout(30):
                    while True:
                        try:
                            win32pipe.ConnectNamedPipe(pipe, None)
                            break
                        except pywintypes.error as exc:
                            if exc.winerror == 535:
                                break
                            if exc.winerror not in (231, 536):
                                raise
                            await asyncio.sleep(0.05)
                stage = "verify_pipe_peer"
                pid = (
                    client_pid(pipe, session.session_id)
                    if local_worker_sid is None
                    else client_pid(pipe, session.session_id, local_worker_sid)
                )
                try:
                    verify_identity()
                except SessionUnavailable:
                    # Do not kill a PID of a changed local login. Closing its verified pipe
                    # aborts worker startup before sending task data.
                    if local_worker_sid is None:
                        _terminate_pid(pid)
                    raise
                log("worker_pipe_verified", workerPid=pid)
                if local_worker_sid is not None:
                    stage = "attach_job"
                    worker = Worker(session, pid, pipe, log=log)
                    handed_off = True
            except BaseException as error:
                launch_error = error
                raise
            finally:
                cleanup_stage = stage
                stage = "scheduler_cleanup"
                try:
                    try:
                        if running and not handed_off:
                            try:
                                running[0].Stop()
                                async with asyncio.timeout(5):
                                    while running[0].State in (
                                        2,
                                        4,
                                    ):  # queued or running
                                        await asyncio.sleep(0.05)
                            except (pywintypes.error, TimeoutError) as error:
                                raise SessionCleanupUnconfirmed(
                                    "local_worker_start_cleanup_unverified"
                                ) from error
                    finally:
                        try:
                            folder.DeleteTask(registration, 0)
                        except Exception as cleanup_error:
                            log(
                                "scheduler_cleanup_failed",
                                stage="scheduler_cleanup",
                                launchStage=cleanup_stage
                                if launch_error is not None
                                else None,
                                **error_fields(cleanup_error),
                            )
                            if launch_error is None:
                                raise
                finally:
                    # 计划任务的 COM 引用必须在当前线程退出 COM 前释放。
                    del folder
                if launch_error is not None:
                    stage = cleanup_stage
        except BaseException:
            if handed_off:
                await worker.terminate()
                await worker.wait()
            raise
        finally:
            running.clear()
            pythoncom.CoUninitialize()
        if not handed_off:
            stage = "attach_job"
            worker = Worker(session, pid, pipe, log=log)
        log("worker_job_attached", workerPid=pid)
        return worker
    except BaseException as error:
        log("worker_launch_failed", stage=stage, **error_fields(error))
        if pipe is not None:
            pipe.Close()
        raise
