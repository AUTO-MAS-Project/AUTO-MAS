"""真实 main.main() 与应用 lifespan：经健康接口读取业务就绪结算，不需要发行 wheel。"""

import json
import sqlite3
import sys
import zipfile
from contextlib import closing
from pathlib import Path

import pytest

from app.core.business_readiness import BUSINESS_FAILURE_MESSAGE_MAX, STAGE_CODES
from app.core.operation_backup import publish_backup
from tests.support.business_startup import OPERATION_ID, expect, start_main

GENERAL = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a401"
MAA = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a402"


def _scripts(*, maa: bool = False) -> str:
    text = f"order:\n  - uid: {GENERAL}\n    type: GeneralConfig\n"
    if maa:
        text += f"  - uid: {MAA}\n    type: MaaConfig\n"
    text += f"data:\n  {GENERAL}:\n    Info:\n      Name: T11 就绪对照\n"
    if maa:
        text += f"  {MAA}:\n    Info:\n      Name: MAA\n"
    return text


def _root(tmp_path: Path, name: str) -> Path:
    root = tmp_path / name
    for folder in ("config", "data", "history"):
        (root / folder).mkdir(parents=True)
    (root / "config/scripts.yaml").write_text(_scripts(), encoding="utf-8")
    with closing(sqlite3.connect(root / "data/data.db")) as db, db:
        db.execute("CREATE TABLE version(v text)")
        db.execute("INSERT INTO version VALUES ('v2.3')")
    return root


@pytest.mark.parametrize(
    ("sdk", "case", "stage", "code"),
    [
        ("development", "ready", None, None),
        (
            "development",
            "corrupt_config",
            "config_migration",
            "BUSINESS_MIGRATION_FAILED",
        ),
        ("development", "history", "business_start", "BUSINESS_START_FAILED"),
        # 发行态只做就绪冒烟：多走一道已装环境核验，没有插件时照常就绪。
        ("production", "ready", None, None),
    ],
)
def test_lifespan_settles_through_health(tmp_path, sdk, case, stage, code):
    root = _root(tmp_path, case)
    if case == "corrupt_config":
        (root / "config/scripts.yaml").write_text("order: [\n", encoding="utf-8")
    elif case == "history":
        # 配置与插件都就绪，历史库路径被目录占住：失败在配置之后，归业务启动阶段。
        (root / "data/history.db").mkdir()
    setup = ""
    if sys.platform == "win32" and sdk == "production":
        # 空配置会关闭自启，启动时还会恢复分身备份。后台任务会捕获异常，
        # 因此在子进程内拦截并留下标记，不能只断言健康接口就绪。
        setup = """
import winreg
from pathlib import Path
from app.execution_session.child_session import startup_guard
from app.utils.common.process.runner import ProcessRunner

open_key = winreg.OpenKey
run_process = ProcessRunner.run_process

def check_key(key, path, *args, **kwargs):
    if path == startup_guard._JOURNAL:
        Path("system-access").write_text("StartupGuard")
        raise PermissionError
    return open_key(key, path, *args, **kwargs)

async def check_process(program, *args, **kwargs):
    if Path(program).stem.lower() == "schtasks":
        Path("system-access").write_text("schtasks")
        raise PermissionError
    return await run_process(program, *args, **kwargs)

winreg.OpenKey = check_key
ProcessRunner.run_process = staticmethod(check_process)
"""
    result = start_main(root, case, sdk=sdk, setup=setup)
    marker = root / "system-access"
    assert not marker.exists(), marker.read_text()
    failure = expect(result, stage, code, (str(root),))
    if failure is not None:
        assert failure["missingPackages"] == [], failure


@pytest.mark.parametrize(
    ("scenario", "setup", "stage", "needle"),
    [
        # 超长异常：后台错误与结算摘要都截断。
        (
            "long_error",
            "from app.core import Config\n"
            "async def explode(**kwargs):\n"
            "    raise RuntimeError('x' * 200_000)\n"
            "Config.init_config = explode\n",
            "business_start",
            "RuntimeError: xxx",
        ),
        # 触发器与下载中心不是插件，即使在插件准备里初始化，也不归 plugin_load。
        (
            "downloads",
            "from app.core import Downloads\n"
            "def boom(*args, **kwargs):\n"
            "    raise OSError('injected by Downloads.initialize')\n"
            "Downloads.initialize = boom\n",
            "business_start",
            "injected by Downloads.initialize",
        ),
        # 整包升级记不下迁移边界，迁移无法开始，归 config_migration。升级前备份照常
        # 准备（真实 UpgradeBackup 与 prepare），只让记迁移边界这一步失败。
        (
            "begin_migration",
            "from app.core.config.upgrade_backup import UpgradeBackup\n"
            "def boom(*args, **kwargs):\n"
            "    raise OSError('injected by UpgradeBackup.begin_migration')\n"
            "UpgradeBackup.begin_migration = boom\n",
            "config_migration",
            "injected by UpgradeBackup.begin_migration",
        ),
    ],
    ids=["long_error", "downloads", "begin_migration"],
)
def test_injected_failure_settles_in_its_stage(
    tmp_path, scenario, setup, stage, needle
):
    root = _root(tmp_path, scenario)
    env = {}
    if scenario == "begin_migration":
        # 升级前备份只在发行态、由桌面带版本号拉起的非受管启动里进行。
        env = {"AUTO_MAS_ENV": "production", "AUTO_MAS_DESKTOP_VERSION": "5.10.0"}
    result = start_main(root, scenario, setup=setup, env=env)
    failure = expect(result, stage, STAGE_CODES[stage])
    # 失败确实来自注入点，而不是别处先失败。
    assert needle in result["health"]["backgroundError"], result["health"]
    assert len(result["health"]["backgroundError"]) <= BUSINESS_FAILURE_MESSAGE_MAX + 1
    assert len(failure["message"]) <= BUSINESS_FAILURE_MESSAGE_MAX + 1


def test_batch_rollback_boot_uses_runtime_restored_data(tmp_path):
    """普通批次验证启动缺必需插件失败后回退：读配置前已换回同批备份，旧环境照常就绪。

    候选盘面的配置引用了候选环境里没有的专项，验证启动按插件加载失败。
    """
    root = _root(tmp_path, "user")
    app_root = tmp_path / "program"
    (root / "history/note.txt").write_text("before batch", encoding="utf-8")
    baseline = (root / "config/scripts.yaml").read_text(encoding="utf-8")

    # Python 在线备份同批三目录，随后 Runtime 换入候选、带操作编号启动。
    backup = publish_backup(root, OPERATION_ID)["backup"] | {"verifiedAtStop": "reused"}
    operation = app_root / "runtime-state/operations" / OPERATION_ID
    operation.mkdir(parents=True)
    (root / "config/scripts.yaml").write_text(_scripts(maa=True), encoding="utf-8")
    candidate = (root / "config/scripts.yaml").read_bytes()
    active = operation.parent / "active.json"
    record = {
        "schemaVersion": 1,
        "handoffProtocol": 1,
        "writer": "electron",
        "operationId": OPERATION_ID,
        "kind": "online_plugin_batch",
        "status": "in_progress",
        "stage": "verifying_boot",
        "backup": backup,
    }
    active.write_text(json.dumps(record), encoding="utf-8")
    env = {"AUTO_MAS_APP_ROOT": str(app_root), "AUTO_MAS_OPERATION_ID": OPERATION_ID}

    # 1. 验证启动：必需插件不在环境，按插件加载失败，配置原样。
    failure = expect(
        start_main(root, "batch", env=env),
        "plugin_load",
        "BUSINESS_REQUIRED_PLUGIN_MISSING",
    )
    assert [
        (item["pluginId"], item["packageName"], item["reason"])
        for item in failure["missingPackages"]
    ] == [("maa_adapter", "auto-mas-maa-adapter", "not_installed")], failure
    assert (root / "config/scripts.yaml").read_bytes() == candidate

    # 2. 失败批次可能已写盘（verifying_boot 一律按可能写过处理），模拟半途改动。
    (root / "config/scripts.yaml").write_text("order: [\n", encoding="utf-8")
    with closing(sqlite3.connect(root / "data/data.db")) as db, db:
        db.execute("UPDATE version SET v = 'v9.9'")
    (root / "history/note.txt").write_text("partial", encoding="utf-8")

    # 模拟 Runtime 成套换回数据后的盘面，只验证真实后端不再二次还原。
    # 归档和换入本身由 Runtime 的 TestLostResultAndResume 覆盖。
    with zipfile.ZipFile(root / backup["archivePath"]) as archive:
        for name in ("config/scripts.yaml", "data/data.db", "history/note.txt"):
            (root / name).write_bytes(archive.read(name))
    record.update(stage="rolling_back")
    active.write_text(json.dumps(record), encoding="utf-8")
    (root / backup["archivePath"]).unlink()
    rollback = start_main(root, "rollback", env=env)
    # 第一次导入 Config 之前三目录已换回同批备份，换回的配置不再引用 MAA。
    assert rollback["seen"] == {
        "config/scripts.yaml": baseline,
        "history/note.txt": "before batch",
        "db": "v2.3",
    }, rollback["seen"]
    expect(rollback, None, None)
