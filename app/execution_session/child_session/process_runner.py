"""主会话对分身进程的启动、退出观察和停止控制。"""

import asyncio
import base64
import json
import threading
import time
from collections.abc import Awaitable, Callable, Mapping
from contextlib import closing, suppress
from contextvars import ContextVar
from pathlib import Path
from typing import NamedTuple
from uuid import uuid4

import win32api
import win32con
import win32event
import win32job
import win32pipe
from pywintypes import error as Win32Error

from app.execution_session.child_session.target import DesktopProcessTarget
from app.utils import get_logger

from ..errors import SessionCleanupUnconfirmed
from .credentials import current_identity
from .diagnostics import DesktopLog, error_fields
from .launcher import (
    client_pid,
    create_executor_pipe,
    message_chunks,
    read_chunk,
    run_executor,
    schedule_executor,
    write_chunk,
)
from .scheduler_cleanup import finish_cleanup, finish_cleanup_async, remove_registration

_action_lock = asyncio.Lock()
_action_callback = ContextVar("desktop_action_callback", default=False)


class _ExecutorScope(NamedTuple):
    session_id: int
    pid: int
    worker: object
    job_handle: int | None = None
    retained_job: object | None = None
    launcher_pid: int | None = None


_executors_lock = threading.Lock()
_executors: dict[int, _ExecutorScope] = {}


def supervised_processes(session_id: int) -> set[int]:
    """查询仍由分身执行器持有的 Job，包含启动器退出后的进程。"""
    result: set[int] = set()
    with _executors_lock:
        for entry in tuple(_executors.values()):
            if entry.session_id != session_id:
                continue
            try:
                worker_running = (
                    win32event.WaitForSingleObject(entry.worker, 0)
                    == win32event.WAIT_TIMEOUT
                )
                if worker_running:
                    result.add(entry.pid)
                    if entry.launcher_pid is not None:
                        result.add(entry.launcher_pid)
                if entry.retained_job is not None:
                    result.update(
                        win32job.QueryInformationJobObject(
                            entry.retained_job, win32job.JobObjectBasicProcessIdList
                        )
                    )
                elif worker_running and entry.job_handle is not None:
                    with closing(
                        win32api.DuplicateHandle(
                            entry.worker,
                            entry.job_handle,
                            win32api.GetCurrentProcess(),
                            win32job.JOB_OBJECT_QUERY,
                            False,
                            0,
                        )
                    ) as job:
                        result.update(
                            win32job.QueryInformationJobObject(
                                job, win32job.JobObjectBasicProcessIdList
                            )
                        )
            except Win32Error:
                continue
    return result


async def _read(pipe, *, deadline: float | None = None) -> dict:
    payload = bytearray()
    while True:
        while not win32pipe.PeekNamedPipe(pipe, 0)[1]:
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("等待分身进程响应超时")
            await asyncio.sleep(0.05)
        chunk = read_chunk(pipe)
        payload.extend(chunk)
        if chunk.endswith(b"\n"):
            break
    response = json.loads(payload)
    if "error" in response:
        raise RuntimeError(
            f"分身进程执行失败：{response['error']} ({response['nativeCode']})"
        )
    return response


async def _write(pipe, message: dict, *, deadline: float) -> None:
    for chunk in message_chunks(message):
        while not write_chunk(pipe, chunk):
            if time.monotonic() >= deadline:
                raise TimeoutError("等待分身进程读取请求超时")
            await asyncio.sleep(0.05)


class DesktopInput:
    def __init__(self, process: "DesktopProcess") -> None:
        self._process = process
        self._pending = bytearray()
        self._closed = False

    def write(self, data: bytes) -> None:
        if self._closed:
            raise BrokenPipeError
        self._pending.extend(data)

    async def drain(self) -> None:
        data = bytes(self._pending)
        self._pending.clear()
        await self._process.send_control(
            {"input": base64.b64encode(data).decode("ascii")}
        )

    def close(self) -> None:
        # 交互输入只用于短指令，进程退出或停止时由执行器关闭写端。
        self._closed = True


class DesktopProcess:
    def __init__(
        self,
        pid: int,
        pipe,
        worker,
        on_log: Callable[[str], None] | None = None,
        *,
        stream_limit: int | None = None,
        merge: bool = False,
        stream_stdout: bool = True,
        stream_stderr: bool = True,
        on_restart: Callable[[], Awaitable[None]] | None = None,
        interactive: bool = False,
        owned: bool = True,
        root_handle=None,
        job_handle=None,
        create_time: float | None = None,
        log: DesktopLog | None = None,
    ) -> None:
        self._log = log
        self.pid = pid
        self.create_time = create_time
        self.owned = owned
        self._pipe = pipe
        self._worker = worker
        self._root_handle = root_handle
        self._job_handle = job_handle
        self._pipe_error: BaseException | None = None
        self._observe_error: BaseException | None = None
        self._observe_cleanup_error: BaseException | None = None
        self._completed_result: tuple[int, bytes, bytes] | None = None
        self._reaped = False
        self._stopping = False
        self._on_log = on_log
        self._on_restart = on_restart
        self._write_lock = asyncio.Lock()
        self._restarting: asyncio.Task | None = None
        self.stdin = DesktopInput(self) if interactive else None
        self.stdout = (
            asyncio.StreamReader(limit=stream_limit)
            if stream_limit and stream_stdout
            else None
        )
        self.stderr = (
            asyncio.StreamReader(limit=stream_limit)
            if stream_limit and stream_stderr and not merge
            else None
        )
        self.returncode: int | None = None
        self._exited = asyncio.Event()
        self._result: tuple[int, bytes, bytes] | None = None
        self._completion = asyncio.create_task(self._observe())

    async def _observe(self) -> tuple[int, bytes, bytes]:
        output = {"stdout": bytearray(), "stderr": bytearray()}
        try:
            while True:
                try:
                    response = await _read(self._pipe)
                except (OSError, Win32Error) as error:
                    if getattr(error, "winerror", None) == 109:
                        self._pipe_error = error
                    raise
                if "returnCode" in response:
                    break
                if "log" in response:
                    if self._on_log is not None:
                        # 复用本机启动器的回调契约，让回调能同步等主循环交付进度。
                        await asyncio.to_thread(self._on_log, response["log"])
                elif "restart" in response:
                    if self._on_restart is None:
                        raise RuntimeError("分身任务没有注册重启操作")
                    token = _action_callback.set(True)
                    try:
                        self._restarting = asyncio.create_task(self._on_restart())
                        await self._restarting
                    except asyncio.CancelledError:
                        if not self._stopping:
                            raise
                        self.returncode = 1
                        self._completed_result = (1, b"", b"")
                        return self._completed_result
                    finally:
                        self._restarting = None
                        _action_callback.reset(token)
                    await self.send_control({"restart": True})
                elif "eof" in response:
                    stream = self.stdout if response["eof"] == "stdout" else self.stderr
                    if stream is not None:
                        stream.feed_eof()
                elif "exitCode" in response:
                    self.returncode = int(response["exitCode"])
                    if self._log:
                        self._log("root_exit", returnCode=self.returncode)
                    self._result = (
                        self.returncode,
                        bytes(output["stdout"]),
                        bytes(output["stderr"]),
                    )
                    self._exited.set()
                else:
                    name, chunk = next(iter(response.items()))
                    data = base64.b64decode(chunk)
                    stream = self.stdout if name == "stdout" else self.stderr
                    if stream is None:
                        output[name].extend(data)
                    else:
                        stream.feed_data(data)
                        # 交出事件循环，让上层及时读取长时间运行中的输出。
                        await asyncio.sleep(0)
            self.returncode = int(response["returnCode"])
            if self._log:
                self._log("executor_result", returnCode=self.returncode)
            self._completed_result = (
                self.returncode,
                bytes(output["stdout"]),
                bytes(output["stderr"]),
            )
            return self._completed_result
        except BaseException as exc:
            self._observe_error = exc
            if self._log:
                self._log(
                    "observe_failed",
                    stopping=self._stopping,
                    rootExit=self.returncode,
                    **error_fields(exc),
                )
            raise
        finally:
            self._exited.set()
            for stream in (self.stdout, self.stderr):
                if stream is not None:
                    stream.feed_eof()
            # 关闭控制管道会让执行器收尾。先等进程退出再释放主端的任务资源。
            try:
                self._pipe.Close()
            finally:
                try:
                    await self._reap()
                except BaseException as exc:
                    self._observe_cleanup_error = exc
                    raise

    async def _reap(self, *, release: bool = False, stop: bool = False) -> None:
        # 管道失败时仍以原生句柄确认退出。失败保留句柄，允许后续清理重试。
        async with self._write_lock:
            if self._reaped:
                return
            try:
                await asyncio.to_thread(_finish_worker, self._worker, self._root_handle)
                if self._log:
                    self._log(
                        "executor_exit_confirmed",
                        rootHandleChecked=self._root_handle is not None,
                    )
                if (
                    self._observe_error is not None
                    and not self.owned
                    and self._root_handle is None
                    and not release
                ):
                    if not stop or self._job_handle is None:
                        if self._log:
                            self._log(
                                "job_exit_unconfirmed",
                                retained=self._job_handle is not None,
                            )
                        return
                    await asyncio.to_thread(_stop_job, self._job_handle)
                    if self._log:
                        self._log("job_exit_confirmed")
            except BaseException as exc:
                if self._log:
                    self._log("executor_cleanup_failed", **error_fields(exc))
                raise
            self._reaped = True
            with _executors_lock:
                _executors.pop(id(self._worker), None)
                self._worker.Close()
                if self._root_handle is not None:
                    self._root_handle.Close()
                if self._job_handle is not None:
                    self._job_handle.Close()
            if self._log:
                self._log("tracking_released", release=release, stop=stop)

    def _observe_outcome(self) -> tuple[int, bytes, bytes]:
        if self._reaped and self._observe_cleanup_error is not None:
            if self._observe_error is not None:
                raise self._observe_error
            if (
                self._completed_result is not None
                and not self._completion.cancelled()
                and self._completion.exception() is self._observe_cleanup_error
            ):
                return self._completed_result
        return self._completion.result()

    @property
    def running(self) -> bool:
        if not self._completion.done():
            return True
        self._observe_outcome()
        return False

    async def wait(self) -> tuple[int, bytes, bytes]:
        try:
            return await asyncio.shield(self._completion)
        except asyncio.CancelledError:
            raise
        except Exception:
            return self._observe_outcome()

    async def send_control(self, message: dict) -> None:
        async with self._write_lock:
            control = next(
                (
                    key
                    for key in ("stop", "release", "terminateRoot", "restart")
                    if key in message
                ),
                "input",
            )
            try:
                await _write(self._pipe, message, deadline=time.monotonic() + 5)
            except BaseException as exc:
                if self._log:
                    self._log("control_failed", control=control, **error_fields(exc))
                raise
            if self._log and control != "input":
                self._log("control_sent", control=control)

    async def wait_result(self) -> tuple[int, bytes, bytes]:
        await self._exited.wait()
        if self._result is not None:
            return self._result
        return await self.wait()

    async def wait_exit(self) -> int:
        await self._exited.wait()
        if self.returncode is None:
            code, _, _ = await self.wait()
            return code
        return self.returncode

    async def terminate_root(self) -> None:
        """停止本次启动的主进程，等待退出而不等待其后代。"""
        if self.returncode is None:
            with suppress(OSError, Win32Error):
                await self.send_control({"terminateRoot": True})
            await asyncio.wait_for(self.wait_exit(), timeout=5)

    async def release(self) -> None:
        if self._root_handle is not None:
            await self.stop()
            return
        already_done = self._completion.done()
        if not already_done:
            with suppress(OSError, Win32Error):
                await self.send_control({"release": True})
        done, _ = await asyncio.wait({self._completion}, timeout=5)
        if not done:
            raise TimeoutError("分身进程执行器未释放")
        await self._wait_cleanup(release=True, retry_cleanup=already_done)

    async def _wait_cleanup(
        self, *, release: bool = False, retry_cleanup: bool = True
    ) -> None:
        try:
            await asyncio.shield(self._completion)
        except Exception:
            needs_mode_reap = (
                self._observe_error is not None
                and not self.owned
                and self._root_handle is None
                and self._observe_cleanup_error is None
            )
            if not self._reaped and (retry_cleanup or needs_mode_reap):
                await self._reap(release=release, stop=not release)
                if not self._reaped:
                    raise RuntimeError(
                        "分身控制管道已断开，无法确认受管进程退出"
                    ) from (self._pipe_error or self._observe_error)
            elif not self._reaped:
                raise
            if self._pipe_error is not None:
                get_logger("桌面分身").warning(
                    "分身控制管道提前断开（WinError 109），已确认清理完成"
                )

    async def stop(self) -> None:
        already_done = self._completion.done()
        if not already_done and not self._stopping:
            self._stopping = True
            if self._restarting is not None:
                self._restarting.cancel()
            try:
                await self.send_control({"stop": True})
            except (OSError, Win32Error):
                # 执行器可能已经退出，由观察任务确认退出结果。
                pass
        done, _ = await asyncio.wait({self._completion}, timeout=5)
        if not done and not self._completion.done():
            if self._log:
                self._log("executor_stop_timeout")
            _terminate_if_running(self._worker)
        await self._wait_cleanup(retry_cleanup=already_done)


def _wait_worker(worker) -> None:
    if win32event.WaitForSingleObject(worker, 3000) == win32event.WAIT_TIMEOUT:
        _terminate_if_running(worker)
        if win32event.WaitForSingleObject(worker, 3000) == win32event.WAIT_TIMEOUT:
            raise TimeoutError("分身进程执行器未退出")


def _terminate_if_running(handle) -> None:
    if win32event.WaitForSingleObject(handle, 0) == win32event.WAIT_OBJECT_0:
        return
    try:
        win32api.TerminateProcess(handle, 1)
    except Win32Error:
        if win32event.WaitForSingleObject(handle, 0) != win32event.WAIT_OBJECT_0:
            raise


def _stop_job(job) -> None:
    win32job.TerminateJobObject(job, 1)
    deadline = time.monotonic() + 3
    while win32job.QueryInformationJobObject(job, win32job.JobObjectBasicProcessIdList):
        if time.monotonic() >= deadline:
            raise TimeoutError("无法确认分身受管进程退出")
        time.sleep(0.05)


def _finish_worker(worker, root_handle) -> None:
    try:
        _wait_worker(worker)
    finally:
        if root_handle is not None:
            try:
                _terminate_if_running(root_handle)
                result = win32event.WaitForSingleObject(root_handle, 3000)
            except Win32Error as error:
                raise RuntimeError("无法确认分身根进程停止") from error
            if result == win32event.WAIT_TIMEOUT:
                raise TimeoutError("分身根进程未退出")


async def launch_desktop_process(
    desktop: DesktopProcessTarget,
    *,
    argv: list[str],
    cwd: Path | None,
    capture: bool = False,
    merge: bool = False,
    retain: bool = False,
    owned: bool = True,
    drain: bool = False,
    env: Mapping[str, str] | None = None,
    stream_limit: int | None = None,
    stdin: bytes | None = None,
    interactive: bool = False,
    stream_stdout: bool = True,
    stream_stderr: bool = True,
    stop_root_only: bool = False,
) -> DesktopProcess:
    from app.utils.common.process_env import strip_compat_layer_env

    # env=None 表示在分身执行器侧继承分身用户自己的环境，控制端只过滤显式 env
    sanitized_env = strip_compat_layer_env(env) if env is not None else None
    return await _launch(
        desktop,
        {
            "argv": argv,
            "cwd": str(cwd) if cwd is not None else None,
            "capture": capture,
            "merge": merge,
            "retain": retain,
            "owned": owned,
            "drain": drain,
            "env": dict(sanitized_env) if sanitized_env is not None else None,
            "stream": stream_limit is not None,
            "stream_stdout": stream_stdout,
            "stream_stderr": stream_stderr,
            "interactive": interactive,
            "stop_root_only": stop_root_only,
            "stdin": base64.b64encode(stdin).decode("ascii")
            if stdin is not None
            else None,
        },
        stream_limit=stream_limit,
    )


async def open_in_desktop(desktop: DesktopProcessTarget, target: str) -> None:
    process = await _launch(desktop, {"open": target})
    try:
        await process.wait()
    finally:
        await process.stop()


async def run_desktop_action(
    desktop: DesktopProcessTarget,
    action: str,
    arguments: dict[str, str | bool | float | None],
    on_log: Callable[[str], None] | None = None,
    *,
    worker_module: str = "app.execution_session.child_session.process_worker",
    on_restart: Callable[[], Awaitable[None]] | None = None,
) -> tuple[int, bytes, bytes]:
    from app.utils.common.process.scope import current_process_scope

    async def run() -> tuple[int, bytes, bytes]:
        if (scope := current_process_scope.get()) is not None:
            scope.ensure_can_start()
        process = await _launch(
            desktop,
            {"action": action, "arguments": arguments, "root": str(desktop.root)},
            on_log=on_log,
            worker_module=worker_module,
            on_restart=on_restart,
        )
        try:
            return await process.wait()
        finally:
            await process.stop()

    if _action_callback.get():
        return await run()
    async with _action_lock:
        return await run()


async def _launch(
    desktop: DesktopProcessTarget,
    request: dict,
    *,
    on_log: Callable[[str], None] | None = None,
    worker_module: str = "app.execution_session.child_session.process_worker",
    stream_limit: int | None = None,
    on_restart: Callable[[], Awaitable[None]] | None = None,
) -> DesktopProcess:
    log = DesktopLog(
        desktop.root / "debug" / "desktop-session" / "host.log",
        role="controller",
        launchId=uuid4().hex,
        targetSession=desktop.session_id,
    )
    log(
        "pipe_create",
        request="open"
        if "open" in request
        else "action"
        if "action" in request
        else "process",
    )
    try:
        name, pipe = create_executor_pipe()
    except BaseException as exc:
        log("pipe_create_failed", **error_fields(exc))
        raise
    worker = None
    root_handle = None
    job_handle = None
    stop_root_only = request.get("stop_root_only", False)
    request_sent = False
    rollback_after_worker = False
    stage = "schedule"
    try:
        log("schedule_start")
        registration = await schedule_executor(
            lambda: run_executor(
                desktop.session_id,
                source=desktop.source,
                root=desktop.root,
                account=current_identity()[0],
                pipe_name=name,
                worker_module=worker_module,
                log=log,
            )
        )
        deadline = time.monotonic() + 30
        launch_error = None
        try:
            stage = "pipe_connect"
            log("pipe_wait")
            while True:
                try:
                    win32pipe.ConnectNamedPipe(pipe, None)
                    break
                except Win32Error as error:
                    if error.winerror == 535:  # ERROR_PIPE_CONNECTED
                        break
                    if error.winerror not in (231, 536) or time.monotonic() >= deadline:
                        raise
                    await asyncio.sleep(0.05)
            stage = "verify_client"
            worker_pid = client_pid(pipe, desktop.session_id)
            log.context["workerPid"] = worker_pid
            log("pipe_verified")
            worker = win32api.OpenProcess(
                win32con.SYNCHRONIZE
                | win32con.PROCESS_TERMINATE
                | win32con.PROCESS_DUP_HANDLE,
                False,
                worker_pid,
            )
            from .worker import _launcher_stub_pid

            launcher_pid = _launcher_stub_pid(worker_pid, desktop.session_id)
            with _executors_lock:
                _executors[id(worker)] = _ExecutorScope(
                    desktop.session_id,
                    worker_pid,
                    worker,
                    launcher_pid=launcher_pid,
                )
            stage = "send_request"
            await _write(pipe, request, deadline=deadline)
            request_sent = True
            stage = "wait_response"
            log("request_sent")
            result = await _read(pipe, deadline=deadline)
            stage = "transfer_handles"
            log(
                "executor_response",
                job="jobHandle" in result,
                rootHandle="rootHandle" in result,
            )
            if "jobHandle" in result:
                # 游戏可在执行器退出后保留；主端持有同一 Job 才能在断管后继续核对或停止。
                if not request.get("owned", True) and not stop_root_only:
                    job_handle = win32api.DuplicateHandle(
                        worker,
                        int(result["jobHandle"]),
                        win32api.GetCurrentProcess(),
                        win32job.JOB_OBJECT_QUERY | win32job.JOB_OBJECT_TERMINATE,
                        False,
                        0,
                    )
                    await _write(pipe, {"jobHandleReceived": True}, deadline=deadline)
                    log("job_handle_received")
                with _executors_lock:
                    _executors[id(worker)] = _ExecutorScope(
                        desktop.session_id,
                        worker_pid,
                        worker,
                        int(result["jobHandle"]),
                        job_handle,
                        launcher_pid,
                    )
            if stop_root_only:
                root_handle = win32api.DuplicateHandle(
                    worker,
                    int(result["rootHandle"]),
                    win32api.GetCurrentProcess(),
                    0,
                    False,
                    win32con.DUPLICATE_SAME_ACCESS,
                )
                await _write(pipe, {"rootHandleReceived": True}, deadline=deadline)
        except BaseException as error:
            launch_error = error
            raise
        finally:
            try:
                if launch_error is not None and worker is not None:
                    # 已取得内核句柄，先沿现有清理路径确认目标退出，再移除唯一注册。
                    rollback_after_worker = True
                else:
                    if launch_error is None:
                        await finish_cleanup(
                            lambda: remove_registration(registration.name)
                        )
                    else:
                        await finish_cleanup(registration.rollback)
                    log("scheduled_task_removed")
            except Exception as cleanup_error:
                log("scheduler_cleanup_failed", **error_fields(cleanup_error))
                stage = "scheduler_cleanup"
                raise SessionCleanupUnconfirmed(
                    "local_worker_start_cleanup_unverified"
                ) from (launch_error or cleanup_error)
        process = DesktopProcess(
            int(result["pid"]),
            pipe,
            worker,
            on_log,
            stream_limit=stream_limit,
            merge=request.get("merge", False),
            stream_stdout=request.get("stream_stdout", True),
            stream_stderr=request.get("stream_stderr", True),
            on_restart=on_restart,
            interactive=request.get("interactive", False),
            owned=request.get("owned", True),
            root_handle=root_handle,
            job_handle=job_handle,
            create_time=result.get("createTime"),
            log=log,
        )
        log.context["rootPid"] = process.pid
        log("executor_ready")
        return process
    except BaseException as failure:
        log("launch_failed", stage=stage, **error_fields(failure))

        async def release_failed_launch() -> None:
            try:
                if (
                    worker is not None
                    and request_sent
                    and not request.get("owned", True)
                ):
                    # 未交付给管理器的游戏仍属于失败的启动请求。
                    with suppress(OSError, Win32Error):
                        await _write(
                            pipe, {"stop": True}, deadline=time.monotonic() + 1
                        )
                        await asyncio.to_thread(_wait_worker, worker)
            finally:
                try:
                    pipe.Close()
                finally:
                    if worker is not None:
                        try:
                            await asyncio.to_thread(_finish_worker, worker, root_handle)
                            if job_handle is not None:
                                await asyncio.to_thread(_stop_job, job_handle)
                            if rollback_after_worker:
                                await finish_cleanup(registration.rollback)
                                log("scheduled_task_removed")
                            log("launch_cleanup_confirmed")
                        except BaseException as exc:
                            log("launch_cleanup_failed", **error_fields(exc))
                            if rollback_after_worker:
                                raise SessionCleanupUnconfirmed(
                                    "local_worker_start_cleanup_unverified"
                                ) from exc
                            raise
                        finally:
                            with _executors_lock:
                                _executors.pop(id(worker), None)
                                if root_handle is not None:
                                    root_handle.Close()
                                if job_handle is not None:
                                    job_handle.Close()
                                worker.Close()

        await finish_cleanup_async(release_failed_launch(), failure=failure)
        raise
