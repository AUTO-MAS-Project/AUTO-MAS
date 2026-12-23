"""PiCLI 退出码与任务终态不同，兼容两代官方事件格式及单任务选择。"""

import asyncio
import gzip
import json
import sys
import threading
from pathlib import Path

import pytest


@pytest.fixture
def picli(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(
        Path(__file__).resolve().parents[2]
        / "examples/macos-plugins/maa_mac_common/src"
    )
    monkeypatch.syspath_prepend(
        Path(__file__).resolve().parents[2]
        / "examples/macos-plugins/maa_playcover_adapter/src"
    )
    from maa_playcover_adapter import m9a

    root, state = tmp_path / "M9A", tmp_path / "account"
    (root / "config").mkdir(parents=True)
    device = {
        "controller": {"name": "iOS"},
        "resource": "CN",
        "playcover": {"address": "127.0.0.1:1718", "uuid": "test"},
        "task": [
            {"name": "A", "option": ["preset"], "enabled": False},
            {"name": "B", "option": []},
        ],
    }
    cfg = root / "config/maa_pi_config.json"
    cfg.write_text(json.dumps(device))
    (root / "interface.json").write_text(
        json.dumps(
            {
                "controller": [{"name": "iOS", "type": "PlayCover"}],
                "resource": [{"name": "CN"}],
                "task": [
                    {"name": "A", "entry": "First", "controller": [], "resource": []},
                    {"name": "B", "entry": "Second"},
                ],
            }
        )
    )
    program = root / "M9A"
    program.write_text(
        f"#!{sys.executable}\n"
        "import json, os, socket, stat, sys, uuid\nfrom pathlib import Path\n"
        "assert sys.argv[1:] == ['-d']\n"
        "tmp=Path(os.environ['TMPDIR'])\n"
        "assert os.environ['TMP']==os.environ['TEMP']==str(tmp)\n"
        "assert stat.S_IMODE(tmp.stat().st_mode)==0o700\n"
        "with socket.socket(socket.AF_UNIX) as sock: sock.bind(str(tmp/f'maafw-agent-{uuid.uuid4()}.sock'))\n"
        "rows=json.loads(Path('config/maa_pi_config.json').read_text())['task']\n"
        "assert len(rows)==1 and rows[0].get('enabled', True)\n"
        "if rows[0]['name']=='A':assert rows[0]['option']==['preset']\n"
        "d={'entry':{'A':'First','B':'Second'}[rows[0]['name']]}\n"
        "if reason:=os.getenv('TEST_PI_REASON'):d['reason']=reason\n"
        "Path('debug').mkdir()\n"
        "if os.getenv('TEST_PI_NO_RECEIPT'):\n"
        "    Path('debug/maafw.log').write_text('discard-start' + 'a' * 100000 + 'retained-tail')\n"
        "    print('Failed to connect agent: private-account-data',file=sys.stderr); sys.exit(0)\n"
        "Path('debug/maafw.log').write_text('[msg=Tasker.Task.Succeeded][details='+json.dumps(d)+']\\n')\n"
    )
    program.chmod(0o700)
    return m9a, root, state, cfg, device


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS PiCLI 进程")
@pytest.mark.asyncio
async def test_private_picli_plan_and_terminal_reason(picli, tmp_path, monkeypatch):
    m9a, root, state, cfg, device = picli
    assert m9a.choices(root, include_saved=True) == ["@saved", "A", "B"]
    monkeypatch.setenv("TMPDIR", str(tmp_path / ("long-host-tmp" * 12)))
    assert await m9a.execute(root, "A", False, 5, state=state) == "M9A 已完成：A"
    monkeypatch.setenv("TEST_PI_REASON", "completed")
    assert await m9a.execute(root, "@saved", False, 5, state=state) == "M9A 已完成：B"
    for reason in ("cancelled", "stopped"):
        monkeypatch.setenv("TEST_PI_REASON", reason)
        with pytest.raises(RuntimeError, match=reason):
            await m9a.execute(root, "A", False, 5, state=state)
    monkeypatch.setenv("TEST_PI_NO_RECEIPT", "1")
    with pytest.raises(RuntimeError, match="Agent 连接失败") as failure:
        await m9a.execute(root, "A", False, 5, state=state)
    assert "private-account-data" not in str(failure.value)
    report = state / "last-failure.maafw.log"
    assert str(report) in str(failure.value)
    detail = report.read_text()
    assert "private-account-data" in detail and "retained-tail" in detail
    assert "discard-start" not in detail and report.stat().st_size < 34_000
    assert report.stat().st_mode & 0o777 == 0o600
    assert not (state / "debug").exists()
    assert json.loads(cfg.read_text()) == device


@pytest.mark.parametrize(
    ("field", "guidance"), [("controller", "控制器"), ("playcover", "地址")]
)
def test_explicit_null_in_saved_device_has_setup_guidance(picli, field, guidance):
    m9a, root, _, cfg, device = picli
    device[field] = None
    cfg.write_text(json.dumps(device))
    with pytest.raises(ValueError, match=guidance):
        m9a.choices(root)


@pytest.mark.parametrize(
    ("details", "message"),
    [
        ('{"entry":"First","task_id":1}', "未完成"),
        ('{"entry":"First","task_id":null,"reason":"completed"}', "task_id"),
        ('{"entry":"First",}', "回执 JSON 格式错误"),
    ],
)
def test_incomplete_or_malformed_receipts_fail_closed(
    picli, tmp_path, details, message
):
    debug = tmp_path / "debug"
    debug.mkdir()
    (debug / "maafw.log").write_text(f"[msg=Tasker.Task.Succeeded][details={details}]")
    with pytest.raises(RuntimeError, match=message):
        picli[0]._outcome(tmp_path, ["First"])


def test_numeric_log_rotation_preserves_task_order(picli, tmp_path):
    m9a = picli[0]
    debug = tmp_path / "debug"
    debug.mkdir()
    names = ["First", "Second", "Third", "Last"]
    for name, entry in zip(
        ["maafw.log.10.gz", "maafw.log.2", "maafw.log.1.gz", "maafw.log"], names
    ):
        line = (
            "[msg=Tasker.Task.Succeeded][details="
            + json.dumps({"entry": entry})
            + "]\n"
        )
        if name.endswith(".gz"):
            with gzip.open(debug / name, "wt") as stream:
                stream.write(line)
        else:
            (debug / name).write_text(line)
    m9a._outcome(tmp_path, names)
    with pytest.raises(RuntimeError, match="未确认"):
        m9a._outcome(tmp_path, list(reversed(names)))


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS PiCLI 工作区")
@pytest.mark.asyncio
async def test_cancel_during_workspace_copy_keeps_lock_until_cleanup(
    picli, monkeypatch
):
    m9a, root, state, _, _ = picli
    start_copy, allow_copy = threading.Event(), threading.Event()
    original_copy = m9a.shutil.copytree

    def paused_copy(source, destination, *args, **kwargs):
        if source == root / "config":
            start_copy.set()
            assert allow_copy.wait(4), "M9A 工作区复制阻塞了事件循环"
        return original_copy(source, destination, *args, **kwargs)

    monkeypatch.setattr(m9a.shutil, "copytree", paused_copy)
    run = asyncio.create_task(m9a.execute(root, "A", False, 5, state=state))
    try:
        assert await asyncio.to_thread(start_copy.wait, 2)
        run.cancel()
        await asyncio.sleep(0)
        run.cancel()
        with pytest.raises(RuntimeError, match="正在运行"):
            await m9a.execute(root, "A", False, 5, state=state)
        allow_copy.set()
        with pytest.raises(asyncio.CancelledError):
            await run
        assert not (state / ".m9a-run").exists()
        assert not (state / "M9A").exists()
        assert await m9a.execute(root, "A", False, 5, state=state) == "M9A 已完成：A"
    finally:
        allow_copy.set()
        await asyncio.gather(run, return_exceptions=True)
