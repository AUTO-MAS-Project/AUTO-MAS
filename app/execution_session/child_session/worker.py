"""复用 Windows 同账户分身启动器，派发前后核对登录代次。"""

import asyncio
import ctypes as C
import threading
from ctypes import wintypes as W
from dataclasses import replace
from typing import Any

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
from app.execution_session.child_session.diagnostics import DesktopLog
from app.execution_session.child_session.launcher import (
    client_pid,
    create_executor_pipe,
    run_executor,
)
from app.execution_session.child_session.native import (
    bind,
    checked,
    child_session,
    process_session,
    wtsapi32,
)

from ..errors import SessionUnavailable
from ..types import ExecutionSessionTarget, ReadySession, WorkerLaunchSpec
from .stream import PipeStream


class _WTSInfo(C.Structure):
    # WTSINFOW，WTSQuerySessionInformation 的 WTSSessionInfo 信息类。
    _fields_ = [
        ("state", W.DWORD),
        ("session", W.DWORD),
        ("counters", W.DWORD * 6),
        ("station", W.WCHAR * 32),
        ("domain", W.WCHAR * 17),
        ("user", W.WCHAR * 21),
        ("connect", C.c_int64),
        ("disconnect", C.c_int64),
        ("last_input", C.c_int64),
        ("logon", C.c_int64),
        ("now", C.c_int64),
    ]


def session_times(session_id: int) -> tuple[int, int, int]:
    """同一次 WTS 查询返回会话状态、连接时间及登录时间。"""
    query = bind(
        wtsapi32,
        "WTSQuerySessionInformationW",
        W.BOOL,
        W.HANDLE,
        W.DWORD,
        C.c_int,
        C.POINTER(C.c_void_p),
        C.POINTER(W.DWORD),
    )
    ptr = C.c_void_p()
    size = W.DWORD()
    checked(query(None, session_id, 24, C.byref(ptr), C.byref(size)), "WTSSessionInfo")
    try:
        if not ptr or size.value < C.sizeof(_WTSInfo):
            raise SessionUnavailable("无法读取 Windows 会话登录时间")
        info = C.cast(ptr, C.POINTER(_WTSInfo)).contents
        if info.session != session_id:
            raise SessionUnavailable("Windows 会话未就绪")
        return info.state, info.connect, info.logon
    finally:
        bind(wtsapi32, "WTSFreeMemory", None, C.c_void_p)(ptr)


def session_logon_time(session_id: int) -> int:
    state, _, logon = session_times(session_id)
    if state != 0 or not logon:
        raise SessionUnavailable("Windows 会话未就绪")
    return logon


def identity(target: ExecutionSessionTarget, session_id: int) -> ReadySession:
    if child_session() != session_id:
        raise SessionUnavailable("桌面分身已变化")
    return ReadySession(
        target, session_id, current_identity()[1], session_logon_time(session_id)
    )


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
    def __init__(self, session: ReadySession, pid: int, pipe: Any):
        self.session = session
        self.pid = pid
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
        return code

    async def terminate(self) -> None:
        with _workers_lock:
            if self._closed or self.exit_code is not None:
                return
            try:
                win32job.TerminateJobObject(self.job, 1)
            except pywintypes.error:
                pass


async def spawn(session: ReadySession, spec: WorkerLaunchSpec) -> Worker:
    if identity(session.target, session.session_id) != replace(session, adopted=False):
        raise SessionUnavailable("桌面分身登录已变化")
    log = DesktopLog(
        spec.work_path / "debug" / "desktop-session" / "executor-start.log"
    )
    name, pipe = create_executor_pipe()
    try:
        pythoncom.CoInitialize()
        try:
            folder, registration = run_executor(
                session.session_id,
                source=spec.source_root,
                root=spec.work_path,
                account=current_identity()[0],
                pipe_name=name,
                worker_module="app.execution_session.worker_entry",
                log=log,
            )
            try:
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
                pid = client_pid(pipe, session.session_id)
                if identity(session.target, session.session_id) != replace(
                    session, adopted=False
                ):
                    _terminate_pid(pid)
                    raise SessionUnavailable("启动执行器期间登录已变化")
            finally:
                try:
                    folder.DeleteTask(registration, 0)
                finally:
                    # 计划任务的 COM 引用必须在当前线程退出 COM 前释放。
                    del folder
        finally:
            pythoncom.CoUninitialize()
        return Worker(session, pid, pipe)
    except BaseException:
        pipe.Close()
        raise
