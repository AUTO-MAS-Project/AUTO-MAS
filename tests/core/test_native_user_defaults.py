"""常规新建账号时，宿主为仍依赖它的旧专项提供原生来源默认值。"""

import pytest
from pydantic import Field

from app.config import ConfigCollection, ConfigGroup, collection
from app.core import Config, Plugin
from app.models.config import ScriptEntry, UserEntry
from app.utils import BASE_NATIVE, BASE_SHARED


class LegacyUser(UserEntry):
    class LegacyInfo(ConfigGroup):
        Base: str = BASE_SHARED
        IfQuickConfig: bool = True

    Info: LegacyInfo = Field(default_factory=LegacyInfo)


class LegacyScript(ScriptEntry):
    users: ConfigCollection[LegacyUser] = collection(LegacyUser)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("script_key", "expected"),
    [
        ("MaaEnd", (BASE_NATIVE, False)),
        ("OkNte", (BASE_NATIVE, False)),
        ("Other", (BASE_SHARED, True)),
    ],
)
async def test_legacy_plugin_native_defaults_on_account_creation(
    monkeypatch, script_key, expected
):
    scripts = ConfigCollection.build([LegacyScript])
    await scripts.activate()
    script_id = scripts.add(LegacyScript)
    await scripts.commit()
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    monkeypatch.setattr(Plugin, "script_classes", lambda: {script_key: LegacyScript})
    monkeypatch.setattr(Plugin, "script_types", {})

    _, user = await Config.add_user(str(script_id), native_defaults=True)
    assert (user.Info.Base, user.Info.IfQuickConfig) == expected
