"""Cross-release acceptance. Set AUTO_MAS_HANDOFF_TEST_RUNTIME to the paired build."""

import json
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

OP = "01K9T1B000A1B2C3D4E5F6G7H8"
RUNTIME = os.getenv("AUTO_MAS_HANDOFF_TEST_RUNTIME")
pytestmark = pytest.mark.skipif(
    not RUNTIME, reason="paired Runtime executable required"
)
FIXTURES = Path(__file__).resolve().parents[2] / "docs/fixtures/operation-handoff"


def runtime_command(app, root, command, discard=False):
    completed = subprocess.run(
        [
            RUNTIME,
            "operation",
            command,
            "--operation-id",
            OP,
            "--app-root",
            str(app),
            "--data-root",
            str(root),
            "--output",
            "ndjson",
        ],
        stdout=subprocess.DEVNULL if discard else subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        timeout=45,
    )
    assert completed.returncode == 0, (completed.stdout, completed.stderr)
    if discard:
        return
    events = [json.loads(line) for line in completed.stdout.splitlines()]
    assert events[0]["type"] == "hello"
    assert [e["type"] for e in events].count("result") == 1
    assert events[-1]["success"] is True
    return events[-1]["details"]


@pytest.mark.parametrize(
    "scenario",
    ["full_upgrade", "full_upgrade_late", "unload_late", "changed_before_execute"],
)
def test_operation_backup_boundary(tmp_path, scenario):
    lifecycle = scenario in ("unload_late", "changed_before_execute")
    late_write = scenario.endswith("_late")
    changed = scenario == "changed_before_execute"
    app = tmp_path / "runtime-root"
    root = tmp_path / "user-root"
    manifest = app / "runtime-state/operations/active.json"
    manifest.parent.mkdir(parents=True)
    for directory in ("config", "data", "history"):
        (root / directory).mkdir(parents=True)
    db = root / "data/data.db"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE events(value TEXT)")
        conn.execute("INSERT INTO events VALUES ('before')")
        conn.commit()
    frontend = root / "config/frontend_config.json"
    frontend.write_text('{"epoch":1}')
    attachment = root / "history/large.log"
    payload = bytes(range(256)) * 8192 + b"end"
    attachment.write_bytes(payload)
    if lifecycle:
        # 真实拆卸删除专属配置，回调轨迹放在备份目录之外，不能被恢复动作覆盖。
        package = root / "handoff_probe"
        package.mkdir()
        (package / "__init__.py").write_text(
            """from pathlib import Path
from app.plugin.base import BasePlugin

class Probe(BasePlugin):
    async def pre_unload(self):
        Path("hooks").write_text("pre_unload")

    async def on_disable(self):
        with Path("hooks").open("a") as stream:
            stream.write(",disable")

    async def on_unload(self):
        with Path("hooks").open("a") as stream:
            stream.write(",unload")

PLUGIN = Probe
""",
            encoding="utf-8",
        )
        dedicated = root / "config/plugins/handoff_probe.yaml"
        dedicated.parent.mkdir()
        dedicated.write_bytes(b"before: 1\n")
    # Keep an active SQLite WAL at publication and close normally after the backup.
    program = """
import socket, sqlite3
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from app.api.core import Config, ShutdownCoordinator, router

conn = sqlite3.connect("data/data.db")
conn.execute("PRAGMA journal_mode=WAL")
conn.execute("CREATE TABLE checkpoint_probe(id)")
conn.commit()

Config.work_path = Path.cwd()
Config.config_path = Config.work_path / 'config'

@asynccontextmanager
async def lifespan(app):
    if Path("handoff_probe").exists():
        from app.config import config_manager
        from app.core import Plugin
        from app.models.config import GlobalConfig, PluginRecord, PluginRegistryCollection

        Config.setting = GlobalConfig.build()
        await Config.setting.activate()
        registry = Config.plugin_registry = PluginRegistryCollection.build([PluginRecord])
        await registry.activate()
        config_manager.register_root(registry, Config.config_path / 'plugin_registry.yaml')
        uid = registry.add(PluginRecord, payload={"info": {
            "plugin_name":"handoff_probe", "import_name":"handoff_probe", "source":"local"
        }})
        await registry.commit()
        item = registry[uid]
        item._project_dir = Config.work_path
        await Plugin.load(item)
        await Plugin.enable(item)
        item.info.source = 'installed'
        item.info.is_local = False
        item.info.version = '1.0'
        item.info.package_name = 'handoff-probe'
        await item.commit()
    yield

app = FastAPI(lifespan=lifespan)
app.include_router(router)

@app.post("/test/last-write")
async def last_write():
    conn.execute("INSERT INTO events VALUES ('after')")
    conn.commit()
    Path("history/final.png").write_bytes(b"final attachment")
    Path("config/frontend_config.json").write_text('{"epoch":2}')

async def teardown():
    from app.core.plugin.batch_lifecycle import finalize_batch
    finalize_batch(Config.work_path)
    conn.close()

ShutdownCoordinator.set_teardown(teardown)
server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
Config.server = server
with socket.socket() as listener:
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    Path("test-port").write_text(str(listener.getsockname()[1]))
    server.run(sockets=[listener])
assert ShutdownCoordinator.exit_reason == "update_restart"
"""
    started = datetime.now(UTC).isoformat()
    token = "t08-integration-test-token"
    with subprocess.Popen(
        [sys.executable, "-c", program],
        cwd=root,
        env=os.environ
        | {
            "PYTHONPATH": str(FIXTURES.parents[2]),
            "AUTO_MAS_DESKTOP_CONTROL_TOKEN": token,
            "AUTO_MAS_APP_ROOT": str(app),
            "AUTO_MAS_ENV": "production",
            "AUTO_MAS_TELEMETRY": "disabled",
        },
    ) as backend:
        try:
            port_file = root / "test-port"
            deadline = time.monotonic() + 20
            while not port_file.exists() and backend.poll() is None:
                assert time.monotonic() < deadline, "backend did not bind a port"
                time.sleep(0.05)
            assert backend.poll() is None
            with httpx.Client(
                base_url=f"http://127.0.0.1:{port_file.read_text()}",
                headers={"X-Mas-Desktop-Session": token},
                timeout=10,
                trust_env=False,
            ) as client:
                owner = {"ownerId": f"operation:{OP}"}
                path = "/api/core/change-drain"
                drain = client.post(path + "/begin", json=owner | {"policy": "wait"})
                assert drain.status_code == 200, drain.text
                assert drain.json()["isDrained"] is True
                assert db.with_suffix(".db-wal").stat().st_size > 32
                if lifecycle:
                    request = owner | {
                        "operationId": OP,
                        "instanceId": drain.json()["instanceId"],
                        "leaseId": drain.json()["leaseId"],
                        "targets": {},
                        "installs": {},
                        "removals": ["handoff_probe"],
                        "lock": "a" * 64,
                    }
                    response = client.post(
                        path + "/lifecycle", json=request | {"action": "preview"}
                    )
                    assert response.is_success, response.text
                    plan = response.json()
                    assert [
                        (i["name"], i["action"], i["mounted"]) for i in plan["items"]
                    ] == [("handoff_probe", "unload", True)]
                    assert not (root / "hooks").exists()
                    active = dict(
                        schemaVersion=1,
                        handoffProtocol=1,
                        writer="electron",
                        operationId=OP,
                        kind="online_plugin_batch",
                        stage="backing_up",
                        backup={"directories": ["config", "data"]},
                        pluginBatch={"lifecycle": plan},
                        lock={"sha256": request["lock"]},
                    )
                    manifest.write_text(json.dumps(active))
                    client.post(
                        path + "/lifecycle",
                        json=request | {"action": "check", "digest": plan["digest"]},
                    ).raise_for_status()
                else:
                    manifest.write_text(
                        json.dumps(
                            {
                                "schemaVersion": 1,
                                "handoffProtocol": 1,
                                "writer": "electron",
                                "operationId": OP,
                                "stage": "backing_up",
                                "backup": {"directories": ["config", "data"]},
                            }
                        )
                    )
                result = client.post(
                    path + "/backup",
                    json=owner
                    | (
                        {"planDigest": plan["digest"], "leaseId": request["leaseId"]}
                        if lifecycle
                        else {}
                    )
                    | {"operationId": OP, "instanceId": drain.json()["instanceId"]},
                )
                assert result.status_code == 200, result.text
                online = result.json()["backup"]
                if lifecycle:
                    online.update(
                        lifecycle=True, beforeDigest=result.json()["sourceDigest"]
                    )
                    manifest.write_text(
                        json.dumps(
                            active | {"stage": "handoff_pending", "backup": online}
                        )
                    )
                    original = (root / "config/plugin_registry.yaml").read_bytes()
                    assert b"handoff_probe" in original
                    assert dedicated.is_file() and not (root / "hooks").exists()
                    if changed:
                        frontend.write_text('{"epoch":2}')
                    for _ in range(2):
                        response = client.post(
                            path + "/lifecycle",
                            json=request
                            | {"action": "execute", "digest": plan["digest"]},
                        )
                        if changed:
                            assert response.status_code == 409, response.text
                            detail = response.json()["detail"]
                            assert detail["code"] == "LIFECYCLE_EXECUTION_FAILED"
                            assert "归档后数据发生变化" in detail["message"]
                            assert not (root / "hooks").exists()
                            assert dedicated.read_bytes() == b"before: 1\n"
                            assert (
                                root / "config/plugin_registry.yaml"
                            ).read_bytes() == original
                            assert json.loads(frontend.read_bytes()) == {"epoch": 2}
                            break
                        assert response.is_success, response.text
                        assert response.json()["success"], response.text
                        assert response.json()["items"] == [
                            {
                                "name": "handoff_probe",
                                "action": "unload",
                                "status": "done",
                                "unloadHook": None,
                            }
                        ]
                        assert (
                            root / "hooks"
                        ).read_text() == "pre_unload,disable,unload"
                        assert not dedicated.exists()
                        assert (
                            b"handoff_probe"
                            not in (root / "config/plugin_registry.yaml").read_bytes()
                        )
                if late_write:
                    client.post("/test/last-write").raise_for_status()
                closed = client.post(
                    "/api/core/close", json={"reason": "update_restart"}
                )
                assert closed.status_code == 200, closed.text
            assert backend.wait(timeout=10) == 0
        finally:
            if backend.poll() is None:
                backend.kill()
    assert not db.with_suffix(".db-wal").exists()
    record = json.loads((FIXTURES / "startup-handoff-success.json").read_bytes())
    if lifecycle:
        receipt = json.loads((manifest.parent / OP / "lifecycle.json").read_bytes())
        if changed:
            assert receipt == {
                "phase": "prepared",
                "operationId": OP,
                "digest": plan["digest"],
            }
            return
        assert receipt["items"] == response.json()["items"]
        assert receipt["digest"] == plan["digest"] and receipt["operationId"] == OP
        online.update(postDigest=receipt["postDigest"])
        record.update(kind="online_plugin_batch", replacedRevoked=True)
    record.update(
        operationId=OP, stage="backing_up", status="in_progress", backup=online
    )
    exited = datetime.now(UTC)
    assert datetime.fromisoformat(online["completedAt"]) < exited
    record["processHandoff"]["oldBackend"].update(
        pid=backend.pid, startedAt=started, exitedAt=exited.isoformat()
    )

    def run(command):
        manifest.write_text(json.dumps(record), encoding="utf-8")
        return runtime_command(app, root, command)

    result = run("backup-quiescent")["backup"]
    assert result["verifiedAtStop"] == (
        "rebacked_up" if late_write and not lifecycle else "reused"
    )
    assert result["completedAt"] == online["completedAt"]
    record.update(backup=result, stage="rolling_back")
    # 无论是否检测到写入，始终恢复完整的执行前快照。
    untouched = run("recover")
    expected = "retained_current" if lifecycle else "retained_new_sdk_restored_data"
    assert untouched["recoveryResult"] == expected
    assert untouched["dataRestored"] is True
    if lifecycle:
        assert result["archiveSha256"] == online["archiveSha256"]
        assert (root / "history/final.png").exists()
        assert dedicated.read_bytes() == b"before: 1\n"
        assert (root / "config/plugin_registry.yaml").read_bytes() == original
        assert (root / "hooks").read_text() == "pre_unload,disable,unload"
        late_write = False
    registry = root / "config/plugin_registry.yaml"
    registry.write_text("plugins: []")
    assert run("recover")["dataRestored"] is True
    if lifecycle:
        assert registry.read_bytes() == original
    else:
        assert not registry.exists()
    frontend.write_text("damaged")
    attachment.write_bytes(b"damaged")
    (root / "history/partial-migration").touch()
    db.write_bytes(b"damaged")
    restored = run("recover")
    assert restored["recoveryResult"] == expected
    assert restored["dataRestored"] is True
    assert attachment.read_bytes() == b"damaged"
    assert (root / "history/partial-migration").exists()
    with closing(sqlite3.connect(db)) as conn:
        rows = [r[0] for r in conn.execute("SELECT value FROM events ORDER BY rowid")]
    assert rows == (["before", "after"] if late_write else ["before"])
    assert json.loads(frontend.read_bytes())["epoch"] == (2 if late_write else 1)
    if late_write:
        assert (root / "history/final.png").read_bytes() == b"final attachment"
