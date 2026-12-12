import json
import sqlite3
from contextlib import closing

import pytest

from app.core.config.upgrade import upgrade_legacy_data


@pytest.mark.asyncio
async def test_v18_upgrade_preserves_nested_account_on_disk_and_on_retry(
    isolated_app_paths,
):
    config = isolated_app_paths
    with closing(sqlite3.connect(config.database_path)) as database:
        database.execute("CREATE TABLE version(v text)")
        database.execute("INSERT INTO version VALUES ('v1.8')")
        database.commit()

    script = config.config_path / "GeneralConfig" / "demo"
    account = script / "SubData" / "account"
    account.mkdir(parents=True)
    (script / "config.json").write_text(
        json.dumps({"Script": {"Name": "demo", "RootPath": "game"}}), encoding="utf-8"
    )
    payload = {"Info": {"Enabled": False, "Password": "opaque"}, "Empty": {}}
    (account / "config.json").write_text(json.dumps(payload), encoding="utf-8")

    await upgrade_legacy_data(config)
    target = config.config_path / "ScriptConfig.json"
    saved = target.read_bytes()
    scripts = json.loads(saved)
    (entry,) = scripts["instances"]
    users = scripts[entry["uid"]]["SubConfigsInfo"]["UserData"]
    (user,) = users["instances"]
    assert user["type"] == "GeneralUserConfig"
    assert users[user["uid"]] == payload

    await upgrade_legacy_data(config)
    assert target.read_bytes() == saved
