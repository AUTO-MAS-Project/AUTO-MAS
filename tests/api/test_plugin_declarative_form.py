"""插件声明经 HTTP 到达表单，保存和动作使用同一份字段声明。"""

from typing import Annotated, Literal
from uuid import UUID

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import Field, PrivateAttr, ValidationInfo, field_validator

from app.api import background_tasks, plugin
from app.config import (
    ConfigCollection,
    ConfigGroup,
    Trigger,
    config_manager,
    ref,
    select,
    trigger_field,
)
from app.config.core.manager import ConfigManager
from app.config.fields.hints import hint_for_field
from app.core import Config
from app.core.background_tasks import BackgroundTaskRegistry
from app.models.config import PlanEntry, PluginConfig, PluginRecord


class Settings(PluginConfig):
    class Limits(ConfigGroup):
        ratio: float = 0.125
        lower: int = Field(default=0, ge=0)
        upper: float = Field(default=0, le=0)
        positive: int = Field(default=1, gt=0)
        negative: int = Field(default=-1, lt=0)
        retention: Literal[7, 15, 30] = 7

        @field_validator("ratio")
        @classmethod
        def check_live_ratio(cls, value: float, info: ValidationInfo) -> float:
            if info.context and value > 1:
                raise ValueError("比例超过当前限额")
            return value

    class Actions(ConfigGroup):
        run: Trigger = None
        check: Trigger = None
        plan: Annotated[
            str, select(endpoint="/api/plugin/options/plans", plan_type="FirstPlan")
        ] = "-"

    left: Limits = Field(default_factory=Limits)
    right: Limits = Field(default_factory=Limits)
    actions: Actions = Field(default_factory=Actions)
    _received: list[str | bool] = PrivateAttr(default_factory=list)

    @trigger_field("actions.run")
    def run(self):
        self._received.append("run")

    @trigger_field("actions.check")
    def check(self):
        self._received.append("check")


@pytest_asyncio.fixture
async def form(monkeypatch):
    cfg = Settings.build()
    await cfg.activate()
    record = PluginRecord()
    record._config = cfg
    monkeypatch.setattr(Config, "plugin_registry", {record.uid: record})
    app = FastAPI()
    app.include_router(plugin.router)
    app.include_router(background_tasks.router)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client, str(record.uid), cfg


@pytest.mark.asyncio
async def test_plan_filter_and_unfiltered_post(form, monkeypatch):
    class FirstPlan(PlanEntry):
        pass

    class SecondPlan(PlanEntry):
        pass

    class Picker(ConfigGroup):
        plan: Annotated[
            UUID | str,
            select(endpoint="/api/plugin/options/plans"),
            ref("PlanConfig", entry_types=(FirstPlan,)),
        ] = "-"

    plan_hint = hint_for_field("plan", Picker.model_fields["plan"])
    plans = ConfigCollection[PlanEntry].build([FirstPlan, SecondPlan])
    await plans.activate()
    first = plans.add(FirstPlan)
    second = plans.add(SecondPlan)
    await plans.commit()
    monkeypatch.setattr(Config, "PlanConfig", plans)
    client, _, _ = form
    for body, expected in [
        ({"type": plan_hint["plan_type"]}, [str(first)]),
        ({"type": "PlanEntry"}, [str(first), str(second)]),
        (None, [str(first), str(second)]),
    ]:
        result = (await client.post("/api/plugin/options/plans", json=body)).json()
        assert result["code"] == 200
        assert [item["value"] for item in result["data"]] == expected


@pytest.mark.asyncio
async def test_invalid_patch_identifies_only_rejected_fields(form):
    client, record, _ = form

    async def save(data):
        response = await client.post(
            "/api/plugin_config/update", json={"recordId": record, "data": data}
        )
        payload = response.json()
        assert payload["status"] == "error" and payload["message"]
        return payload["fieldErrors"]

    assert await save({"left": {"lower": -1, "ratio": 0.5}, "right": {"upper": 1}}) == {
        "left.lower": "Input should be greater than or equal to 0",
        "right.upper": "Input should be less than or equal to 0",
    }
    assert await save({"left": {"ratio": 2}, "right": {"ratio": 3}}) == {
        "left.ratio": "Value error, 比例超过当前限额",
        "right.ratio": "Value error, 比例超过当前限额",
    }


@pytest.mark.asyncio
async def test_update_returns_committed_tasks_and_repeatable_results(form, monkeypatch):
    client, record, cfg = form
    manager = ConfigManager()
    background = BackgroundTaskRegistry()
    manager.initialize_triggers(background, max_running=2)
    monkeypatch.setattr(config_manager, "_trigger_group", manager._trigger_group)
    monkeypatch.setattr(background_tasks, "BackgroundTaskManager", background)

    async def update(**commands):
        return (
            await client.post(
                "/api/plugin_config/update",
                json={"recordId": record, "data": {"actions": commands}},
            )
        ).json()

    try:
        assert (await update(run="refresh"))["status"] == "error"
        assert not (await update(run=None))["triggerTasks"]
        result = await update(run=True, check=True)
        tasks = result["triggerTasks"]
        assert (
            set(tasks) == {"actions.run", "actions.check"}
            and len(set(tasks.values())) == 2
        )
        assert await background.get_group("config-triggers").drain(2)
        assert sorted(cfg._received) == ["check", "run"]
        for task_id in tasks.values():
            for _ in range(2):
                response = await client.post(
                    "/api/background_tasks/get", json={"taskId": task_id}
                )
                assert response.json()["data"]["state"] == "succeeded"
    finally:
        await manager.shutdown_triggers()
