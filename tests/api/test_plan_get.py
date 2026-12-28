from uuid import uuid4

import pytest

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

    current = plan.PlanGetIn(planId=str(uid))
    assert (await plan.get_plan(current)).code == 200
    missing = await plan.get_plan(plan.PlanGetIn(planId=str(uuid4())))
    assert missing.code == 404 and missing.index == [] and missing.data == {}

    def broken_editor(_):
        raise KeyError("editor metadata")

    monkeypatch.setattr(plan, "config_editor_context", broken_editor)
    assert (await plan.get_plan(current)).code == 500
