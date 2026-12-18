"""在不占用子执行器控制管道和等待预算的情况下记录本地诊断。"""

import threading
from collections.abc import Callable
from queue import Full, Queue

type _Event = tuple[Callable[..., None], str, dict[str, object]]


class WorkerDiagnosticWriter:
    """一个进程共享一个有界写队列，拥塞时仅丢诊断，不等待磁盘。"""

    def __init__(self, capacity: int = 128) -> None:
        self._events: Queue[_Event] = Queue(maxsize=capacity)
        self._start_lock = threading.Lock()
        self._started = False

    def start(self) -> None:
        if self._started or not self._start_lock.acquire(blocking=False):
            return
        try:
            if not self._started:
                try:
                    threading.Thread(
                        target=self._write,
                        name="desktop-worker-diagnostics",
                        daemon=True,
                    ).start()
                except RuntimeError:
                    return
                self._started = True
        finally:
            self._start_lock.release()

    def enqueue(
        self, sink: Callable[..., None], event: str, fields: dict[str, object]
    ) -> bool:
        if not self._started:
            return False
        try:
            self._events.put_nowait((sink, event, fields))
        except Full:
            return False
        return True

    def _write(self) -> None:
        while True:
            sink, event, fields = self._events.get()
            try:
                sink(event, **fields)
            except Exception:
                # 本地日志写入失败不能反馈到任务控制流。
                pass
            finally:
                self._events.task_done()


_writer = WorkerDiagnosticWriter()


class QueuedWorkerLog:
    """由阶段入口预热；每条事件只做内存入队，不在退出路径等待刷盘。"""

    def __init__(self, sink: Callable[..., None]) -> None:
        self._sink = sink
        _writer.start()

    def __call__(self, event: str, **fields: object) -> None:
        _writer.enqueue(self._sink, event, fields)
