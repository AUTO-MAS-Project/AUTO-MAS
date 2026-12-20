"""Small, protocol-only client for AzurPilot's WebUI gateway.

The adapter intentionally uses the documented WebSocket API for control, state,
and logs.  It never treats AP's process stdout as an API or a status channel.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import sys
import urllib.error
import urllib.request
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from auto_mas_core.utils import ProcessManager

try:  # websockets 15 (the AUTO-MAS runtime lock) moved connect here.
    from websockets.asyncio.client import connect
except ImportError:  # pragma: no cover - compatibility with older host installs
    from websockets import connect  # type: ignore[assignment]


class AzurPilotApiError(RuntimeError):
    """An error returned by AP's WebUI protocol."""

    def __init__(self, code: str, message: str, details: Any = None) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.details = details


@dataclass(frozen=True)
class AzurPilotEndpoint:
    host: str = "127.0.0.1"
    port: int = 25548
    key: str = ""
    timeout: float = 30.0

    def url(self, channel: str = "control") -> str:
        return f"ws://{self.host}:{self.port}/api/v1/ws?channel={channel}"

    @property
    def health_url(self) -> str:
        return f"http://{self.host}:{self.port}/healthz"


class AzurPilotClient:
    """Async AP WebUI client used by both adapter workers and tests."""

    def __init__(self, endpoint: AzurPilotEndpoint) -> None:
        self.endpoint = endpoint

    async def _authenticate(self, websocket: Any) -> None:
        if not self.endpoint.key:
            return
        request_id = uuid4().hex
        await websocket.send(
            json.dumps(
                {
                    "v": 1,
                    "type": "request",
                    "id": request_id,
                    "method": "auth.login",
                    "params": {"password": self.endpoint.key},
                }
            )
        )
        async with asyncio.timeout(self.endpoint.timeout):
            while True:
                payload = _decode(await websocket.recv())
                # AP sends a session event immediately after accepting the
                # socket, before the auth.login response.
                if payload.get("type") != "response" or payload.get("id") != request_id:
                    continue
                if not payload.get("ok"):
                    _raise_api_error(payload)
                return

    async def request(
        self,
        method: str,
        params: Mapping[str, Any] | None = None,
        *,
        channel: str = "control",
    ) -> Any:
        """Send one request and wait for its matching response.

        A fresh short-lived control socket keeps the worker independent from
        subscriptions and allows cancellation to close all network resources.
        """

        request_id = uuid4().hex
        async with connect(
            self.endpoint.url(channel),
            open_timeout=self.endpoint.timeout,
            close_timeout=5,
            max_size=4 * 1024 * 1024,
        ) as websocket:
            await self._authenticate(websocket)
            await websocket.send(
                json.dumps(
                    {
                        "v": 1,
                        "type": "request",
                        "id": request_id,
                        "method": method,
                        "params": dict(params or {}),
                    }
                )
            )
            async with asyncio.timeout(self.endpoint.timeout):
                while True:
                    payload = _decode(await websocket.recv())
                    if payload.get("type") != "response":
                        continue
                    if payload.get("id") != request_id:
                        continue
                    if not payload.get("ok"):
                        _raise_api_error(payload)
                    return payload.get("result")

    async def instances(self) -> list[dict[str, Any]]:
        result = await self.request("instances.list")
        if not isinstance(result, list):
            raise TypeError("AP instances.list returned a non-list result")
        return [item for item in result if isinstance(item, dict)]

    async def overview(self, instance: str) -> dict[str, Any]:
        result = await self.request("overview.get", {"instance": instance})
        if not isinstance(result, dict):
            raise TypeError("AP overview.get returned a non-object result")
        return result

    async def start(self, instance: str, task: str | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {"instance": instance}
        if task:
            params["task"] = task
        # AP exposes the optional task parameter through tasks.run; the
        # scheduler.start schema intentionally accepts only an instance.
        method = "tasks.run" if task else "scheduler.start"
        result = await self.request(method, params)
        if not isinstance(result, dict):
            raise TypeError("AP scheduler.start returned a non-object result")
        return result

    async def stop(self, instance: str) -> dict[str, Any]:
        result = await self.request("scheduler.stop", {"instance": instance})
        if not isinstance(result, dict):
            raise TypeError("AP scheduler.stop returned a non-object result")
        return result

    async def logs(self, instance: str, after: int = 0) -> dict[str, Any]:
        result = await self.request(
            "logs.get", {"instance": instance, "after": after}, channel="data"
        )
        if not isinstance(result, dict):
            raise TypeError("AP logs.get returned a non-object result")
        return result

    async def stream_logs(
        self,
        instance: str,
        on_entry: Callable[[dict[str, Any]], Awaitable[None]],
        *,
        after: int = 0,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        """Subscribe to AP's data-channel logs until cancelled or stopped."""

        async with connect(
            self.endpoint.url("data"),
            open_timeout=self.endpoint.timeout,
            close_timeout=5,
            max_size=4 * 1024 * 1024,
        ) as websocket:
            await self._authenticate(websocket)
            await websocket.send(
                json.dumps(
                    {
                        "v": 1,
                        "type": "request",
                        "id": uuid4().hex,
                        "method": "events.subscribe",
                        "params": {"instance": instance, "topics": ["logs"]},
                    }
                )
            )
            # The subscribe acknowledgement is the first response.  The
            # following messages are event frames, not CLI output.
            async with asyncio.timeout(self.endpoint.timeout):
                while True:
                    if stop_event is not None and stop_event.is_set():
                        return
                    payload = _decode(await websocket.recv())
                    if payload.get("type") == "response":
                        if not payload.get("ok"):
                            _raise_api_error(payload)
                        continue
                    if payload.get("type") != "event" or payload.get("topic") != "logs":
                        continue
                    data = payload.get("data")
                    if not isinstance(data, dict):
                        continue
                    entries = data.get("entries", [])
                    if not isinstance(entries, list):
                        continue
                    for entry in entries:
                        if isinstance(entry, dict):
                            await on_entry(entry)

    async def health(self) -> bool:
        def probe() -> bool:
            try:
                with urllib.request.urlopen(self.endpoint.health_url, timeout=self.endpoint.timeout) as response:
                    return 200 <= response.status < 300
            except (OSError, urllib.error.URLError):
                return False

        return await asyncio.to_thread(probe)

    async def ensure_available(
        self,
        root: str | Path,
        *,
        launch_on_demand: bool,
        startup_timeout: float,
    ) -> ProcessManager | None:
        """Return a manager for an adapter-launched AP process, if any."""

        if await self.health():
            return None
        if not launch_on_demand:
            raise RuntimeError(f"AzurPilot WebUI is not reachable at {self.endpoint.health_url}")
        root_path = Path(root).expanduser()
        if not (root_path / "gui.py").is_file():
            raise FileNotFoundError(f"AzurPilot gui.py was not found under {root_path}")

        uv = shutil.which("uv")
        if uv:
            program = uv
            args = ["run", "python", "gui.py"]
        else:
            venv_python = root_path / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
            program = str(venv_python if venv_python.is_file() else Path(sys.executable))
            args = ["gui.py"]
        args += ["--host", self.endpoint.host, "--port", str(self.endpoint.port)]
        if self.endpoint.key:
            args += ["--key", self.endpoint.key]

        manager = ProcessManager()
        await manager.open_process(program, *args, cwd=root_path)
        deadline = asyncio.get_running_loop().time() + startup_timeout
        while asyncio.get_running_loop().time() < deadline:
            if await self.health():
                return manager
            await asyncio.sleep(0.5)
        await manager.kill()
        raise TimeoutError(f"AzurPilot WebUI did not become ready within {startup_timeout:.0f}s")


def _decode(raw: str | bytes) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError) as error:
        raise RuntimeError("AzurPilot returned invalid JSON over WebSocket") from error
    if not isinstance(value, dict):
        raise RuntimeError("AzurPilot returned a non-object WebSocket frame")
    return value


def _raise_api_error(payload: Mapping[str, Any]) -> None:
    error = payload.get("error")
    if isinstance(error, Mapping):
        raise AzurPilotApiError(
            str(error.get("code", "AP_ERROR")),
            str(error.get("message", "AzurPilot request failed")),
            error.get("details"),
        )
    raise AzurPilotApiError("AP_ERROR", "AzurPilot request failed")


__all__ = ["AzurPilotApiError", "AzurPilotClient", "AzurPilotEndpoint"]
