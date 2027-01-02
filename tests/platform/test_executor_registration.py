"""计划任务注册清理只接受一次性任务名，按原生状态确认结果。"""

import asyncio
import threading
from unittest.mock import Mock

import pytest

from app.execution_session.child_session import scheduler_cleanup as cleanup

_NAME = "AUTO-MAS-DesktopSession-" + "a" * 32


@pytest.mark.parametrize("delete", [0, 1])
def test_remove_requires_confirmed_absence(monkeypatch, delete):
    run = Mock(side_effect=[delete, 0x80070002])
    monkeypatch.setattr(cleanup, "_schtasks", run)
    cleanup.remove_registration(_NAME)
    path = "\\" + _NAME
    assert [call.args for call in run.call_args_list] == [
        ("/Delete", "/TN", path, "/F"),
        ("/Query", "/TN", path, "/HRESULT"),
    ]


@pytest.mark.parametrize("code", [0, 1, 0x80070005, 0x8004130B])
def test_unknown_state_is_not_absence(monkeypatch, code):
    monkeypatch.setattr(cleanup, "_schtasks", Mock(side_effect=[0, code]))
    with pytest.raises(RuntimeError, match="unconfirmed"):
        cleanup.remove_registration(_NAME)


@pytest.mark.parametrize("bad_name", ["*", "other", _NAME + "/F", "\\" + _NAME])
def test_no_wildcard_or_foreign_name(monkeypatch, bad_name):
    run = Mock()
    monkeypatch.setattr(cleanup, "_schtasks", run)
    with pytest.raises(ValueError):
        cleanup.remove_registration(bad_name)
    run.assert_not_called()


@pytest.mark.asyncio
async def test_cancel_waits_for_cleanup(monkeypatch):
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    done = threading.Event()
    release = threading.Event()

    def remove(name):
        assert name == _NAME
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(5)
        done.set()

    monkeypatch.setattr(cleanup, "remove_registration", remove)
    work = asyncio.create_task(
        cleanup.finish_cleanup(lambda: cleanup.remove_registration(_NAME))
    )
    try:
        await asyncio.wait_for(entered.wait(), 5)
        work.cancel()
        await asyncio.sleep(0)
        assert not work.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await work
    assert done.is_set()


@pytest.mark.parametrize("query", [0x80070002, 0x80070005])
def test_delete_timeout_requires_independent_query(monkeypatch, query):
    import subprocess

    run = Mock(side_effect=[subprocess.TimeoutExpired("schtasks", 5), query])
    monkeypatch.setattr(cleanup, "_schtasks", run)
    if query == 0x80070002:
        cleanup.remove_registration(_NAME)
    else:
        with pytest.raises(RuntimeError, match="unconfirmed"):
            cleanup.remove_registration(_NAME)
    assert run.call_args.args == ("/Query", "/TN", "\\" + _NAME, "/HRESULT")
