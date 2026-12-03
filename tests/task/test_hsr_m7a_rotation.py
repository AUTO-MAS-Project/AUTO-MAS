"""直控用户在三月七开启多账号时改由三月七轮流运行全部账号。"""

import asyncio
import os
import sys
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.task.HSR import manager
from app.task.HSR.tools import native_control
from app.task.HSR.tools.m7a_accounts import M7ARotation, read_m7a_rotation
from app.task.HSR.tools.native_control import HSRRunResult
from app.task.legacy import TaskExecuteBase
from app.utils import ProcessManager

INDEX = """enabled: {enabled}
current: '100000001'
accounts:
- uid: '100000001'
  name: 大号
- uid: '100000002'
  name: 小号
  rotate: {rotate}
"""


def write_index(path, *, enabled="true", rotate="true"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(INDEX.format(enabled=enabled, rotate=rotate), encoding="utf-8")


@pytest.mark.parametrize("layout", ["userdata", "legacy"])
def test_reads_rotating_accounts_from_current_data_layout(tmp_path, layout):
    if layout == "userdata":
        (tmp_path / "userdata").mkdir()
        (tmp_path / "userdata" / "config.yaml").write_text("", encoding="utf-8")
        index = tmp_path / "userdata" / "accounts" / "accounts.yaml"
    else:
        (tmp_path / "config.yaml").write_text("", encoding="utf-8")
        index = tmp_path / "settings" / "accounts" / "accounts.yaml"
    write_index(index)

    rotation = read_m7a_rotation(tmp_path)

    assert rotation == M7ARotation(index_path=index, accounts=("大号", "小号"))


@pytest.mark.parametrize(
    "content",
    [
        INDEX.format(enabled="false", rotate="true"),
        # 只有一个账号参与轮流：照旧单账号运行。
        INDEX.format(enabled="true", rotate="false"),
        "enabled: true\naccounts:\n- uid: '1'\n  rotate: false\n",
        "enabled: true\naccounts: []\n",
        "enabled: [\n",
        None,
    ],
)
def test_disabled_or_unusable_index_keeps_plain_direct_run(tmp_path, content):
    (tmp_path / "userdata").mkdir()
    (tmp_path / "userdata" / "config.yaml").write_text("", encoding="utf-8")
    if content is not None:
        index = tmp_path / "userdata" / "accounts" / "accounts.yaml"
        index.parent.mkdir(parents=True)
        index.write_text(content, encoding="utf-8")

    assert read_m7a_rotation(tmp_path) is None


@pytest.mark.parametrize("code", [0, 3])
def test_rotation_waits_for_exit_across_per_account_stop_markers(
    tmp_path, monkeypatch, code
):
    """轮流时每个账号都会打「停止运行」，整轮以父进程退出为准。"""
    (tmp_path / "March7th Assistant.exe").touch()
    (tmp_path / "simulate.py").write_text(
        "import pathlib, sys, time\n"
        "pathlib.Path('argv.txt').write_text(' '.join(sys.argv[1:]), encoding='utf-8')\n"
        "print('停止运行', flush=True)\n"
        "time.sleep(0.6)\n"
        "print('second account', flush=True)\n"
        "print('停止运行', flush=True)\n"
        f"sys.exit({code})\n",
        encoding="utf-8",
    )
    original_open = ProcessManager.open_process
    original_runner = native_control.M7ARunner

    async def open_python(process_manager, program, *args, **kwargs):
        kwargs["env"] = {
            **(kwargs.get("env") or os.environ),
            "PYTHONIOENCODING": "utf-8",
        }
        await original_open(
            process_manager,
            sys.executable,
            "-u",
            str(tmp_path / "simulate.py"),
            *args,
            **kwargs,
        )

    monkeypatch.setattr(ProcessManager, "open_process", open_python)
    monkeypatch.setattr(
        native_control,
        "M7ARunner",
        lambda *a, **k: original_runner(*a, completion_grace_timeout=0.15, **k),
    )
    session = native_control.M7ADirectControlSession(tmp_path, lambda _: None)

    async def scenario():
        try:
            return await asyncio.wait_for(session.run(5, rotation=True), timeout=8)
        finally:
            await session.close()

    result = asyncio.run(scenario())

    assert (tmp_path / "argv.txt").read_text(encoding="utf-8") == "main --account all"
    assert result.success is (code == 0)
    assert result.returncode == code


class FakeSession:
    def __init__(self, calls, result):
        self.calls = calls
        self.result = result

    async def run(self, timeout, **kwargs):
        self.calls.append((timeout, kwargs))
        return self.result

    async def cancel(self):
        pass

    async def close(self):
        pass


def fake_user(name):
    log_item = SimpleNamespace(set_state=AsyncMock())
    item = SimpleNamespace(
        name=name,
        user_id=str(uuid.uuid4()),
        status="等待",
        add_log_record=AsyncMock(return_value=log_item),
    )

    async def set_state(*, status):
        item.status = status

    item.set_state = set_state
    return item, SimpleNamespace(Info=SimpleNamespace(Name=name))


@pytest.fixture
def direct_run(monkeypatch):
    def build(*, rotation, engines=("M7A",), result=None):
        instance = object.__new__(manager.HSRManager)
        TaskExecuteBase.__init__(instance)
        instance.script_config = SimpleNamespace()
        instance.script_info = SimpleNamespace(script_id=str(uuid.uuid4()))
        instance.stopped_manually = False
        instance.history = Mock()
        instance._runtime = SimpleNamespace(game_launch_checked=False)
        instance._direct_sessions = {}
        instance._m7a_rotation_result = None
        instance._append_log = Mock()
        instance._prepare_m7a_runtime_config = AsyncMock()
        instance._reset_m7a_config_for_direct = Mock()
        instance._read_m7a_config_bytes = Mock(return_value=b"")
        instance._refresh_m7a_backup_after_direct = Mock()

        calls = []
        switcher = SimpleNamespace(
            ensure_game_started_by_mas=AsyncMock(),
            wait_before_external_script=AsyncMock(),
        )
        provider = SimpleNamespace(
            open_direct_session=AsyncMock(
                side_effect=lambda **_: FakeSession(
                    calls, result or HSRRunResult(status="completed", summary="ok")
                )
            )
        )
        control = SimpleNamespace(
            engines=engines,
            timeout_seconds=600,
            timeout_minutes=10,
            daily_limit_minutes=10,
            weekly_limit_minutes=0,
        )
        monkeypatch.setattr(manager, "resolve_user_control", lambda *a, **k: control)
        monkeypatch.setattr(manager, "run_script_before_task", AsyncMock())
        monkeypatch.setattr(manager, "HSRAccountSwitcher", lambda **_: switcher)
        monkeypatch.setattr(manager, "is_cloud_platform", lambda _: False)
        monkeypatch.setattr(manager, "is_game_management_enabled", lambda _: True)
        monkeypatch.setattr(manager, "resolve_script_path", lambda *_: "M7A")
        monkeypatch.setattr(manager, "read_m7a_rotation", lambda _: rotation)
        monkeypatch.setattr(manager, "native_provider", lambda _: provider)
        monkeypatch.setattr(
            manager,
            "_DirectUserFinalizer",
            lambda **_: SimpleNamespace(_run_final_task=AsyncMock()),
        )
        return instance, calls, switcher

    return build


ROTATION = M7ARotation(index_path=None, accounts=("大号", "小号"))


@pytest.mark.asyncio
async def test_rotation_runs_once_per_round_and_lets_m7a_start_the_game(direct_run):
    instance, calls, switcher = direct_run(rotation=ROTATION)
    users = [fake_user("甲"), fake_user("乙")]

    for item, config in users:
        await instance._run_direct_user(item, config)

    assert calls == [(1200, {"rotation": True})]
    switcher.ensure_game_started_by_mas.assert_not_awaited()
    assert [item.status for item, _ in users] == ["完成", "完成"]


@pytest.mark.asyncio
async def test_failed_rotation_marks_every_direct_user_without_rerun(direct_run):
    instance, calls, _ = direct_run(
        rotation=ROTATION, result=HSRRunResult(status="failed", error="小号失败")
    )
    users = [fake_user("甲"), fake_user("乙")]

    for item, config in users:
        with pytest.raises(RuntimeError):
            await instance._run_direct_user(item, config)

    assert len(calls) == 1
    assert [item.status for item, _ in users] == ["异常", "异常"]


@pytest.mark.asyncio
async def test_without_m7a_accounts_direct_run_is_unchanged(direct_run):
    instance, calls, switcher = direct_run(rotation=None)
    users = [fake_user("甲"), fake_user("乙")]

    for item, config in users:
        await instance._run_direct_user(item, config)

    assert calls == [(600, {}), (600, {})]
    assert switcher.ensure_game_started_by_mas.await_count == 2


@pytest.mark.parametrize(
    ("platform", "direct", "pinned"),
    [
        ("Client", True, False),
        ("Cloud", True, False),
        ("Client", False, True),
        ("Cloud", False, True),
    ],
)
def test_after_finish_pinned_only_for_managed(monkeypatch, platform, direct, pinned):
    from app.task.HSR.tools.account_switch import configure_m7a_runner
    from app.task.HSR.tools.m7a_runtime import M7ARunner, build_m7a_env

    monkeypatch.setenv("MARCH7TH_AFTER_FINISH", "Shutdown")
    script_config = SimpleNamespace(
        Game=SimpleNamespace(Platform=platform),
        Cloud=SimpleNamespace(UsePaidTime=False),
    )
    runner = M7ARunner(".")
    configure_m7a_runner(runner, script_config, direct=direct)

    env = build_m7a_env(runner.env_overrides, pin_after_finish=runner.pin_after_finish)
    assert runner.pin_after_finish is pinned
    assert env.get("MARCH7TH_AFTER_FINISH") == ("None" if pinned else None)
    assert env["MARCH7TH_GUI_STARTED"] == "true"


def test_unpinned_runner_waits_longer_after_stop_marker():
    from app.task.HSR.tools.m7a_runtime import (
        M7A_AFTER_FINISH_GRACE_SECONDS,
        M7ARunner,
    )

    runner = M7ARunner(".")
    assert runner._after_completion_grace() == 5.0
    runner.pin_after_finish = False
    assert runner._after_completion_grace() == M7A_AFTER_FINISH_GRACE_SECONDS


@pytest.mark.parametrize("marker", [True, False])
def test_clean_exit_after_stop_marker_with_game_holding_pipes(
    tmp_path, monkeypatch, marker
):
    """三月七打过「停止运行」后自己 rc=0 退出，游戏继承管道也算成功；没打过仍不算。"""
    import psutil

    (tmp_path / "March7th Assistant.exe").touch()
    (tmp_path / "simulate.py").write_text(
        "import pathlib, subprocess, sys\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'],"
        " close_fds=False)\n"
        "pathlib.Path('child.pid').write_text(str(child.pid))\n"
        "print('native output', flush=True)\n"
        + ("print('停止运行', flush=True)\n" if marker else "")
        + "sys.exit(0)\n",
        encoding="utf-8",
    )
    original_open = ProcessManager.open_process
    original_runner = native_control.M7ARunner

    async def open_python(process_manager, program, *args, **kwargs):
        kwargs["env"] = {
            **(kwargs.get("env") or os.environ),
            "PYTHONIOENCODING": "utf-8",
        }
        await original_open(
            process_manager,
            sys.executable,
            "-u",
            str(tmp_path / "simulate.py"),
            *args,
            **kwargs,
        )

    monkeypatch.setattr(ProcessManager, "open_process", open_python)
    monkeypatch.setattr(
        native_control,
        "M7ARunner",
        lambda *a, **k: original_runner(*a, completion_grace_timeout=0.3, **k),
    )
    session = native_control.M7ADirectControlSession(tmp_path, lambda _: None)

    async def scenario():
        try:
            return await asyncio.wait_for(session.run(10), timeout=8)
        finally:
            await session.close()

    try:
        result = asyncio.run(scenario())
        assert result.returncode == 0
        assert result.success is marker
    finally:
        pid_file = tmp_path / "child.pid"
        if pid_file.exists():
            try:
                psutil.Process(int(pid_file.read_text())).kill()
            except psutil.NoSuchProcess:
                pass


# 照抄 12-03 真机两号轮流的三月七运行记录（只留用到的字段）。
ROTATION_PARENT = {
    "run_id": "20261203-135825-7747",
    "status": "failed",
    "args": ["main", "--account", "all"],
    "started_at": "2026-12-03T13:58:25+01:00",
    "exit_code": 1,
    "error": None,
    "rotation": {
        "index": 1,
        "accounts": [
            {
                "uid": "162577120",
                "name": "小号",
                "status": "partial",
                "run_id": "20261203-135826-9fb1",
                "reason": "child_failed",
            },
            {
                "uid": "119220534",
                "name": "qiyinxi",
                "status": "success",
                "run_id": "20261203-140424-2d41",
                "reason": None,
            },
        ],
        "merge": False,
    },
}
ROTATION_CHILDREN = {
    "20261203-135826-9fb1": {
        "status": "failed",
        "error": "每日实训未完成",
        "args": ["main", "--account", "162577120"],
        "started_at": "2026-12-03T13:58:26+01:00",
    },
    "20261203-140424-2d41": {
        "status": "success",
        "error": None,
        "args": ["main", "--account", "119220534"],
        "started_at": "2026-12-03T14:04:24+01:00",
    },
}


def write_runs(root, *, parent=ROTATION_PARENT, children=ROTATION_CHILDREN):
    import json

    (root / "userdata").mkdir(exist_ok=True)
    (root / "userdata" / "config.yaml").write_text("", encoding="utf-8")
    runs = root / "userdata" / "logs" / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    (runs / f"{parent['run_id']}.json").write_text(json.dumps(parent), encoding="utf-8")
    for run_id, child in children.items():
        (runs / f"{run_id}.json").write_text(json.dumps(child), encoding="utf-8")
    return runs


def test_summarize_rotation_from_m7a_run_records(tmp_path):
    from datetime import datetime

    from app.task.HSR.tools.m7a_accounts import summarize_m7a_rotation

    write_runs(tmp_path)
    since = datetime.fromisoformat("2026-12-03T13:58:25.300+01:00")
    assert summarize_m7a_rotation(tmp_path, since) == (
        "三月七多账号轮流：小号 失败（每日实训未完成），qiyinxi 成功"
    )
    # 本轮之前的记录不算。
    later = datetime.fromisoformat("2026-12-03T14:30:00+01:00")
    assert summarize_m7a_rotation(tmp_path, later) is None
    assert summarize_m7a_rotation(tmp_path / "missing", since) is None


def test_failed_rotation_reports_per_account_summary(tmp_path, monkeypatch):
    from datetime import datetime, timezone

    from app.task.HSR.tools.m7a_runtime import M7ACommandResult

    parent = {**ROTATION_PARENT, "started_at": datetime.now().astimezone().isoformat()}
    write_runs(tmp_path, parent=parent)
    huge_output = "开始检测更新\n" * 2000

    async def fake_run_task(self, task_name, timeout=600, **kwargs):
        now = datetime.now(timezone.utc)
        return M7ACommandResult(
            task_name=task_name,
            exe_path="",
            success=False,
            output=huge_output,
            error=huge_output,
            returncode=1,
            started_at=now,
            finished_at=now,
        )

    monkeypatch.setattr(native_control.M7ARunner, "run_task", fake_run_task)
    session = native_control.M7ADirectControlSession(tmp_path, lambda _: None)
    result = asyncio.run(session.run(10, rotation=True))

    assert not result.success
    assert result.returncode == 1
    assert result.error == "三月七多账号轮流：小号 失败（每日实训未完成），qiyinxi 成功"
