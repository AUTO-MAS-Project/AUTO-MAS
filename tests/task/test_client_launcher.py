"""客户端兼容包装显式借用设备；配置不齐不推断唯一设备。"""

import asyncio
import sys
from pathlib import Path
from uuid import uuid4

import pytest

from app.config import ConfigCollection, config_manager
from app.core import Config
from app.core.game_manager import _GameManager
from app.models.config import ScriptEntry
from app.models.config.game import GameDeviceEntry, GameEntry
from app.plugin.base.client import ClientControl
from app.task.client import ClientProcess, client_executable_path, client_launcher_path
from app.task.game import acquire_configured_device
from app.utils import ProcessManager


class _LocalClient(ClientControl[GameEntry, GameDeviceEntry]):
    @property
    def executable_path(self) -> Path:
        return Path(sys.executable)

    @property
    def launcher_path(self) -> Path:
        return self.executable_path

    async def refresh(self):
        if not self.config.devices:
            self.config.devices.add(GameDeviceEntry)
            await self.config.devices.commit()

    def checked_process(self, uid, *, ticket):
        self.check_subscription(uid, ticket)
        return ProcessManager()

    async def open(self, device_uid, *, ticket):
        self.check_subscription(device_uid, ticket)

    close = show = hide = minimize = maximize = open

    async def process_operation(self, uid, *args, ticket, **kwargs):
        self.check_subscription(uid, ticket)

    start_process = track_process = stop_process = start_protocol = process_operation


async def _open_test_launcher(marker: Path, device=None) -> None:
    await ClientProcess(device).open_launcher(
        Path(sys.executable),
        "-c",
        "from pathlib import Path; import sys; Path(sys.argv[1]).touch()",
        str(marker),
    )
    async with asyncio.timeout(5):
        while not marker.exists():
            await asyncio.sleep(0.05)


@pytest.mark.asyncio
async def test_unbound_client_can_open_launcher(tmp_path):
    await _open_test_launcher(tmp_path / "launcher-started")


@pytest.mark.asyncio
async def test_client_path_queries_do_not_read_an_emulator_as_a_client():
    from app.models.config.game import TRIGGER_TICKET
    from app.plugin.base.game import DeviceHandle

    game = GameEntry.build(payload={"info": {"type": "emulator"}})
    await game.activate()
    control = _GameManager.create_control(config=game, control_class=_LocalClient)
    handle = DeviceHandle(control=control, ticket=TRIGGER_TICKET, device_uid=uuid4())
    config = ScriptEntry.build()
    assert client_executable_path(config, device=handle) is None
    assert client_launcher_path(config, device=handle) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("device_count", [1, 2])
async def test_client_without_explicit_device_does_not_subscribe(
    monkeypatch, tmp_path, device_count
):
    games = ConfigCollection[GameEntry].build([GameEntry])
    await games.activate()
    uid = games.add(GameEntry, payload={"info": {"type": "client"}})
    await games.commit()
    game = games[uid]
    control = _GameManager.create_control(config=game, control_class=_LocalClient)
    for index in range(device_count):
        game.devices.add(GameDeviceEntry, payload={"info": {"index": str(index)}})
    await game.devices.commit()
    monkeypatch.setitem(config_manager._collections, "games", games)
    monkeypatch.setattr(Config, "GameConfig", games)
    config = ScriptEntry.build(payload={"game": {"game_id": str(uid)}})
    await config.activate()
    ticket, device = await acquire_configured_device(
        config, subscriber_id=uuid4(), usage="test"
    )
    assert ticket is None and device is None
    assert all(control.device_usage(key) is None for key in game.devices.keys())
    assert not game.is_locked
    await _open_test_launcher(tmp_path / "launcher-started")


@pytest.mark.asyncio
async def test_client_wrapper_rejects_operations_after_its_explicit_ticket_is_released(
    monkeypatch, tmp_path
):
    from app.plugin.base.game import DeviceSubscribeError

    games = ConfigCollection.build(GameEntry)
    await games.activate()
    uid = games.add(GameEntry, payload={"info": {"type": "client"}})
    await games.commit()
    game = games[uid]
    _GameManager.create_control(config=game, control_class=_LocalClient)
    device_uid = game.devices.add(GameDeviceEntry)
    await game.devices.commit()
    monkeypatch.setitem(config_manager._collections, "games", games)
    monkeypatch.setattr(Config, "GameConfig", games)
    manager = _GameManager()
    monkeypatch.setattr("app.core.GameManager", manager)
    config = ScriptEntry.build(
        payload={"game": {"game_id": str(uid), "device_id": str(device_uid)}}
    )
    await config.activate()
    ticket, device = await acquire_configured_device(
        config, subscriber_id=uuid4(), usage="test"
    )
    try:
        await _open_test_launcher(tmp_path / "launcher-started", device)
    finally:
        await manager.unsubscribe(ticket)
    rejected = tmp_path / "must-not-start"
    with pytest.raises(DeviceSubscribeError):
        await _open_test_launcher(rejected, device)
    assert not rejected.exists()
