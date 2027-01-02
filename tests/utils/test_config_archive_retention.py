"""Config snapshot retention with a deterministic clock and actual disk files."""

from datetime import datetime, timedelta

import pytest

from app.utils.common.config import archive


@pytest.fixture
def clock(monkeypatch):
    """Keep the clock fixed only; exercise the production filesystem operations."""

    class FrozenDateTime(datetime):
        current = datetime(2026, 12, 29, 1, 0, 0)

        @classmethod
        def now(cls, tz=None):
            return cls.current

    monkeypatch.setattr(archive, "datetime", FrozenDateTime)
    return FrozenDateTime


def payload(n):
    return f"synthetic-history-{n}".encode()


def retained(root):
    return [(root / ts / "config.json").read_bytes() for ts in archive.list_times(root)]


@pytest.mark.parametrize("keep", [1, 10])
@pytest.mark.parametrize("source", ["files", "directory"])
def test_same_second_rotation_preserves_latest(clock, tmp_path, keep, source):
    store = tmp_path / "snapshots"
    src = tmp_path / "source"
    src.mkdir()

    for n in range(25):
        if source == "directory":
            (src / "config.json").write_bytes(payload(n))
            last = archive.archive_dir(src, store, keep=keep)
        else:
            last = archive.archive_files({"config.json": payload(n)}, store, keep=keep)
        assert last is not None
        expected = [payload(i) for i in range(n, max(-1, n - keep), -1)]
        assert retained(store) == expected, (
            n,
            archive.list_times(store),
            last.exists(),
        )
        assert last.is_dir() and last.name == archive.list_times(store)[0]

    assert archive.archive_files({"config.json": payload(24)}, store, keep=keep) is None
    assert len(archive.list_times(store)) == keep


def test_normal_distinct_seconds_and_history_after_revert(clock, tmp_path):
    store = tmp_path / "snapshots"
    for n in range(12):
        if n:
            clock.current += timedelta(seconds=1)
        now = clock.current.strftime(archive._TIME_FORMAT)
        last = archive.archive_files({"config.json": payload(n)}, store)
        assert last is not None and last.name == now
        assert archive.archive_files({"config.json": payload(n)}, store) is None

    assert retained(store) == [payload(n) for n in range(11, 1, -1)]
    clock.current += timedelta(seconds=1)
    latest = archive.archive_files({"config.json": payload(6)}, store)
    assert latest is not None and latest.is_dir()
    assert retained(store) == [payload(6), *[payload(n) for n in range(11, 2, -1)]]


def test_force_after_same_second_rotation_keeps_all_and_restores_selected(
    clock, tmp_path
):
    store = tmp_path / "snapshots"
    for n in range(11):
        assert archive.archive_files({"config.json": payload(n)}, store) is not None
    before = archive.list_times(store)
    assert retained(store) == [payload(n) for n in range(10, 0, -1)]
    assert archive.archive_files({"config.json": payload(3)}, store, force=True) is None
    assert archive.list_times(store) == before

    saved = archive.archive_files({"config.json": payload(11)}, store, force=True)
    assert saved is not None and saved.is_dir()
    assert archive.list_times(store) == [saved.name, *before]
    assert retained(store) == [payload(n) for n in range(11, 0, -1)]

    target = tmp_path / "restore-target"
    target.mkdir()
    (target / "config.json").write_bytes(payload(11))
    selected = before[-1]
    archive.restore_dir(store, selected, target)
    assert (target / "config.json").read_bytes() == payload(1)
    assert (saved / "config.json").read_bytes() == payload(11)


def test_same_second_gap_with_existing_partial_and_non_snapshot_dir(clock, tmp_path):
    store = tmp_path / "snapshots"
    now = clock.current.strftime(archive._TIME_FORMAT)
    existing = store / f"{now}-11"
    existing.mkdir(parents=True)
    (existing / "config.json").write_bytes(payload(10))
    partial = store / f"{now}-12.partial"
    partial.mkdir()
    (partial / "staged").write_bytes(b"partial")
    other = store / "mas-backups"
    other.mkdir()
    (other / "keep").write_bytes(b"unrelated")

    saved = archive.archive_files({"config.json": payload(11)}, store)
    assert saved is not None and saved.name == f"{now}-13"
    assert archive.list_times(store) == [saved.name, existing.name]
    assert retained(store) == [payload(11), payload(10)]
    assert (partial / "staged").read_bytes() == b"partial"
    assert (other / "keep").read_bytes() == b"unrelated"


def test_force_retains_existing_history_in_distinct_seconds(clock, tmp_path):
    store = tmp_path / "snapshots"
    for n in range(11):
        if n:
            clock.current += timedelta(seconds=1)
        assert archive.archive_files({"config.json": payload(n)}, store) is not None
    before = archive.list_times(store)
    assert retained(store) == [payload(n) for n in range(10, 0, -1)]
    clock.current += timedelta(seconds=1)
    saved = archive.archive_files({"config.json": payload(11)}, store, force=True)
    assert saved is not None and saved.is_dir()
    assert archive.list_times(store) == [saved.name, *before]
    assert retained(store) == [payload(n) for n in range(11, 0, -1)]
