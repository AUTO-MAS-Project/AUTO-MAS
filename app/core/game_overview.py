"""总览只观察已登记设备和已连接的桌面分身；每条订阅拥有自己的采集资源。"""

import asyncio
import base64
import os
import sys
from collections.abc import AsyncIterator
from uuid import UUID

import anyio

from app.core import Config
from app.core.desktop_session.lifecycle import (
    DesktopSessionConflict,
    DesktopSessionLifecycle,
)
from app.core.plugin import Plugin
from app.models.config.game import GameEntry, is_deleted_device
from app.models.emulator import DeviceStatus
from app.plugin.base.emulator import EmulatorControl
from app.plugin.errors import PluginBusyError


async def _running_devices(entry: GameEntry) -> list[dict]:
    try:
        with Plugin.observe_game_adapter(entry) as control:
            if not isinstance(control, EmulatorControl):
                return []
            try:
                statuses = await asyncio.wait_for(
                    control.overview_statuses(), timeout=5
                )
                observer_ready = True
            except (OSError, RuntimeError, ValueError):
                statuses = await EmulatorControl.overview_statuses(control)
                observer_ready = False
            return [
                {
                    "gameId": str(entry.uid),
                    "deviceId": str(device.uid),
                    "name": device.info.name,
                    "installation": entry.info.name,
                    "preview": observer_ready and control.supports_preview(device.uid),
                }
                for device in control.config.devices.values()
                if not is_deleted_device(device)
                and statuses.get(device.info.index) == DeviceStatus.ONLINE
            ]
    except PluginBusyError:
        return []


async def list_running_devices() -> list[dict]:
    groups = await asyncio.gather(
        *(_running_devices(entry) for entry in list(Config.GameConfig.values()))
    )
    return [device for group in groups for device in group]


def open_device_preview(game_id: UUID, device_id: UUID) -> AsyncIterator[bytes]:
    from app.utils.common.thumbnail import encode_thumbnail

    game = Config.GameConfig.get(game_id)
    device = game.devices.get(device_id) if game is not None else None
    if device is None or is_deleted_device(device):
        raise KeyError(device_id)
    with Plugin.observe_game_adapter(game) as control:
        if not isinstance(control, EmulatorControl) or not control.supports_preview(
            device_id
        ):
            raise NotImplementedError("此设备不提供预览")

    async def frames() -> AsyncIterator[bytes]:
        while (
            Config.GameConfig.get(game_id) is game
            and game.devices.get(device_id) is device
            and not is_deleted_device(device)
        ):
            try:
                with Plugin.observe_game_adapter(game) as current:
                    if current is not control:
                        return
                    # 等原生调用交回帧再退出调用门，避免停用插件时留下正在使用的 DLL。
                    with anyio.CancelScope(shield=True):
                        with await control.preview_frame(device_id) as image:
                            data = await asyncio.to_thread(encode_thumbnail, image)
            except (OSError, RuntimeError, ValueError, PluginBusyError):
                return
            yield base64.b64encode(data) + b"\n"
            await asyncio.sleep(1)

    return frames()


def open_desktop_preview(session_id: int) -> AsyncIterator[bytes]:
    from app.utils.windows.desktop_session.process_runner import launch_desktop_process

    target = DesktopSessionLifecycle.preview_target(session_id)

    async def frames() -> AsyncIterator[bytes]:
        process = await launch_desktop_process(
            target,
            argv=[
                sys.executable,
                "-m",
                "app.utils.windows.desktop_session.preview_worker",
                str(target.session_id),
            ],
            cwd=target.source,
            env={"SystemRoot": os.environ["SystemRoot"], "PYTHONNOUSERSITE": "1"},
            interactive=True,
            stream_limit=512 * 1024,
            stream_stderr=False,
        )
        try:
            assert process.stdin is not None and process.stdout is not None
            while DesktopSessionLifecycle.preview_target(session_id) == target:
                process.stdin.write(b"frame\n")
                await process.stdin.drain()
                line = await asyncio.wait_for(process.stdout.readline(), timeout=5)
                if (
                    not line
                    or DesktopSessionLifecycle.preview_target(session_id) != target
                ):
                    return
                yield line
                await asyncio.sleep(1)
        except (DesktopSessionConflict, OSError, TimeoutError):
            return
        finally:
            with anyio.CancelScope(shield=True):
                await process.stop()

    return frames()
