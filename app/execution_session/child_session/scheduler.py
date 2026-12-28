"""每次启动独占一个计划任务线程，COM 引用不进入异步调用方。"""

import time
import traceback
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pythoncom
import pywintypes

from app.core.background_tasks import run_in_worker

from ..errors import SessionCleanupUnconfirmed
from .diagnostics import error_fields

_COM_ERRORS = (pywintypes.error, pywintypes.com_error)
# ERROR_FILE_NOT_FOUND (0x80070002), SCHED_E_TASK_NOT_RUNNING (0x8004130B)
_TASK_NOT_RUNNING_SCODES = frozenset({-2147024894, -2147216629})


def _com_scode(error: BaseException) -> int | None:
    excepinfo = getattr(error, "excepinfo", None)
    if isinstance(excepinfo, tuple) and len(excepinfo) >= 6:
        scode = excepinfo[5]
        if type(scode) is int and scode != 0:
            return scode
    return None


def _is_task_gone(error: BaseException) -> bool:
    if getattr(error, "winerror", None) == 2:
        return True
    for code in (getattr(error, "hresult", None), _com_scode(error)):
        if type(code) is int and code in _TASK_NOT_RUNNING_SCODES:
            return True
    return False


def _running_state(task: Any) -> tuple[int | None, bool]:
    try:
        refresh = getattr(task, "Refresh", None)
        if callable(refresh):
            refresh()
        state = getattr(task, "State", None)
        return (int(state), False) if state is not None else (None, False)
    except _COM_ERRORS as error:
        return (None, _is_task_gone(error))


def _invoke[T](action: Callable[[], T]) -> T:
    try:
        return action()
    except BaseException as error:
        # 异常回传时，win32com 调用栈中的局部变量也可能持有 COM 代理。
        seen: set[int] = set()
        pending = [error]
        while pending:
            current = pending.pop()
            if id(current) in seen:
                continue
            seen.add(id(current))
            if current.__traceback__ is not None:
                traceback.clear_frames(current.__traceback__)
            for cause in (current.__cause__, current.__context__):
                if cause is not None:
                    pending.append(cause)
        raise


class ScheduledExecutor:
    """仅在启动握手期间保留线程，管道和 Job 仍由调用方接管。"""

    def __init__(self, log: Callable[..., None]) -> None:
        self._log = log
        self._thread = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="desktop-scheduler"
        )
        self._initialized = False
        self._folder: Any = None
        self._name = ""
        self._running: Any = None

    def record_running(self, task: Any) -> None:
        self._running = task

    async def start(self, launch: Callable[[], tuple[Any, str]]) -> None:
        def register() -> None:
            pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
            self._initialized = True
            self._log("scheduler_com_initialized")
            self._folder, self._name = launch()

        await run_in_worker(lambda: _invoke(register), executor=self._thread)

    async def state(self) -> tuple[int | None, bool]:
        return await run_in_worker(
            lambda: _invoke(lambda: _running_state(self._running)),
            executor=self._thread,
        )

    def _stop(self) -> None:
        state, gone = _running_state(self._running)
        if gone or (state is not None and state not in (2, 4)):
            return
        self._running.Stop()
        deadline = time.monotonic() + 5
        while True:
            state, gone = _running_state(self._running)
            if gone or (state is not None and state not in (2, 4)):
                return
            if time.monotonic() >= deadline:
                raise TimeoutError("worker_task_stop_timeout")
            time.sleep(0.05)

    def _cleanup(self, handed_off: bool, failed_stage: str | None) -> None:
        if self._folder is None:
            return
        self._log("scheduled_task_cleanup_started")
        try:
            # 仅本地多用户启动记录运行实例。交接后由 Worker 的 Job 负责终止。
            if self._running is not None and not handed_off:
                try:
                    self._stop()
                except (*_COM_ERRORS, TimeoutError) as error:
                    if not _is_task_gone(error):
                        self._log(
                            "scheduler_cleanup_failed",
                            stage="scheduler_cleanup",
                            cleanupStep="stop_task",
                            launchStage=failed_stage,
                            **error_fields(error),
                        )
                        raise SessionCleanupUnconfirmed(
                            "local_worker_start_cleanup_unverified"
                        ) from error
        finally:
            try:
                self._folder.DeleteTask(self._name, 0)
                self._log("scheduled_task_removed")
            except Exception as error:
                if not _is_task_gone(error):
                    self._log(
                        "scheduler_cleanup_failed",
                        stage="scheduler_cleanup",
                        launchStage=failed_stage,
                        **error_fields(error),
                    )
                    if failed_stage is None:
                        raise

    async def close(
        self, *, handed_off: bool = False, failed_stage: str | None = None
    ) -> None:
        def release() -> None:
            if not self._initialized:
                return
            try:
                _invoke(lambda: self._cleanup(handed_off, failed_stage))
            finally:
                self._running = self._folder = None
                pythoncom.CoUninitialize()
                self._log("scheduler_com_released")

        try:
            await run_in_worker(release, executor=self._thread)
        finally:
            self._thread.shutdown()
            self._log("scheduler_thread_finished")
