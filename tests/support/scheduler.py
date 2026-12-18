"""Task scheduler fixtures shared by core and task regression tests."""

import asyncio
from contextlib import nullcontext
from unittest.mock import AsyncMock, MagicMock

import pytest_asyncio

from app.config import ConfigCollection, config_manager
from app.core import Config
from app.core.background_tasks import BackgroundTaskRegistry
from app.core.task_manager import _TaskManager
from app.models.config import (
    GeneralConfig,
    GeneralUserConfig,
    QueueConfig,
    ScriptConfigType,
)
from app.task.legacy import TaskExecuteBase


async def create_runtime_tree(*, script_id="script", user_id="user"):
    """建立不启动执行器的真实运行树，供预下载状态和路径发布回归共用。"""
    from app.models.task import TaskItem, TaskScriptItem, TaskUserItem

    root = TaskItem()
    await root.activate()
    sid = root.scripts.add(
        TaskScriptItem, payload={"info": {"script_id": script_id, "name": "Script"}}
    )
    await root.scripts.commit()
    script = root.scripts[sid]
    uid = script.users.add(
        TaskUserItem, payload={"info": {"user_id": user_id, "name": "User"}}
    )
    await script.users.commit()
    await root.set_current_index(0)
    return root, script, script.users[uid]


class Builtin(TaskExecuteBase):
    def __init__(self, script):
        super().__init__()
        self.script_info = script
        self.task_info = script.task_info

    async def main_task(self):
        for user in self.script_info.users.values():
            await user.set_state(status="完成")
        await self.script_info.set_state(status="完成")

    async def final_task(self):
        pass

    async def on_crash(self, exc):
        raise exc


@pytest_asyncio.fixture
async def scheduler(monkeypatch):
    scripts = ConfigCollection[ScriptConfigType].build([GeneralConfig])
    queues = ConfigCollection[QueueConfig].build([QueueConfig])
    await scripts.activate()
    await queues.activate()
    sid = scripts.add(GeneralConfig, payload={"Info": {"Name": "script"}})
    await scripts.commit()
    for name in ("first", "second"):
        scripts[sid].UserData.add(
            GeneralUserConfig,
            payload={"Info": {"Name": name, "Status": True, "RemainedDay": -1}},
        )
    await scripts[sid].UserData.commit()
    manager = _TaskManager()
    manager.bind_manager_factories({GeneralConfig: lambda script: Builtin(script)})
    notify = MagicMock()
    notify.task_notification_batch.side_effect = lambda **kwargs: nullcontext()
    background = BackgroundTaskRegistry()
    import app.core as core_module
    from app.core import task_manager as task_manager_module
    from app.core.power import _PowerManager
    from app.core.timer import MainTimer
    from app.core.ws import Publisher
    from app.task import prefetch as prefetch_module
    from app.task import script_expander as script_expander_module

    power = _PowerManager()
    # 使用 monkeypatch 与用例体内的 monkeypatch.setattr 共享 LIFO 撤销栈，
    # 避免 patch 与 monkeypatch 拆卸顺序交错把 Publisher.send 等全局属性永久留在 Mock 上。
    monkeypatch.setattr(task_manager_module, "TaskManager", manager)
    monkeypatch.setattr(core_module, "Power", power)
    monkeypatch.setattr(core_module, "BackgroundTaskManager", background)
    monkeypatch.setattr(prefetch_module, "BackgroundTaskManager", background)
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    monkeypatch.setattr(Config, "QueueConfig", queues)
    monkeypatch.setitem(config_manager._collections, "ScriptConfig", scripts)
    monkeypatch.setattr(script_expander_module, "Notify", notify)
    monkeypatch.setattr(Publisher, "send", AsyncMock(return_value=True))
    monkeypatch.setattr(MainTimer, "schedule_community_for_task", MagicMock())
    try:
        yield manager, scripts, queues, sid
    finally:
        for run in list(manager._running.values()):
            await asyncio.wait_for(run.stop(), 3)
        await power.cancel_power_task()
        assert await background.shutdown(timeout=3)
