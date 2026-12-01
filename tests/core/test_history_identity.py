"""历史记录的托管/账号稳定标识，以及 v1 数据库升级到 v2。"""

import sqlite3
from datetime import date, datetime, timezone

import pytest

import app.core.history as history_module
from app.models.schema import HistoryWrite
from tests.support.history import store as store

V1_SCHEMA = """
BEGIN;
CREATE TABLE IF NOT EXISTS records (
    id TEXT PRIMARY KEY,
    time TEXT NOT NULL, timestamp REAL NOT NULL, date TEXT NOT NULL,
    username TEXT NOT NULL, script_name TEXT NOT NULL,
    status TEXT NOT NULL, message TEXT NOT NULL, data TEXT NOT NULL,
    log_path TEXT, log_text_fallback TEXT, storage_errors TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS attachments (
    archive_order INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    record_id TEXT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    kind TEXT NOT NULL, role TEXT NOT NULL, display_name TEXT NOT NULL,
    relative_path TEXT, byte_size INTEGER NOT NULL,
    saved_via TEXT, available INTEGER NOT NULL, unavailable_reason TEXT
);
CREATE TABLE IF NOT EXISTS pending_files (
    attachment_id TEXT PRIMARY KEY,
    record_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    target_path TEXT NOT NULL,
    source_path TEXT,
    byte_size INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS history_date ON records(date, timestamp, id);
CREATE INDEX IF NOT EXISTS history_user ON records(username, timestamp, id);
CREATE INDEX IF NOT EXISTS history_script ON records(script_name, timestamp, id);
CREATE INDEX IF NOT EXISTS history_attachments ON attachments(record_id);
PRAGMA user_version=1;
COMMIT;
"""


def identity_record(**overrides):
    values = {
        "time": datetime.now(timezone.utc),
        "username": "synthetic-user",
        "script_name": "synthetic-script",
        "script_id": "script-uid",
        "user_id": "user-uid",
        "status": "error",
        "message": "synthetic failure",
        "logs": "synthetic log",
    }
    values.update(overrides)
    return HistoryWrite(**values)


@pytest.mark.asyncio
async def test_record_roundtrip_keeps_identity(store):
    saved = await store.record(identity_record())
    assert saved.script_id == "script-uid"
    assert saved.user_id == "user-uid"

    today = saved.time.date()
    result = await store.search(start_date=today, end_date=today, mode="DAILY")
    item = result[today.isoformat()]["synthetic-user"].index[0]
    assert item.script_id == "script-uid"
    assert item.user_id == "user-uid"

    detail = await store.get_detail(record_id=saved.id)
    assert detail.script_id == "script-uid"
    assert detail.user_id == "user-uid"


@pytest.mark.asyncio
async def test_record_without_identity_stays_null(store):
    saved = await store.record(identity_record(script_id=None, user_id=None))
    assert saved.script_id is None
    assert saved.user_id is None


@pytest.mark.asyncio
async def test_v1_database_migrates_and_keeps_old_rows(isolated_app_paths):
    from app.core import Config

    database = Config.data_path / "history.db"
    database.parent.mkdir(parents=True, exist_ok=True)
    moment = datetime(2026, 11, 27, 10, 0, tzinfo=timezone.utc)
    with sqlite3.connect(database) as connection:
        connection.executescript(V1_SCHEMA)
        connection.execute(
            """
            INSERT INTO records
                (id, time, timestamp, date, username, script_name,
                 status, message, data, log_path, log_text_fallback, storage_errors)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "11111111-1111-4111-8111-111111111111",
                moment.isoformat(),
                moment.timestamp(),
                moment.date().isoformat(),
                "legacy-user",
                "legacy-script",
                "error",
                "legacy failure",
                "{}",
                None,
                None,
                "[]",
            ),
        )

    storage = history_module.HistoryStore()
    await storage.initialize(video_limit_bytes=1024 * 1024)
    try:
        with sqlite3.connect(database) as connection:
            assert connection.execute("PRAGMA user_version").fetchone()[0] == 2
            columns = {
                row[1] for row in connection.execute("PRAGMA table_info(records)")
            }
            assert {"script_id", "user_id"} <= columns
            assert connection.execute(
                "SELECT script_id, user_id FROM records"
            ).fetchone() == (None, None)

        day = date(2026, 11, 27)
        result = await storage.search(start_date=day, end_date=day, mode="DAILY")
        item = result[day.isoformat()]["legacy-user"].index[0]
        assert item.script_id is None
        assert item.user_id is None

        # 迁移后新记录正常写入并带标识
        saved = await storage.record(identity_record())
        assert saved.script_id == "script-uid"
    finally:
        await storage.close()
