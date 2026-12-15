"""远端账号配置和逐人设备票的生命周期。"""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.config import ConfigCollection, collection
from app.execution_session.errors import SessionUnavailable, SessionUnsupported
from app.execution_session.remote_runner import RemoteL3Runner
from app.execution_session.rpc_bridge import Accounts
from app.models.config import ScriptEntry, UserEntry
from app.models.task import TaskItem, TaskScriptItem, TaskUserItem
from app.plugin.base.game import DeviceSubscribeError
from app.task.user_expander import UserExpander
from tests.support.history import store as store


class LeaseUser(UserEntry):
    pass


class LeaseScript(ScriptEntry):
    users: ConfigCollection[LeaseUser] = collection(LeaseUser)


async def make_runner():
    entry = LeaseScript.build(uid=uuid4())
    await entry.activate()
    ids = [
        entry.users.add(LeaseUser, payload={"info": {"name": name}})
        for name in ("账号 A", "账号 B")
    ]
    await entry.users.commit()
    task = TaskItem.build()
    await task.activate()
    sid = task.scripts.add(
        TaskScriptItem,
        payload={"info": {"name": "测试托管", "script_id": str(entry.uid)}},
    )
    await task.scripts.commit()
    script = task.scripts[sid]
    for name, uid in zip(("账号 A", "账号 B"), ids, strict=True):
        script.users.add(
            TaskUserItem, payload={"info": {"name": name, "user_id": str(uid)}}
        )
    await script.users.commit()
    return task, entry, script, RemoteL3Runner(script, entry)


class Loopback:
    def __init__(self, runner):
        self.runner = runner
        self.statistics = set()

    async def call(self, method, **data):
        return await self.runner.dispatch(method, data)


@pytest.mark.asyncio
async def test_group_accounts_use_same_device_in_sequence(monkeypatch):
    task, entry, script, runner = await make_runner()
    assert script.task_info is task
    users = tuple(script.users.values())
    owner = None
    events = []

    async def reserve(uid, config, **_):
        nonlocal owner
        if owner is not None:
            raise DeviceSubscribeError("同一客户端设备正忙")
        assert entry.users[config.uid].is_locked
        owner = uid
        events.append(("acquire", uid))
        return None

    async def release(uid):
        nonlocal owner
        if owner == uid:
            events.append(("release", uid))
            owner = None

    monkeypatch.setattr(runner.games, "reserve", reserve)
    monkeypatch.setattr(runner.games, "release", release)
    monkeypatch.setattr(
        "app.task.user_expander.acquire_configured_device",
        AsyncMock(return_value=(None, None)),
    )
    worker_entry = LeaseScript.build(uid=entry.uid)
    await worker_entry.activate()
    accounts = Accounts(Loopback(runner), LeaseUser, script_entry=worker_entry)

    class GroupExpander(UserExpander):
        def build_worker(self, user, config, *, device=None):
            return SimpleNamespace(expander=self, user_info=user, user_config=config)

        async def spawn(self, worker):
            assert owner == str(worker.user_info.uid)
            await worker.user_info.set_state(status="完成")

    expander = GroupExpander(script, worker_entry)
    expander.account_scope = accounts.open
    expander.account_game_scope = accounts.game
    async with accounts.group(users) as snapshots:
        assert len(snapshots) == 2
        assert not events
        expander.group_entries = snapshots
        await expander.dispatch_users(users)
        assert all(user.status == "完成" for user in users)
        assert owner is None
        assert all(account.is_locked for account in entry.users.values())
    assert events == [
        (event, str(user.uid)) for user in users for event in ("acquire", "release")
    ]
    assert not any(account.is_locked for account in entry.users.values())


@pytest.mark.asyncio
@pytest.mark.parametrize("group", [False, True])
@pytest.mark.parametrize("stage", ["plan", "device"])
async def test_first_resource_failure_persists_once_before_release(
    group, stage, store, monkeypatch
):
    from app.task import history_core

    task, entry, script, runner = await make_runner()
    assert script.task_info is task
    first, second = tuple(script.users.values())
    uid = str(first.uid)

    async def record(record):
        assert entry.users[first.info.user_id].is_locked
        return await store.record(record)

    monkeypatch.setattr(history_core.History, "record", record)

    async def plans(config):
        if stage == "plan" and str(config.uid) == first.info.user_id:
            raise SessionUnsupported("引用的计划已删除")
        return {}

    reserve = AsyncMock(
        side_effect=DeviceSubscribeError("客户端设备申请失败")
        if stage == "device"
        else None
    )
    monkeypatch.setattr(runner, "_referenced_plans", plans)
    monkeypatch.setattr(runner.games, "reserve", reserve)
    if group:
        rows = await runner.dispatch(
            "try_group", {"uids": [str(first.uid), str(second.uid)]}
        )
        assert rows[str(second.uid)]["snapshot"]
        row = rows[uid]
    else:
        row = await runner.dispatch("try_user", {"uid": uid})
    reserve.assert_not_awaited()
    if stage == "device":
        assert "snapshot" in row
        row = await runner.dispatch("acquire_user_game", {"uid": uid})
        await runner.dispatch("release_user", {"uid": uid})
    assert "unsupported" in row
    assert not entry.users[first.info.user_id].is_locked
    assert not runner.games.tickets
    with pytest.raises(SessionUnavailable):
        await runner.dispatch("user_history", {"uid": uid, "records": [{}]})
    if group:
        await runner.dispatch("release_user", {"uid": str(second.uid)})

    today = datetime.now(timezone.utc).date()
    buckets = await store.search(start_date=today, end_date=today, mode="DAILY")
    (item,) = buckets[today.isoformat()][first.info.name].index
    result = await store.get_detail(record_id=item.id)
    assert result.status == "error"
    assert row["unsupported"] in result.message
    assert result.script_name == script.info.name
    assert result.attachments == []
    assert not any(account.is_locked for account in entry.users.values())
