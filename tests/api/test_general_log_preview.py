from hmac import digest
from time import time

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.scripts import router
from app.core import local_control_auth
from app.utils.remote_origin import remote_request
from tests.support.scheduler import scheduler as scheduler


@pytest.mark.asyncio
async def test_editor_preview_uses_saved_path_and_explicit_draft(
    scheduler, tmp_path, monkeypatch
):
    _, scripts, _, sid = scheduler
    sample = tmp_path / "run-2026-10-01.log"
    sample.write_text("old")
    current = tmp_path / "run-2026-11-25.log"
    current.write_bytes(b"first\r\nlast\r\n")
    script = scripts[sid]
    script.Script.LogPath = sample
    script.Script.LogPathFormat = "run-%Y-%m-%d"
    await script.commit()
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
        assert (await preview(logPathFormat=""))["data"]["lines"] == ["old"]
        assert (await preview(logPathFormat=None))["message"] == "format"
        assert (await preview(logPathFormat="other-%Y"))["message"] == "noMatch"
        assert (await preview(logPathFormat="%Q"))["message"] == "format"
        sample.unlink()
        assert (await preview(mode="head"))["data"]["lines"] == ["first"]
        assert (
            await client.post(url, json={**body, "path": str(current)})
        ).status_code == 422
        assert (
            await client.post(url, json=body, headers={"origin": "https://example.org"})
        ).status_code == 403
        with remote_request():
            assert (await client.post(url, json=body)).status_code == 403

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
