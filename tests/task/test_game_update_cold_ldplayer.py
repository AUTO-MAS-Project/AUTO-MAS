"""在更新任务拿到版本前，才等自己刚启动的雷电；不得阻塞其它设备。"""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.models.emulator import DeviceInfo, DeviceRef, DeviceStatus
from app.models.task import ScriptItem
from app.task.game import BoundEmulator
from app.task.game_update import EmulatorGameUpdateTask
from app.utils import ProcessRunner, game_apk
from app.utils.common.game_update import GameUpdateResult
from app.utils.common.process.runner import ProcessResult

SERIAL = "emulator-5564"
ADB = Path("ldplayer/adb.exe")
PACKAGE = "com.example.game"


def make_task(vendor="ldplayer", initial=DeviceStatus.OFFLINE, *, private=None):
    device = Mock(spec=BoundEmulator)
    device.device_uid = "bound-instance"
    device.getStatus.return_value = initial
    device.open.return_value = DeviceInfo("instance", DeviceStatus.ONLINE, SERIAL)
    device.resolve_device.return_value = DeviceRef(vendor, "ldconsole.exe", "5")
    device.host_adb.return_value = private
    device.get_adb_path.return_value = ADB
    config = SimpleNamespace(
        run=SimpleNamespace(game_update_time_limit=1, if_auto_install_game_apk=False)
    )

    async def check(*, adb_path, adb_address, package_name, **kwargs):
        version = await game_apk.get_installed_client_version(
            adb_path, adb_address, package_name
        )
        return GameUpdateResult(
            "UpToDate" if version else "Skipped", version or "not found"
        )

    task = EmulatorGameUpdateTask(
        script_info=Mock(spec=ScriptItem),
        script_config=config,
        emulator_manager=device,
        server="Official",
        package_name=PACKAGE,
        checker=check,
    )
    return task, device


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("vendor", "initial", "online", "should_wait"),
    [
        ("ldplayer", DeviceStatus.OFFLINE, False, True),
        ("ldplayer", DeviceStatus.OFFLINE, True, True),
        ("ldplayer", DeviceStatus.ONLINE, True, False),
        ("general", DeviceStatus.OFFLINE, True, False),
    ],
)
async def test_update_uses_returned_serial_after_cold_start(
    monkeypatch, vendor, initial, online, should_wait
):
    task, _ = make_task(vendor, initial)
    commands = []

    async def run(program, *args, timeout, **options):
        nonlocal online
        assert program == ADB and args[:2] == ("-s", SERIAL)
        commands.append(args[2:])
        if args[2:] == ("wait-for-device",):
            assert timeout == 30
            online = True
            return ProcessResult("", "", 0)
        assert args[2:] == ("shell", "dumpsys", "package", PACKAGE)
        if not online:
            return ProcessResult(f"adb.exe: device '{SERIAL}' not found", "", 1)
        return ProcessResult("versionName=2.3.1\nversionCode=8", "", 0)

    monkeypatch.setattr(ProcessRunner, "run_process", run)

    await task.main_task()
    assert task.result == GameUpdateResult("UpToDate", "2.3.1")
    assert commands == ([("wait-for-device",)] if should_wait else []) + [
        ("shell", "dumpsys", "package", PACKAGE)
    ]


@pytest.mark.asyncio
async def test_private_device_keeps_its_own_transport(monkeypatch):
    private = AsyncMock(return_value=(0, "versionName=2.3.1"))
    task, _ = make_task("avd", private=private)
    public = AsyncMock()
    monkeypatch.setattr(ProcessRunner, "run_process", public)
    await task.main_task()
    assert task.result == GameUpdateResult("UpToDate", "2.3.1")
    public.assert_not_awaited()


@pytest.mark.asyncio
async def test_failed_start_never_waits_for_adb(monkeypatch):
    task, device = make_task()
    device.open.side_effect = RuntimeError("startup failed")
    public = AsyncMock()
    monkeypatch.setattr(ProcessRunner, "run_process", public)
    with pytest.raises(RuntimeError, match="startup failed"):
        await task.main_task()
    public.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancel_during_wait_does_not_run_checker(monkeypatch):
    task, _ = make_task()

    async def run(program, *args, **options):
        assert args == ("-s", SERIAL, "wait-for-device")
        asyncio.get_running_loop().call_soon(asyncio.current_task().cancel)
        await asyncio.Event().wait()

    monkeypatch.setattr(ProcessRunner, "run_process", run)
    async with asyncio.timeout(1):
        with pytest.raises(asyncio.CancelledError):
            await asyncio.create_task(task.main_task())
    assert task.result is None


@pytest.mark.asyncio
async def test_readiness_timeout_still_uses_original_checker(monkeypatch):
    task, _ = make_task()
    public = AsyncMock(
        side_effect=[
            TimeoutError(),
            ProcessResult(f"adb.exe: device '{SERIAL}' not found", "", 1),
        ]
    )
    monkeypatch.setattr(ProcessRunner, "run_process", public)
    await task.main_task()
    assert task.result.status == "Skipped"
    assert [call.args[3:] for call in public.await_args_list] == [
        ("wait-for-device",),
        ("shell", "dumpsys", "package", PACKAGE),
    ]
