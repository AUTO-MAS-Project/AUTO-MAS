"""历史记录的托管/账号稳定标识，以及 v1 数据库兼容回归。"""

import sqlite3
from datetime import date, datetime, timedelta, timezone
from uuid import UUID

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

V2_SCHEMA = """
BEGIN;
CREATE TABLE IF NOT EXISTS records (
    id TEXT PRIMARY KEY,
    time TEXT NOT NULL, timestamp REAL NOT NULL, date TEXT NOT NULL,
    username TEXT NOT NULL, script_name TEXT NOT NULL,
    script_id TEXT, user_id TEXT,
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
PRAGMA user_version=2;
COMMIT;
"""

V1_COLUMNS = [
    "id",
    "time",
    "timestamp",
    "date",
    "username",
    "script_name",
    "status",
    "message",
    "data",
    "log_path",
    "log_text_fallback",
    "storage_errors",
]

LEGACY_ID = "11111111-1111-4111-8111-111111111111"
LEGACY_TIME = datetime(2026, 11, 27, 10, 0, tzinfo=timezone.utc)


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


def insert_legacy_record(
    connection: sqlite3.Connection,
    *,
    record_id: str = LEGACY_ID,
    moment: datetime = LEGACY_TIME,
    username: str = "legacy-user",
    script_name: str = "legacy-script",
) -> None:
    connection.execute(
        """
        INSERT INTO records
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            record_id,
            moment.isoformat(),
            moment.timestamp(),
            moment.date().isoformat(),
            username,
            script_name,
            "error",
            "legacy failure",
            "{}",
            None,
            None,
            "[]",
        ),
    )


def record_columns(connection: sqlite3.Connection) -> list[str]:
    return [row[1] for row in connection.execute("PRAGMA table_info(records)")]


def table_names(connection: sqlite3.Connection) -> set[str]:
    return {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }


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

    with sqlite3.connect(store.database) as connection:
        assert record_columns(connection) == V1_COLUMNS
        assert connection.execute(
            "SELECT script_id, user_id FROM record_identity WHERE record_id=?",
            (str(saved.id),),
        ).fetchone() == ("script-uid", "user-uid")


@pytest.mark.asyncio
async def test_record_without_identity_stays_null(store):
    saved = await store.record(identity_record(script_id=None, user_id=None))
    assert saved.script_id is None
    assert saved.user_id is None
    with sqlite3.connect(store.database) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM record_identity WHERE record_id=?",
            (str(saved.id),),
        ).fetchone() == (0,)


@pytest.mark.asyncio
async def test_v1_database_keeps_schema_and_can_be_reopened_by_old_reader(
    isolated_app_paths,
):
    from app.core import Config

    database = Config.data_path / "history.db"
    database.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(database) as connection:
        connection.executescript(V1_SCHEMA)
        insert_legacy_record(connection)

    storage = history_module.HistoryStore()
    await storage.initialize(video_limit_bytes=1024 * 1024)
    try:
        with sqlite3.connect(database) as connection:
            # 新版只加附表，不修改 records 结构，也不抬版本号。
            assert connection.execute("PRAGMA user_version").fetchone()[0] == 1
            assert record_columns(connection) == V1_COLUMNS
            assert "record_identity" in table_names(connection)
            assert connection.execute(
                "SELECT COUNT(*) FROM record_identity"
            ).fetchone() == (0,)

        day = LEGACY_TIME.date()
        result = await storage.search(start_date=day, end_date=day, mode="DAILY")
        item = result[day.isoformat()]["legacy-user"].index[0]
        assert item.script_id is None
        assert item.user_id is None

        saved = await storage.record(identity_record())
        assert saved.script_id == "script-uid"
        assert saved.user_id == "user-uid"

        with sqlite3.connect(database) as connection:
            # 模拟旧版仍按 v1 读取并写入一条新历史。
            assert connection.execute("PRAGMA user_version").fetchone()[0] == 1
            assert record_columns(connection) == V1_COLUMNS
            insert_legacy_record(
                connection,
                record_id="22222222-2222-4222-8222-222222222222",
                username="old-reader-user",
            )
    finally:
        await storage.close()

    # 旧版写入后，新版仍能读到两条记录；旧版写入的记录没有标识。
    reopened = history_module.HistoryStore()
    await reopened.initialize(video_limit_bytes=1024 * 1024)
    try:
        day = LEGACY_TIME.date()
        result = await reopened.search(start_date=day, end_date=day, mode="DAILY")
        assert result[day.isoformat()]["old-reader-user"].index[0].script_id is None
        detail = await reopened.get_detail(record_id=saved.id)
        assert detail.script_id == "script-uid"
        assert detail.user_id == "user-uid"
    finally:
        await reopened.close()


@pytest.mark.asyncio
async def test_identity_rows_follow_record_cleanup(store):
    saved = await store.record(identity_record())
    with sqlite3.connect(store.database) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM record_identity WHERE record_id=?",
            (str(saved.id),),
        ).fetchone() == (1,)

    report = await store.prune(
        today=saved.time.date() + timedelta(days=2), retention_days=1
    )
    assert report.deleted_records == 1
    with sqlite3.connect(store.database) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM record_identity WHERE record_id=?",
            (str(saved.id),),
        ).fetchone() == (0,)


@pytest.mark.asyncio
async def test_preview_v2_database_falls_back_to_v1(isolated_app_paths):
    from app.core import Config

    database = Config.data_path / "history.db"
    database.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(database) as connection:
        connection.executescript(V2_SCHEMA)
        connection.execute(
            """
            INSERT INTO records
                (id, time, timestamp, date, username, script_name,
                 script_id, user_id, status, message, data, log_path,
                 log_text_fallback, storage_errors)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                LEGACY_ID,
                LEGACY_TIME.isoformat(),
                LEGACY_TIME.timestamp(),
                LEGACY_TIME.date().isoformat(),
                "preview-user",
                "preview-script",
                "preview-script-id",
                "preview-user-id",
                "error",
                "preview failure",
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
            assert connection.execute("PRAGMA user_version").fetchone()[0] == 1
            assert record_columns(connection) == V1_COLUMNS
            assert connection.execute(
                "SELECT script_id, user_id FROM record_identity WHERE record_id=?",
                (LEGACY_ID,),
            ).fetchone() == ("preview-script-id", "preview-user-id")
            # beta.1 使用不带列名的 12 个位置值写入，多一列都会失败。
            insert_legacy_record(
                connection,
                record_id="33333333-3333-4333-8333-333333333333",
                username="preview-old-reader",
            )
        day = LEGACY_TIME.date()
        result = await storage.search(start_date=day, end_date=day, mode="DAILY")
        item = result[day.isoformat()]["preview-user"].index[0]
        assert item.script_id == "preview-script-id"
        assert item.user_id == "preview-user-id"
        detail = await storage.get_detail(record_id=UUID(LEGACY_ID))
        assert detail.script_id == "preview-script-id"
        assert detail.user_id == "preview-user-id"
    finally:
        await storage.close()
