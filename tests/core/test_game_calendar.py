from types import SimpleNamespace
from typing import Literal
from unittest.mock import AsyncMock, call

import pytest
from pydantic import Field

from app.config import ConfigCollection, collection
from app.core import Config
from app.core.game_calendar import _GameCalendar
from app.core.plugin import Plugin
from app.models.config import ScriptEntry, UserEntry
from app.models.config.script import BAAHConfig, BAAHUserConfig
from app.tools import game_calendar


class CalendarUser(UserEntry):
    class InfoFields(UserEntry.Info):
        activity_line_type: Literal["CN", "JP", "Globle"] = "CN"

    info: InfoFields = Field(default_factory=InfoFields)


class CalendarScript(ScriptEntry):
    users: ConfigCollection[CalendarUser] = collection(CalendarUser)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("legacy", "disabled", "expected"),
    [
        (False, None, ["ba-cn", "ba-jp", "ba-global"]),
        (True, "JP", ["ba-cn", "ba-global"]),
        (False, "CN", ["ba-jp", "ba-global"]),
    ],
)
async def test_refresh_fetches_each_enabled_server_once(
    monkeypatch, tmp_path, legacy, disabled, expected
):
    model = BAAHConfig if legacy else CalendarScript
    scripts = ConfigCollection.build([model])
    await scripts.activate()
    sid = scripts.add(model)
    await scripts.commit()
    users = scripts[sid].UserData if legacy else scripts[sid].users
    for server in ("CN", "CN", "JP", "Globle"):
        enabled = server != disabled
        if legacy:
            users.add(
                BAAHUserConfig,
                payload={"Info": {"ActivityLineType": server, "Status": enabled}},
            )
        else:
            users.add(
                CalendarUser,
                payload={"info": {"activity_line_type": server, "enabled": enabled}},
            )
    await users.commit()
    monkeypatch.setattr(Config, "config_path", tmp_path)
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    monkeypatch.setattr(
        Plugin, "script_decl", lambda _: SimpleNamespace(activity_game="bluearchive")
    )
    fetch = AsyncMock(return_value=None)
    monkeypatch.setattr(game_calendar, "fetch_calendar_activities", fetch)
    await _GameCalendar().refresh_schedule()
    assert fetch.await_args_list == [call(source) for source in expected]
