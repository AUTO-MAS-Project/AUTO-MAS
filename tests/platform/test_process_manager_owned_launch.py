"""单次直属进程的专有 Job，不扩大普通进程的收尾范围。"""

import asyncio
import json
import sys
import threading
from contextlib import suppress

import psutil
import pytest

from app.utils.common.process import runner
from auto_mas_core.utils import ProcessCleanupUnconfirmed, ProcessManager
from app.utils.common.process.scope import TaskProcessScope, current_process_scope

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows Job")
_SLEEP = "import time;time.sleep(60)"


def test_owned_launch_cleanup_error_is_public_sdk():
    from app.plugin.compliance.sdk_manifest import ROOT, load_sdk_manifest

    assert ProcessCleanupUnconfirmed is runner.ProcessCleanupUnconfirmed
    assert (
        "ProcessCleanupUnconfirmed"
        in load_sdk_manifest(ROOT, production=True).submodule_exports[
            "auto_mas_core.utils"
        ]
    )


async def _wait_pid(path):
    async with asyncio.timeout(8):
        while not path.is_file() or not path.read_text().strip():
            await asyncio.sleep(0.02)
    return psutil.Process(int(path.read_text()))


@pytest.mark.asyncio
@pytest.mark.parametrize("root_exits", [False, True])
async def test_owned_launch_cleans_child_after_root_exit_without_sibling(
    tmp_path, root_exits
):
    """两个同 exe 托管实例和外部同 exe 实例，仅收尾当前启动的子 Job。"""
    outside = await asyncio.create_subprocess_exec(
        sys._base_executable, "-I", "-c", _SLEEP
    )
    scope = TaskProcessScope()
    token = current_process_scope.set(scope)
    first, sibling = ProcessManager(), ProcessManager()
    child = None
    try:
        await sibling.open_process(
            sys._base_executable, "-I", "-c", _SLEEP, owned_tree=True
        )
        child_file = tmp_path / "child.pid"
        root_code = (
            "import subprocess,sys,time;from pathlib import Path;"
            "p=subprocess.Popen([sys.executable,'-I','-c','import time;time.sleep(60)']);"
            "Path(sys.argv[1]).write_text(str(p.pid));"
            f"time.sleep({0 if root_exits else 60})"
        )
        await first.open_process(
            sys._base_executable,
            "-I",
            "-c",
            root_code,
            str(child_file),
            owned_tree=True,
        )
        child = await _wait_pid(child_file)
        if root_exits:
            await asyncio.wait_for(first.launched_process.wait(), 8)
            assert not await first.is_running()
            assert child.is_running()
        assert first.owned_tree_pending
        await first.kill()
        _, live = await asyncio.to_thread(psutil.wait_procs, [child], timeout=3)
        assert not live
        assert not first.owned_tree_pending and first.main_pid is None
        assert await sibling.is_running() and outside.returncode is None
        await first.clear()
        await first.kill()
        assert await sibling.is_running() and outside.returncode is None
        await first.open_process(
            sys._base_executable, "-I", "-c", "pass", owned_tree=True
        )
        await first.kill()
        assert await sibling.is_running()
    finally:
        await scope.force_close()
        current_process_scope.reset(token)
        if child is not None and child.is_running():
            with suppress(psutil.NoSuchProcess):
                child.kill()
        if outside.returncode is None:
            with suppress(ProcessLookupError):
                outside.kill()
        await asyncio.wait_for(outside.wait(), 3)


@pytest.mark.asyncio
@pytest.mark.parametrize("outer_closes", [False, True])
async def test_owned_launch_cancelled_creation_is_settled(monkeypatch, outer_closes):
    """暂停真实 CreateProcess 前的等待，取消后登记仍受外层或本次收尾约束。"""
    entered, release = asyncio.Event(), asyncio.Event()
    original_create = asyncio.create_subprocess_exec
    created = []

    async def delayed_create(*args, **kwargs):
        entered.set()
        await release.wait()
        proc = await original_create(*args, **kwargs)
        created.append(proc)
        return proc

    class LocalAsyncio:
        def __getattr__(self, key):
            return getattr(asyncio, key)

        async def create_subprocess_exec(self, *args, **kwargs):
            return await delayed_create(*args, **kwargs)

    monkeypatch.setattr(runner, "asyncio", LocalAsyncio())
    scope = TaskProcessScope()
    token = current_process_scope.set(scope)
    manager = ProcessManager()
    launch = asyncio.create_task(
        manager.open_process(sys._base_executable, "-I", "-c", _SLEEP, owned_tree=True)
    )
    try:
        await asyncio.wait_for(entered.wait(), 5)
        launch.cancel()
        with pytest.raises(asyncio.CancelledError):
            await launch
        assert manager.owned_tree_pending and len(scope.pending_creations) == 1
        if outer_closes:
            await scope.force_close()
        cleanup = asyncio.create_task(manager.kill())
        await asyncio.sleep(0.05)
        assert not cleanup.done()
        release.set()
        await asyncio.wait_for(cleanup, 12)
        assert len(created) == 1 and created[0].returncode is not None
        assert not manager.owned_tree_pending and not scope.pending_creations
    finally:
        release.set()
        if not scope.closed:
            await scope.force_close()
        current_process_scope.reset(token)
        for p in created:
            if p.returncode is None:
                with suppress(ProcessLookupError):
                    p.kill()
                await asyncio.wait_for(p.wait(), 3)


@pytest.mark.asyncio
async def test_unconfirmed_owned_launch_cannot_be_cleared(monkeypatch):
    scope = TaskProcessScope()
    token = current_process_scope.set(scope)
    manager = ProcessManager()
    try:
        await manager.open_process(
            sys._base_executable, "-I", "-c", _SLEEP, owned_tree=True
        )
        process = manager.launched_process
        job = manager._owned_launch.job
        original_kill = job.kill

        def reject():
            raise TimeoutError("fixture group stop unconfirmed")

        monkeypatch.setattr(job, "kill", reject)
        with pytest.raises(ProcessCleanupUnconfirmed):
            await manager.clear()
        assert manager.owned_tree_pending
        assert manager.launched_process is process and process.returncode is None
        assert scope.cleanup_failed
        monkeypatch.setattr(job, "kill", original_kill)
        await manager.kill()
        assert process.returncode is not None
        assert not manager.owned_tree_pending and manager.main_pid is None
    finally:
        await scope.force_close()
        current_process_scope.reset(token)


@pytest.mark.asyncio
async def test_outer_cancellation_does_not_close_pending_inner_confirmation(
    monkeypatch,
):
    scope = TaskProcessScope()
    token = current_process_scope.set(scope)
    manager = ProcessManager()
    entered, unblock = threading.Event(), threading.Event()
    try:
        await manager.open_process(
            sys._base_executable, "-I", "-c", _SLEEP, owned_tree=True
        )
        launch = manager._owned_launch
        original_kill = launch.job.kill

        def gated_kill():
            entered.set()
            if not unblock.wait(10):
                raise TimeoutError("fixture inner confirmation gate")
            original_kill()

        monkeypatch.setattr(launch.job, "kill", gated_kill)
        outer = asyncio.create_task(scope.force_close())
        assert await asyncio.to_thread(entered.wait, 5)
        outer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await outer
        assert scope.cleanup_failed
        assert not launch.closed and not launch.confirmed
        assert manager.owned_tree_pending
        unblock.set()
        await asyncio.wait_for(launch._stop_task, 8)
        assert launch.closed and launch.confirmed
        await manager.clear()
        assert not manager.owned_tree_pending
    finally:
        unblock.set()
        if not scope.closed:
            await scope.force_close()
        current_process_scope.reset(token)


@pytest.mark.asyncio
@pytest.mark.parametrize("owned_tree", [False, True])
async def test_explicit_child_breakaway_respects_launch_contract(tmp_path, owned_tree):
    """A dedicated launch must contain its descendants; ordinary jobs still allow escape."""
    import win32api
    import win32con
    import win32job

    marker = tmp_path / "explicit.json"
    child_marker = str(marker)
    root_code = (
        "import json,subprocess,sys;from pathlib import Path;"
        "outcome={};"
        "exec(\"try:\\n p=subprocess.Popen([sys.executable,'-I','-c',"
        "'import time;time.sleep(60)',sys.argv[1]],"
        "creationflags=subprocess.CREATE_BREAKAWAY_FROM_JOB,"
        "stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)"
        "\\n outcome['pid']=p.pid\\nexcept OSError as e:\\n outcome['winerror']=e.winerror\");"
        "Path(sys.argv[1]).write_text(json.dumps(outcome))"
    )
    scope = TaskProcessScope()
    token = current_process_scope.set(scope)
    manager = ProcessManager()
    child = None
    try:
        await manager.open_process(
            sys._base_executable,
            "-I",
            "-c",
            root_code,
            child_marker,
            owned_tree=owned_tree,
        )
        await asyncio.wait_for(manager.launched_process.wait(), 8)
        outcome = json.loads(marker.read_text())
        outer_job = scope._job._handles[False]
        flag = win32job.JOB_OBJECT_LIMIT_BREAKAWAY_OK
        limits = win32job.QueryInformationJobObject(
            outer_job, win32job.JobObjectExtendedLimitInformation
        )
        assert limits["BasicLimitInformation"]["LimitFlags"] & flag
        # An immediate Job with no breakaway flag forbids escape. Depending on
        # the platform, explicit creation may fail or create a retained child.
        if "pid" in outcome:
            child = psutil.Process(outcome["pid"])
            assert child_marker in child.cmdline()
            assert child.is_running()
        if owned_tree:
            own_job = manager._owned_launch.job._handles[False]
            limits = win32job.QueryInformationJobObject(
                own_job, win32job.JobObjectExtendedLimitInformation
            )
            if child is None:
                assert outcome["winerror"] == 5
            else:
                handle = win32api.OpenProcess(
                    win32con.PROCESS_QUERY_INFORMATION, False, child.pid
                )
                try:
                    child_in_job = win32job.IsProcessInJob(handle, own_job)
                finally:
                    handle.Close()
            await manager.kill()
            assert not manager.owned_tree_pending
            if child is not None:
                _, alive = await asyncio.to_thread(
                    psutil.wait_procs, [child], timeout=3
                )
                assert not alive, (
                    "manager confirmed stop while breakaway child survived"
                )
                assert child_in_job
            assert not limits["BasicLimitInformation"]["LimitFlags"] & flag
            assert limits["BasicLimitInformation"]["LimitFlags"] & (
                win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            )
        else:
            assert child is not None
            await scope.force_close()
            assert child.is_running()
    finally:
        if not scope.closed:
            await scope.force_close()
        current_process_scope.reset(token)
        if child is not None and child.is_running():
            with suppress(psutil.NoSuchProcess):
                child.kill()
            await asyncio.to_thread(child.wait, timeout=3)
