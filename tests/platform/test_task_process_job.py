"""混合启动仍保持 Runtime 归属，并完整回收任务进程树。"""

import asyncio
import json
import os
import subprocess
import sys
import textwrap
import time
import uuid
from contextlib import suppress

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows 任务 Job")


@pytest.mark.asyncio
async def test_script_restart_releases_exited_process_before_scope_closes():
    """同一托管任务切换账号时释放旧实例，仍在运行的实例继续由任务回收。"""
    import gc
    import weakref

    from app.utils.common.process.manager import ProcessManager
    from app.utils.common.process.scope import TaskProcessScope, current_process_scope

    scope = TaskProcessScope()
    token = current_process_scope.set(scope)
    manager = ProcessManager()
    try:
        await manager.open_process(sys._base_executable, "-I", "-c", "pass")
        previous = weakref.ref(manager.process)
        await asyncio.wait_for(manager.process.wait(), timeout=10)
        await manager.open_process(
            sys._base_executable, "-I", "-c", "import time; time.sleep(60)"
        )
        gc.collect()
        assert previous() is None

        running = manager.process
        await manager.clear()
        await scope.force_close()
        await asyncio.wait_for(running.wait(), timeout=10)
    finally:
        current_process_scope.reset(token)
        if not scope.closed:
            await scope.force_close()


@pytest.mark.asyncio
async def test_fluxdown_releases_cli_processes_before_task_ends(tmp_path, monkeypatch):
    """同一任务的状态查询与本地下载结束后，都不应继续持有 CLI 进程。"""
    import gc
    import weakref
    from pathlib import Path

    from app.utils.common import fluxdown_cli
    from app.utils.common.process.scope import TaskProcessScope, current_process_scope

    started = []

    class ObservedScope(TaskProcessScope):
        def track_started(self, process, **kwargs):
            super().track_started(process, **kwargs)
            started.append(weakref.ref(process))

    # 用真实 Python 子进程代替外部 CLI，add 脚本按下载命令写出目标文件。
    cli = Path(sys._base_executable)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(fluxdown_cli, "_local_cli_exe", lambda path: path)
    (tmp_path / "add").write_text(
        "from pathlib import Path\nPath('output').write_bytes(b'ok')\n",
        encoding="utf-8",
    )
    scope = ObservedScope()
    token = current_process_scope.set(scope)
    try:
        code, _ = await asyncio.to_thread(
            fluxdown_cli._run_cli, cli, dict(os.environ), ["-I", "-c", "pass"]
        )
        assert code == 0
        size, _ = await fluxdown_cli.fluxdown_download(
            "https://example.test/file", tmp_path / "output", cli_exe=cli
        )
        assert size == 2
        gc.collect()
        assert len(started) == 2
        assert all(ref() is None for ref in started)
    finally:
        current_process_scope.reset(token)
        await scope.force_close()


@pytest.mark.asyncio
@pytest.mark.parametrize("launch_mode", ["created", "adopted", "adopted_during"])
@pytest.mark.parametrize("cleanup", ["scope", "path", "cancel"])
async def test_script_breakaway_survives_task_cleanup(
    tmp_path, monkeypatch, launch_mode, cleanup
):
    """脚本主动脱离的游戏保留，普通后代清理；显式关闭游戏仍然有效。"""
    import psutil
    import win32api
    import win32con
    import win32job

    from app.utils.common.process.manager import ProcessInfo, ProcessManager
    from app.utils.common.process.operations import kill_process_by_pid
    from app.utils.common.process.runner import create_subprocess, stop_process
    from app.utils.common.process.scope import TaskProcessScope, current_process_scope

    gate, result_file = tmp_path / "gate", tmp_path / "result.json"
    early_gate, early_pid = tmp_path / "early_gate", tmp_path / "early_pid"
    code = textwrap.dedent("""
        import json,subprocess,sys,time
        from pathlib import Path
        gate,result,early_gate,early_pid=map(Path,sys.argv[1:])
        children=[]
        try:
            for flags in (0,subprocess.CREATE_BREAKAWAY_FROM_JOB):
                ready = early_gate if flags == 0 else gate
                while not ready.exists(): time.sleep(.01)
                child=subprocess.Popen(
                    [sys.executable,'-I','-c','import time; time.sleep(60)'],
                    creationflags=flags,stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                children.append(child.pid)
                if flags == 0: early_pid.write_text(str(child.pid))
            result.write_text(json.dumps({'pids':children}))
        except OSError as error:
            result.write_text(json.dumps({'pids':children,'error':str(error)}))
        time.sleep(60)
    """)
    scope = TaskProcessScope()
    token = current_process_scope.set(scope)
    parent = None
    children = []
    try:
        if launch_mode == "created":
            parent = await create_subprocess(
                sys._base_executable,
                "-I",
                "-c",
                code,
                str(gate),
                str(result_file),
                str(early_gate),
                str(early_pid),
            )
            early_gate.touch()
            gate.touch()
        else:
            parent = await asyncio.create_subprocess_exec(
                sys._base_executable,
                "-I",
                "-c",
                code,
                str(gate),
                str(result_file),
                str(early_gate),
                str(early_pid),
            )
            assign = win32job.AssignProcessToJobObject
            open_process = win32api.OpenProcess

            def open_and_start(access, inherit, pid):
                if (
                    launch_mode == "adopted_during"
                    and pid == parent.pid
                    and access & win32con.PROCESS_SET_QUOTA
                    and not early_gate.exists()
                ):
                    # 此时已发现父进程但尚未登记，包装进程趁机再派生一个后代。
                    early_gate.touch()
                    deadline = time.monotonic() + 5
                    while not early_pid.exists():
                        assert time.monotonic() < deadline
                        time.sleep(0.01)
                return open_process(access, inherit, pid)

            def assign_and_start(job, handle):
                assign(job, handle)
                # 登记后补扫能找到登记前出生的后代，无需暂停进程等待。
                early_gate.touch()
                gate.touch()

            monkeypatch.setattr(win32api, "OpenProcess", open_and_start)
            monkeypatch.setattr(win32job, "AssignProcessToJobObject", assign_and_start)
            scope.track(psutil.Process(parent.pid))

        async with asyncio.timeout(5):
            while not result_file.exists():
                await asyncio.sleep(0.01)
        result = json.loads(result_file.read_text())
        children = [psutil.Process(pid) for pid in result["pids"]]
        assert "error" not in result, result.get("error")
        worker, game = children
        if cleanup == "scope":
            await scope.force_close()
        elif cleanup == "path":
            assert await kill_process_by_pid(parent.pid)
        else:
            await stop_process(parent, kill_tree=True)
        await asyncio.wait_for(parent.wait(), 3)
        _, alive = await asyncio.to_thread(psutil.wait_procs, [worker], timeout=3)
        assert not alive, "普通子进程必须随任务清理"
        assert game.is_running(), "已主动脱离的游戏不应被任务清理关闭"

        # 不关闭时已确认游戏存活；用户选择关闭时，独立游戏关闭入口仍须有效。
        manager = ProcessManager()
        await manager.search_process(
            ProcessInfo(pid=game.pid), timeout_seconds=3, owned=False
        )
        await manager.kill()
        assert not game.is_running()
    finally:
        current_process_scope.reset(token)
        if not scope.closed:
            await scope.force_close()
        for child in children:
            with suppress(psutil.NoSuchProcess):
                child.kill()
                await asyncio.to_thread(child.wait, timeout=3)
        if parent is not None:
            with suppress(ProcessLookupError):
                parent.kill()
            await asyncio.wait_for(parent.wait(), 3)


@pytest.mark.asyncio
async def test_failed_adoption_is_reported_without_touching_the_process(
    tmp_path, monkeypatch
):
    """登记失败须上抛给调用方判定，既不吞成成功，也不干预脚本自身运行。"""
    import psutil
    import win32job

    from app.utils.common.process.scope import TaskProcessScope

    heartbeat = tmp_path / "heartbeat"
    parent = await asyncio.create_subprocess_exec(
        sys._base_executable,
        "-I",
        "-c",
        "import sys,time; from pathlib import Path; p=Path(sys.argv[1]); "
        "\nfor i in range(600):\n p.write_text(str(i)); time.sleep(.02)",
        str(heartbeat),
    )
    scope = TaskProcessScope()
    try:
        async with asyncio.timeout(5):
            while not heartbeat.exists():
                await asyncio.sleep(0.01)

        def deny_assignment(job, handle):
            raise PermissionError("injected Job assignment failure")

        monkeypatch.setattr(win32job, "AssignProcessToJobObject", deny_assignment)
        with pytest.raises(PermissionError, match="injected Job assignment failure"):
            scope.track(psutil.Process(parent.pid))
        # 接管失败只影响归属登记，脚本仍按自己的节奏运行。
        before = heartbeat.read_text()
        async with asyncio.timeout(3):
            while heartbeat.read_text() in ("", before):
                await asyncio.sleep(0.01)
        assert parent.returncode is None
    finally:
        await scope.force_close()
        with suppress(ProcessLookupError):
            parent.kill()
        await asyncio.wait_for(parent.wait(), 3)


@pytest.mark.asyncio
async def test_adoption_does_not_suspend_the_target_process(tmp_path):
    """接管不得暂停目标进程：受保护的游戏线程会拒绝挂起，登记仍须完成。"""
    import psutil

    from app.utils.common.process.scope import TaskProcessScope

    heartbeat = tmp_path / "heartbeat"
    parent = await asyncio.create_subprocess_exec(
        sys._base_executable,
        "-I",
        "-c",
        "import sys,time; from pathlib import Path; p=Path(sys.argv[1]); "
        "\nfor i in range(600):\n p.write_text(str(i)); time.sleep(.02)",
        str(heartbeat),
    )
    scope = TaskProcessScope()
    try:
        async with asyncio.timeout(5):
            while not heartbeat.exists():
                await asyncio.sleep(0.01)

        scope.track(psutil.Process(parent.pid))

        # 计数继续推进说明接管全程没有把目标进程挂起过；只要求推进，
        # 不对采样间隔做假设，避免机器繁忙时误报。
        started = int(heartbeat.read_text())
        async with asyncio.timeout(3):
            while int(heartbeat.read_text()) <= started + 2:
                await asyncio.sleep(0.01)
        assert scope.kill_process_tree(parent.pid)
        await asyncio.wait_for(parent.wait(), 3)
    finally:
        await scope.force_close()
        with suppress(ProcessLookupError):
            parent.kill()
        await asyncio.wait_for(parent.wait(), 3)


@pytest.mark.asyncio
async def test_game_launched_by_mas_is_closed_only_explicitly():
    """MAS 提前启动的游戏也不能被任务的兜底清理抢先关闭。"""
    from app.utils.common.process.manager import ProcessManager
    from app.utils.common.process.scope import TaskProcessScope, current_process_scope

    scope = TaskProcessScope()
    manager = ProcessManager()
    token = current_process_scope.set(scope)
    try:
        await manager.open_process(
            sys._base_executable,
            "-I",
            "-c",
            "import time; time.sleep(60)",
            breakaway=True,
            owned=False,
        )
        await scope.force_close()
        assert await manager.is_running()
        await manager.kill()
        assert not await manager.is_running()
    finally:
        current_process_scope.reset(token)
        await manager.kill()
        if not scope.closed:
            await scope.force_close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "launcher,first_breakaway,allow_breakaway,force_retry",
    [
        (launcher, first, allow, False)
        for launcher in ("async", "popen")
        for first in (False, True)
        for allow in (False, True)
    ]
    + [(launcher, True, True, True) for launcher in ("async", "popen")],
)
async def test_task_job_inside_runtime_job(
    launcher, first_breakaway, allow_breakaway, force_retry, record_property
):
    import ctypes

    import psutil
    import win32api
    import win32con
    import win32job
    import win32process

    name = f"AUTO_MAS_test_{uuid.uuid4().hex}"
    outer = win32job.CreateJobObject(None, name)
    info = win32job.QueryInformationJobObject(
        outer, win32job.JobObjectExtendedLimitInformation
    )
    info["BasicLimitInformation"]["LimitFlags"] = (
        win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        | (win32job.JOB_OBJECT_LIMIT_BREAKAWAY_OK if allow_breakaway else 0)
    )
    win32job.SetInformationJobObject(
        outer, win32job.JobObjectExtendedLimitInformation, info
    )
    code = textwrap.dedent("""
        import asyncio,ctypes,json,subprocess,sys
        import psutil,win32api,win32con,win32job
        from app.utils import process_platform
        from app.utils.common.process.runner import create_subprocess
        from app.utils.common.process.scope import TaskProcessScope,current_process_scope

        async def main():
            name,launcher,first_breakaway,allow_breakaway,force_retry=json.loads(sys.argv[1])
            outer=win32job.OpenJobObject(win32job.JOB_OBJECT_QUERY,False,name)
            scope=TaskProcessScope()
            unrelated=await asyncio.create_subprocess_exec(
                sys._base_executable,'-I','-c','import time; time.sleep(30)')
            retry_pending=force_retry
            if force_retry:
                native_async=asyncio.create_subprocess_exec
                native_popen=subprocess.Popen

                def check_flags(flags):
                    nonlocal retry_pending
                    if retry_pending and flags & process_platform.platform_process.breakaway_flags:
                        retry_pending=False
                        error=PermissionError('injected CREATE_BREAKAWAY_FROM_JOB rejection')
                        error.winerror=5
                        raise error

                async def spawn_async(*args,**kwargs):
                    check_flags(kwargs.get('creationflags',0))
                    return await native_async(*args,**kwargs)

                def spawn_popen(*args,**kwargs):
                    check_flags(kwargs.get('creationflags',0))
                    return native_popen(*args,**kwargs)

                asyncio.create_subprocess_exec=spawn_async
                subprocess.Popen=spawn_popen
            token=current_process_scope.set(scope)
            owned=[]
            descendants=[]
            memberships=[]
            try:
                for index,breakaway in enumerate((first_breakaway,not first_breakaway,first_breakaway)):
                    delay=0 if index==0 else 30
                    payload=(
                        'import subprocess,sys,time; '
                        "child=subprocess.Popen([sys.executable,'-I','-c','import time; time.sleep(30)'],"
                        'stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL); '
                        f'print(child.pid,flush=True); time.sleep({delay})')
                    if launcher=='async':
                        process=await create_subprocess(
                            sys._base_executable,'-I','-c',payload,
                            breakaway=breakaway,stdout=subprocess.PIPE)
                        owned.append(process)
                        child_pid=int(await asyncio.wait_for(process.stdout.readline(),3))
                    else:
                        process=await asyncio.to_thread(
                            scope.popen,[sys._base_executable,'-I','-c',payload],
                            creationflags=process_platform.platform_process.breakaway_flags if breakaway else 0,
                            stdout=subprocess.PIPE)
                        owned.append(process)
                        child_pid=int(await asyncio.wait_for(asyncio.to_thread(process.stdout.readline),3))
                    descendants.append(psutil.Process(child_pid))
                    handle=win32api.OpenProcess(win32con.PROCESS_QUERY_INFORMATION,False,child_pid)
                    try:
                        inherited=bool(win32job.IsProcessInJob(handle,outer))
                    finally:
                        handle.Close()
                    memberships.append(inherited)
                    expected=not breakaway or not allow_breakaway or (force_retry and index==0)
                    assert inherited == expected
                    if index==0:
                        if launcher=='async':
                            await asyncio.wait_for(process.wait(),3)
                        else:
                            await asyncio.to_thread(process.wait,timeout=3)
            finally:
                current_process_scope.reset(token)
                try:
                    await scope.force_close()
                    for process in owned:
                        if launcher=='async':
                            await asyncio.wait_for(process.wait(),3)
                        else:
                            await asyncio.to_thread(process.wait,timeout=3)
                    _,alive=await asyncio.to_thread(psutil.wait_procs,descendants,timeout=3)
                    assert not alive
                    assert unrelated.returncode is None
                    assert not retry_pending
                finally:
                    for child in descendants:
                        if child.is_running():
                            child.kill()
                    unrelated.kill()
                    await unrelated.wait()
                    outer.Close()
            print(json.dumps({'elevated':bool(ctypes.windll.shell32.IsUserAnAdmin()),
                              'memberships':memberships}),flush=True)
        asyncio.run(main())
    """)
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            code,
            json.dumps([name, launcher, first_breakaway, allow_breakaway, force_retry]),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        creationflags=0x00000004 | subprocess.CREATE_NO_WINDOW,
    )
    try:
        handle = win32api.OpenProcess(
            win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, process.pid
        )
        try:
            win32job.AssignProcessToJobObject(outer, handle)
        finally:
            handle.Close()
        for thread in psutil.Process(process.pid).threads():
            handle = win32api.OpenThread(
                win32con.THREAD_SUSPEND_RESUME, False, thread.id
            )
            try:
                win32process.ResumeThread(handle)
            finally:
                handle.Close()
        stdout, stderr = await asyncio.to_thread(process.communicate, timeout=20)
        assert process.returncode == 0, stderr.decode("utf-8", errors="replace")
        result = json.loads(stdout)
        assert result["elevated"] == bool(ctypes.windll.shell32.IsUserAnAdmin())
        record_property("elevated", result["elevated"])
        assert len(result["memberships"]) == 3
    finally:
        win32job.TerminateJobObject(outer, 1)
        outer.Close()
        if process.poll() is None:
            process.kill()
        await asyncio.to_thread(process.wait, timeout=5)


@pytest.mark.asyncio
async def test_failed_job_cleanup_still_reaps_the_other_group(monkeypatch):
    import win32job

    from app.utils.common.process.runner import create_subprocess
    from app.utils.common.process.scope import TaskProcessScope, current_process_scope

    scope = TaskProcessScope()
    token = current_process_scope.set(scope)
    processes = []
    terminate = win32job.TerminateJobObject
    try:
        for breakaway in (False, True):
            processes.append(
                await create_subprocess(
                    sys._base_executable,
                    "-I",
                    "-c",
                    "import time; time.sleep(30)",
                    breakaway=breakaway,
                )
            )

        failed = False

        def fail_first(job, code):
            nonlocal failed
            if not failed:
                failed = True
                raise OSError("injected Job termination failure")
            terminate(job, code)

        monkeypatch.setattr(win32job, "TerminateJobObject", fail_first)
        with pytest.raises(ExceptionGroup):
            await scope.force_close()
        assert scope.cleanup_failed
        await asyncio.wait_for(processes[1].wait(), 3)
        assert processes[0].returncode is None
    finally:
        current_process_scope.reset(token)
        for process in processes:
            with suppress(ProcessLookupError):
                process.kill()
            await asyncio.wait_for(process.wait(), 3)
        if not scope.closed:
            await scope.force_close()


@pytest.mark.asyncio
async def test_installer_created_during_stop_is_reaped(monkeypatch):
    from threading import Event

    from app.utils.common.process.scope import TaskProcessScope

    scope = TaskProcessScope()
    created, release = Event(), Event()
    processes = []
    popen = subprocess.Popen

    class DelayedPopen(popen):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            processes.append(self)
            created.set()
            assert release.wait(5)

    monkeypatch.setattr(subprocess, "Popen", DelayedPopen)
    worker = asyncio.create_task(
        asyncio.to_thread(
            scope.popen,
            [sys._base_executable, "-I", "-c", "import time; time.sleep(30)"],
        )
    )
    try:
        assert await asyncio.to_thread(created.wait, 3)
        await scope.force_close()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await worker
        await asyncio.to_thread(processes[0].wait, timeout=3)
    finally:
        release.set()
        await asyncio.gather(worker, return_exceptions=True)
        for process in processes:
            if process.poll() is None:
                process.kill()
            await asyncio.to_thread(process.wait, timeout=3)
        if not scope.closed:
            await scope.force_close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "child_before_registration,intermediate,exit_on_open",
    [
        (False, False, False),
        (True, False, False),
        (False, True, False),
        pytest.param(True, False, True, id="parent_exits_during_open"),
    ],
)
async def test_adoption_reaps_descendants_but_never_a_looked_up_foreign_process(
    tmp_path, monkeypatch, child_before_registration, intermediate, exit_on_open
):
    """接管进程的已有及后续子进程都须随任务停止，任务外进程不受影响。"""
    import psutil
    import win32api
    import win32con

    from app.utils.common.process.manager import ProcessInfo, ProcessManager
    from app.utils.common.process.scope import TaskProcessScope, current_process_scope

    scope = TaskProcessScope()
    gate, pid_file, heartbeat = (
        tmp_path / name for name in ("gate", "pid", "heartbeat")
    )
    marker = f"mas-adoption-test-{uuid.uuid4().hex}"
    child_code = (
        "import os,sys,time; from pathlib import Path; "
        "Path(sys.argv[1]).write_text(str(os.getpid())); "
        "p=Path(sys.argv[2]); "
        "\nfor i in range(600):\n p.write_text(str(i)); time.sleep(.02)"
    )
    launch = (
        "subprocess.Popen([sys.executable,'-I','-c',sys.argv[2],"
        "sys.argv[3],sys.argv[4],sys.argv[5]])"
    )
    if intermediate:
        wrapper = "import subprocess,sys; subprocess.Popen([sys.executable,'-I','-c',*sys.argv[1:]])"
        launch = (
            f"subprocess.Popen([sys.executable,'-I','-c',{wrapper!r},sys.argv[2],"
            "sys.argv[3],sys.argv[4],sys.argv[5]])"
        )
    parent_code = (
        "import subprocess,sys,time; from pathlib import Path; "
        "gate=Path(sys.argv[1]); "
        f"\ndef start():\n {launch}"
        "\nif sys.argv[6]=='before': start()"
        "\nwhile not gate.exists(): time.sleep(.01)"
        "\nif sys.argv[6]=='after': start()"
    )
    unrelated = await asyncio.create_subprocess_exec(
        sys._base_executable, "-I", "-c", "import time; time.sleep(30)"
    )
    parent = await asyncio.create_subprocess_exec(
        sys._base_executable,
        "-I",
        "-c",
        parent_code,
        str(gate),
        child_code,
        str(pid_file),
        str(heartbeat),
        marker,
        "before" if child_before_registration else "after",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    child = None
    output = asyncio.create_task(parent.communicate())
    try:
        if child_before_registration:
            async with asyncio.timeout(5):
                while not pid_file.exists():
                    await asyncio.sleep(0.01)
        if exit_on_open:
            open_process = win32api.OpenProcess
            parent_process = psutil.Process(parent.pid)

            def open_after_parent_exit(access, inherit, pid):
                if pid == parent.pid and access & win32con.PROCESS_SET_QUOTA:
                    # 父子都已存在；只在打开父句柄的边界放行包装进程退出。
                    gate.touch()
                    parent_process.wait(timeout=3)
                return open_process(access, inherit, pid)

            monkeypatch.setattr(win32api, "OpenProcess", open_after_parent_exit)
        token = current_process_scope.set(scope)
        try:
            manager = ProcessManager()
            await manager.search_process(ProcessInfo(pid=parent.pid), timeout_seconds=3)
        finally:
            current_process_scope.reset(token)
        gate.touch()
        async with asyncio.timeout(5):
            while (
                not pid_file.exists()
                or parent.returncode is None
                or not heartbeat.exists()
            ):
                await asyncio.sleep(0.01)
        child = psutil.Process(int(pid_file.read_text()))
        child.create_time()
        assert marker in child.cmdline()
        assert not output.done(), "子进程应仍占用父进程的输出管道"
        await asyncio.wait_for(scope.force_close(), timeout=3)
        _, alive = await asyncio.to_thread(psutil.wait_procs, [child], timeout=1)
        assert not alive, "接管的父进程退出后，其子进程仍然存活"
        before = heartbeat.read_text()
        await asyncio.sleep(0.08)
        assert heartbeat.read_text() == before
        await asyncio.wait_for(asyncio.shield(output), timeout=1)
        assert unrelated.returncode is None
    finally:
        gate.touch()
        if child is None and pid_file.exists():
            child = psutil.Process(int(pid_file.read_text()))
        if child is not None:
            with suppress(psutil.NoSuchProcess):
                child.kill()
                await asyncio.to_thread(child.wait, timeout=3)
        with suppress(ProcessLookupError):
            parent.kill()
        await asyncio.wait_for(asyncio.shield(output), timeout=3)
        if not scope.closed:
            await scope.force_close()
        unrelated.kill()
        await unrelated.wait()


@pytest.mark.asyncio
@pytest.mark.parametrize("job_fails", [False, True])
async def test_failed_adoption_still_reaps_known_process_and_keeps_failure(
    monkeypatch, job_fails
):
    from app.utils.common.process.scope import TaskProcessScope

    scope = TaskProcessScope()
    process = await asyncio.create_subprocess_exec(
        sys._base_executable, "-I", "-c", "import time; time.sleep(30)"
    )

    def deny_adoption(pid, create_time):
        raise PermissionError("injected ownership registration failure")

    monkeypatch.setattr(scope._job, "adopt", deny_adoption)
    if job_fails:

        def deny_job_kill():
            raise PermissionError("injected Job termination failure")

        monkeypatch.setattr(scope._job, "kill", deny_job_kill)
    try:
        with pytest.raises(PermissionError):
            scope.track(process)
        assert scope.cleanup_failed
        if job_fails:
            with pytest.raises(PermissionError):
                await asyncio.wait_for(scope.force_close(), 3)
        else:
            await asyncio.wait_for(scope.force_close(), 3)
        await asyncio.wait_for(process.wait(), 3)
        assert scope.cleanup_failed, "终止已知进程不能把不完整的归属登记报告为成功"
    finally:
        with suppress(ProcessLookupError):
            process.kill()
        await process.wait()
        if not scope.closed:
            await scope.force_close()


@pytest.mark.asyncio
async def test_lookup_of_existing_process_does_not_take_stop_ownership():
    from app.utils.common.process.manager import ProcessInfo, ProcessManager
    from app.utils.common.process.scope import TaskProcessScope, current_process_scope

    existing = await asyncio.create_subprocess_exec(
        sys._base_executable, "-I", "-c", "import time; time.sleep(30)"
    )
    scope = TaskProcessScope()
    token = current_process_scope.set(scope)
    try:
        manager = ProcessManager()
        await manager.search_process(
            ProcessInfo(pid=existing.pid), timeout_seconds=3, owned=False
        )
    finally:
        current_process_scope.reset(token)
    try:
        await asyncio.wait_for(scope.force_close(), 3)
        assert existing.returncode is None, "查找现有窗口不应取得结束该进程的权限"
    finally:
        existing.kill()
        await existing.wait()
        if not scope.closed:
            await scope.force_close()


@pytest.mark.asyncio
@pytest.mark.parametrize("child_exits", [True, False])
async def test_adoption_open_failure_distinguishes_exited_and_live_child(
    tmp_path, monkeypatch, child_exits
):
    """A dead child must not block adoption; access denial for a live child must."""
    import time

    import psutil
    import pywintypes
    import win32api

    from app.utils.common.process.scope import TaskProcessScope

    ready, reaped = tmp_path / "ready", tmp_path / "reaped"
    sleeper = "import time; time.sleep(30)"
    launcher = (
        "import json,os,subprocess,sys,time; from pathlib import Path; "
        f"p=subprocess.Popen([sys.executable,'-I','-c',{sleeper!r}]); "
        "Path(sys.argv[1]).write_text(json.dumps([os.getpid(),p.pid])); "
        "time.sleep(30)"
    )
    parent_code = (
        "import subprocess,sys,time; from pathlib import Path; "
        "p=subprocess.Popen([sys.executable,'-I','-c',sys.argv[1],sys.argv[2]]); "
        f"s=subprocess.Popen([sys.executable,'-I','-c',{sleeper!r}]); "
        "\nwhile p.poll() is None: time.sleep(.01)"
        "\np._handle.Close(); Path(sys.argv[3]).touch(); time.sleep(30)"
    )
    parent = await asyncio.create_subprocess_exec(
        sys._base_executable, "-I", "-c", parent_code, launcher, str(ready), str(reaped)
    )
    unrelated = await asyncio.create_subprocess_exec(
        sys._base_executable, "-I", "-c", sleeper
    )
    scope = TaskProcessScope()
    known = []
    try:
        async with asyncio.timeout(3):
            while not ready.exists() or not ready.read_text():
                await asyncio.sleep(0.01)
        child_pid, grandchild_pid = json.loads(ready.read_text())
        known = psutil.Process(parent.pid).children(recursive=True)
        assert {child_pid, grandchild_pid} <= {p.pid for p in known}
        open_process = win32api.OpenProcess

        def exit_or_deny_before_open(access, inherit, pid):
            if pid == child_pid:
                if not child_exits:
                    raise pywintypes.error(5, "OpenProcess", "injected access denial")
                child = psutil.Process(pid)
                child.kill()
                child.wait(timeout=3)
                # Wait for the real parent to close its dead child's final handle.
                deadline = time.monotonic() + 3
                while not reaped.exists():
                    if time.monotonic() >= deadline:
                        raise TimeoutError("parent did not reap exited child")
                    time.sleep(0.01)
            return open_process(access, inherit, pid)

        with monkeypatch.context() as native:
            native.setattr(win32api, "OpenProcess", exit_or_deny_before_open)
            if child_exits:
                scope.track(parent)
                assert not scope.cleanup_failed
            else:
                with pytest.raises(pywintypes.error):
                    scope.track(parent)
                assert scope.cleanup_failed
        await asyncio.wait_for(scope.force_close(), 3)
        await asyncio.wait_for(parent.wait(), 3)
        _, alive = await asyncio.to_thread(psutil.wait_procs, known, timeout=1)
        assert not alive, "remaining siblings and descendants must still be reaped"
        assert unrelated.returncode is None
    finally:
        for target in known:
            with suppress(psutil.NoSuchProcess):
                target.kill()
        with suppress(ProcessLookupError):
            parent.kill()
        await parent.wait()
        unrelated.kill()
        await unrelated.wait()
        if not scope.closed:
            await scope.force_close()
