from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api import plan
from app.config import ConfigCollection
from app.core import Config
from app.models.config import PlanEntry


@pytest.mark.asyncio
async def test_plan_detail_only_reports_missing_for_an_absent_entry(monkeypatch):
    plans = ConfigCollection[PlanEntry].build([PlanEntry])
    await plans.activate()
    uid = plans.add(PlanEntry)
    await plans.commit()
    monkeypatch.setattr(Config, "PlanConfig", plans)
    app = FastAPI()
    app.include_router(plan.router)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:

        async def read(body):
            response = await client.post("/api/plan/get", json=body)
            assert response.status_code == 200
            return response.json()

        for body in ({}, {"planId": str(uid)}):
            result = await read(body)
            assert result["code"] == 200 and str(uid) in result["data"]

        missing = await read({"planId": str(uuid4())})
        assert missing["code"] == 404 and missing["status"] == "error"
        assert missing["index"] == [] and missing["data"] == {}

        def broken_editor(_):
            raise KeyError("editor metadata")

        monkeypatch.setattr(plan, "config_editor_context", broken_editor)
        assert (await read({"planId": str(uid)}))["code"] == 500
