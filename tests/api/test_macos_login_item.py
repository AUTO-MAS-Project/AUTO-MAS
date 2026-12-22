import socket
import sys
import threading

import httpx
import pytest
from fastapi import FastAPI

from app.api import setting
from app.core.config.manager import AppConfig
from app.models.config import GlobalConfig
from app.utils.macos import login_item
from tests.config_support import activate_config


@pytest.mark.asyncio
async def test_settings_follow_desktop_login_item_and_ignore_imported_windows_state(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(setting.startup, "supported", False)
    config = object.__new__(AppConfig)
    config.setting = GlobalConfig.build(
        payload={
            "Start": {"IfSelfStart": True, "IfScheduledWakeUp": True},
            "Function": {"IfAllowSleep": True},
        }
    )
    await activate_config(config.setting, tmp_path / "settings.yaml")
    monkeypatch.setattr(setting, "Config", config)
    app = FastAPI()
    app.include_router(setting.router)
    client_socket, server_socket = socket.socketpair()
    state = "not-registered"

    def desktop():
        nonlocal state
        with server_socket, server_socket.makefile("rb") as messages:
            for message in messages:
                key, action = message.strip().split()
                if action == b"enable":
                    state = "requires-approval"
                if action == b"disable":
                    state = "not-registered"
                server_socket.sendall(key + b" " + state.encode("ascii") + b"\n")

    thread = threading.Thread(target=desktop, daemon=True)
    thread.start()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:

        async def read():
            body = (await client.post("/api/setting/get")).json()
            assert body["code"] == 200, body["message"]
            return body

        async def write(group, key, value):
            return (
                await client.post(
                    "/api/setting/update", json={"data": {group: {key: value}}}
                )
            ).json()

        with client_socket:
            monkeypatch.setattr(login_item, "_desktop_socket", None)
            unavailable = await read()
            assert unavailable["macosLoginItemStatus"] == "unavailable"
            assert not unavailable["data"]["Start"]["IfSelfStart"]
            assert not unavailable["scheduledWakeupSupported"]
            assert not unavailable["data"]["Start"]["IfScheduledWakeUp"]
            assert not unavailable["data"]["Function"]["IfAllowSleep"]
            for group, value in (
                ("Start", None),
                ("Function", None),
                ("Start", {"IfSelfStart": None}),
            ):
                response = await client.post(
                    "/api/setting/update", json={"data": {group: value}}
                )
                assert response.json()["code"] == 422
            assert (await write("Start", "IfSelfStart", True))["code"] != 200
            assert (await write("Start", "IfScheduledWakeUp", True))["code"] != 200
            monkeypatch.setattr(login_item, "_desktop_socket", client_socket)
            assert (await read())["macosLoginItemStatus"] == "not-registered"
            assert (await write("Start", "IfSelfStart", True))["code"] != 200
            assert (await read())["macosLoginItemStatus"] == "requires-approval"
            state = "enabled"
            assert (await read())["data"]["Start"]["IfSelfStart"]
            assert (await write("Start", "IfSelfStart", False))["code"] == 200
            assert not (await read())["data"]["Start"]["IfSelfStart"]
            assert (
                config.setting.Start.IfSelfStart
            )  # Imported data never claims current registration.
    thread.join(timeout=2)
    assert not thread.is_alive()
