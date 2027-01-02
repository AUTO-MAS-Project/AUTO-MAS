"""任务所属进程及停止检查；确认结束后统一强制清理。"""

from __future__ import annotations

import asyncio
import subprocess
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager, suppress
from contextvars import Context, ContextVar, copy_context
from dataclasses import dataclass
from typing import Any, Literal

import psutil

from app.utils.contracts.process import TaskProcessJob

from .platform import breakaway_rejected


@dataclass
class StopCheck:
    name: str
    run: Callable[[], Awaitable[None]]
    timeout: float
    status: Literal["pending", "passed", "timed_out", "failed"] = "pending"


class OwnedLaunch:
    """本次直接启动的专有 Job，保留到已确认全部成员退出，不依赖根 PID。"""

    def __init__(self, scope: TaskProcessScope, job: TaskProcessJob) -> None:
        self.scope = scope
        self.job = job
        self.process: asyncio.subprocess.Process | None = None
        self.confirmed = False
        self.closed = False
        self._stop_task: asyncio.Task[None] | None = None

    async def _kill(self) -> None:
        await asyncio.to_thread(self.job.kill)
        self.job.close()
        self.closed = True
        self.confirmed = True
        self.scope._owned_launches.discard(self)

    async def stop(self) -> None:
        from .runner import ProcessCleanupUnconfirmed

        if self.confirmed:
            return
        if self.closed:
            raise ProcessCleanupUnconfirmed("本次启动的进程树未确认停止")
        task = self._stop_task
        if task is None or (
            task.done() and (task.cancelled() or task.exception() is not None)
        ):
            task = asyncio.create_task(self._kill(), context=detached_process_context())
            self._stop_task = task
            self.scope.retain_worker(task)
        await asyncio.shield(task)

    def close_unconfirmed(self) -> None:
        """整个外层任务收尾仍失败时释放专有 Job 句柄，不伪造停止确认。"""
        if self.closed:
            return
        task = self._stop_task
        if task is not None and not task.done():
            # 外层结束与当前收尾可能相交；不能在正在确认的 Job.kill 前
            # 关闭句柄，让后者把已关闭的 Job 当成成功确认。
            task.add_done_callback(lambda _: self.close_unconfirmed())
            return
        self.closed = True
        self.job.close()


class TaskProcessScope:
    def __init__(self) -> None:
        from app.utils import process_platform

        self._job = process_platform.platform_process.create_task_job()
        self._base_flags = process_platform.platform_process.creation_flags
        self._breakaway_flags = process_platform.platform_process.breakaway_flags
        self.checks: list[StopCheck] = []
        self.requested = False
        self.closed = False
        self.cleanup_failed = False
        self.pending_creations: set[asyncio.Task] = set()
        self.retained_workers: set[asyncio.Task] = set()
        self._finalizers: dict[asyncio.Task, float] = {}
        self.finished = asyncio.Event()
        self._updates: dict[asyncio.Task, int] = {}
        self._update_stoppers: dict[asyncio.Task, Callable[[], None]] = {}
        self._updates_idle = asyncio.Event()
        self._updates_idle.set()
        self._update_stop_error: Exception | None = None
        self._processes: dict[int, tuple[Any, psutil.Process | None]] = {}
        self._writers: dict[int, Any] = {}
        self._external_processes: dict[int, tuple[Any, psutil.Process | None]] = {}
        self._owned_launches: set[OwnedLaunch] = set()

    def create_owned_launch(self) -> OwnedLaunch:
        """只支持能够在启动前登记进程树的宿主 Job，不改普通进程策略。"""
        from app.utils import process_platform

        self.ensure_can_start()
        if self._job is None or not self.creation_flags:
            raise NotImplementedError("当前平台不支持独立托管的本次启动进程树")
        job = process_platform.platform_process.create_task_job(
            kill_on_close=True, allow_breakaway=False
        )
        if job is None:
            raise NotImplementedError("当前平台不支持独立托管的本次启动进程树")
        launch = OwnedLaunch(self, job)
        self._owned_launches.add(launch)
        return launch

    def add_check(
        self, name: str, run: Callable[[], Awaitable[None]], *, timeout: float
    ) -> None:
        if timeout <= 0:
            raise ValueError("停止检查超时必须大于 0")
        self.checks.append(StopCheck(name, run, timeout))

    def retain_worker(self, task: asyncio.Task) -> None:
        """保留反映底层真实完成的句柄，不让统一取消制造假完成。"""
        self.retained_workers.add(task)
        task.add_done_callback(self.retained_workers.discard)

    def watch_finalizer(self, task: asyncio.Task, *, timeout: float) -> None:
        self._finalizers[task] = timeout
        task.add_done_callback(lambda done: self._finalizers.pop(done, None))
        if self.requested or self.closed:
            # 停止确认已启动的新收尾也必须有上限，不能卡在文件线程里。
            # 确认点超时和这里的取消计时独立运行，避免根 finalizer 悬空。
            timer = asyncio.get_running_loop().call_later(timeout, task.cancel)
            task.add_done_callback(lambda done: timer.cancel())

    @contextmanager
    def updating(self, *, cancel: Callable[[], None] | None = None) -> Iterator[None]:
        task = asyncio.current_task()
        if task is None:
            raise RuntimeError("更新必须在异步任务中执行")
        if self.closed or (self.requested and task not in self._updates):
            raise asyncio.CancelledError
        token = current_update_scope.set(self)
        self._updates[task] = self._updates.get(task, 0) + 1
        previous_stop = self._update_stoppers.get(task)
        if cancel is not None:
            self._update_stoppers[task] = cancel
            self.retain_worker(task)
        self._updates_idle.clear()
        try:
            yield
        except Exception as error:
            if self.requested:
                self._update_stop_error = error
            raise
        finally:
            current_update_scope.reset(token)
            if cancel is not None:
                if previous_stop is None:
                    self._update_stoppers.pop(task, None)
                else:
                    self._update_stoppers[task] = previous_stop
            count = self._updates[task] - 1
            if count:
                self._updates[task] = count
            else:
                del self._updates[task]
            if not self._updates:
                self._updates_idle.set()

    async def stop_updates(self) -> None:
        for task in tuple(self._updates):
            stop = self._update_stoppers.get(task)
            if stop is None:
                task.cancel()
            else:
                stop()
        await self._updates_idle.wait()
        # 协程结束不等于安装子进程退出；仍在运行的写入者必须等到退出或检查超时。
        while any(
            (
                handle.poll() is None
                if isinstance(handle, subprocess.Popen)
                else handle.returncode is None
            )
            for handle in tuple(self._writers.values())
        ):
            await asyncio.sleep(0.01)
        if self._update_stop_error is not None:
            raise RuntimeError(
                "更新停止未正常确认，转入强制清理"
            ) from self._update_stop_error

    async def run_update_worker[T](
        self,
        operation: Callable[[], T],
        *,
        cancel: Callable[[], None],
        release_cancelled: Callable[[T], Any] | None = None,
    ) -> T:
        """线程结束前更新确认保持未完成；取消后的成功资源交给 release_cancelled。"""
        with self.updating():
            worker = asyncio.create_task(asyncio.to_thread(operation))
            self.retain_worker(worker)
            owner = asyncio.current_task()
            if owner is not None:
                self.retain_worker(owner)
            try:
                return await asyncio.shield(worker)
            except asyncio.CancelledError:
                cancel()
                while not worker.done():
                    try:
                        await asyncio.shield(worker)
                    except (asyncio.CancelledError, Exception):
                        if worker.done():
                            break
                if (
                    release_cancelled is not None
                    and not worker.cancelled()
                    and worker.exception() is None
                ):
                    # 取消仍向上传播，但迟到的成功资源必须交回既有释放入口。
                    cleanup = asyncio.create_task(
                        asyncio.to_thread(release_cancelled, worker.result())
                    )
                    self.retain_worker(cleanup)
                    cleanup.add_done_callback(_consume_result)
                else:
                    _consume_result(worker)
                raise

    async def run_checks(self) -> None:
        self.requested = True
        # 只确认停止时已经开始的收尾；每项独立限时，到期后仍执行强制清理。
        for finalizer, timeout in tuple(self._finalizers.items()):
            if finalizer.done():
                continue

            async def finish(task=finalizer) -> None:
                await asyncio.shield(task)

            self.add_check(f"finalize:{finalizer.get_name()}", finish, timeout=timeout)

        async def run(check: StopCheck) -> None:
            scope_token = current_process_scope.set(self)
            check_token = current_stop_check.set(self)
            try:
                task = asyncio.ensure_future(check.run())
            except (asyncio.CancelledError, Exception):
                check.status = "failed"
                return
            finally:
                current_stop_check.reset(check_token)
                current_process_scope.reset(scope_token)
            done, _ = await asyncio.wait({task}, timeout=check.timeout)
            if not done:
                check.status = "timed_out"
                task.cancel()
                # 不 await 可能屏蔽取消的检查；超时就是转入强制清理。
                task.add_done_callback(_consume_result)
            else:
                try:
                    task.result()
                    check.status = "passed"
                except (asyncio.CancelledError, Exception):
                    check.status = "failed"

        await asyncio.gather(
            *(run(check) for check in self.checks if check.status == "pending")
        )

    def ensure_can_start(self) -> None:
        if self.closed or (
            self.requested
            and current_update_scope.get() is not self
            and current_stop_check.get() is not self
        ):
            raise asyncio.CancelledError

    @property
    def creation_flags(self) -> int:
        return self._job.creation_flags if self._job is not None else 0

    def track(self, process: psutil.Process) -> None:
        """接管通过扫描找到的进程前核验它所在的会话。"""
        from .session import process_in_scope

        if not process_in_scope(process.pid):
            raise ProcessLookupError("进程不属于桌面分身")
        self._track(process)

    def track_started(
        self,
        process: subprocess.Popen | asyncio.subprocess.Process,
        *,
        suspended: bool,
        writer: bool,
        breakaway: bool,
        owned_launch: OwnedLaunch | None = None,
    ) -> None:
        """登记本任务直接创建并持有句柄的进程，包括在主会话运行的更新工具。"""
        self._track(
            process,
            suspended=suspended,
            writer=writer,
            breakaway=breakaway,
            owned_launch=owned_launch,
        )

    def _track(
        self,
        handle: Any,
        *,
        suspended: bool = False,
        writer: bool = False,
        breakaway: bool = False,
        owned_launch: OwnedLaunch | None = None,
    ) -> None:
        if self.closed:
            raise asyncio.CancelledError
        pid = handle.pid
        if pid is None:
            return
        try:
            process = (
                handle if isinstance(handle, psutil.Process) else psutil.Process(pid)
            )
            process.create_time()  # 缓存身份，避免命令退出后把复用 PID 当成本任务。
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            process = None
        already_owned = process is not None and any(
            known is not None
            and known.pid == pid
            and known.create_time() == process.create_time()
            for _, known in tuple(self._processes.values())
        )
        self._processes[id(handle)] = (handle, process)
        if writer:
            self._writers[id(handle)] = handle
        if self._job is None:
            self._external_processes[id(handle)] = (handle, process)
            return
        # 登记失败仍保留已知身份供停止清理；成功标记后由 Job 接管。
        self._external_processes[id(handle)] = (handle, process)
        try:
            if owned_launch is not None:
                if not suspended or owned_launch not in self._owned_launches:
                    raise RuntimeError("本次启动进程树未能在恢复线程前登记")
                self._job.assign(
                    pid,
                    suspended=True,
                    breakaway=breakaway,
                    launch_job=owned_launch.job,
                )
            elif suspended:
                self._job.assign(pid, suspended=True, breakaway=breakaway)
            elif not already_owned:
                if process is None:
                    raise RuntimeError("无法核验接管进程的身份")
                self._job.adopt(pid, process.create_time())
            self._external_processes.pop(id(handle), None)
        except BaseException as error:
            from app.utils import get_logger

            self.cleanup_failed = True
            get_logger("进程管理").error(
                f"任务进程归属登记失败（pid {pid}），保留资源占用: {error}"
            )
            raise

    def release_exited(
        self, handle: subprocess.Popen | asyncio.subprocess.Process
    ) -> None:
        """仅在 Job 已接管后代且根进程确认退出后释放句柄。"""
        if handle.returncode is None or id(handle) in self._external_processes:
            return
        # 包装进程退出后，后代仍可能占用管道，保留到任务收尾才能强制关闭。
        if isinstance(handle, asyncio.subprocess.Process) and any(
            (pipe := handle._transport.get_pipe_transport(fd)) is not None
            and not pipe.is_closing()
            for fd in (0, 1, 2)
        ):
            return
        self.forget(handle)

    def forget(self, handle: Any) -> None:
        self._processes.pop(id(handle), None)
        self._writers.pop(id(handle), None)
        self._external_processes.pop(id(handle), None)

    def kill_process_tree(self, pid: int) -> bool:
        """按任务归属清理进程树，保留脚本主动脱离的游戏等子进程。"""
        return self._job is not None and self._job.kill_tree(pid)

    def popen(self, *args: Any, **kwargs: Any) -> subprocess.Popen:
        """供安装线程使用的进程工厂，同样登记到任务进程组。"""
        if self.closed:
            raise asyncio.CancelledError
        kwargs["creationflags"] = (
            kwargs.get("creationflags", 0) | self._base_flags | self.creation_flags
        )
        try:
            process = subprocess.Popen(*args, **kwargs)
        except OSError as error:
            retry_flags = breakaway_rejected(
                error,
                flags=kwargs["creationflags"],
                breakaway_flags=self._breakaway_flags,
            )
            if retry_flags is None:
                raise
            kwargs["creationflags"] = retry_flags
            process = subprocess.Popen(*args, **kwargs)
        try:
            if self.closed:
                process.kill()
                raise asyncio.CancelledError
            self.track_started(
                process,
                suspended=bool(self.creation_flags),
                writer=True,
                breakaway=bool(kwargs["creationflags"] & self._breakaway_flags),
            )
        except BaseException:
            with suppress(ProcessLookupError):
                process.kill()
            raise
        return process

    async def force_close(self) -> None:
        """只强杀本任务记录的进程树，并直接关闭其管道。"""
        self.closed = True
        owned = tuple(self._processes.values())
        launches = tuple(self._owned_launches)

        def kill(handle: Any, process: psutil.Process | None) -> None:
            if process is None:
                if getattr(handle, "returncode", None) is None:
                    with suppress(ProcessLookupError, psutil.NoSuchProcess):
                        handle.kill()
                return
            # children() 使用父进程的缓存身份，并一次获取进程树；Windows 上
            # 包装命令已退出时，仍能找到继承了管道的后代，PID 复用会被拒绝。
            try:
                children = process.children(recursive=True)
            except psutil.NoSuchProcess:
                children = []
            for target in [*reversed(children), process]:
                with suppress(psutil.NoSuchProcess):
                    if target.is_running():
                        target.kill()

        try:
            cleanups = []
            if self._job is not None:
                cleanups.append(asyncio.to_thread(self._job.kill))
                targets = tuple(self._external_processes.values())
            else:
                targets = owned
            cleanups.extend(
                asyncio.to_thread(kill, handle, process) for handle, process in targets
            )
            # 同一专有子 Job 的停止协程可被 ProcessManager 和外层收尾共同等待。
            cleanups.extend(launch.stop() for launch in launches)
            results = await asyncio.gather(*cleanups, return_exceptions=True)
            if self._job is not None and isinstance(results[0], BaseException):
                raise results[0]
            errors = [result for result in results if isinstance(result, BaseException)]
            if errors:
                raise RuntimeError("部分任务进程未能强制终止") from errors[0]
        except BaseException:
            self.cleanup_failed = True
            raise
        finally:
            for handle, _ in owned:
                transport = getattr(handle, "_transport", None)
                if transport is not None:
                    for fd in (0, 1, 2):
                        pipe = transport.get_pipe_transport(fd)
                        if pipe is not None:
                            pipe.close()
            # 同步 Popen 的管道由正在 communicate() 的安装线程自行关闭。
            # 从事件循环线程抢先 close 会使该线程的 select/read 触发 EBADF。
            self._processes.clear()
            self._writers.clear()
            self._external_processes.clear()
            self._owned_launches.clear()
            try:
                for launch in launches:
                    if not launch.confirmed:
                        launch.close_unconfirmed()
            finally:
                if self._job is not None:
                    self._job.close()


def _consume_result(task: asyncio.Future) -> None:
    if not task.cancelled():
        task.exception()


current_process_scope: ContextVar[TaskProcessScope | None] = ContextVar(
    "current_process_scope", default=None
)
current_update_scope: ContextVar[TaskProcessScope | None] = ContextVar(
    "current_update_scope", default=None
)
current_stop_check: ContextVar[TaskProcessScope | None] = ContextVar(
    "current_stop_check", default=None
)


def detached_process_context() -> Context:
    """应用级后台任务不继承调用方的任务停止/进程归属，保留其余上下文。"""
    context = copy_context()
    for variable in (current_process_scope, current_update_scope, current_stop_check):
        context.run(variable.set, None)
    return context


@contextmanager
def process_finalizer_scope(*, timeout: float = 10.0) -> Iterator[None]:
    """登记当前层级收尾的停止确认上限，收尾期间允许完成已有进程资源的释放操作。"""
    scope = current_process_scope.get()
    token = current_stop_check.set(scope)
    try:
        task = asyncio.current_task()
        if scope is not None and task is not None:
            scope.watch_finalizer(task, timeout=timeout)
        yield
    finally:
        current_stop_check.reset(token)
