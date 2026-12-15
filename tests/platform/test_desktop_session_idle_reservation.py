"""空闲检查必须等最后一个分身任务结束，然后挡住竞争派发。"""

import sys
from types import ModuleType
from uuid import uuid4

import pytest

from app.core.desktop_session.lifecycle import (
    DesktopSessionConflict,
    _DesktopSessionLifecycle,
)


@pytest.mark.asyncio
async def test_only_final_task_can_reserve_idle_close_under_competing_admission(
    monkeypatch,
):
    from app.core import TaskManager

    native = ModuleType("app.utils.windows.desktop_session.native")
    native.child_session = lambda: 7
    inventory = ModuleType("app.utils.windows.desktop_session.inventory")
    inventory.has_unmanaged_processes = lambda _: False
    monkeypatch.setitem(sys.modules, native.__name__, native)
    monkeypatch.setitem(sys.modules, inventory.__name__, inventory)

    service = _DesktopSessionLifecycle()
    service.set_process_scope(session_id=7, connecting=False)
    first, second, attempt = uuid4(), uuid4(), uuid4()
    tasks = {first: object(), second: object()}
    service.task_ids.update(tasks)
    monkeypatch.setattr(type(TaskManager), "task_info", property(lambda _: tasks))

    tasks.pop(first)
    assert await service.close_status(7, "idle", attempt_id=attempt) == (
        True,
        False,
        False,
    )
    tasks.pop(second)
    assert await service.close_status(7, "idle", attempt_id=attempt) == (
        False,
        False,
        True,
    )
    with pytest.raises(DesktopSessionConflict, match="正在关闭"):
        await service.dispatch_queues(
            [], preview_only=True, main_session_queue_ids=set()
        )

    # 其他关闭尝试不可抢走当前预约或误把竞争判断成无任务。
    assert await service.close_status(7, "idle", attempt_id=uuid4()) == (
        False,
        None,
        False,
    )
    await service.close_status(7, "release", attempt_id=attempt)
    # 同一次尝试的迟到请求也不能恢复已释放的锁。
    assert await service.close_status(7, "idle", attempt_id=attempt) == (
        False,
        None,
        False,
    )
