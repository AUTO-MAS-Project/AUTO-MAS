import asyncio
import ctypes
import os
import subprocess
import time
from collections.abc import Sequence
from contextlib import ExitStack, suppress
from ctypes import wintypes
from pathlib import Path
from threading import Lock
from typing import Any
from weakref import WeakKeyDictionary

import psutil
import pywintypes
import win32api
import win32con
import win32event
import win32job
import win32process
import winerror

from app.utils.common.process.runner import ProcessRunner
from app.utils.common.process.session import (
    desktop_process_target,
    process_in_scope,
    restricted_session,
)

from ..contracts.process import ElevatedProcess

_desktop_jobs: WeakKeyDictionary["WindowsTaskProcessJob", int] = WeakKeyDictionary()


def desktop_task_processes(session_id: int) -> set[int]:
    return {
        pid
        for job, session in tuple(_desktop_jobs.items())
        if session == session_id
        for pid in job.process_ids()
    }


_query_job = ctypes.WinDLL("kernel32", use_last_error=True).QueryInformationJobObject
_query_job.argtypes = [
    wintypes.HANDLE,
    ctypes.c_int,
    wintypes.LPVOID,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
]
_query_job.restype = wintypes.BOOL


def _job_process_ids(job: Any) -> tuple[int, ...]:
    """读取实际返回的 PID 数量，避免 pywin32 在进程退出期间构造不完整元组。"""
    capacity = 64
    while True:
        # JOBOBJECT_BASIC_PROCESS_ID_LIST：两个 DWORD，随后是 ULONG_PTR 数组。
        buffer = ctypes.create_string_buffer(
            8 + ctypes.sizeof(ctypes.c_size_t) * capacity
        )
        if _query_job(
            int(job),
            win32job.JobObjectBasicProcessIdList,
            buffer,
            ctypes.sizeof(buffer),
            None,
        ):
            count = wintypes.DWORD.from_buffer(buffer, 4).value
            return tuple((ctypes.c_size_t * count).from_buffer(buffer, 8))
        error = ctypes.get_last_error()
        if error != winerror.ERROR_MORE_DATA:
            raise ctypes.WinError(error)
        capacity = max(capacity * 2, wintypes.DWORD.from_buffer(buffer).value)


class WindowsTaskProcessJob:
    # 先挂起创建，加入任务 Job 后再恢复，避免短命包装器抢先派生并退出。
    creation_flags = 0x00000004  # CREATE_SUSPENDED

    def __init__(self, *, kill_on_close: bool = False) -> None:
        self._lock = Lock()
        self._closed = False
        self._stopping = False
        inherited = self._create_job()
        try:
            detached = self._create_job()
        except Exception:
            inherited.Close()
            raise
        # 脱离 Runtime 的进程不能与继承 Runtime 的进程共用同一个嵌套 Job。
        self._handles = {False: inherited, True: detached}
        self._adopted: list[Any] = []
        if kill_on_close:
            try:
                for job in self._handles.values():
                    limits = win32job.QueryInformationJobObject(
                        job, win32job.JobObjectExtendedLimitInformation
                    )
                    limits["BasicLimitInformation"]["LimitFlags"] |= (
                        win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                    )
                    win32job.SetInformationJobObject(
                        job, win32job.JobObjectExtendedLimitInformation, limits
                    )
            except BaseException:
                self.close()
                raise
        if (desktop := desktop_process_target.get()) is not None:
            _desktop_jobs[self] = desktop.session_id

    @staticmethod
    def _create_job() -> Any:
        job = win32job.CreateJobObject(None, "")
        try:
            info = win32job.QueryInformationJobObject(
                job, win32job.JobObjectExtendedLimitInformation
            )
            # 默认继承任务归属；只有脚本显式申请的新子进程才允许脱离。
            info["BasicLimitInformation"]["LimitFlags"] |= (
                win32job.JOB_OBJECT_LIMIT_BREAKAWAY_OK
            )
            win32job.SetInformationJobObject(
                job, win32job.JobObjectExtendedLimitInformation, info
            )
        except BaseException:
            job.Close()
            raise
        return job

    def inherited_handle(self) -> int:
        return int(self._handles[False])

    def assign(self, pid: int, *, suspended: bool, breakaway: bool) -> None:
        # 安装线程与任务停止共用这把锁，强杀开始后不得再分配或恢复新进程。
        with self._lock:
            if self._closed or self._stopping:
                raise asyncio.CancelledError
            process = win32api.OpenProcess(
                win32con.PROCESS_SET_QUOTA
                | win32con.PROCESS_TERMINATE
                | win32con.PROCESS_QUERY_INFORMATION,
                False,
                pid,
            )
            try:
                job = self._handles[breakaway]
                if not win32job.IsProcessInJob(process, job):
                    win32job.AssignProcessToJobObject(job, process)
            finally:
                process.Close()
            if suspended:
                for thread in psutil.Process(pid).threads():
                    handle = win32api.OpenThread(
                        win32con.THREAD_SUSPEND_RESUME, False, thread.id
                    )
                    try:
                        win32process.ResumeThread(handle)
                    finally:
                        handle.Close()

    def adopt(self, pid: int, create_time: float) -> None:
        """给明确接管的进程及已有后代加 Job 标记，后续后代由系统继承。"""
        with self._lock:
            if self._closed or self._stopping:
                raise asyncio.CancelledError
            if not process_in_scope(pid):
                raise ProcessLookupError("进程不属于桌面分身")
            root = psutil.Process(pid)
            if root.create_time() != create_time:
                raise psutil.NoSuchProcess(pid, msg="接管进程的 PID 已复用")
            pending, seen = [root], set()
            while pending:
                target = pending.pop()
                if target.pid in seen or not process_in_scope(target.pid):
                    continue
                seen.add(target.pid)

                try:
                    # 包装进程可能在 OpenProcess 期间退出，先保存已发现的孩子，
                    # 父进程消失后仍继续接管；登记后再补扫一轮登记前出生的后代。
                    pending.extend(target.children())
                    process = win32api.OpenProcess(
                        win32con.PROCESS_SET_QUOTA
                        | win32con.PROCESS_TERMINATE
                        | win32con.PROCESS_QUERY_INFORMATION,
                        False,
                        target.pid,
                    )
                    try:
                        # OpenProcess 的句柄固定目标；再用缓存的创建时间核对身份。
                        if not target.is_running():
                            continue
                        jobs = (*self._handles.values(), *self._adopted)
                        if any(win32job.IsProcessInJob(process, job) for job in jobs):
                            if target.pid == root.pid:
                                return
                            continue
                        # 登记对进程原子生效：此后正常新生的后代由系统继承归属，
                        # 无需暂停进程。登记前已存在的后代不会补进 Job，按登记
                        # 时刻下限补扫；登记后才出生的是脚本显式脱离的进程，
                        # 不能重新接管，否则会关掉脚本主动放手的游戏。
                        # 外部进程可能来自不同的系统 Job，不能共用嵌套 Job。
                        job = self._create_job()
                        try:
                            assigned_at = time.time()
                            win32job.AssignProcessToJobObject(job, process)
                        except BaseException:
                            job.Close()
                            raise
                        self._adopted.append(job)
                        for child in target.children():
                            with suppress(psutil.NoSuchProcess):
                                if child.create_time() <= assigned_at:
                                    pending.append(child)
                    finally:
                        process.Close()
                except (psutil.NoSuchProcess, pywintypes.error):
                    # 只容忍已退出或 PID 已复用的旧目标；存活目标的权限等错误仍需上报。
                    if target.is_running():
                        raise

    def kill_tree(self, pid: int) -> bool:
        """仅清理受本任务管理的进程树；未接管的根交给调用方处理。"""
        with self._lock:
            if self._closed:
                return False
            jobs = (*self._handles.values(), *self._adopted)

            def belongs(process: Any) -> bool:
                return any(win32job.IsProcessInJob(process, job) for job in jobs)

            try:
                root = psutil.Process(pid)
                root.create_time()
                handle = win32api.OpenProcess(
                    win32con.PROCESS_QUERY_INFORMATION, False, pid
                )
                try:
                    if not root.is_running():
                        return True
                    if not belongs(handle):
                        return False
                finally:
                    handle.Close()
                targets = [*reversed(root.children(recursive=True)), root]
                stopped = []
                for target in targets:
                    try:
                        if not target.is_running():
                            continue
                        handle = win32api.OpenProcess(
                            win32con.PROCESS_QUERY_INFORMATION
                            | win32con.PROCESS_TERMINATE,
                            False,
                            target.pid,
                        )
                        try:
                            # /T 会越过 Job 边界，连已脱离的游戏一起关闭。
                            if belongs(handle) and target.is_running():
                                win32api.TerminateProcess(handle, 1)
                                stopped.append(target)
                        finally:
                            handle.Close()
                    except (psutil.NoSuchProcess, pywintypes.error):
                        if target.is_running():
                            raise
                _, alive = psutil.wait_procs(stopped, timeout=1)
                if alive:
                    raise TimeoutError("任务进程树强制终止后仍有进程存活")
            except psutil.NoSuchProcess:
                pass
            return True

    def kill(self) -> None:
        with self._lock, ExitStack() as handles:
            if self._closed:
                return
            self._stopping = True
            errors = []
            jobs = (*self._handles.values(), *self._adopted)
            processes = []
            # Job 计数可能先于进程退出句柄归零；终止前固定已有进程，避免提前交还资源。
            for job in jobs:
                try:
                    for pid in _job_process_ids(job):
                        try:
                            process = win32api.OpenProcess(
                                win32con.SYNCHRONIZE, False, pid
                            )
                        except pywintypes.error as error:
                            if error.winerror != winerror.ERROR_INVALID_PARAMETER:
                                errors.append(error)
                        else:
                            handles.callback(process.Close)
                            processes.append(process)
                except Exception as error:
                    errors.append(error)
            for job in jobs:
                try:
                    win32job.TerminateJobObject(job, 1)
                except Exception as error:
                    errors.append(error)
            # TerminateJobObject 只发起终止；确认组内进程已退出，不等待输出 EOF。
            deadline = time.monotonic() + 1
            try:
                while any(
                    win32job.QueryInformationJobObject(
                        job, win32job.JobObjectBasicAccountingInformation
                    )["ActiveProcesses"]
                    for job in jobs
                ):
                    if time.monotonic() >= deadline:
                        raise TimeoutError("任务进程组强制终止后仍有进程存活")
                    time.sleep(0.01)
                for process in processes:
                    remaining = max(0, int((deadline - time.monotonic()) * 1000))
                    if (
                        win32event.WaitForSingleObject(process, remaining)
                        != win32con.WAIT_OBJECT_0
                    ):
                        raise TimeoutError("任务进程组强制终止后仍有进程未确认退出")
            except Exception as error:
                errors.append(error)
            if errors:
                raise ExceptionGroup("部分任务进程组未能强制终止", errors)

    def process_ids(self) -> set[int]:
        with self._lock:
            if self._closed:
                return set()
            return {
                pid
                for job in (*self._handles.values(), *self._adopted)
                for pid in _job_process_ids(job)
            }

    def has_active_processes(self) -> bool:
        with self._lock:
            return not self._closed and any(
                win32job.QueryInformationJobObject(
                    job, win32job.JobObjectBasicAccountingInformation
                )["ActiveProcesses"]
                for job in (*self._handles.values(), *self._adopted)
            )

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            errors = []
            for job in (*self._handles.values(), *self._adopted):
                try:
                    job.Close()
                except Exception as error:
                    errors.append(error)
            if errors:
                raise ExceptionGroup("部分任务进程组句柄未能关闭", errors)


class WindowsProcessPlatform:
    @staticmethod
    def create_task_job(*, kill_on_close: bool = False) -> WindowsTaskProcessJob:
        return WindowsTaskProcessJob(kill_on_close=kill_on_close)

    supports_elevation = True
    # 后端被 AUTO-MAS-Runtime 用 Job Object 监督（KILL_ON_JOB_CLOSE，且允许
    # breakaway）时，子进程默认都留在 Job 里：MAA.exe、各专项脚本进程、MaaFW
    # agent、taskkill/schtasks 之类的工具调用，在后端被硬杀或宿主崩溃时都要
    # 能被 Job 一并回收，不能变成孤儿。所以 creation_flags 只有基础标志，
    # 不带 CREATE_BREAKAWAY_FROM_JOB。
    #
    # 按 Runtime 契约 C8（游戏与模拟器不随后端退出）和 D-3 决策（AUTO-MAS 只在
    # 拉起游戏/模拟器时带 CREATE_BREAKAWAY_FROM_JOB），脱离标志单独放在
    # breakaway_flags 里，由 ProcessManager.open_process / ProcessRunner.run_process
    # 的 breakaway=True 调用点按需叠加——目前只有模拟器控制台、general 脚本
    # 的游戏客户端和 MaaFW DirectExe 桌面游戏三处，其余调用点一律默认 False，
    # 不要把它加回全局标志。
    #
    # 父进程若恰好处在一个不允许 breakaway 的 Job 里，带这个标志的
    # CreateProcess 会以 ERROR_ACCESS_DENIED（WinError 5）失败；
    # ProcessPlatform.breakaway_rejected 对此给出去掉该位重试一次的判据。
    # 也注意 DETACHED_PROCESS 本身不会让子进程脱离 Job，必须靠这个位。
    creation_flags = subprocess.CREATE_NO_WINDOW
    breakaway_flags = subprocess.CREATE_BREAKAWAY_FROM_JOB

    async def open_protocol(self, protocol_url: str) -> None:
        desktop = desktop_process_target.get()
        if desktop is None:
            os.startfile(protocol_url)
            return
        from app.utils.common.process.scope import current_process_scope
        from app.utils.windows.desktop_session.process_runner import open_in_desktop

        if (scope := current_process_scope.get()) is not None:
            scope.ensure_can_start()
        await open_in_desktop(desktop, protocol_url)

    async def kill_process(self, pid: int, kill_tree: bool = False) -> tuple[bool, str]:
        """用 taskkill 终止进程，返回 (是否成功, 失败原因)。"""

        if (session_id := restricted_session()) is not None:
            if not process_in_scope(pid):
                return False, "进程不属于桌面分身"
        from app.utils.common.process.scope import current_process_scope

        scope = current_process_scope.get()
        if kill_tree and scope is not None:
            if await asyncio.to_thread(scope.kill_process_tree, pid):
                return True, ""

        args = ["taskkill", "/F"]
        if session_id is not None:
            args.extend(["/FI", f"SESSION eq {session_id}"])
        if kill_tree:
            args.append("/T")
        args.extend(["/PID", str(pid)])

        result = await ProcessRunner.run_process(*args, timeout=10, cleanup=True)
        if result.returncode != 0:
            output = result.stderr.strip() or result.stdout.strip() or "无错误信息"
            return False, f"返回码: {result.returncode}, 原因: {output}"
        return True, ""

    agent_flags = subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS

    @staticmethod
    def prepare_elevated() -> ElevatedProcess:
        """在事件循环线程解析 UAC 依赖，再返回同步启动函数。"""
        import win32api
        import win32con

        def open_elevated(
            program: str | Path, args: Sequence[str], cwd: str | Path | None
        ) -> None:
            parameters = subprocess.list2cmdline(list(args)) if args else None
            working_directory = str(cwd) if cwd is not None else None

            ret = win32api.ShellExecute(
                None,
                "runas",
                str(program),
                parameters,
                working_directory,
                win32con.SW_SHOWNORMAL,
            )
            if ret <= 32:
                raise RuntimeError(
                    f"以管理员权限启动进程失败: {program} (ShellExecute 返回 {ret})"
                )

        return open_elevated


platform_process = WindowsProcessPlatform()
