"""通用托管的两个日志预览共用已保存的日志配置，不等待新日志生成。"""

from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.scripts import router
from app.config import ConfigCollection
from app.core import Config, local_control_auth
from app.models.config import GeneralConfig

pytestmark = pytest.mark.asyncio
ENDPOINT = "/api/scripts/general-log-preview"


@pytest.mark.parametrize(
    ("sample", "fmt", "files", "expected"),
    [
        (
            "AzurAssistant-2000-01-01.log",
            "AzurAssistant-%Y-%m-%d",
            [
                "AzurAssistant-2025-12-22.log",
                "AzurAssistant-2026-01-03.log",
                "Other-2030-01-01.log",
            ],
            "AzurAssistant-2026-01-03.log",
        ),
        (
            "game-2000-01-01.log",
            "game-%Y-%m-%d.log",
            ["game-2025-12-22.log", "game-2026-01-03.log"],
            "game-2026-01-03.log",
        ),
        (
            "AzurAssistant-2000-01-01.log",
            "AzurAssistant-%Y-%m-%d.log",
            ["AzurAssistant-2000-01-01.log", "AzurAssistant-2026-01-03.log"],
            "AzurAssistant-2000-01-01.log",
        ),
        (
            "log-2000-01-01-1.log",
            "log-%Y-%m-%d******",
            ["log-2025-12-22-99.log", "log-2026-01-03-2.log", "log-2026-01-03-10.log"],
            "log-2026-01-03-10.log",
        ),
        ("fixed.log", "", ["fixed.log", "new.log"], "fixed.log"),
        ("fixed.log", "", ["new.log"], None),
        ("run-2000-01-01.log", "run-%Y-%m-%d", ["other-2026-01-03.log"], None),
    ],
)
async def test_general_log_preview_path(
    monkeypatch, tmp_path, sample, fmt, files, expected
):
    logs = tmp_path / "logs"
    logs.mkdir()
    for name in files:
        (logs / name).write_text("fixture log", encoding="utf-8")
    other = tmp_path / "other"
    other.mkdir()
    (other / "run-2026-01-03.log").write_text("outside", encoding="utf-8")

    scripts = ConfigCollection.build([GeneralConfig])
    await scripts.activate()
    uid = scripts.add(
        GeneralConfig,
        payload={"Script": {"LogPath": str(logs / sample), "LogPathFormat": fmt}},
    )
    await scripts.commit()
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    monkeypatch.setattr(local_control_auth, "_control_token", "fixture-control-token")

    app = FastAPI()
    app.include_router(router)
    async with AsyncClient(
        transport=ASGITransport(app=app, client=("127.0.0.1", 0)),
        base_url="http://127.0.0.1",
        headers={local_control_auth.CONTROL_HEADER: "fixture-control-token"},
    ) as client:
        request = {
            "scriptId": str(uid),
            "logPath": str(logs / sample),
            "logPathFormat": fmt,
        }
        response = await client.post(ENDPOINT, json=request)
        assert response.status_code == 200
        body = response.json()
        if expected is None:
            assert body["code"] == 404
            assert body["path"] is None
        else:
            assert body["code"] == 200
            assert Path(body["path"]) == logs / expected
        # 预览不会修改已保存的样例路径，也不会使用未保存的另一份路径或格式。
        assert scripts[uid].Script.LogPath == logs / sample
        rejected = await client.post(
            ENDPOINT, json={**request, "logPath": str(other / sample)}
        )
        assert rejected.json()["code"] == 409
        assert rejected.json()["path"] is None


async def test_general_log_preview_external_backend_without_control_token(monkeypatch):
    """附加到已有后端但没有主进程凭据时，仅日期定位查询不可用。"""
    monkeypatch.setattr(local_control_auth, "_control_token", "")
    app = FastAPI()
    app.include_router(router)
    async with AsyncClient(
        transport=ASGITransport(app=app, client=("127.0.0.1", 0)),
        base_url="http://127.0.0.1",
        headers={local_control_auth.CONTROL_HEADER: "other-desktop-token"},
    ) as client:
        response = await client.post(
            ENDPOINT,
            json={
                "scriptId": "fixture",
                "logPath": "fixture.log",
                "logPathFormat": "",
            },
        )
        assert response.status_code == 403
        assert response.json()["detail"] == "日志预览定位仅限本机桌面宿主"
