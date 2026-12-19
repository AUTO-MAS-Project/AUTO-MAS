"""Correlate local close diagnostics without using authorization or login data."""

import json
import os
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from queue import Full, Queue
from stat import S_ISREG
from threading import Lock, Thread
from uuid import uuid4

_log_queue: Queue[tuple[Callable[..., None], str, dict[str, object]]] = Queue(128)
_log_worker: Thread | None = None
_log_worker_lock = Lock()
_LOG_CAPACITY = 2 * 1024 * 1024
_MAX_ROW = 2048


def _write_lifecycle_events() -> None:
    while True:
        sink, event, fields = _log_queue.get()
        try:
            sink(event, **fields)
        except Exception:
            # Broken pipes, full disks and logging failures are not close failures.
            pass
        finally:
            _log_queue.task_done()


def start_lifecycle_logging() -> None:
    """Start the background writer at process setup, not on a control request."""
    global _log_worker
    with _log_worker_lock:
        if _log_worker is None:
            with suppress(Exception):
                worker = Thread(
                    target=_write_lifecycle_events,
                    name="session-close-log",
                    daemon=True,
                )
                worker.start()
                _log_worker = worker


def post_lifecycle_log(sink: Callable[..., None], event: str, **fields: object) -> None:
    if _log_worker is not None:
        with suppress(Full):
            _log_queue.put_nowait(
                (sink, event, {"observedAtMs": time.time_ns() // 1_000_000, **fields})
            )


class LifecycleFile:
    """Independent file for the worker only; no application logger or shared locks."""

    def __init__(self, path: Path, **context: object) -> None:
        self._path = path
        self._context = context

    def __call__(self, event: str, **fields: object) -> None:
        row = (
            json.dumps(
                {"event": event, **self._context, **fields},
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
            + b"\n"
        )
        if len(row) > _MAX_ROW:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        try:
            info = self._path.lstat()
        except FileNotFoundError:
            pass
        else:
            if not S_ISREG(info.st_mode):
                return
            if info.st_size + len(row) > _LOG_CAPACITY:
                self._path.replace(self._path.with_name(self._path.name + ".1"))
        with self._path.open("ab", buffering=0) as stream:
            stream.write(row)


# main.py fixes the application working directory before importing app modules.
_backend_log = LifecycleFile(Path.cwd() / "debug" / "desktop-session" / "lifecycle.log")


@dataclass(frozen=True)
class LifecycleTrace:
    source: str
    trace_id: str = field(default_factory=lambda: uuid4().hex)
    started: float = field(default_factory=time.monotonic)

    def emit(self, event: str, **facts: str | int | bool | None) -> None:
        # Never call a sink from the control path. Even a logger with enqueue=True
        # can block its producer after the underlying pipe fills.
        post_lifecycle_log(
            _backend_log,
            event,
            trace=self.trace_id,
            source=self.source,
            backendPid=os.getpid(),
            elapsedMs=round((time.monotonic() - self.started) * 1000),
            **facts,
        )


_current: ContextVar[LifecycleTrace | None] = ContextVar("close_trace", default=None)


@contextmanager
def lifecycle_scope(source: str) -> Iterator[LifecycleTrace]:
    if trace := _current.get():
        yield trace
        return
    with use_lifecycle_trace(LifecycleTrace(source)) as trace:
        yield trace


@contextmanager
def use_lifecycle_trace(trace: LifecycleTrace) -> Iterator[LifecycleTrace]:
    token = _current.set(trace)
    try:
        yield trace
    finally:
        _current.reset(token)


def lifecycle_event(event: str, **facts: str | int | bool | None) -> None:
    if trace := _current.get():
        trace.emit(event, **facts)


def close_reason(reason: str) -> str:
    """Provider failure text is not necessarily an application diagnostic code."""
    if reason in {
        "",
        "close_blocked",
        "close_unverified",
        "host_unavailable",
        "logoff_unconfirmed",
        "session_changed",
        "session_closed",
        "session_closing",
        "work_pending",
    }:
        return reason
    return "other"
