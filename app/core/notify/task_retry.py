"""实际进入脚本重试时向已有全局渠道投递简短提醒。"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

from app.task.run_flow import RunPoint, observe_run

if TYPE_CHECKING:
    from app.models.task import TaskItem


@contextmanager
def observe_task_retries(
    owner: object,
    task: "TaskItem",
    script: str,
    account: str,
    *,
    is_cancelled: Callable[[], bool],
) -> Iterator[None]:
    """每个账号运行独立计数；等锁、首次尝试和最终结果不是重试。"""
    from app.core import Notify
    from app.core.notify.localization import read_notification_text
    from app.models.notification import NotifyPayload

    attempts: dict[str, int] = {}

    def observe(source: object, event: RunPoint) -> None:
        if source is not owner or event.state != "entered" or event.attempt is None:
            return
        if event.stage == "attempt" and event.attempt == 1:
            attempts.pop(event.key, None)
        if event.stage != "retry" or event.attempt <= attempts.get(event.key, 1):
            return
        attempts[event.key] = event.attempt
        # Only the host has the current notification policy. A worker's
        # startup snapshot must not suppress fact events after the switch is enabled.
        if is_cancelled() or task.info.status == "cancelled":
            return

        attempt = str(event.attempt)
        if event.limit is not None and event.attempt <= event.limit:
            attempt = f"{attempt}/{event.limit}"
        text = read_notification_text()
        payload = NotifyPayload(
            title=text.retry_title,
            text=text.retry_body.format(
                script=" ".join(script.split())[:100],
                account=" ".join(account.split())[:100],
                attempt=attempt,
            ),
        )
        Notify.submit_task_retry(payload, task_info=task)

    with observe_run(observe):
        yield
