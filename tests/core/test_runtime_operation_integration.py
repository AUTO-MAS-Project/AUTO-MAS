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


@pytest.mark.parametrize("late_write", [False, True])
def test_full_upgrade_restores_only_dirty_migration(tmp_path, late_write, monkeypatch):
    from app.core.config.upgrade import mark_operation_migration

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
    # Keep an active SQLite WAL at publication and close normally after the backup.
    program = """
import socket, sqlite3
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from app.api.core import Config, ShutdownCoordinator, router

conn = sqlite3.connect("data/data.db")
conn.execute("PRAGMA journal_mode=WAL")
conn.execute("CREATE TABLE checkpoint_probe(id)")
conn.commit()

app = FastAPI()
app.include_router(router)
Config.work_path = Path.cwd()

@app.post("/test/last-write")
async def last_write():
    conn.execute("INSERT INTO events VALUES ('after')")
    conn.commit()
    Path("history/final.png").write_bytes(b"final attachment")
    Path("config/frontend_config.json").write_text('{"epoch":2}')

async def teardown():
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
                result = client.post(
                    path + "/backup",
                    json=owner
                    | {"operationId": OP, "instanceId": drain.json()["instanceId"]},
                )
                assert result.status_code == 200, result.text
                online = result.json()["backup"]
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
    assert result["verifiedAtStop"] == ("rebacked_up" if late_write else "reused")
    assert result["completedAt"] == online["completedAt"]
    record.update(backup=result, stage="rolling_back")
    # 握手前失败不能用备份覆盖当前文件，只有迁移确实进入写入区且停稳水位变化才还原。
    untouched = run("recover")
    assert untouched["recoveryResult"] == "retained_current"
    assert untouched["dataRestored"] is False
    monkeypatch.setenv("AUTO_MAS_OPERATION_ID", OP)
    mark_operation_migration(root)
    assert run("recover")["dataRestored"] is False
    frontend.write_text("damaged")
    (root / "history/partial-migration").touch()
    db.write_bytes(b"damaged")
    restored = run("recover")
    assert restored["recoveryResult"] == "retained_new_sdk_restored_data"
    assert restored["dataRestored"] is True
    assert not (root / "history/partial-migration").exists()
    with closing(sqlite3.connect(db)) as conn:
        rows = [r[0] for r in conn.execute("SELECT value FROM events ORDER BY rowid")]
    assert rows == (["before", "after"] if late_write else ["before"])
    assert json.loads(frontend.read_bytes())["epoch"] == (2 if late_write else 1)
    if late_write:
        assert (root / "history/final.png").read_bytes() == b"final attachment"
