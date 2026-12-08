"""Cross-release acceptance. Set AUTO_MAS_HANDOFF_TEST_RUNTIME to the paired build."""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.core.operation_backup import publish_backup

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
def test_runtime_restores_committed_online_batch(tmp_path, late_write):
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
    # An actual backend commits after Python returns its archive, then exits
    # without checkpointing. Runtime must preserve the final WAL and attachment.
    program = """
import os, sqlite3, sys
from pathlib import Path
print("ready", flush=True)
if input() == "write":
    conn = sqlite3.connect("data/data.db")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("INSERT INTO events VALUES ('after')")
    conn.commit()
    Path("history/final.png").write_bytes(b"final attachment")
    Path("config/frontend_config.json").write_text('{"epoch":2}')
os._exit(0)
"""
    started = datetime.now(UTC).isoformat()
    with subprocess.Popen(
        [sys.executable, "-c", program],
        cwd=root,
        text=True,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as backend:
        try:
            assert backend.stdout.readline().strip() == "ready"
            online = publish_backup(root, OP)["backup"]
            backend.communicate("write\n" if late_write else "stop\n", timeout=10)
            assert backend.returncode == 0
        finally:
            if backend.poll() is None:
                backend.kill()
    if late_write:
        assert Path(str(db) + "-wal").stat().st_size > 32
    record = json.loads((FIXTURES / "startup-handoff-success.json").read_bytes())
    record.update(
        operationId=OP, stage="backing_up", status="in_progress", backup=online
    )
    record["processHandoff"]["oldBackend"].update(pid=backend.pid, startedAt=started)

    def run(command):
        manifest.write_text(json.dumps(record), encoding="utf-8")
        return runtime_command(app, root, command)

    result = run("backup-quiescent")["backup"]
    assert result["verifiedAtStop"] == ("rebacked_up" if late_write else "reused")
    assert result["completedAt"] == online["completedAt"]
    record.update(backup=result, stage="rolling_back")
    frontend.write_text("damaged")
    (root / "history/partial-migration").touch()
    db.write_bytes(b"damaged")
    assert run("recover")["recoveryResult"] == "retained_new_sdk_restored_data"
    assert not (root / "history/partial-migration").exists()
    with closing(sqlite3.connect(db)) as conn:
        rows = [r[0] for r in conn.execute("SELECT value FROM events ORDER BY rowid")]
    assert rows == (["before", "after"] if late_write else ["before"])
    assert json.loads(frontend.read_bytes())["epoch"] == (2 if late_write else 1)
    if late_write:
        assert (root / "history/final.png").read_bytes() == b"final attachment"


def test_lost_swap_result_converges_across_fresh_runtime_processes(tmp_path):
    app, root = tmp_path / "app", tmp_path / "user"
    root.mkdir()
    repo = app / "repo"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "--quiet", str(repo)], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=T08",
            "-c",
            "user.email=test@localhost",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "--allow-empty",
            "-qm",
            "baseline",
        ],
        check=True,
    )
    commit = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
    ).strip()
    live = app / "runtime/environment/venv"
    candidate = app / "runtime/candidates" / OP / "venv"
    previous = app / "runtime/previous" / OP / "venv"

    def environment(directory, label):
        subprocess.run(
            [sys.executable, "-m", "venv", "--copies", "--without-pip", str(directory)],
            check=True,
        )
        (directory / "generation").write_text(label)
        digest = hashlib.sha256()

        def visit(p):
            name = p.relative_to(directory).as_posix().encode()
            token = str(len(name)).encode() + b":" + name
            if p.is_dir():
                digest.update(b"D" + token)
                for child in sorted(p.iterdir(), key=lambda c: c.name.encode()):
                    visit(child)
            else:
                digest.update(
                    b"F" + token + hashlib.sha256(p.read_bytes()).hexdigest().encode()
                )

        visit(directory)
        return "sha256:" + digest.hexdigest()

    record = json.loads((FIXTURES / "online-batch-success.json").read_bytes())
    record["baseline"].update(
        environmentDigest=environment(live, "old"), sourceCommit=commit
    )
    record["candidate"]["candidateDigest"] = environment(candidate, "new")
    record["target"]["targetSourceCommit"] = commit
    started = datetime.now(UTC).isoformat()
    with subprocess.Popen([sys.executable, "-c", "pass"]) as old:
        assert old.wait(timeout=10) == 0
    record["processHandoff"]["oldBackend"].update(pid=old.pid, startedAt=started)
    record.update(
        stage="backing_up",
        status="in_progress",
        backup=publish_backup(root, OP)["backup"],
    )
    manifest = app / "runtime-state/operations/active.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps(record))
    record.update(
        stage="swapping",
        backup=runtime_command(app, root, "backup-quiescent")["backup"],
    )
    manifest.write_text(json.dumps(record))
    runtime_command(app, root, "swap", discard=True)
    expected_previous = previous.stat()
    for _ in range(2):
        assert (
            runtime_command(app, root, "verify-takeover")["nextStage"]
            == "verifying_boot"
        )
        assert runtime_command(app, root, "swap")["nextStage"] == "verifying_boot"
        assert os.path.samestat(previous.stat(), expected_previous)
        assert (previous / "generation").read_text() == "old"
        assert not candidate.exists()
    python = live / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    assert (
        subprocess.check_output(
            [
                str(python),
                "-B",
                "-c",
                "import sys,pathlib;print((pathlib.Path(sys.prefix)/'generation').read_text())",
            ],
            text=True,
        ).strip()
        == "new"
    )
