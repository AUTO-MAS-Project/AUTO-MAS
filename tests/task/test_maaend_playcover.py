"""用隔离的 MXU 配置及可执行程序检验实例选择、取消和逐项回执。"""

import asyncio
import gzip
import json
import os
import plistlib
import sys
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def mxu(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(
        Path(__file__).resolve().parents[2]
        / "examples/macos-plugins/maa_mac_common/src"
    )
    monkeypatch.syspath_prepend(
        str(root / "examples/macos-plugins/maa_playcover_adapter/src")
    )
    from maa_playcover_adapter import maaend

    case = tmp_path / "MaaEnd.app/Contents/MacOS"
    case.mkdir(parents=True)
    program = case / "MaaEnd"
    program.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys, time\n"
        "from pathlib import Path\n"
        "tmp = Path(os.environ['TMPDIR'])\n"
        "assert str(tmp) == os.environ['TMP'] == os.environ['TEMP']\n"
        "assert tmp != Path.home() and tmp.stat().st_mode & 0o777 == 0o700\n"
        "Path('agent-tmp').write_text(str(tmp))\n"
        "data = Path.home() / 'Library/Application Support/MXU'\n"
        "config = json.loads((data / 'config/mxu-MaaEnd.json').read_text())\n"
        "instance, = config['instances']\n"
        "assert sys.argv[1:] == ['--autostart', '--instance', instance['name'], '--quit-after-run']\n"
        "assert config['lastActiveInstanceId'] == instance['id'] == config['settings']['autoStartInstanceId']\n"
        "assert instance['schedulePolicies'] == []\n"
        "assert all(t['enabled'] == t['enabledByController']['PlayCover'] for t in instance['tasks'] if 'PlayCover' in t.get('enabledByController', {}))\n"
        "assert not config['settings']['webServerEnabled']\n"
        "Path('pid').write_text(str(os.getpid()))\n"
        "if Path('sleep').exists(): time.sleep(120)\n"
        "debug = data / 'debug'\n"
        "debug.mkdir()\n"
        "if Path('fail').exists():\n"
        "    (debug / '2026-12-01-1.log').write_text('native failure detail')\n"
        "    print('MXU stdout detail'); print('MXU stderr detail', file=sys.stderr); sys.exit(7)\n"
        "if Path('receipt').exists(): (debug / 'maafw.log').write_bytes(Path('receipt').read_bytes())\n",
        encoding="utf-8",
    )
    program.chmod(0o700)
    (case / "interface.json").write_text(
        json.dumps(
            {
                "name": "MaaEnd",
                "controller": [{"name": "PlayCover", "type": "PlayCover"}],
                "resource": [{"name": "官服"}],
                "import": ["tasks.json"],
            }
        )
    )
    (case / "tasks.json").write_text(
        '// PI allows comments\n {"task":[{"name":"日常","entry":"Daily"}],'
        '"pretask":{"name":"准备","exec":"prep"}}'
    )
    play = {
        "id": "play",
        "name": "测试实例",
        "controllerName": "PlayCover",
        "savedDevice": {"playcoverAddress": "127.0.0.1:7800"},
        "resourceName": "官服",
        "schedulePolicies": [{"enabled": True}],
        "tasks": [
            {
                "taskName": "日常",
                "enabled": False,
                "enabledByController": {"PlayCover": True},
            }
        ],
    }
    local = {
        "instances": [{"id": "adb", "name": "安卓", "controllerName": "ADB"}, play],
        "lastActiveInstanceId": "adb",
        "settings": {"autoStartInstanceId": "play"},
    }
    original = json.dumps(local, ensure_ascii=False)
    config_path = tmp_path / "original.json"
    config_path.write_text(original)
    monkeypatch.setattr(maaend, "_saved", lambda: json.loads(config_path.read_text()))
    monkeypatch.setattr(maaend.psutil, "process_iter", lambda attrs: [])
    yield maaend, case, config_path
    assert config_path.read_text() == original


def event(kind="Succeeded", entry="Daily", task_id=1, reason="completed"):
    detail = json.dumps(
        {"entry": entry, "task_id": task_id, "reason": reason, "uuid": "maa.playcover"}
    )
    return f"[msg=Tasker.Task.{kind}] [details={detail}]\n"


@pytest.mark.skipif(sys.platform != "darwin", reason="Finder action")
async def test_open_native_configuration_folder(mxu, tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    from maa_mac_common import ProcessRunner
    from maa_playcover_adapter.config import PlayCoverConfig

    runtime, root, _ = mxu
    monkeypatch.setenv("HOME", str(tmp_path / "user"))
    mxu_directory = runtime.saved_config_path().parent
    mxu_directory.mkdir(parents=True)
    m9a_root = tmp_path / "M9A-PiCLI"
    (m9a_root / "config").mkdir(parents=True)
    (m9a_root / "M9A").touch()
    (m9a_root / "interface.json").write_text("{}")
    opened = AsyncMock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(ProcessRunner, "run_process", opened)
    for game, release, directory in (
        ("M9A", m9a_root, m9a_root / "config"),
        ("MaaEnd", root, mxu_directory),
    ):
        config = PlayCoverConfig(project={"game": game, "directory": release})
        await config.open_directory()
        opened.assert_awaited_with(
            "/usr/bin/open", "-a", "Finder", str(directory), timeout=10
        )
    assert opened.await_count == 2


@pytest.mark.skipif(sys.platform != "darwin", reason="使用 macOS 原生 MXU 进程及权限")
async def test_saved_playcover_dry_run_and_exact_mxu_command(mxu, tmp_path):
    runtime, root, _ = mxu
    assert runtime.choices(root) == ["测试实例"]
    assert runtime.choices(root, include_saved=True) == ["@saved", "测试实例"]
    assert "已校验 1 项" in await runtime.execute(
        root, "@saved", True, 10, state=tmp_path / "account"
    )
    assert not (root / "pid").exists()
    for name in ("不存在", "安卓"):
        with pytest.raises(ValueError, match="未使用 PlayCover"):
            await runtime.execute(root, name, False, 10, state=tmp_path / "account")
    (root / "receipt").write_text(event("Starting") + event() * 2)
    assert "已完成 1 项" in await runtime.execute(
        root, "测试实例", False, 10, state=tmp_path / "account"
    )
    assert (root / "pid").is_file()


@pytest.mark.skipif(sys.platform != "darwin", reason="使用 macOS 原生 MXU 进程及权限")
async def test_existing_mxu_and_unsafe_selections(mxu, tmp_path, monkeypatch):
    runtime, root, config_path = mxu
    config = json.loads(config_path.read_text())
    config["settings"] = {}
    with pytest.raises(ValueError):
        runtime._selection(config, "@saved")
    config["instances"].append(config["instances"][1])
    with pytest.raises(ValueError):
        runtime._selection(config, "测试实例")
    monkeypatch.setattr(
        runtime.psutil,
        "process_iter",
        lambda attrs: [
            SimpleNamespace(
                info={
                    "uids": SimpleNamespace(real=os.getuid()),
                    "exe": str(root / "MaaEnd"),
                }
            )
        ],
    )
    with pytest.raises(RuntimeError, match="正在运行"):
        await runtime.execute(root, "@saved", False, 2, state=tmp_path / "account")
    assert not (root / "pid").exists()


@pytest.mark.parametrize(
    "receipt",
    [
        "",
        event("Failed", reason="Cancelled"),
        event(reason="cancelled"),
        event(entry="unrelated"),
        event(task_id=None),
        event().replace('"task_id": 1, ', ""),
        event() + event(entry="Another"),
        event().replace(', "reason": "completed"', ""),
        event() + event("Starting", task_id=2),
    ],
)
async def test_missing_failed_and_incomplete_tasks(mxu, receipt, tmp_path):
    runtime, _, _ = mxu
    (tmp_path / "maafw.log").write_text(receipt)
    with pytest.raises(ValueError):
        runtime._confirmed(tmp_path, [("日常", "Daily")])


def test_rotated_framework_and_pretask_receipts(mxu, tmp_path):
    runtime, _, _ = mxu
    tasks = [("准备", "__MXU_PRETASK__准备"), ("日常", "Daily")]
    with gzip.open(tmp_path / "maafw.bak.2026.log.gz", "wt") as log:
        log.write(event())
    path = tmp_path / "2026-12-01-1.log"
    for code in ("", "1"):
        path.write_text(f"[MAA] 预任务执行完成, 退出码: {code}\n")
        with pytest.raises(ValueError, match="预任务"):
            runtime._confirmed(tmp_path, tasks)
    path.write_text("[MAA] 预任务执行完成, 退出码: 0\n")
    assert "已完成 2 项" in runtime._confirmed(tmp_path, tasks)


@pytest.mark.parametrize(
    "option_values",
    [
        None,
        {"LaunchGamePlayCoverAppPath": None},
        {"LaunchGamePlayCoverAppPath": {"values": None}},
    ],
)
def test_native_launch_pretask_resolves_user_game_before_home_isolation(
    mxu, tmp_path, monkeypatch, option_values
):
    runtime, root, config_path = mxu
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    bundle = (
        tmp_path
        / "Library/Containers/io.playcover.PlayCover/Applications/com.hypergryph.endfield.app"
    )
    bundle.mkdir(parents=True)
    (bundle / "Info.plist").write_bytes(
        plistlib.dumps({"CFBundleIdentifier": "com.hypergryph.endfield"})
    )
    task = {
        "enabled": True,
        "taskName": "__MXU_PRETASK__LaunchGamePlayCover",
        "optionValues": option_values,
    }
    instance = json.loads(config_path.read_text())["instances"][1]
    instance["tasks"] = [task]
    (root / "tasks.json").write_text(
        '{"pretask":{"name":"LaunchGamePlayCover","exec":"prep"}}'
    )
    assert len(runtime._tasks(root, instance)) == 1
    assert task["optionValues"]["LaunchGamePlayCoverAppPath"]["values"]["Path"] == str(
        bundle.resolve()
    )


def test_explicit_launch_path_is_forwarded_and_nullable_mxu_fields(mxu, tmp_path):
    runtime, root, config_path = mxu
    saved = json.loads(config_path.read_text())
    instance = saved["instances"][1]
    saved.update(settings=None, lastActiveInstanceId=instance["id"])
    assert runtime._selection(saved, "@saved") is instance
    with pytest.raises(ValueError, match="地址和端口"):
        runtime._selection(
            {**saved, "instances": [{**instance, "savedDevice": None}]}, "@saved"
        )
    bundle = tmp_path / "International.app"
    bundle.mkdir()
    (bundle / "Info.plist").write_bytes(
        plistlib.dumps({"CFBundleIdentifier": "org.example.endfield.global"})
    )
    task = {
        "taskName": "__MXU_PRETASK__LaunchGamePlayCover",
        "enabledByController": None,
        "enabled": True,
        "optionValues": {
            "LaunchGamePlayCoverAppPath": {"values": {"Path": str(bundle)}}
        },
    }
    instance["tasks"] = [task]
    project = json.loads((root / "interface.json").read_text())
    (root / "interface.json").write_text(json.dumps({**project, "languages": None}))
    (root / "tasks.json").write_text(
        '{"pretask":{"name":"LaunchGamePlayCover","exec":"prep"}}'
    )
    assert len(runtime._tasks(root, instance)) == 1
    assert task["optionValues"]["LaunchGamePlayCoverAppPath"]["values"]["Path"] == str(
        bundle
    )


@pytest.mark.skipif(sys.platform != "darwin", reason="使用 macOS 原生 MXU 进程及权限")
async def test_native_failure_and_timeout_leave_local_diagnostic(mxu, tmp_path):
    runtime, root, _ = mxu
    state = tmp_path / "account"
    (root / "fail").touch()
    with pytest.raises(RuntimeError, match="退出码 7") as failed:
        await runtime.execute(root, "@saved", False, 10, state=state)
    log = state / "last-failure.maafw.log"
    assert str(log) in str(failed.value)
    report = log.read_text()
    for detail in ("native failure detail", "MXU stdout detail", "MXU stderr detail"):
        assert detail in report and detail not in str(failed.value)
    (root / "sleep").touch()
    with pytest.raises(RuntimeError, match="MaaEnd 超过运行时限") as timeout:
        await runtime.execute(root, "@saved", False, 0.3, state=state)
    assert str(log) in str(timeout.value)
    assert "native failure detail" not in log.read_text()


@pytest.mark.skipif(sys.platform != "darwin", reason="使用 macOS 原生 MXU 进程及权限")
async def test_only_this_mxu_process_is_cancelled(mxu, tmp_path):
    runtime, root, _ = mxu
    (root / "sleep").touch()
    other = await asyncio.create_subprocess_exec(
        sys.executable, "-c", "import time; time.sleep(120)"
    )
    job = asyncio.create_task(
        runtime.execute(root, "@saved", False, 20, state=tmp_path / "account")
    )
    try:
        async with asyncio.timeout(5):
            while not (root / "pid").exists():
                if job.done():
                    await job
                    pytest.fail("MXU 在写入 pid 前退出")
                await asyncio.sleep(0.01)
        pid = int((root / "pid").read_text())
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
        assert not psutil.pid_exists(pid)
        assert not Path((root / "agent-tmp").read_text()).exists()
        os.kill(other.pid, 0)
    finally:
        if not job.done():
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)
        other.terminate()
        await other.wait()
