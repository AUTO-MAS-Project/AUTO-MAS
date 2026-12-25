from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.config import ConfigCollection
from app.models.config import ScriptEntry, UserEntry
from app.models.config.script import MaaEndConfig, MaaEndUserConfig
from app.utils.common.config.archive import write_backup_base
from app.utils.common.config.restore import (
    ConfigRestorePool,
    RestoreContext,
    build_restore_service,
)
from tests.support.script_adapter import SampleConfig, SampleUserConfig


async def restore_context(model=ScriptEntry):
    scripts = ConfigCollection.build([model])
    await scripts.activate()
    sid = scripts.add(model)
    await scripts.commit()
    script = scripts[sid]
    users = script.UserData if model is MaaEndConfig else script.users
    if model is MaaEndConfig:
        uid = users.add(MaaEndUserConfig, payload={"Info": {"Base": "native"}})
    elif model is SampleConfig:
        uid = users.add(SampleUserConfig, payload={"Info": {"Base": "native"}})
    else:
        uid = users.add(UserEntry, payload={"info": {"mode": "independent"}})
    await users.commit()
    return RestoreContext(
        config=None, script_config=script, script_id=str(sid), user_id=str(uid)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "expected"),
    [(ScriptEntry, "independent"), (MaaEndConfig, "native"), (SampleConfig, "native")],
)
async def test_restore_source_and_explicit_override(model, expected):
    ctx = await restore_context(model)
    pool = ConfigRestorePool(key="mas", kind="user", mas_base="tri_state")
    custom = ConfigRestorePool(
        key="custom",
        kind="user",
        mas_base="tri_state",
        current_base=AsyncMock(return_value="shared"),
    )
    service = build_restore_service(ctx, [pool, custom])
    assert await service.current_base("mas") == expected
    assert await service.current_base("custom") == "shared"
    missing = RestoreContext(
        config=None,
        script_config=ctx.script_config,
        script_id=ctx.script_id,
        user_id=str(uuid4()),
    )
    assert await build_restore_service(missing, [pool]).current_base("mas") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [False, True])
async def test_restore_switches_source_and_rolls_back_on_failure(tmp_path, fail):
    ctx = await restore_context()
    ts = "20261201-120000"
    (tmp_path / ts).mkdir()
    write_backup_base(tmp_path / ts, "shared")
    user = next(iter(ctx.script_config.users.values()))

    async def set_base(ctx, base):
        await user.update(UserEntry.model_validate({"info": {"mode": base}}))

    async def restore(ctx, timestamp):
        assert user.info.mode == "shared"
        if fail:
            raise RuntimeError("restore failed")

    pool = ConfigRestorePool(
        key="mas",
        kind="user",
        mas_base="tri_state",
        backup_root=AsyncMock(return_value=tmp_path),
        set_base=set_base,
        restore=restore,
    )
    service = build_restore_service(ctx, [pool])
    if fail:
        with pytest.raises(RuntimeError, match="restore failed"):
            await service.restore("mas", ts)
        assert user.info.mode == "independent"
    else:
        await service.restore("mas", ts)
        assert user.info.mode == "shared"
