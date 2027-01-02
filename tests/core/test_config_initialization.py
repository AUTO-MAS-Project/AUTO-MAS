"""空白用户目录的配置启动与落盘，资源仍从源码目录读取。"""

import errno
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from app.utils import io as config_io


def _run_config_startup(profile: Path, code: str) -> None:
    source_root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=profile,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={
            **os.environ,
            "PYTHONPATH": str(source_root),
            "PYTHONIOENCODING": "utf-8",
            "AUTO_MAS_ENV": "development",
            "AUTO_MAS_SUPERVISED": "1",
            # 子进程已在独立 tmp_path 运行，显式恢复文件日志以验证落盘脱敏。
            "AUTO_MAS_DISABLE_FILE_LOG": "0",
        },
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("power_supported", [True, False])
def test_empty_profile_initializes_user_data_separately_from_source(
    tmp_path, power_supported
):
    code = """
import asyncio
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from app.config import NodeState
from app.core import Config
from app.utils import power, startup as startup_tool
from app.services import telemetry

root = Path.cwd()
assert Config.work_path == root
assert Config.resource_path == Config.source_path / "res"
assert (Config.resource_path / "version.json").is_file()
for name, directory in {
    "config_path": "config", "data_path": "data", "debug_path": "debug", "temp_path": "temp",
    "cache_path": "cache", "state_path": "state", "backup_path": "backup",
    "history_path": "history", "script_path": "script", "plugins_path": "plugins",
}.items():
    assert getattr(Config, name) == root / directory, name
assert Config.log_path == Config.debug_path / "app.log"
assert Config.database_path == Config.data_path / "data.db"
os.chdir(Config.source_path)
assert Config.config_path == root / "config"
assert Config.data_path == root / "data"
assert Config.temp_path == root / "temp"
assert Config.resource_path != root / "res"
os.chdir(root)

async def run():
    with (
        patch.object(startup_tool, 'set_enabled', new_callable=AsyncMock) as startup,
        patch.object(power, 'supported', __POWER_SUPPORTED__),
        patch.object(power, 'set_sleep_prevention', new_callable=AsyncMock) as sleep,
        patch.object(telemetry, 'set_telemetry_enabled', new_callable=Mock),
    ):
        await Config.init_config()
        if Config.temp_task:
            await asyncio.gather(*tuple(Config.temp_task))
        await Config.flush()
        startup.assert_not_awaited()
        if power.supported:
            sleep.assert_awaited_once_with(Config.setting.Function.IfAllowSleep)
        else:
            sleep.assert_not_awaited()
        assert Config.setting.activation_state == NodeState.ACTIVE
        assert Config.ToolsConfig.activation_state == NodeState.ACTIVE
        assert Config.config_path == Path.cwd() / 'config'
        assert (Config.config_path / 'setting.yaml').is_file()
        assert (Config.config_path / 'tools.yaml').is_file()
        assert not Config.ScriptConfig
        # 新装用户没有旧版签到设置，SignFlow 首次启用时不能误继承宿主默认值。
        assert Config.ToolsConfig.GameSign is None
        assert not Config.ToolsConfig.GameSign_Accounts
        assert 'app.core.maa_manager' not in sys.modules

asyncio.run(run())
"""
    _run_config_startup(
        tmp_path, code.replace("__POWER_SUPPORTED__", repr(power_supported))
    )


def test_login_startup_uses_saved_delay_and_resets_to_immediate(tmp_path):
    code = """
import asyncio
from unittest.mock import AsyncMock, patch

from app.core import Config
from app.utils import environment, power, startup
from app.utils.windows import startup as windows
from tests.support.windows_startup import isolated_windows_startup

async def run():
    register_startup = windows.set_enabled
    with (
        isolated_windows_startup(),
        patch.object(power, "supported", False),
        patch.object(startup, "supported", True),
        patch.object(startup, "set_enabled", register_startup),
        patch.object(windows, "register_task", AsyncMock()) as register,
        patch.object(windows, "task_exists", AsyncMock(return_value=False)),
        patch.object(windows, "delete_task", AsyncMock()),
    ):
        await Config.init_config()
        await asyncio.gather(*tuple(Config.temp_task))
        assert Config.setting.Start.SelfStartDelayMinutes == 0
        with patch.object(environment, "is_development_environment", return_value=False):
            for patch_data, delay in [
                ({"IfSelfStart": True}, None),
                ({"SelfStartDelayMinutes": 7}, "PT7M"),
                ({"SelfStartDelayMinutes": 120}, "PT120M"),
                ({"SelfStartDelayMinutes": 0}, None),
            ]:
                register.reset_mock()
                await Config.update_setting({"Start": patch_data})
                task = register.await_args.args[1]
                assert task.findtext("Triggers/LogonTrigger/Delay") == delay
                assert task.findtext("Actions/Exec/Arguments") == "--auto-start"

asyncio.run(run())
"""
    _run_config_startup(tmp_path, code)


def test_unreadable_managed_blocks_startup_without_overwriting_config(tmp_path):
    """任一托管无法加载时中止启动，保留配置原文及数据版本。"""
    seed = """
import asyncio, json
from app.config import config_manager
from app.core import Config
from tests.support.script_adapter import SampleConfig
Config.ScriptConfig.register_initial_type(SampleConfig)
from app.models.config import QueueItem

async def run():
    await Config.check_data()
    ids = [
        Config.ScriptConfig.add(SampleConfig, payload={"Info": {"Name": name}})
        for name in ("G1", "BAD", "G2")
    ]
    await Config.ScriptConfig.commit()
    qid, queue = await Config.add_queue(payload={"Info": {"Name": "Q"}})
    for target in ids:
        queue.QueueItem.add(QueueItem, payload={"Info": {"ScriptId": str(target)}})
    await queue.QueueItem.commit()
    await config_manager.flush()
    (Config.work_path / "ids.json").write_text(json.dumps([str(i) for i in ids] + [str(qid)]))

asyncio.run(run())
"""
    start = """
import asyncio, json
from app.config import config_manager
from app.core import Config
from tests.support.script_adapter import SampleConfig
Config.ScriptConfig.register_initial_type(SampleConfig)

# 专项配置回调由 main.py 绑定，这里只走配置启动链。
g1, bad, g2, qid = json.loads((Config.work_path / "ids.json").read_text())

async def run():
    try:
        await Config.check_data()
    except Exception as exc:
        # 拒绝时要点名是哪一条，用户才知道去修哪份配置。
        assert bad in str(exc), exc
        return
    raise AssertionError("损坏配置未阻止启动")

asyncio.run(run())
"""
    _run_config_startup(tmp_path, seed)
    ids = json.loads((tmp_path / "ids.json").read_text())
    config = tmp_path / "config"
    scripts = config_io.read_dict_file(config / "scripts.yaml")
    # 类型照旧是已登记的 SampleConfig，只是这一条的值读不进来。
    scripts["data"][ids[1]]["Game"]["WaitTime"] = "oops"
    config_io.write_file(config / "scripts.yaml", scripts)
    files = ("scripts.yaml", "queues.yaml")
    original = {name: (config / name).read_bytes() for name in files}

    def data_version(value=None):
        with sqlite3.connect(tmp_path / "data" / "data.db") as db:
            if value is not None:
                db.execute("UPDATE version SET v = ?", (value,))
            return db.execute("SELECT v FROM version").fetchone()[0]

    assert data_version("v2.1") == "v2.1"
    _run_config_startup(tmp_path, start.replace("__LEGACY__", "True"))
    assert data_version() == "v2.1"
    assert {name: (config / name).read_bytes() for name in files} == original

    assert data_version("v2.3") == "v2.3"
    _run_config_startup(tmp_path, start.replace("__LEGACY__", "False"))
    assert {name: (config / name).read_bytes() for name in files} == original


def test_unreadable_managed_summary_omits_config_values(tmp_path):
    """加载失败中止启动，错误仍提供成员和字段定位且不含配置原值。"""
    secret = "whsec-LEAK-0123456789abcdef"
    seed = """
import asyncio, json
from app.config import config_manager
from app.core import Config
from tests.support.script_adapter import SampleConfig
Config.ScriptConfig.register_initial_type(SampleConfig)

async def run():
    await Config.check_data()
    uid = Config.ScriptConfig.add(SampleConfig, payload={"Info": {"Name": "BAD"}})
    await Config.ScriptConfig.commit()
    await config_manager.flush()
    (Config.work_path / "ids.json").write_text(json.dumps([str(uid)]))

asyncio.run(run())
"""
    start = """
import asyncio, json
from app.config import config_manager
from app.core import Config
from tests.support.script_adapter import SampleConfig
Config.ScriptConfig.register_initial_type(SampleConfig)

(bad,) = json.loads((Config.work_path / "ids.json").read_text())
SECRET = __SECRET__

async def run():
    try:
        await Config.check_data()
    except Exception as exc:
        text = str(exc)
        assert SECRET not in text, text
        assert bad in text and "WaitTime" in text and "int_parsing" in text, text
        return
    raise AssertionError("损坏配置未阻止启动")

asyncio.run(run())
""".replace("__SECRET__", repr(secret))
    _run_config_startup(tmp_path, seed)
    (bad,) = json.loads((tmp_path / "ids.json").read_text())
    config = tmp_path / "config"
    scripts = config_io.read_dict_file(config / "scripts.yaml")
    scripts["data"][bad]["Game"]["WaitTime"] = secret
    config_io.write_file(config / "scripts.yaml", scripts)
    log = tmp_path / "debug" / "app.log"

    with sqlite3.connect(tmp_path / "data" / "data.db") as db:
        db.execute("UPDATE version SET v = ?", ("v2.1",))
    _run_config_startup(tmp_path, start.replace("__LEGACY__", "True"))

    with sqlite3.connect(tmp_path / "data" / "data.db") as db:
        db.execute("UPDATE version SET v = ?", ("v2.3",))
    _run_config_startup(tmp_path, start.replace("__LEGACY__", "False"))
    # 原文照旧原样留在盘上，供恢复。
    saved = config_io.read_dict_file(config / "scripts.yaml")
    assert saved["data"][bad]["Game"]["WaitTime"] == secret
    text = log.read_text(encoding="utf-8", errors="replace")
    assert secret not in text


_QUEUE_UID = "a63ae3c5-4edd-4e21-bb35-a1ab009e8498"
_QUEUE_ORDER = [{"uid": _QUEUE_UID, "type": "QueueConfig"}]


@pytest.mark.parametrize(
    ("filename", "payload", "field"),
    [
        ("setting.yaml", {"Function": False}, "Function"),
        ("queues.yaml", {"order": {}, "data": {}}, "order"),
        ("queues.yaml", {"order": _QUEUE_ORDER, "data": []}, "data"),
        ("queues.yaml", {"order": _QUEUE_ORDER, "data": {_QUEUE_UID: 0}}, _QUEUE_UID),
        (
            "queues.yaml",
            {"order": _QUEUE_ORDER, "data": {_QUEUE_UID: {"QueueItem": []}}},
            "QueueItem",
        ),
    ],
    ids=["group", "order", "data", "member", "nested-collection"],
)
def test_malformed_config_blocks_upgrade_and_preserves_file(
    tmp_path, filename, payload, field
):
    code = f"""
import asyncio
import sqlite3
from contextlib import closing

from app.config import config_manager
from app.config.errors import ConfigAggregateError
from app.core import Config
from app.utils import io

path = Config.config_path / {filename!r}
io.write_file(path, {payload!r})
original = path.read_bytes()
with closing(sqlite3.connect(Config.database_path)) as db:
    db.execute("CREATE TABLE version(v text)")
    db.execute("INSERT INTO version VALUES ('v2.1')")
    db.commit()

async def run():
    try:
        await Config.check_data()
    except (ConfigAggregateError, TypeError) as error:
        assert {field!r} in str(error), error
        assert isinstance(error, TypeError) or "TypeError" in str(error), error
    else:
        raise AssertionError("错型配置未阻断迁移")
    assert path.read_bytes() == original
    with closing(sqlite3.connect(Config.database_path)) as db:
        assert db.execute("SELECT v FROM version").fetchone() == ("v2.1",)

    # 退出时也会 flush，不能把部分激活结果覆盖到原配置。
    await config_manager.flush()
    assert path.read_bytes() == original

asyncio.run(run())
"""
    _run_config_startup(tmp_path, code)


def test_layout_upgrade_preserves_settings_hardlinks_and_ledger(tmp_path):
    """启动写回不泄露或覆盖密文。旧数据回放不能回退已投递的通知。"""
    (tmp_path / "data").mkdir()
    with closing(sqlite3.connect(tmp_path / "data/data.db")) as db, db:
        db.execute("CREATE TABLE version(v text)")
        db.execute("INSERT INTO version VALUES ('v2.5')")
    config = tmp_path / "config"
    config_io.write_file(
        config / "setting.yaml",
        {"Update": {"FluxdownPath": str(tmp_path / "data/fluxdown/bin/fluxdown.exe")}},
    )
    config_io.write_file(
        config / "desktop-session/credentials.json", {"user": {"mode": "credssp"}}
    )
    rdp_accounts = {"host/target": "AQID", "host/damaged": "!!"}
    config_io.write_file(config / "local-rdp/credentials.json", rdp_accounts)
    uid = "12345678-90ab-4cde-8000-123456789abc"
    fixtures = {
        "data/maafw_runner_jobs/job": "temp/maafw_runner_jobs/job",
        "data/maafw_project_locks/lock": "state/maafw_project_locks/lock",
        "data/mfw/abc/project": "cache/mfw/abc/project",
        "data/maafw_blobs/aa/file": "cache/maafw_blobs/aa/file",
        "data/maafw_update_cache/pkg": "cache/maafw_update_cache/pkg",
        "data/cache/maafw_interface_loader/item": "cache/maafw_interface_loader/item",
        "data/maafw_agent_constraints/agent": "cache/maafw_agent_constraints/agent",
        "config/maafw_env_cache/probe": "cache/maafw_env_cache/probe",
        "config/maafw_agent_venvs/python": "cache/maafw_agent_venvs/python",
        f"data/{uid}/MaaFWBackups/original": f"backup/{uid}/MaaFWBackups/original",
        "config/maafw_runtime_pool/library": "cache/maafw_runtime_pool/library",
        "config/desktop-session/pending_reboot_resolved.json": "state/desktop-session/pending_reboot_resolved.json",
        "config/legacy-json/old.json": "backup/migrations/legacy-json/old.json",
        "config/scripts.yaml.m9a-managed-20260101.bak": "backup/migrations/scripts.yaml.m9a-managed-20260101.bak",
        "data/maafw_notifications/delivery.sqlite3": "state/maafw_notifications/delivery.sqlite3",
        "data/fluxdown/bin/fluxdown.exe": "cache/fluxdown/bin/fluxdown.exe",
        "data/fluxdown_server/token": "state/fluxdown/server/token",
        "data/GameApk/game.apk": "cache/downloads/GameApk/game.apk",
        f"data/{uid}/GeneralBackups/save": f"backup/{uid}/adapters/general_adapter/save",
        "data/plugin-market-official-v2-cache.json": "cache/plugin-market-official-v2-cache.json",
    }
    for name in fixtures:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(name.encode())
    # 旧版在换入账号配置后中断。升级后仍须按同级标记恢复原生配置。
    snapshot = tmp_path / "data" / uid / "Temp"
    live = tmp_path / "native"
    live.mkdir()
    (live / "config.ini").write_bytes(b"original")
    config_io.commit_native_config_snapshot(snapshot, live, script_id=uid)
    (live / "config.ini").write_bytes(b"injected")
    config_io.mark_native_config_injected(snapshot, live, script_id=uid)
    link = tmp_path / "link"
    link.hardlink_to(tmp_path / "config/maafw_runtime_pool/library")
    startup = """
import asyncio
from app.core import Config
from app.config import config_manager
async def run():
    await Config.check_data()
    await config_manager.flush()
    assert 'WindowsCredentials' not in Config.setting.model_dump(mode='json', context={'audience':'api'})
asyncio.run(run())
"""
    _run_config_startup(tmp_path, startup)
    for old, new in fixtures.items():
        assert not (tmp_path / old).exists()
        assert (tmp_path / new).read_bytes() == old.encode()
    assert link.samefile(tmp_path / "cache/maafw_runtime_pool/library")
    assert (
        config_io.recover_native_config(snapshot, live, expected_script_id=uid)
        == "restored"
    )
    assert (live / "config.ini").read_bytes() == b"original"
    settings = config_io.read_dict_file(config / "setting.yaml")
    assert settings["WindowsCredentials"] == {
        "DesktopSession": {"user": {"mode": "credssp"}},
        "LocalRdp": rdp_accounts,
    }
    assert settings["Update"]["FluxdownPath"] == str(
        tmp_path / "cache/fluxdown/bin/fluxdown.exe"
    )
    for name in ("desktop-session", "local-rdp"):
        assert not (config / name / "credentials.json").exists()
    record = config / ".config-migration-v2.json"
    assert (
        config_io.read_dict_file(record)["steps"]["data_directory_layout"]["state"]
        == "complete"
    )
    # 模拟恢复迁移前的操作归档。
    record.unlink()
    old = tmp_path / "data/maafw_notifications/delivery.sqlite3"
    old.parent.mkdir()
    old.write_bytes(b"stale")
    _run_config_startup(tmp_path, startup)
    assert not old.exists()
    assert (
        tmp_path / "state/maafw_notifications/delivery.sqlite3"
    ).read_bytes() != b"stale"
    assert [
        p.read_bytes()
        for p in (tmp_path / "backup/migrations/conflicts").rglob("delivery.sqlite3")
    ] == [b"stale"]


@pytest.mark.asyncio
async def test_windows_credentials_migrate_together_and_stay_private(
    isolated_app_paths, monkeypatch
):
    from app.config import config_manager
    from app.core.config.layout import finish_layout, migrate_windows_credentials
    from app.models.config import GlobalConfig

    config = isolated_app_paths
    record = config.config_path / ".config-migration-v2.json"
    desktop = config.config_path / "desktop-session/credentials.json"
    rdp = config.config_path / "local-rdp/credentials.json"
    settings = config.config_path / "setting.yaml"
    config_io.write_file(
        settings, {"WindowsCredentials": {"DesktopSession": {"other": None}}}
    )
    monkeypatch.setattr(config, "setting", GlobalConfig.build(file=settings))
    await config.setting.activate()
    config_io.write_file(desktop, {"user": {"mode": "credssp"}})
    config_io.write_file(rdp, {"host/target": []})
    with pytest.raises(ValueError, match="重新录入"):
        await migrate_windows_credentials(config)
    assert desktop.exists() and rdp.exists() and not record.exists()
    assert config.setting.WindowsCredentials.DesktopSession == {"other": None}

    config_io.write_file(rdp, {"host/target": "BAUG"})
    await migrate_windows_credentials(config)
    assert not desktop.exists() and not rdp.exists()
    config.setting.Voice.Enabled = False
    await config.setting.commit()
    await config_manager.flush()
    expected = {
        "DesktopSession": {"user": {"mode": "credssp"}, "other": None},
        "LocalRdp": {"host/target": "BAUG"},
    }
    assert config_io.read_dict_file(settings)["WindowsCredentials"] == expected
    assert "WindowsCredentials" not in await config.get_setting()
    await config_manager.export(config.temp_path)
    exported = (config.temp_path / "setting.yaml").read_text(encoding="utf-8")
    assert "BAUG" not in exported and "host/target" not in exported
    config_io.write_file(desktop, {"user": "AQID"})
    with pytest.raises(ValueError, match="不一致"):
        await migrate_windows_credentials(config)
    assert (
        desktop.exists()
        and config_io.read_dict_file(settings)["WindowsCredentials"] == expected
    )
    config_io.write_file(desktop, {"user": {"mode": "credssp"}})
    await migrate_windows_credentials(config)
    assert (
        not desktop.exists()
        and config_io.read_dict_file(settings)["WindowsCredentials"] == expected
    )
    finish_layout(config, record, "absent")
    assert record.exists()


@pytest.mark.asyncio
async def test_taskboard_migrates_before_data_root_exists(isolated_app_paths):
    from app.core.config.layout import migrate_layout
    from app.core.taskboard import TaskboardManager

    config = isolated_app_paths
    config.data_path.rmdir()
    original = config.config_path / "TaskboardData.json"
    config_io.write_file(original, {"selected_games": ["a"], "weekly_games": ["b"]})
    migrate_layout(config, config.config_path / ".config-migration-v2.json")
    board = TaskboardManager()
    assert (await board.load_state()).selected_games == ["a"]
    await board.save_selection(["c"])
    assert (await board.load_state()).weekly_games == ["b"]
    assert config_io.read_dict_file(config.state_path / original.name)[
        "selected_games"
    ] == ["c"]
    assert not original.exists()


def test_obsolete_pypi_state_is_removed_after_layout_migration(isolated_app_paths):
    from app.core.config.layout import STEP, migrate_layout

    config = isolated_app_paths
    record = config.config_path / ".config-migration-v2.json"
    config_io.write_file(record, {"version": 2, "steps": {STEP: {"state": "complete"}}})
    legacy = [
        config.data_path / name for name in ("pypi-source.json", "pypi-source.lock")
    ]
    for path in legacy:
        path.touch()
    keep = config.data_path / "other.json"
    keep.touch()
    assert not migrate_layout(config, record)
    assert keep.exists()
    for path in legacy:
        assert not path.exists()
        assert not (config.cache_path / path.name).exists()


@pytest.mark.parametrize("portable", [True, False])
def test_fluxdown_preserves_active_directory(isolated_app_paths, portable):
    from app.core.config.layout import migrate_layout

    config = isolated_app_paths
    for folder in (
        "fluxdown/bin",
        "fluxdown/server",
        "fluxdown/local",
        "fluxdown_server",
        "fluxdown_local",
    ):
        root = config.data_path / folder
        root.mkdir(parents=True)
        (root / "origin").write_text(folder)
    (config.data_path / "fluxdown/bin/cli.exe").touch()
    if portable:
        (config.data_path / "fluxdown_local/portable_data").mkdir()
    settings = config.config_path / "setting.yaml"
    config_io.write_file(
        settings, {"Update": {"FluxdownPath": "data/bin/../fluxdown/bin/cli.exe"}}
    )
    migrate_layout(config, config.config_path / ".config-migration-v2.json")
    assert (
        config.state_path / "fluxdown/server/origin"
    ).read_text() == "fluxdown_server"
    assert (config.state_path / "fluxdown/local/origin").read_text() == (
        "fluxdown_local" if portable else "fluxdown/local"
    )
    assert config_io.read_dict_file(settings)["Update"]["FluxdownPath"] == str(
        config.cache_path / "fluxdown/bin/cli.exe"
    )
    assert len(list((config.backup_path / "migrations/conflicts").rglob("origin"))) == 2


def test_layout_retries_cross_volume_cache_before_rewriting_fluxdown(
    isolated_app_paths, monkeypatch
):
    from app.core.config.layout import migrate_layout

    config = isolated_app_paths
    settings = config.config_path / "setting.yaml"
    record = config.config_path / ".config-migration-v2.json"
    exe = config.data_path / "fluxdown/bin/cli.exe"
    exe.parent.mkdir(parents=True)
    exe.touch()
    config_io.write_file(settings, {"Update": {"FluxdownPath": str(exe)}})
    rename = Path.rename

    def cross_volume(source, target):
        if source == exe.parent:
            raise OSError(errno.EXDEV, "cross-device")
        return rename(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", cross_volume)
        with pytest.raises(OSError, match="同卷"):
            migrate_layout(config, record)
    assert exe.is_file() and not record.exists()
    assert config_io.read_dict_file(settings)["Update"]["FluxdownPath"] == str(exe)
    migrate_layout(config, record)
    target = config.cache_path / "fluxdown/bin/cli.exe"
    assert target.is_file() and not exe.exists()
    assert config_io.read_dict_file(settings)["Update"]["FluxdownPath"] == str(target)


def test_layout_recovers_lone_marker_and_leaves_unmanaged_paths(isolated_app_paths):
    from app.core.config.layout import migrate_layout

    config = isolated_app_paths
    pending = config.data_path / ".upgrade-backup-migrating"
    pending.write_text("v5.9.0")
    user_dir = config.data_path / "custom/Temp"
    user_dir.mkdir(parents=True)
    settings = config.config_path / "setting.yaml"
    original = {"Update": {"FluxdownPath": "data/fluxdown/bin/missing.exe"}}
    config_io.write_file(settings, original)
    migrate_layout(config, config.config_path / ".config-migration-v2.json")
    assert not pending.exists()
    assert (
        config.data_path / ".upgrade-backup-version"
    ).read_text() == "pending:v5.9.0"
    assert user_dir.is_dir()
    assert config_io.read_dict_file(settings) == original


def test_worker_tools_need_no_host_config(tmp_path):
    _run_config_startup(
        tmp_path,
        """
import asyncio
import sys
from pathlib import Path
from app.utils.common import fluxdown_cli, game_resolution, hpatchz
state = Path.cwd() / "state"
exe = Path("dummy.exe")
exe.touch()
assert fluxdown_cli._server_data_dir(exe) == state / "fluxdown/server"
assert fluxdown_cli._local_cli_exe(exe).parent == state / "fluxdown/local"
assert game_resolution._default_journal_dir() == state / "maafw_resolution_journal"
cache = Path.cwd() / "cache/hpatchz"
cache.mkdir(parents=True)
hpatchz.update_native.HPATCHZ_FILENAME = "fixture"
(cache / "fixture").touch()
assert asyncio.run(hpatchz.ensure_hpatchz(cache=cache)) == cache / "fixture"
assert "app.core.config" not in sys.modules
""",
    )


def test_backups_already_in_legacy_backup_root_follow_adapter_after_layout_completed(
    isolated_app_paths,
):
    from app.core.config.layout import STEP, finish_layout

    config = isolated_app_paths
    record = config.config_path / ".config-migration-v2.json"
    config_io.write_file(record, {"version": 2, "steps": {STEP: {"state": "complete"}}})
    root = config.backup_path / "ec70a7d6-8759-4cfd-9a47-91de827bef10"
    old = root / "GeneralBackups"
    old.mkdir(parents=True)
    (old / "save").write_bytes(b"archive")
    (root / "unrelated").write_bytes(b"other")
    finish_layout(config, record, "current")
    finish_layout(config, record, "current")
    assert not old.exists()
    assert (root / "adapters/general_adapter/save").read_bytes() == b"archive"
    assert (root / "unrelated").read_bytes() == b"other"
