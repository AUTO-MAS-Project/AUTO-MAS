"""自定义前/后置脚本的流式输出、进度折叠与调度台提示测试。"""

from __future__ import annotations

import asyncio
import os
import sys
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from typing import Any

import psutil
import pytest

from app.core import Publisher
from app.core.task_manager import TaskManager
from app.core.ws import protocol
from app.models.task import (
    LogRecord,
    TaskItem,
    TaskMode,
    TaskScriptItem,
    TaskUserItem,
    current_task_info,
)
from app.services.common.custom_script import (
    CustomScriptExecutor,
    _ScriptStreamBuffer,
    custom_script_scope,
)
from app.utils.common.process.runner import (
    ProcessCleanupUnconfirmed,
    ProcessResult,
    ProcessRunner,
)


async def _make_running_task() -> tuple[TaskItem, TaskScriptItem, TaskUserItem]:
    task = TaskItem(info={"name": "队列测试", "mode": TaskMode.AUTO_PROXY})
    await task.activate()
    script_uid = task.scripts.add(
        TaskScriptItem,
        payload={"info": {"script_id": "s1", "script_type": "Okww", "name": "鸣潮"}},
    )
    await task.scripts.commit()
    script = task.scripts[script_uid]
    user_uid = script.users.add(
        TaskUserItem,
        payload={"info": {"user_id": "u1", "name": "寒风", "status": "运行"}},
    )
    await script.users.commit()
    user = script.users[user_uid]
    task.current.index = script.uid
    script.current.index = user.uid
    await task.commit()
    await script.commit()
    return task, script, user


@pytest.mark.asyncio
async def test_custom_script_streams_progress_folds_cr_and_yields_to_business_log(
    monkeypatch, tmp_path
):
    """账号级前置/后置脚本流式推送控制台输出、折叠进度条，且仅对当前业务源让位。"""
    task, script, user = await _make_running_task()
    other_user_uid = script.users.add(
        TaskUserItem,
        payload={"info": {"user_id": "u2", "name": "其他账号", "status": "等待"}},
    )
    await script.users.commit()
    other_user = script.users[other_user_uid]
    other_log = await other_user.add_log_record(
        datetime.now().astimezone(),
        LogRecord(status="等待", content=["非当前账号日志\n"]),
    )
    existing_log = await user.add_log_record(
        datetime.now().astimezone(),
        LogRecord(status="运行中", content=["原有账号日志\n"]),
    )
    TaskManager._running[task.uid] = task

    events: list[tuple[str, Any]] = []
    live_seen = asyncio.Event()

    async def fake_send(*, id: str, type: str, data: Any, **_kwargs) -> None:
        if id != task.task_id:
            return
        events.append((type, data))
        if type == protocol.TASK_LOG_UPDATED and "阶段一完成" in data.log:
            live_seen.set()

    monkeypatch.setattr(Publisher, "send", fake_send)

    # 使用文件握手替代固定休眠，确保在脚本尚未退出时验证流式推送到达。
    release_flag = tmp_path / "release.flag"
    py_script = tmp_path / "pre_hook.py"
    py_script.write_text(
        "import sys, time\n"
        "from pathlib import Path\n"
        "sys.stdout.reconfigure(encoding='utf-8')\n"
        "sys.stderr.reconfigure(encoding='utf-8')\n"
        "sys.stdout.write('下载 10%\\r下载 50%\\r下载 100%\\n')\n"
        "sys.stdout.write('阶段一完成\\n')\n"
        "sys.stdout.flush()\n"
        f"flag = Path({str(release_flag)!r})\n"
        "deadline = time.monotonic() + 10\n"
        "while not flag.exists() and time.monotonic() < deadline:\n"
        "    time.sleep(0.02)\n"
        "sys.stderr.write('窗口比例提示\\n')\n"
        "sys.stderr.flush()\n"
        "sys.stdout.write('阶段二完成\\n')\n"
        "sys.stdout.flush()\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "app.services.common.custom_script.custom_script_native.build",
        lambda path: [sys.executable, "-X", "utf8", "-u", str(path)],
    )

    executor = CustomScriptExecutor(
        run_process=ProcessRunner.run_process,
        open_file=lambda _p: asyncio.sleep(0),
        flush_interval=0.05,
    )
    token = current_task_info.set(task)
    run_task = asyncio.create_task(executor.execute(py_script, "脚本前任务"))
    try:
        await asyncio.wait_for(live_seen.wait(), timeout=5)
        assert not run_task.done(), "脚本尚未退出前就应收到阶段一的实时控制台输出"
        release_flag.write_text("go", encoding="utf-8")
        succeeded = await asyncio.wait_for(run_task, timeout=5)
    finally:
        release_flag.write_text("go", encoding="utf-8")
        if not run_task.done():
            run_task.cancel()
            with suppress(BaseException):
                await run_task
        current_task_info.reset(token)
        TaskManager._running.pop(task.uid, None)

    assert succeeded is True

    notices = [data for kind, data in events if kind == protocol.TASK_NOTICE]
    assert [n.level for n in notices] == ["info", "info"]
    assert "账号 寒风 的脚本前任务" in notices[0].message
    assert "执行成功" in notices[1].message

    snapshot = task.get_log_snapshot()["log"]
    assert "开始执行: pre_hook.py" in snapshot
    assert "下载 100%" in snapshot
    assert "下载 10%" not in snapshot
    assert "下载 50%" not in snapshot
    assert "[stderr] 窗口比例提示" in snapshot
    assert "阶段二完成" in snapshot
    assert "执行成功（返回码: 0" in snapshot

    # 账号历史 LogRecord 未被污染
    assert existing_log.info.content == ["原有账号日志\n"]

    # 非当前账号日志更新不应提前清掉钩子终态视图，保证快照与在线客户端一致
    TaskManager._running[task.uid] = task
    try:
        await other_log.append_content("无关更新\n")
        assert task.current_log_source() is task

        # 当前账号业务日志写入后，自动让位切回并向在线客户端发替换帧
        before_log_events = sum(1 for k, _ in events if k == protocol.TASK_LOG_UPDATED)
        await existing_log.append_content("代理正式日志\n")
        after_log_events = sum(1 for k, _ in events if k == protocol.TASK_LOG_UPDATED)
        assert task.current_log_source() is existing_log
        assert "代理正式日志" in task.get_log_snapshot()["log"]
        assert after_log_events > before_log_events
    finally:
        TaskManager._running.pop(task.uid, None)


@pytest.mark.asyncio
async def test_custom_script_reports_failure_timeout_cancel_and_missing(
    monkeypatch, tmp_path
):
    """失败/超时（含清理未确认）/取消/文件不存在均准确报告，取消继续上抛。"""
    task, _, _ = await _make_running_task()
    task.current.index = None
    TaskManager._running[task.uid] = task

    notices: list[Any] = []

    async def fake_send(*, id: str, type: str, data: Any, **_kwargs) -> None:
        if id == task.task_id and type == protocol.TASK_NOTICE:
            notices.append(data)

    monkeypatch.setattr(Publisher, "send", fake_send)
    monkeypatch.setattr(
        "app.services.common.custom_script.custom_script_native.build",
        lambda path: [str(path)],
    )

    dummy_file = tmp_path / "hook.cmd"
    dummy_file.write_text("echo ok\n", encoding="utf-8")

    token = current_task_info.set(task)
    try:
        # 1. 文件不存在
        executor_missing = CustomScriptExecutor(
            run_process=ProcessRunner.run_process,
            open_file=lambda _p: asyncio.sleep(0),
        )
        assert (
            await executor_missing.execute(tmp_path / "nope.cmd", "队列运行前脚本")
            is False
        )
        assert notices[-1].level == "warning"
        assert "不存在" in notices[-1].message

        # 2. 非零退出码（且 runner 不接受 on_output，验证批式兼容回退）
        async def fail_runner(
            program: str,
            *args: str,
            cwd: Path,
            timeout: float,
            kill_tree_on_cancel: bool,
        ) -> ProcessResult:
            return ProcessResult(stdout="批式输出\n", stderr="出错了\n", returncode=2)

        executor_fail = CustomScriptExecutor(
            run_process=fail_runner,  # type: ignore[arg-type]
            open_file=lambda _p: asyncio.sleep(0),
        )
        assert await executor_fail.execute(dummy_file, "队列运行前脚本") is False
        assert notices[-1].level == "warning"
        assert "返回码: 2" in notices[-1].message
        snap = task.get_log_snapshot()["log"]
        assert "批式输出" in snap
        assert "[stderr] 出错了" in snap
        assert "执行失败（返回码: 2" in snap

        # 3. 超时 + 清理未确认（保留超时语义和未确认提示）
        async def timeout_unconfirmed_runner(*_args, **_kwargs) -> ProcessResult:
            raise TimeoutError("超时") from ProcessCleanupUnconfirmed("未确认停止")

        executor_timeout = CustomScriptExecutor(
            run_process=timeout_unconfirmed_runner,
            open_file=lambda _p: asyncio.sleep(0),
        )
        assert await executor_timeout.execute(dummy_file, "队列运行后脚本") is False
        assert notices[-1].level == "warning"
        assert "执行超时" in notices[-1].message
        assert "未确认停止" in notices[-1].message
        assert "未确认停止" in task.get_log_snapshot()["log"]

        # 4. 取消（必须继续向上抛出 CancelledError）
        started = asyncio.Event()

        async def blocking_runner(*_args, **_kwargs) -> ProcessResult:
            started.set()
            await asyncio.sleep(60)
            return ProcessResult("", "", 0)

        executor_cancel = CustomScriptExecutor(
            run_process=blocking_runner,
            open_file=lambda _p: asyncio.sleep(0),
        )
        cancel_task = asyncio.create_task(
            executor_cancel.execute(dummy_file, "队列运行后脚本")
        )
        try:
            await asyncio.wait_for(started.wait(), timeout=2)
            cancel_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await cancel_task
        finally:
            if not cancel_task.done():
                cancel_task.cancel()
                with suppress(BaseException):
                    await cancel_task
        assert notices[-1].level == "warning"
        assert "已取消" in notices[-1].message
        assert "已取消" in task.get_log_snapshot()["log"]
    finally:
        current_task_info.reset(token)
        TaskManager._running.pop(task.uid, None)


def test_stream_buffer_bounds_unbroken_lines_and_separates_dual_streams():
    """跨 chunk CRLF、无换行洪泛内存上限、双流未完成行分隔均正常。"""
    buf = _ScriptStreamBuffer(max_chars=1024)
    buf.feed("stdout", "第一行\r")
    buf.feed("stdout", "\n第二行\r")
    buf.feed("stdout", "覆盖第二行\n")
    rendered = buf.render()
    assert "第一行\n" in rendered
    assert rendered.endswith("覆盖第二行\n")
    assert rendered.count("第二行") == 1

    # 双流同时存在未完成行时应换行分隔而非粘在同一行
    buf2 = _ScriptStreamBuffer(max_chars=1024)
    buf2.feed("stdout", "out-partial")
    buf2.feed("stderr", "err-partial")
    assert buf2.render() == "out-partial\n[stderr] err-partial"

    # 无换行洪泛写入时立即受限于 max_chars
    buf3 = _ScriptStreamBuffer(max_chars=1024)
    for i in range(200):
        buf3.feed("stdout", f"{i:04d}-" + "x" * 50)
    assert len(buf3._active["stdout"]) <= 1024
    tail = buf3.render()
    assert len(tail) <= 1024
    assert "0199-" in tail


@pytest.mark.asyncio
async def test_process_runner_stream_bounds_tail_and_isolates_callback_error():
    """流式模式丢头留尾且回调异常不会停止排空导致进程卡死。"""
    chunks: list[str] = []

    def flaky_callback(_stream: str, text: str) -> None:
        chunks.append(text)
        if len(chunks) == 1:
            raise RuntimeError("observer boom")

    result = await ProcessRunner.run_process(
        sys.executable,
        "-u",
        "-c",
        "for i in range(50): print(f'row-{i:02d}-' + 'a' * 30)",
        timeout=10,
        on_output=flaky_callback,
        stream_tail_chars=256,
    )
    assert result.returncode == 0
    assert "".join(chunks).startswith("row-00-")
    assert len(result.stdout) <= 256
    assert "row-49-" in result.stdout
    assert "row-00-" not in result.stdout


@pytest.mark.asyncio
async def test_process_runner_stream_returns_promptly_when_grandchild_inherits_pipes(
    tmp_path,
):
    """孙进程继承 stdout 句柄时，根进程退出后流式采集应在有限排空窗口内返回。"""
    pid_file = tmp_path / "grandchild.pid"
    launcher = tmp_path / "spawn_bg.py"
    launcher.write_text(
        "import subprocess, sys\n"
        "from pathlib import Path\n"
        "p = subprocess.Popen([sys.executable, '-I', '-c', 'import time; time.sleep(60)'], "
        "stdout=sys.stdout, stderr=sys.stderr)\n"
        f"Path({str(pid_file)!r}).write_text(str(p.pid), encoding='utf-8')\n"
        "print('root-done', flush=True)\n",
        encoding="utf-8",
    )
    chunks: list[str] = []
    try:
        result = await asyncio.wait_for(
            ProcessRunner.run_process(
                sys.executable,
                "-u",
                str(launcher),
                timeout=30,
                on_output=lambda _stream, text: chunks.append(text),
            ),
            timeout=5,
        )
        assert result.returncode == 0
        assert "root-done" in "".join(chunks)
    finally:
        if pid_file.is_file():
            pid = int(pid_file.read_text(encoding="utf-8").strip())
            with suppress(psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                proc = psutil.Process(pid)
                proc.kill()
                proc.wait(timeout=3)
            with suppress(OSError):
                os.remove(pid_file)


@pytest.mark.asyncio
async def test_custom_script_isolates_observer_failures_and_strips_ansi_with_queue_scope(
    monkeypatch, tmp_path
):
    """WS 推送异常不影响脚本执行成功；显式队列作用域不误带账号名，ANSI 码被清理。"""
    task, _, _ = await _make_running_task()
    TaskManager._running[task.uid] = task

    async def broken_send(*_args, **_kwargs) -> None:
        raise RuntimeError("ws disconnected")

    monkeypatch.setattr(Publisher, "send", broken_send)

    py_script = tmp_path / "queue_after.py"
    py_script.write_text(
        "import sys\n"
        "sys.stdout.reconfigure(encoding='utf-8')\n"
        "sys.stdout.write('\\x1b[32m全部完成\\x1b[0m\\n')\n"
        "sys.stdout.flush()\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "app.services.common.custom_script.custom_script_native.build",
        lambda path: [sys.executable, "-X", "utf8", "-u", str(path)],
    )

    executor = CustomScriptExecutor(
        run_process=ProcessRunner.run_process,
        open_file=lambda _p: asyncio.sleep(0),
        flush_interval=0.05,
    )
    task_token = current_task_info.set(task)
    scope_token = custom_script_scope.set("queue")
    try:
        assert await executor.execute(py_script, "队列运行后脚本") is True
    finally:
        custom_script_scope.reset(scope_token)
        current_task_info.reset(task_token)
        TaskManager._running.pop(task.uid, None)

    snapshot = task.get_log_snapshot()["log"]
    assert "[队列运行后脚本] 开始执行: queue_after.py" in snapshot
    assert "账号 寒风" not in snapshot
    assert "全部完成" in snapshot
    assert "\x1b[" not in snapshot


@pytest.mark.asyncio
@pytest.mark.parametrize("limit_kind", ["timeout", "deadline"])
async def test_process_runner_stream_exit_before_limit_not_turned_into_timeout_during_drain(
    monkeypatch, limit_kind
):
    """根进程在执行时限前确认退出后，排空期间越过执行时限不得改判为超时。"""
    import time

    from app.utils.common.process import runner as process_runner

    class _HeldStream:
        def __init__(self, initial: bytes, gate: asyncio.Event) -> None:
            self._initial = initial
            self._gate = gate
            self._sent = False

        async def read(self, _n: int = -1) -> bytes:
            if not self._sent:
                self._sent = True
                return self._initial
            await self._gate.wait()
            return b""

    class _FakeProcess:
        def __init__(self, gate: asyncio.Event) -> None:
            self.pid = 999999
            self.returncode: int | None = None
            self.stdout = _HeldStream(b"done-line\n", gate)
            self.stderr = _HeldStream(b"", gate)

    eof_gate = asyncio.Event()
    drain_entered = asyncio.Event()
    stop_called = False
    fake_proc = _FakeProcess(eof_gate)

    async def fake_create(*_args, **_kwargs):
        return fake_proc

    def fake_observe(_proc):
        async def _exit() -> int:
            fake_proc.returncode = 0
            return 0

        return asyncio.create_task(_exit())

    async def fake_stop(*_args, **_kwargs) -> None:
        nonlocal stop_called
        stop_called = True

    orig_drain = process_runner._StreamCollector.drain

    async def tracked_drain(self, *, timeout: float) -> tuple[str, str]:
        drain_entered.set()
        return await orig_drain(self, timeout=timeout)

    monkeypatch.setattr(process_runner, "create_subprocess", fake_create)
    monkeypatch.setattr(process_runner, "observe_process_exit", fake_observe)
    monkeypatch.setattr(process_runner, "stop_process", fake_stop)
    monkeypatch.setattr(process_runner, "close_process_pipes", lambda _p: eof_gate.set())
    monkeypatch.setattr(process_runner, "_STREAM_EOF_GRACE_SECONDS", 5.0)
    monkeypatch.setattr(process_runner._StreamCollector, "drain", tracked_drain)

    chunks: list[str] = []
    kwargs: dict[str, Any] = {
        "on_output": lambda _stream, text: chunks.append(text),
    }
    if limit_kind == "timeout":
        kwargs["timeout"] = 0.25
    else:
        kwargs["timeout"] = 10.0
        kwargs["deadline"] = time.monotonic() + 0.25

    run_task = asyncio.create_task(
        ProcessRunner.run_process("fake-script", **kwargs)
    )
    try:
        await asyncio.wait_for(drain_entered.wait(), timeout=2)
        # 等到外层执行时限（0.25s）明确到期，而独立排空宽限（5.0s）远未到期
        await asyncio.sleep(0.32)
        assert not run_task.done(), "排空期间不应被已结束的执行时限改判为超时"
        assert not stop_called
        eof_gate.set()
        result = await asyncio.wait_for(run_task, timeout=2)
    finally:
        eof_gate.set()
        if not run_task.done():
            run_task.cancel()
        with suppress(BaseException):
            await run_task

    assert result.returncode == 0
    assert "done-line" in "".join(chunks)
    assert not stop_called


@pytest.mark.asyncio
async def test_process_runner_stream_propagates_caller_cancel_during_drain(monkeypatch):
    """确认退出后进入排空阶段时，外部取消仍必须向上传播并走取消清理路径。"""
    from app.utils.common.process import runner as process_runner

    class _BlockedStream:
        async def read(self, _n: int = -1) -> bytes:
            await asyncio.sleep(60)
            return b""

    class _FakeProcess:
        def __init__(self) -> None:
            self.pid = 999998
            self.returncode: int | None = 0
            self.stdout = _BlockedStream()
            self.stderr = _BlockedStream()

    drain_entered = asyncio.Event()
    stop_called = False
    fake_proc = _FakeProcess()

    async def fake_create(*_args, **_kwargs):
        return fake_proc

    def fake_observe(_proc):
        async def _exit() -> int:
            return 0

        return asyncio.create_task(_exit())

    async def fake_stop(*_args, **_kwargs) -> None:
        nonlocal stop_called
        stop_called = True

    orig_drain = process_runner._StreamCollector.drain

    async def tracked_drain(self, *, timeout: float) -> tuple[str, str]:
        drain_entered.set()
        return await orig_drain(self, timeout=timeout)

    monkeypatch.setattr(process_runner, "create_subprocess", fake_create)
    monkeypatch.setattr(process_runner, "observe_process_exit", fake_observe)
    monkeypatch.setattr(process_runner, "stop_process", fake_stop)
    monkeypatch.setattr(process_runner, "_STREAM_EOF_GRACE_SECONDS", 5.0)
    monkeypatch.setattr(process_runner._StreamCollector, "drain", tracked_drain)

    run_task = asyncio.create_task(
        ProcessRunner.run_process(
            "fake-script",
            timeout=10.0,
            on_output=lambda _s, _t: None,
        )
    )
    try:
        await asyncio.wait_for(drain_entered.wait(), timeout=2)
        run_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await run_task
    finally:
        if not run_task.done():
            run_task.cancel()
        with suppress(BaseException):
            await run_task

    assert stop_called
