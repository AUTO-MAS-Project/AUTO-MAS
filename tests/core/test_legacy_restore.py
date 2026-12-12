"""T11 PR 2：缺包旧档与普通批次回退。

当前做法（#2446 待维护者确认）：缺必需插件的旧档整体启动失败，交无后端修复页补包后重启；
配置、数据版本保持原样，补包后引用照常定位。若改选「集合内保留占位、其余业务继续启动」：
- 本文件的缺包用例要改为断言启动就绪、缺包项进入 ``background_warnings`` 或占位状态，
  并另断言占位托管不可运行、引用它的队列项与计划仍可定位；
- ``check_legacy_restore.py`` 的「迁移后撤包」「加载失败」两步同理改断言；
- 回退用例不受影响：它验证的是读配置前已还原同批备份。
"""

import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from app.core.operation_backup import publish_backup

REPO = Path(__file__).resolve().parents[2]
LEGACY_CHECK = REPO / "docs/testing/t11/check_legacy_restore.py"
T05 = REPO / "docs/testing/t05/legacy-maaend"
NAMES = ("scripts.yaml", "plans.yaml", "queues.yaml")
OPERATION_ID = "01K9T1R000D4E5F6G7H8J9K0M1"


def _require_host_without_maaend() -> None:
    """缺包用例要求子进程在临时目录之外看不到 MaaEnd，否则临时旧档里的缺包不成立。

    仓库的测试插件目录（含 MaaEnd 候选包）按脚本的排除规则不算宿主环境，
    子进程启动时也会把它从 sys.path 剔除。
    """
    spec = importlib.util.spec_from_file_location("t11_legacy_check", LEGACY_CHECK)
    assert spec is not None and spec.loader is not None
    check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check)
    found = check.host_conflicts(
        ["auto-mas-maaend-adapter"], ["auto_mas_maaend_adapter"]
    )
    if found:
        pytest.fail(
            "前置条件不符：宿主解释器已能发现 MaaEnd，请改用不含它的 venv：\n"
            + "\n".join(found),
            pytrace=False,
        )


def _legacy_root(tmp_path: Path) -> Path:
    root = tmp_path / "user"
    shutil.copytree(T05, root / "config")
    (root / "data").mkdir()
    with closing(sqlite3.connect(root / "data/data.db")) as db, db:
        db.execute("CREATE TABLE version(v text)")
        db.execute("INSERT INTO version VALUES ('v2.2')")
    return root


def _db_version(root: Path) -> str:
    with closing(sqlite3.connect(root / "data/data.db")) as db:
        return db.execute("SELECT v FROM version").fetchone()[0]


@pytest.mark.parametrize(
    "test_plugins_on_pythonpath", [False, True], ids=["plain", "pythonpath"]
)
@pytest.mark.parametrize("mode", ["ordinary", "managed"])
def test_t05_legacy_without_maaend_fails_as_plugin_load(
    tmp_path, monkeypatch, mode, test_plugins_on_pythonpath
):
    """T05 v2.2 旧档、MaaEnd 不在环境：按插件加载失败，三份配置与数据版本原样。

    测试插件目录经 PYTHONPATH 带进子进程时，缺包仍须成立。
    """
    if test_plugins_on_pythonpath:
        monkeypatch.setenv("PYTHONPATH", str(REPO / ".test-plugins"))
    _require_host_without_maaend()
    root = _legacy_root(tmp_path)
    original = {name: (root / "config" / name).read_bytes() for name in NAMES}
    proc = subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            str(LEGACY_CHECK),
            "--child",
            mode,
            str(root),
            str(mode == "ordinary"),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert proc.returncode == 0, proc.stdout[-3000:] + proc.stderr[-3000:]
    result = json.loads(proc.stdout.strip().splitlines()[-1])

    assert result["ok"] is False, result
    assert result["stage"] == "plugin_load", result
    if mode == "managed":
        # 受管启动不在进程内装包，直接列出缺的专项交修复页。
        assert result["installs"] == [], result
        assert result["code"] == "BUSINESS_REQUIRED_PLUGIN_MISSING", result
        assert [
            (item["pluginName"], item["reason"], item["source"])
            for item in result["missingPlugins"]
        ] == [("maaend_adapter", "not_installed", "config")], result
    else:
        # 普通启动沿用旧档升级的进程内补装；装不上时阶段正确，但暂无缺包清单。
        assert result["installs"] == ["uv.install"], result
        assert result["code"] == "BUSINESS_PLUGIN_LOAD_FAILED", result
        assert result["missingPlugins"] == [], result
    assert {name: (root / "config" / name).read_bytes() for name in NAMES} == original
    assert _db_version(root) == "v2.2"


# 回退用例锚定的启动契约（main.py 改动这两处时须同步本用例）：
# 1. main.main() 在首次导入 app.core.config 之前调用 restore_before_config，换回同批备份；
#    ObserveConfig 在这次导入时记下盘面。
# 2. 业务配置在 uvicorn.Server.serve 启动的 lifespan 里由 Config.init_config 加载；这里把 serve
#    换成直接调用 init_config，不监听端口。
_RUN_MAIN = r"""
import json, sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

out = Path(sys.argv[1])
seen = {}

class ObserveConfig:
    # 第一次导入 Config 时记下盘面：回退必须在这之前把同批备份换回来。
    def find_spec(self, fullname, path, target=None):
        if fullname == "app.core.config" and not seen:
            import sqlite3
            from contextlib import closing
            seen["scripts"] = Path("config/scripts.yaml").read_text(encoding="utf-8")
            with closing(sqlite3.connect("data/data.db")) as db:
                seen["db"] = db.execute("SELECT v FROM version").fetchone()[0]
            seen["history"] = Path("history/note.txt").read_text(encoding="utf-8")
        return None

sys.meta_path.insert(0, ObserveConfig())

import uvicorn

async def serve(self, sockets=None):
    from app.core import Config, Plugin
    from app.core.business_readiness import settle_business_failure
    from app.plugin import uv

    result = {"seen": seen}
    try:
        with patch.object(uv, "prepare_environment", AsyncMock()):
            await Config.init_config(prepare_plugins=Plugin.initialize)
        result["ok"] = True
    except Exception as error:
        result["ok"] = False
        result["failure"] = settle_business_failure(
            error, operation_id=__import__("os").getenv("AUTO_MAS_OPERATION_ID")
        ).to_health()
    finally:
        await Plugin.shutdown()
    out.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")

uvicorn.Server.serve = serve
import main
main.main()
"""


def test_batch_rollback_restores_backup_before_config_is_read(tmp_path):
    """普通批次缺本批插件失败后回退：读配置前已换回同批备份，换回的旧环境照常就绪。"""
    root = tmp_path / "user"
    app_root = tmp_path / "program"
    for name in ("config", "data", "history"):
        (root / name).mkdir(parents=True)
    general = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a301"
    scripts = (
        "order:\n"
        f"  - uid: {general}\n"
        "    type: GeneralConfig\n"
        "data:\n"
        f"  {general}:\n"
        "    Info:\n"
        "      Name: T11 回退对照\n"
    )
    (root / "config/scripts.yaml").write_text(scripts, encoding="utf-8")
    with closing(sqlite3.connect(root / "data/data.db")) as db, db:
        db.execute("CREATE TABLE version(v text)")
        db.execute("INSERT INTO version VALUES ('v2.3')")
    (root / "history/note.txt").write_text("before batch", encoding="utf-8")
    baseline = (root / "config/scripts.yaml").read_bytes()

    # Python 在线备份同批三目录，随后 Runtime 换入候选、带操作编号启动。
    backup = publish_backup(root, OPERATION_ID)["backup"] | {"verifiedAtStop": "reused"}
    operations = app_root / "runtime-state/operations"
    (operations / OPERATION_ID).mkdir(parents=True)
    (operations / OPERATION_ID / "solver-input.json").write_text(
        json.dumps(
            {
                "operationId": OPERATION_ID,
                "requirements": ["auto-mas-t11-absent-adapter>=1.0"],
            }
        ),
        encoding="utf-8",
    )
    active = operations / "active.json"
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

    env = {
        **os.environ,
        "PYTHONPATH": str(REPO),
        "PYTHONIOENCODING": "utf-8",
        "AUTO_MAS_ENV": "development",
        "AUTO_MAS_SUPERVISED": "1",
        "AUTO_MAS_APP_ROOT": str(app_root),
        "AUTO_MAS_OPERATION_ID": OPERATION_ID,
    }
    env.pop("AUTO_MAS_RESTORE_MANIFEST", None)

    def start(name: str, environment: dict[str, str]) -> dict:
        out = tmp_path / f"{name}.json"
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", "-c", _RUN_MAIN, str(out)],
            cwd=root,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
        )
        assert proc.returncode == 0 and out.is_file(), (
            proc.stdout[-3000:] + proc.stderr[-3000:]
        )
        return json.loads(out.read_text(encoding="utf-8"))

    # 1. 验证启动：本批要求的插件不在环境，按插件加载失败，配置原样。
    batch = start("batch", env)
    assert batch["ok"] is False, batch
    failure = batch["failure"]
    assert (failure["stage"], failure["code"], failure["operationId"]) == (
        "plugin_load",
        "BUSINESS_REQUIRED_PLUGIN_MISSING",
        OPERATION_ID,
    ), failure
    assert [(item["reason"], item["source"]) for item in failure["missingPlugins"]] == [
        ("not_installed", "operation")
    ], failure
    assert (root / "config/scripts.yaml").read_bytes() == baseline

    # 2. 失败批次可能已写盘（verifying_boot 一律按可能写过处理），模拟半途改动。
    (root / "config/scripts.yaml").write_text("order: [\n", encoding="utf-8")
    with closing(sqlite3.connect(root / "data/data.db")) as db, db:
        db.execute("UPDATE version SET v = 'v9.9'")
    (root / "history/note.txt").write_text("partial", encoding="utf-8")

    # 3. 回退启动：Runtime 换回旧插件环境，带同一操作编号与恢复清单重启后端。
    record.update(stage="rolling_back")
    active.write_text(json.dumps(record), encoding="utf-8")
    rollback = start("rollback", env | {"AUTO_MAS_RESTORE_MANIFEST": str(active)})
    assert rollback["seen"] == {
        "scripts": scripts,
        "db": "v2.3",
        "history": "before batch",
    }, rollback
    # 失败批次的要求不再适用；换回的旧环境就绪。
    assert rollback["ok"] is True, rollback
    assert _db_version(root) == "v2.3"
    assert (root / "history/note.txt").read_text(encoding="utf-8") == "before batch"
