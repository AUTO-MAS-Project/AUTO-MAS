"""任务根归属、设备与串行闸门的统一等待，以及取消交接。"""

import asyncio
from dataclasses import dataclass, field
from uuid import UUID, uuid4

import pytest
import pytest_asyncio

from app.config import ConfigCollection, LockTicket
from app.core.game_manager import _GameManager
from app.models.config.game import GameDeviceEntry, GameEntry
from app.plugin.base.game import DeviceHandle, DeviceSubscribeError, GameControl


class VendorControl(GameControl):
    async def refresh(self) -> None:
        pass

    async def open(self, device_uid: UUID, *, ticket: LockTicket) -> None:
        self.check_subscription(device_uid, ticket)

    close = show = hide = minimize = maximize = open


@dataclass
class SubscriptionWorld:
    manager: _GameManager
    games: ConfigCollection[GameEntry]
    tickets: list[LockTicket] = field(default_factory=list)
    pending: list[asyncio.Task] = field(default_factory=list)

    async def acquire(
        self, root: UUID, game_index: int = 0, device_index: int = 0
    ) -> tuple[LockTicket, DeviceHandle]:
        game = tuple(self.games.values())[game_index]
        control, ticket = await self.manager.subscribe(game.uid, subscriber_id=root)
        self.tickets.append(ticket)
        device = tuple(game.devices.values())[device_index]
        handle = await control.subscribe_device(ticket, device.uid, str(root))
        return ticket, handle

    async def enqueue(self, root: UUID, game_index: int = 0, device_index: int = 0):
        task = asyncio.create_task(self.acquire(root, game_index, device_index))
        self.pending.append(task)
        await asyncio.sleep(0)
        return task


@pytest_asyncio.fixture
async def world(monkeypatch):
    from app.core import Config

    games = ConfigCollection.build(GameEntry)
    await games.activate()
    for concurrent in (True, False, False):
        games.add(GameEntry, payload={"info": {"concurrent_execution": concurrent}})
    await games.commit()
    for game in games.values():
        for index in range(3):
            game.devices.add(GameDeviceEntry, payload={"info": {"index": str(index)}})
        await game.devices.commit()
        _GameManager.create_control(config=game, control_class=VendorControl)
    monkeypatch.setattr(Config, "GameConfig", games)
    state = SubscriptionWorld(_GameManager(), games)
    try:
        yield state
    finally:
        for pending in state.pending:
            pending.cancel()
        await asyncio.gather(*state.pending, return_exceptions=True)
        for ticket in reversed(state.tickets):
            await state.manager.unsubscribe(ticket)


@pytest.mark.asyncio
async def test_same_root_rejects_mutex_but_can_hold_independent_devices(world):
    root = uuid4()
    _, first = await world.acquire(root, device_index=0)
    _, independent = await world.acquire(root, device_index=1)
    with pytest.raises(DeviceSubscribeError) as rejected:
        await world.acquire(root, device_index=0)
    assert rejected.value.reason == "same_subscriber_conflict"
    assert str(root) in str(rejected.value)
    await first.open()
    await independent.open()


@pytest.mark.asyncio
async def test_same_root_cannot_reuse_serial_gate_for_a_different_game(world):
    root = uuid4()
    _, held = await world.acquire(root, game_index=1)
    with pytest.raises(DeviceSubscribeError) as rejected:
        await world.acquire(root, game_index=2)
    assert rejected.value.reason == "same_subscriber_conflict"
    await held.open()


@pytest.mark.asyncio
@pytest.mark.parametrize("release_parent_first", [False, True])
async def test_account_switch_holds_serial_gate_until_both_games_release(
    world, monkeypatch, release_parent_first
):
    monkeypatch.setattr(GameEntry, "serial_account_switch", True)
    _, parent, other = tuple(world.games.values())
    for game in (parent, other):
        game.info.type = "client"
        await game.commit()
    root = uuid4()
    first, _ = await world.acquire(root, game_index=1)
    pending = await world.enqueue(uuid4(), game_index=2)
    second, _ = await world.acquire(root, game_index=2)
    with pytest.raises(DeviceSubscribeError, match="同一订阅者"):
        await world.acquire(root, game_index=1, device_index=1)
    earlier, last = (first, second) if release_parent_first else (second, first)
    await world.manager.unsubscribe(earlier)
    await asyncio.sleep(0)
    assert not pending.done()
    await world.manager.unsubscribe(last)
    _, device = await asyncio.wait_for(pending, timeout=1)
    await device.open()


@pytest.mark.asyncio
async def test_queued_same_root_siblings_cannot_both_acquire_the_device(world):
    _, held = await world.acquire(uuid4())
    root = uuid4()
    first = await world.enqueue(root)
    duplicate = await world.enqueue(root)
    await held.release()
    _, acquired = await asyncio.wait_for(first, timeout=1)
    with pytest.raises(DeviceSubscribeError) as rejected:
        await asyncio.wait_for(duplicate, timeout=1)
    assert rejected.value.reason == "same_subscriber_conflict"
    await acquired.open()


@pytest.mark.asyncio
async def test_device_wait_cancel_and_handoff_cancel_leave_next_request_runnable(world):
    _, held = await world.acquire(uuid4())
    cancelled = await world.enqueue(uuid4())
    handed_off = await world.enqueue(uuid4())
    assert not cancelled.done() and not handed_off.done()
    cancelled.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancelled
    assert not handed_off.done()
    await held.release()
    handed_off.cancel()
    with pytest.raises(asyncio.CancelledError):
        await handed_off
    _, following = await asyncio.wait_for(world.acquire(uuid4()), timeout=1)
    await following.open()


@pytest.mark.asyncio
async def test_three_task_wait_cycle_rejects_only_latest_request(world):
    first_root, second_root, third_root = uuid4(), uuid4(), uuid4()
    _, first = await world.acquire(first_root, device_index=0)
    _, second = await world.acquire(second_root, device_index=1)
    _, third = await world.acquire(third_root, device_index=2)
    first_wait = await world.enqueue(first_root, device_index=1)
    second_wait = await world.enqueue(second_root, device_index=2)
    with pytest.raises(DeviceSubscribeError) as rejected:
        await world.acquire(third_root, device_index=0)
    assert rejected.value.reason == "wait_cycle"
    assert all(
        str(root) in str(rejected.value)
        for root in (first_root, second_root, third_root)
    )
    assert "等待环" in str(rejected.value)
    await third.open()
    await third.release()
    _, acquired_by_second = await asyncio.wait_for(second_wait, timeout=1)
    await acquired_by_second.open()
    await second.release()
    _, acquired_by_first = await asyncio.wait_for(first_wait, timeout=1)
    await acquired_by_first.open()
    await first.open()


@pytest.mark.asyncio
async def test_device_and_serial_gate_share_wait_cycle_detection(world):
    first_root, second_root = uuid4(), uuid4()
    _, first = await world.acquire(first_root)
    second_ticket, second = await world.acquire(second_root, game_index=1)
    waiting = await world.enqueue(first_root, game_index=2)
    with pytest.raises(DeviceSubscribeError) as rejected:
        await world.acquire(second_root)
    assert rejected.value.reason == "wait_cycle"
    assert "serial" in str(rejected.value) and "device" in str(rejected.value)
    await first.open()
    await second.open()
    await world.manager.unsubscribe(second_ticket)
    _, acquired = await asyncio.wait_for(waiting, timeout=1)
    await acquired.open()


@pytest.mark.asyncio
async def test_fifo_predecessor_participates_in_wait_cycle_detection(world):
    first_root, queued_root = uuid4(), uuid4()
    await world.acquire(first_root)
    await world.acquire(uuid4(), game_index=1)
    queued = await world.enqueue(queued_root, game_index=2)
    later = await world.enqueue(first_root, game_index=1)
    assert not queued.done() and not later.done()
    with pytest.raises(DeviceSubscribeError) as rejected:
        await world.acquire(queued_root)
    assert rejected.value.reason == "wait_cycle"


@pytest.mark.asyncio
async def test_cancelling_one_request_does_not_erase_same_roots_other_wait(world):
    first_root, second_root, waiting_root = uuid4(), uuid4(), uuid4()
    await world.acquire(first_root, device_index=0)
    await world.acquire(second_root, device_index=1)
    await world.acquire(waiting_root, device_index=2)
    cancelled = await world.enqueue(waiting_root, device_index=0)
    remaining = await world.enqueue(waiting_root, device_index=1)
    cancelled.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancelled
    with pytest.raises(DeviceSubscribeError) as rejected:
        await world.acquire(second_root, device_index=2)
    assert rejected.value.reason == "wait_cycle"
    assert not remaining.done()


@pytest.mark.asyncio
async def test_game_missing_before_subscription_and_removed_while_waiting_are_distinct(
    world,
):
    with pytest.raises(DeviceSubscribeError) as missing:
        await world.manager.subscribe(uuid4(), subscriber_id=uuid4())
    assert missing.value.reason == "game_missing"
    held, _ = await world.acquire(uuid4(), game_index=1)
    waiting = await world.enqueue(uuid4(), game_index=2)
    game = tuple(world.games.values())[2]
    world.games.remove(game.uid)
    await world.games.commit()
    await world.manager.unsubscribe(held)
    with pytest.raises(DeviceSubscribeError) as removed:
        await asyncio.wait_for(waiting, timeout=1)
    assert removed.value.reason == "game_changed"
    _, following = await asyncio.wait_for(
        world.acquire(uuid4(), game_index=1), timeout=1
    )
    await following.open()


@pytest.mark.asyncio
async def test_device_removed_during_wait_returns_failure_and_releases_occupancy(world):
    held, _ = await world.acquire(uuid4())
    waiting = await world.enqueue(uuid4())
    game = tuple(world.games.values())[0]
    device = tuple(game.devices.values())[0]
    game.devices.remove(device.uid)
    await game.devices.commit()
    await world.manager.unsubscribe(held)
    with pytest.raises(DeviceSubscribeError) as removed:
        await asyncio.wait_for(waiting, timeout=1)
    assert removed.value.reason == "device_missing"
    _, other_device = await asyncio.wait_for(world.acquire(uuid4()), timeout=1)
    await other_device.open()


@pytest.mark.asyncio
async def test_remote_client_reserves_without_local_device_hooks(world, monkeypatch):
    from unittest.mock import AsyncMock

    game = next(iter(world.games.values()))
    game.info.type = "client"
    await game.commit()
    device = next(iter(game.devices.values()))
    prepare, restore = AsyncMock(), AsyncMock()
    monkeypatch.setattr(game._control, "_on_device_subscribed", prepare)
    monkeypatch.setattr(game._control, "_on_device_unsubscribed", restore)
    _, ticket = await world.manager.reserve_remote_client(
        game.uid, device.uid, subscriber_id=uuid4(), usage="远程托管"
    )
    waiting = await world.enqueue(uuid4())
    assert not waiting.done()
    await world.manager.unsubscribe(ticket)
    prepare.assert_not_awaited()
    restore.assert_not_awaited()
    _, handle = await asyncio.wait_for(waiting, 1)
    await handle.open()
    prepare.assert_awaited_once()
    emulator = tuple(world.games.values())[1]
    with pytest.raises(TypeError):
        await world.manager.reserve_remote_client(
            emulator.uid, device.uid, subscriber_id=uuid4(), usage="账号覆写"
        )
