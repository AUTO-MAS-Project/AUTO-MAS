from hmac import digest
from time import time
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.scripts import log_preview, router
from app.core import local_control_auth
from app.plugin.errors import PluginBusyError, PluginError
from app.utils.remote_origin import remote_request


@pytest.mark.asyncio
async def test_preview_local_authorization_and_service_contract(tmp_path, monkeypatch):
    sid = uuid4()
    current = tmp_path / "run.log"
    service = AsyncMock(return_value=(current.name, ["last"], True))
    services = {"general.logs.v1.preview": service}
    monkeypatch.setattr(log_preview, "Plugin", SimpleNamespace(services=services))
    app = FastAPI()
    app.include_router(router)
    url = "/api/scripts/general/log-preview"
    body = dict(scriptId=str(sid), mode="tail", lines=1)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://localhost"
    ) as client:

        async def preview(**changes):
            response = await client.post(url, json={**body, **changes})
            assert response.status_code == 200
            assert tmp_path.name not in response.text
            return response.json()

        assert (await preview())["data"] == {
            "fileName": current.name,
            "lines": ["last"],
            "truncated": True,
        }
        service.assert_awaited_once_with(str(sid), "tail", 1, fmt=None)
        assert (await preview(logPathFormat=""))["code"] == 200
        service.assert_awaited_with(str(sid), "tail", 1, fmt="")
        service.reset_mock()
        assert (await preview(logPathFormat=None))["message"] == "format"
        assert (
            await client.post(url, json={**body, "path": str(current)})
        ).status_code == 422
        assert (
            await client.post(url, json=body, headers={"origin": "https://example.org"})
        ).status_code == 403
        with remote_request():
            assert (await client.post(url, json=body)).status_code == 403

        service.assert_not_awaited()
        monkeypatch.setattr(local_control_auth, "_control_token", "test")
        issued = str(int(time()))
        payload = "\n".join(
            ("local-tool-v1", "general", str(sid), "log-preview", issued)
        )
        proof = issued + "." + digest(b"test", payload.encode(), "sha256").hex()
        headers = {"origin": "null"}
        assert (await client.post(url, json=body, headers=headers)).status_code == 403
        headers["X-MAS-Local-Tool"] = proof
        assert (await client.post(url, json=body, headers=headers)).status_code == 200
        with remote_request():
            assert (
                await client.post(url, json=body, headers=headers)
            ).status_code == 403

        assert service.await_count == 1
        monkeypatch.setattr(local_control_auth, "_control_token", None)
        service.return_value = None
        assert (await preview())["message"] == "noMatch"
        for exc, reason in (
            (PluginBusyError, "missing"),
            (PluginError, "missing"),
            (KeyError, "missing"),
            (FileNotFoundError, "missing"),
            (OverflowError, "limit"),
            (ValueError, "format"),
            (IndexError, "format"),
            (OSError, "unreadable"),
            (RuntimeError, "unreadable"),
        ):
            service.side_effect = exc(str(tmp_path))
            result = await preview()
            assert result["code"] == 400 and result["message"] == reason
        services.clear()
        assert (await preview())["message"] == "missing"
