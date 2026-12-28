from datetime import datetime

import pytest

from app.task.general.log_locator import LogLocator
from app.task.general.log_preview import preview_log


def test_log_directory_created_after_script_start(tmp_path):
    now = datetime(2026, 11, 25)
    log = tmp_path / "logs" / "2026-11-25.log"
    locator = LogLocator(log, "%Y-%m-%d")

    assert locator.running_candidate(now) is None
    assert locator.latest(now) is None

    log.parent.mkdir()
    log.touch()
    assert locator.running_candidate(now).path == log
    assert locator.latest(now) == log


def test_sequence_filters_bad_dates_and_preserves_runtime_scope(tmp_path):
    now = datetime(2026, 11, 25, 12)
    for name in (
        "2026-11-31-99.log",
        "2026-11-24-100.log",
        "2026-11-25-2.log",
        "2026-11-25-10.log",
        "2026-11-25-15.txt",
    ):
        (tmp_path / name).touch()
    locator = LogLocator(tmp_path / "2026-10-01-1.log", "%Y-%m-%d******")
    assert locator.latest(now).name == "2026-11-25-10.log"
    assert locator.running_candidate(now).number == 15
    assert locator.running_candidate(datetime(2026, 11, 26)) is None
    assert locator.latest(datetime(2026, 11, 26)).name == "2026-11-25-10.log"


@pytest.mark.parametrize("fmt", ["Azur-%Y-%m-%d", "Azur-%Y-%m-%d.log"])
def test_sample_is_not_a_fallback(tmp_path, fmt):
    sample = tmp_path / "Azur-2026-10-01.log"
    current = tmp_path / "Azur-2026-11-25.log"
    current.touch()
    sample.touch()
    locator = LogLocator(sample, fmt)
    now = datetime(2026, 11, 25)
    assert locator.latest(now) == current
    sample.unlink()
    assert locator.running_candidate(now).path == current
    current.unlink()
    assert locator.latest(now) is None


def test_bounded_preview_preserves_complete_lines_and_encodings(tmp_path):
    path = tmp_path / "fixed.log"
    path.write_bytes(
        "第一行\r\n".encode("utf-8-sig")
        + b"x" * 600000
        + b"\r\n"
        + "末行\r\n".encode("gbk")
    )
    assert preview_log(path, "", "head", 100) == (path.name, ["第一行"], True)
    assert preview_log(path, "", "tail", -1) == (path.name, ["末行"], True)
    path.write_bytes(b"x" * 600000)
    with pytest.raises(OverflowError):
        preview_log(path, "", "tail", -1)


def test_preview_rejects_link_outside_directory(tmp_path):
    folder = tmp_path / "logs"
    folder.mkdir()
    target = tmp_path / "private.log"
    target.write_text("private")
    link = folder / "2026-11-25.log"
    try:
        link.symlink_to(target)
    except OSError as exc:
        pytest.skip(f"无法创建符号链接: {exc}")
    with pytest.raises(PermissionError):
        preview_log(link, "", "head", 1)
    with pytest.raises(FileNotFoundError):
        preview_log(folder / "2026-11-22.log", "%Y-%m-%d", "head", 1)


def test_preview_rechecks_blocked_directory_and_line_limits(tmp_path, monkeypatch):
    path = tmp_path / "fixed.log"
    path.write_bytes(b"line\n" * 5001)
    assert preview_log(path, "", "tail", -1) == (path.name, ["line"] * 5000, True)
    assert preview_log(path, "", "tail", 0) == (path.name, [], True)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(PermissionError):
        preview_log(path, "", "head", 1)


def test_preview_retries_rotation_once(tmp_path, monkeypatch):
    original = tmp_path / "2026-11-25.log"
    original.write_text("old")
    latest = original.with_name("2026-11-26.log")
    open_file = type(original).open

    def rotate(path, *args, **kwargs):
        if path == original:
            original.unlink()
            latest.write_text("new")
        return open_file(path, *args, **kwargs)

    monkeypatch.setattr(type(original), "open", rotate)
    assert preview_log(original, "%Y-%m-%d", "tail", 1) == (latest.name, ["new"], False)


def test_latest_prefers_non_future_candidates_for_partial_formats(tmp_path):
    cross_year = tmp_path / "year"
    cross_year.mkdir()
    for name in ("12-30.log", "12-31.log", "01-02.log"):
        (cross_year / name).touch()
    locator = LogLocator(cross_year / "12-30.log", "%m-%d")
    now = datetime(2027, 1, 2, 10)
    assert locator.latest(now) == cross_year / "01-02.log"
    (cross_year / "01-02.log").unlink()
    assert locator.latest(now) == cross_year / "12-31.log"

    cross_midnight = tmp_path / "time"
    cross_midnight.mkdir()
    for name in ("23-30-00.log", "07-50-00.log"):
        (cross_midnight / name).touch()
    time_locator = LogLocator(cross_midnight / "23-30-00.log", "%H-%M-%S")
    assert (
        time_locator.latest(datetime(2026, 12, 24, 8, 0, 0))
        == cross_midnight / "07-50-00.log"
    )
