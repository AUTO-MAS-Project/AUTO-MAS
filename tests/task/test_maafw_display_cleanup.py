"""Display lease lifetime for the beta.1 built-in MaaFW account finalizer."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.models.config import MaaFWConfig, MaaFWUserConfig
from app.services.common.custom_script import CustomScriptExecutor
from app.task.MaaFW.registration import build_manager
from app.task.MaaFW.tools.embedded import runner_task
from app.task.script_expander import ScriptExpander
from app.utils import process_platform
from tests.support.scheduler import create_runtime_tree
from tests.support.scheduler import scheduler as scheduler


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome", ["normal", "failed_script", "stop_quick", "stop_timeout"]
)
async def test_maafw_display_lease_survives_after_script_until_settlement(
    isolated_app_paths, scheduler, monkeypatch, tmp_path, outcome
):
    uid = uuid4()
    root, script, _ = await create_runtime_tree(
        script_id=str(uuid4()), user_id=str(uid)
    )
    after_file = tmp_path / "after.py"
    after_file.write_text("# fixture only - never executed\n", encoding="utf-8")
    user = MaaFWUserConfig(
        Info={"IfScriptAfterTask": True, "ScriptAfterTask": after_file}
    )
    worker = runner_task.MaaFWPluginAutoProxyTask(
        script, MaaFWConfig(), {uid: user}, None
    )
    manager = build_manager(script)
    events = []
    waiting, resume = asyncio.Event(), asyncio.Event()
    lease = Mock()
    lease.release.side_effect = lambda: events.append("release")

    async def execute_external(*args, **kwargs):
        # CustomScriptExecutor remains real; the native subprocess is replaced.
        assert kwargs["cwd"] == after_file.parent
        assert kwargs["kill_tree_on_cancel"] is True
        events.append("after_enter")
        waiting.set()
        try:
            await resume.wait()
        except asyncio.CancelledError:
            events.append("after_cancel")
            raise
        events.append("after_return")
        return SimpleNamespace(
            returncode=1 if outcome == "failed_script" else 0, stdout="", stderr=""
        )

    forbidden_open = AsyncMock(side_effect=AssertionError("no native protocol opens"))
    executor = CustomScriptExecutor(
        run_process=execute_external, open_file=forbidden_open
    )
    monkeypatch.setattr(runner_task, "execute_script_task", executor.execute)
    # Real stop checks and cancellation; no actual Windows jobs, display
    # requests, emulator, shell process, game or network.
    monkeypatch.setattr(
        process_platform.platform_process, "create_task_job", lambda: None
    )

    async def run_account_body():
        worker._display_hold = lease
        worker._user_teardown_pending = True
        worker.check_result = "not-run"

    async def shutdown_runner():
        events.append("shutdown_runner")

    async def save_history():
        worker._history_saved = True

    worker.main_task = run_account_body
    worker._shutdown_runner = shutdown_runner
    worker._save_user_history = save_history
    worker._release_project_path = AsyncMock()
    # Same production timeout branch, reduced only to keep this test short.
    worker.stop_finalizer_timeout = 0.05 if outcome == "stop_timeout" else 2.0
    manager.history = Mock()

    async def run_manager_body():
        manager.inner_task = worker
        manager._inner_finalized = False
        await manager.spawn(worker)

    manager.main_task = run_manager_body
    manager.final_task = AsyncMock()
    await root.set_state(status="running")
    from app.api import dispatch

    host_manager, _, _, _ = scheduler
    l2 = ScriptExpander(root, host_manager)
    l2._manager = manager
    host_manager._running[root.uid] = l2

    async def run_l2():
        await manager._execute_task()
        await root.set_state(status="success")

    l2.main_task = run_l2
    l2.final_task = AsyncMock()
    monkeypatch.setattr(dispatch, "TaskManager", host_manager)
    l2.start()
    try:
        await asyncio.wait_for(waiting.wait(), 4)
        assert events == ["after_enter"]
        assert worker._display_hold is lease
        if outcome in ("stop_quick", "stop_timeout"):
            # The actual dispatch endpoint runs L1/L2 and manager checks.
            app = FastAPI()
            app.include_router(dispatch.router)
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://fixture"
            ) as client:
                stop = asyncio.create_task(
                    client.post("/api/dispatch/stop", json={"taskId": str(root.uid)})
                )
                try:
                    if outcome == "stop_quick":

                        async def wait_for_stop():
                            while not manager.stopped_manually:
                                await asyncio.sleep(0)

                        await asyncio.wait_for(wait_for_stop(), 1)
                        assert worker._display_hold is lease
                        resume.set()
                    response = await asyncio.wait_for(stop, 4)
                finally:
                    resume.set()
            assert response.status_code == 200
            assert response.json()["code"] == 200
            assert root.status == "cancelled"
            assert manager.stopped_manually
            assert worker.stopped_manually
            if outcome == "stop_timeout":
                assert worker.execution._finalizer.cancelled()
                assert any(
                    check.name.startswith("finalize:") and check.status == "timed_out"
                    for check in manager.execution._process_scope.checks
                )
                assert events == ["after_enter", "after_cancel", "release"]
            else:
                assert events == [
                    "after_enter",
                    "after_return",
                    "release",
                    "shutdown_runner",
                ]
        else:
            resume.set()
            await asyncio.wait_for(l2.accomplish.wait(), 4)
            assert events == [
                "after_enter",
                "after_return",
                "release",
                "shutdown_runner",
            ]
        lease.release.assert_called_once_with()
        assert worker._display_hold is None
        forbidden_open.assert_not_awaited()
    finally:
        resume.set()
        if l2.running:
            await asyncio.wait_for(l2.stop(), 4)
        worker._history_temp.cleanup()
