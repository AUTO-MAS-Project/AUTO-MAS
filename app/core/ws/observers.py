"""Read-only web subscribers to the host's frontend event stream."""

from asyncio import Queue, QueueFull
from collections.abc import Iterator
from contextlib import contextmanager

from pydantic import JsonValue

from . import protocol

WebEvent = dict[str, JsonValue]
_OBSERVERS: set[Queue[WebEvent | None]] = set()
_LOCAL_ONLY = {
    protocol.BACKEND_SHUTDOWN_READY,
    protocol.DESKTOP_SESSION_LOGIN_NEEDED,
    protocol.FRONTEND_CLOSE_REQUESTED,
    protocol.FRONTEND_RESTART_REQUESTED,
    protocol.DISPLAY_DETACH_PROMPT,
    protocol.DISPLAY_DETACH_PROMPT_CLOSED,
}


@contextmanager
def observe() -> Iterator[Queue[WebEvent | None]]:
    queue: Queue[WebEvent | None] = Queue(maxsize=128)
    _OBSERVERS.add(queue)
    try:
        yield queue
    finally:
        _OBSERVERS.discard(queue)


def publish_to_observers(event: WebEvent) -> None:
    if event["type"] in _LOCAL_ONLY:
        return

    for queue in tuple(_OBSERVERS):
        try:
            queue.put_nowait(event)
        except QueueFull:
            # Force a fresh snapshot after reconnect when a browser falls behind.
            _OBSERVERS.discard(queue)
            while not queue.empty():
                queue.get_nowait()
            queue.put_nowait(None)
