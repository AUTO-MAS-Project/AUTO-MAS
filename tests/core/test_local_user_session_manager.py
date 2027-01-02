"""Cross-provider arbitration without any real Windows or remote connection."""

import asyncio
import unittest
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from app.execution_session.errors import SessionCleanupUnconfirmed, SessionConflict
from app.execution_session.local_user_session.settings import (
    LocalChannel,
    LocalSessionSettings,
)
from app.execution_session.manager import ExecutionSessionManager
from app.execution_session.types import (
    CloseResult,
    EnvironmentProbeResult,
    ExecutionSessionOption,
    ExecutionSessionTarget,
    ReadySession,
    WorkerLaunchSpec,
)
from tests.support.scheduler import scheduler as scheduler


@dataclass
class MemorySettings:
    mode: str = "local-rdp"

    def read(self):
        return LocalSessionSettings(
            mode=self.mode,
            channels=[
                LocalChannel(id="a", username="alpha", sid="S-1-5-21-12"),
                LocalChannel(id="b", username="beta", sid="S-1-5-21-13"),
            ],
        )

    def write(self, config):
        self.mode = config.mode


@dataclass
class Bound:
    target: ExecutionSessionTarget
    operations: list
    session_id: int
    adopted: bool = False
    mode: str = "manual"
    blocking: asyncio.Event | None = None
    dispatch_fails: bool = False

    def probe_environment(self):
        return EnvironmentProbeResult(True)

    async def ensure_ready(self, target, *, cancel_event, control_mode):
        assert target == self.target
        self.mode = control_mode
        self.operations.append(("ready", target.ref))
        if self.blocking is not None:
            self.blocking.set()
            await cancel_event.wait()
            self.operations.append(("opening_cancelled", target.ref))
            raise asyncio.CancelledError
        return ReadySession(target, self.session_id, "S-1-5-21-12", 4018, self.adopted)

    async def spawn_worker(self, session, *, worker_spec):
        assert session.target == self.target
        if self.dispatch_fails:
            raise RuntimeError("simulated_worker_failure")
        self.operations.append(("worker", session.target.ref))
        return session.session_id

    async def set_control_mode(self, mode):
        self.mode = mode
        self.operations.append(("control", self.target.ref, mode))

    async def request_close(self, session, *, mode, force):
        assert session.target == self.target
        self.operations.append(("close", session.target.ref, mode))
        return CloseResult(True)


@dataclass
class Catalog:
    kind: str
    operations: list
    adopted: bool = False
    bindings: list = field(default_factory=list)
    blocking: asyncio.Event | None = None
    dispatch_fails: bool = False

    def list_targets(self):
        refs = (
            ("local_user:a", "local_user:b")
            if self.kind == "local_user"
            else ("child_session",)
        )
        return [ExecutionSessionOption(ref, ref) for ref in refs]

    def conflicts_with(self):
        return ("child_session",) if self.kind == "local_user" else ("local_user",)

    def is_active(self):
        return False

    def bind_target(self, target):
        side = Bound(target, self.operations, len(self.bindings) + 7, self.adopted)
        side.blocking = self.blocking
        side.dispatch_fails = self.dispatch_fails
        self.bindings.append(side)
        return side


class LocalUserManagerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.history = []
        self.settings = MemorySettings()
        self.manager = ExecutionSessionManager(local_config=self.settings, grace=0.01)
        self.a = ExecutionSessionTarget.resolve("local_user:a")
        self.b = ExecutionSessionTarget.resolve("local_user:b")
        self.child = ExecutionSessionTarget.resolve("child_session")
        self.local = Catalog("local_user", self.history)
        self.manager.register(self.local)
        self.manager.register(Catalog("child_session", self.history))
        self.spec = WorkerLaunchSpec(*([Path(".")] * 5))

    async def test_mode_switch_never_reuses_preflight_result(self):
        params = {"expected": "local-rdp", "feature_enabled": lambda _: False}
        await self.manager.set_local_mode("desktop-session", check_only=True, **params)
        self.assertEqual(self.settings.mode, "local-rdp")
        for state, code in [
            (True, "session_mode_enabled"),
            (None, "session_mode_unknown"),
        ]:
            with (
                self.subTest(state=state),
                self.assertRaisesRegex(SessionConflict, code),
            ):
                await self.manager.set_local_mode(
                    "desktop-session",
                    expected="local-rdp",
                    feature_enabled=lambda _: state,
                )
            self.assertEqual(self.settings.mode, "local-rdp")
            self.assertFalse(self.manager.local_mode_busy())
        await self.manager.set_local_mode("desktop-session", **params)
        self.assertEqual(self.settings.mode, "desktop-session")
        with self.assertRaisesRegex(SessionConflict, "session_mode_changed"):
            await self.manager.set_local_mode("desktop-session", **params)

    async def test_failed_mode_probe_releases_guard_and_cannot_write(self):
        def probe(_):
            raise OSError("unreadable")

        with self.assertRaisesRegex(SessionConflict, "session_mode_unknown"):
            await self.manager.set_local_mode(
                "desktop-session", expected="local-rdp", feature_enabled=probe
            )
        self.assertEqual(self.settings.mode, "local-rdp")
        self.assertFalse(self.manager.local_mode_busy())

    async def test_other_work_cannot_start_during_mode_switch(self):
        from threading import Event

        entered, finish = asyncio.Event(), Event()
        loop = asyncio.get_running_loop()

        def probe(_):
            loop.call_soon_threadsafe(entered.set)
            return not finish.wait(5)

        switching = asyncio.create_task(
            self.manager.set_local_mode(
                "desktop-session", expected="local-rdp", feature_enabled=probe
            )
        )
        try:
            await asyncio.wait_for(entered.wait(), 3)
            with self.assertRaisesRegex(SessionConflict, "local_session_mode_busy"):
                self.manager.reserve_work([self.a])
        finally:
            finish.set()
            await switching
        self.assertEqual(self.settings.mode, "desktop-session")

    async def test_manual_logoff_orders_later_dispatch_per_target(self):
        plan = self.manager.reserve_work([self.a, self.b, self.b])
        plan.dequeue(self.a)
        async with await self.manager.acquire_session_lease(self.a, task_name="A"):
            async with await self.manager.acquire_session_lease(self.b, preview=True):
                pass
            old_token = self.manager.close_token(self.b)
            old_id = self.local.bindings[-1].session_id
            started, finish = asyncio.Event(), asyncio.Event()

            async def close(*args, **kwargs):
                started.set()
                await finish.wait()
                return CloseResult(True)

            self.local.bindings[-1].request_close = close
            closing = asyncio.create_task(self.manager.manual_logoff(self.b, old_token))
            await asyncio.wait_for(started.wait(), 1)
            arrivals = [
                asyncio.create_task(
                    self.manager.acquire_session_lease(self.b, task_name="B")
                )
                for _ in range(3)
            ]
            try:
                await asyncio.sleep(0)
                assert all(not job.done() for job in arrivals)
                assert self.manager.in_use(self.a)
                # 取消一个等待者不得取消已发送的注销或其他队列的等待者。
                arrivals[0].cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await arrivals[0]
            finally:
                finish.set()
            assert (await closing).closed
            first, second = await asyncio.gather(*arrivals[1:])
            try:
                plan.dequeue(self.b)
                assert self.manager.work_status(self.b)["pendingTasks"]
                plan.dequeue(self.b)
                assert not self.manager.work_status(self.b)["pendingTasks"]
                assert self.manager.has_work(self.b)  # 整个队列仍保活。
                assert first.session.session_id == second.session.session_id != old_id
                assert first.session.target == self.b
                assert self.manager.close_token(self.b) != old_token
                first.release()
                assert self.manager.work_status(self.b)["activeTaskNames"] == ["B"]
                result = await self.manager.manual_logoff(
                    self.b, self.manager.close_token(self.b)
                )
                assert not result.closed and result.reason == "session_in_use"
            finally:
                first.release()
                second.release()
        plan()
        assert not self.manager.work_status(self.b)["activeTaskNames"]
        await self.manager.shutdown()

    async def test_failed_manual_logoff_never_reuses_the_unverified_login(self):
        async with await self.manager.acquire_session_lease(self.b, preview=True):
            pass
        started, finish = asyncio.Event(), asyncio.Event()

        async def close(*args, **kwargs):
            started.set()
            await finish.wait()
            return CloseResult(False, "close_unverified")

        self.local.bindings[-1].request_close = close
        closing = asyncio.create_task(
            self.manager.manual_logoff(self.b, self.manager.close_token(self.b))
        )
        await asyncio.wait_for(started.wait(), 1)
        applying = asyncio.create_task(self.manager.acquire_session_lease(self.b))
        try:
            await asyncio.sleep(0)
            assert not applying.done()
        finally:
            finish.set()
        assert not (await closing).closed
        with self.assertRaisesRegex(SessionCleanupUnconfirmed, "close_unverified"):
            await applying
        with self.assertRaisesRegex(SessionCleanupUnconfirmed, "close_unverified"):
            await self.manager.acquire_session_lease(self.b)
        assert len(self.local.bindings) == 1

        # 显式注销失败后不把新任务派给旧会话，但仍允许沿用原令牌重试注销。
        retry_token = self.manager.close_token(self.b)
        assert retry_token is not None

        async def close_ok(*args, **kwargs):
            return CloseResult(True)

        self.local.bindings[-1].request_close = close_ok
        assert (await self.manager.manual_logoff(self.b, retry_token)).closed
        async with await self.manager.acquire_session_lease(self.b, preview=True):
            pass
        assert len(self.local.bindings) == 2

    async def test_unconfirmed_worker_quarantines_only_this_generation(self):
        from unittest.mock import AsyncMock, patch

        from app.execution_session.errors import SessionUnavailable

        async with await self.manager.acquire_session_lease(
            self.a, for_task=True
        ) as lease:
            with patch.object(
                self.local.bindings[-1],
                "spawn_worker",
                AsyncMock(side_effect=SessionCleanupUnconfirmed("failed")),
            ) as spawn:
                with self.assertRaises(SessionCleanupUnconfirmed):
                    await lease.spawn_worker(self.spec)
                with self.assertRaises(SessionUnavailable):
                    await lease.spawn_worker(self.spec)
                spawn.assert_awaited_once()
        with self.assertRaises(SessionCleanupUnconfirmed):
            await self.manager.acquire_session_lease(self.a, for_task=True)
        async with await self.manager.acquire_session_lease(self.b, for_task=True):
            pass
        self.assertTrue((await self.manager.request_close(self.a)).closed)
        async with await self.manager.acquire_session_lease(
            self.a, for_task=True
        ) as fresh:
            self.assertNotEqual(fresh.generation, lease.generation)
        await self.manager.settle_idle()

    async def test_stop_timeout_rechecks_exact_worker_before_close(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, Mock

        from app.execution_session import transport

        async with await self.manager.acquire_session_lease(
            self.a, for_task=True
        ) as lease:
            worker = SimpleNamespace(
                session=lease.session,
                stdin=Mock(),
                terminate=AsyncMock(),
                wait=AsyncMock(
                    side_effect=[TimeoutError, TimeoutError, TimeoutError, 0]
                ),
            )
            with self.assertRaises(SessionCleanupUnconfirmed):
                await transport.WorkerChannel._close_worker(lease, worker)
            worker.terminate.assert_awaited_once()
        self.assertFalse((await self.manager.request_close(self.a)).closed)
        with self.assertRaises(SessionCleanupUnconfirmed):
            await self.manager.acquire_session_lease(self.a, for_task=True)
        self.assertTrue((await self.manager.request_close(self.a)).closed)

    async def test_reserved_without_login_blocks_mode_and_worker_is_reused(self):
        release = self.manager.reserve_work([self.a])
        self.assertEqual(self.history, [])
        self.assertFalse(self.manager.in_use(self.a))
        self.assertTrue(self.manager.has_work(self.a))
        with self.assertRaises(SessionConflict):
            await self.manager.set_local_mode(
                "desktop-session", expected="local-rdp", feature_enabled=lambda _: False
            )
        for _ in range(3):
            async with await self.manager.acquire_session_lease(
                self.a, for_task=True
            ) as lease:
                self.assertTrue(self.manager.in_use(self.a))
                self.assertEqual(await lease.spawn_worker(self.spec), 7)
        await self.manager.settle_idle()
        self.assertEqual(
            self.history, [("ready", self.a.ref), *([("worker", self.a.ref)] * 3)]
        )
        release()
        await self.manager.settle_idle()
        self.assertEqual(self.history[-1], ("close", self.a.ref, "logoff"))
        self.assertFalse(self.manager.has_work(self.a))

    async def test_local_channels_are_distinct_and_preview_does_not_reclaim_worker(
        self,
    ):
        release = self.manager.reserve_work([self.a, self.b])
        first = await self.manager.acquire_session_lease(self.a, for_task=True)
        second = await self.manager.acquire_session_lease(self.b, for_task=True)
        preview = await self.manager.acquire_session_lease(self.a, preview=True)
        self.assertEqual(preview.session, first.session)
        self.assertNotEqual(first.session.session_id, second.session.session_id)
        preview.release()
        await self.manager.set_control_mode(self.a, "manual")
        first.release()
        second.release()
        release()
        await self.manager.settle_idle()
        self.assertNotIn(("close", self.a.ref, "logoff"), self.history)
        self.assertIn(("close", self.b.ref, "logoff"), self.history)
        await self.manager.shutdown()
        self.assertEqual(self.history[-1], ("close", self.a.ref, "disconnect"))

    async def test_adopted_login_is_manual_and_mixed_remote_modes_fail_without_reservation(
        self,
    ):
        self.local.adopted = True
        with self.assertRaises(SessionConflict):
            self.manager.reserve_work([self.a, self.child])
        self.assertFalse(self.manager.in_use(self.a))
        async with await self.manager.acquire_session_lease(self.a, for_task=True):
            self.assertEqual(self.manager.control_mode(self.a), "manual")
        await self.manager.settle_idle()
        self.assertNotIn(("close", self.a.ref, "logoff"), self.history)
        await self.manager.shutdown()
        self.assertEqual(self.history[-1], ("close", self.a.ref, "disconnect"))

        async with await self.manager.acquire_session_lease(self.a, preview=True):
            pass
        await self.manager.shutdown(mode="logoff")
        self.assertEqual(self.history[-1], ("close", self.a.ref, "logoff"))

    async def test_task_session_ready_callback_fires_only_for_non_preview_leases(self):
        notified = []
        self.manager._on_task_session_ready = lambda session: notified.append(
            session.target.ref
        )
        preview = await self.manager.acquire_session_lease(self.a, preview=True)
        self.assertEqual(notified, [])
        preview.release()
        lease = await self.manager.acquire_session_lease(self.a, for_task=True)
        self.assertEqual(notified, [self.a.ref])
        lease.release()
        await self.manager.shutdown()

    async def test_notify_task_session_ready_reads_config_setting_if_silence(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch

        import app.core
        import app.execution_session as exec_session
        from app.core.ws import protocol

        fake_config = SimpleNamespace(
            setting=SimpleNamespace(Function=SimpleNamespace(IfSilence=True))
        )
        send = AsyncMock()
        ready = ReadySession(self.a, 12, "S-1-5-21-12", 100)
        with (
            patch.object(app.core, "Config", fake_config),
            patch.object(app.core, "Publisher", SimpleNamespace(send=send)),
        ):
            exec_session._notify_task_session_ready(ready)
            await asyncio.sleep(0)
        send.assert_awaited_once_with(
            id="local_user",
            type=protocol.EXECUTION_SESSION_PREVIEW,
            data={
                "target": self.a.ref,
                "kind": "local_user",
                "channelId": self.a.channel_id,
                "silent": True,
            },
        )

    async def test_sealed_or_environment_busy_target_is_not_admitted(self):
        with self.manager.seal(self.a):
            with self.assertRaises(SessionConflict):
                self.manager.reserve_work([self.a])
        with self.manager.rdp_environment_operation():
            with self.assertRaises(SessionConflict):
                self.manager.reserve_work([self.a])
            self.assertEqual(
                {
                    opt.value: opt.disabled
                    for opt in self.manager.options(queue_item=False)
                },
                {
                    "main": False,
                    "child_session": True,
                    "local_user:a": True,
                    "local_user:b": True,
                },
            )
            self.assertEqual(
                {
                    opt.value: opt.disabled_reason
                    for opt in self.manager.options(queue_item=False)
                },
                {
                    "main": None,
                    "child_session": "mode_mismatch",
                    "local_user:a": "unavailable",
                    "local_user:b": "unavailable",
                },
            )
            self.assertFalse(self.settings.read().mode_stale(self.a))
        self.assertFalse(
            self.settings.read().mode_stale(
                ExecutionSessionTarget.resolve("local_user:missing")
            )
        )
        self.assertEqual(self.history, [])

    async def test_cancel_before_readiness_reclaims_only_its_own_slot(self):
        self.local.blocking = asyncio.Event()
        stop = asyncio.Event()
        acquire = asyncio.create_task(
            self.manager.acquire_session_lease(self.a, for_task=True, cancel_event=stop)
        )
        await asyncio.wait_for(self.local.blocking.wait(), 1)
        self.assertTrue(self.manager.in_use(self.a))
        self.assertEqual(
            (await self.manager.manual_logoff(self.a, None)).reason, "session_in_use"
        )
        stop.set()
        with self.assertRaises(asyncio.CancelledError):
            await acquire
        await self.manager.shutdown()
        self.assertEqual(
            self.history, [("ready", self.a.ref), ("opening_cancelled", self.a.ref)]
        )
        self.assertFalse(self.manager.active)

    async def test_failed_worker_still_releases_and_never_executes_another_channel(
        self,
    ):
        self.local.dispatch_fails = True
        reservation = self.manager.reserve_work([self.a])
        try:
            with self.assertRaisesRegex(RuntimeError, "simulated_worker_failure"):
                async with await self.manager.acquire_session_lease(
                    self.a, for_task=True
                ) as lease:
                    await lease.spawn_worker(self.spec)
        finally:
            reservation()
        await self.manager.settle_idle()
        self.assertEqual(
            self.history, [("ready", self.a.ref), ("close", self.a.ref, "logoff")]
        )
        self.assertFalse(self.manager.in_use(self.a))


@pytest.mark.asyncio
async def test_queue_dispatch_waits_for_the_next_local_login(monkeypatch, scheduler):
    """真实 L2 顺序：A 运行、B 已排队；B 的旧预览注销与轮到 B 派发交错。"""
    from contextlib import nullcontext
    from unittest.mock import AsyncMock, Mock

    from app.config import ConfigCollection, config_manager
    from app.core import Config, Plugin
    from app.models.config import ScriptEntry, UserEntry
    from app.models.task import TaskScriptItem
    from app.plugin.base.script import ScriptTypeDecl
    from app.task.script_expander import ScriptExpander
    from app.task.user_expander import UserExpander
    from tests.support.scheduler import create_runtime_tree

    task_manager = scheduler[0]
    scripts = ConfigCollection.build([ScriptEntry])
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    monkeypatch.setitem(config_manager._collections, "ScriptConfig", scripts)
    await scripts.activate()
    first_id, second_id = scripts.add(ScriptEntry), scripts.add(ScriptEntry)
    await scripts.commit()
    root, first, _ = await create_runtime_tree(script_id=str(first_id))
    channel_a = ExecutionSessionTarget.resolve("local_user:a")
    channel_b = ExecutionSessionTarget.resolve("local_user:b")
    first.info.name = "A"
    first.info.execution_session = channel_a
    await first.commit()
    second_uid = root.scripts.add(
        TaskScriptItem,
        payload={
            "info": {
                "name": "B",
                "script_id": str(second_id),
                "execution_session": channel_b,
            }
        },
    )
    await root.scripts.commit()
    manager = ExecutionSessionManager(local_config=MemorySettings())
    catalog = Catalog("local_user", [])
    manager.register(catalog)
    monkeypatch.setattr("app.task.script_expander.sessions", manager)
    monkeypatch.setattr(task_manager, "plugin_expander", Mock())
    decl = ScriptTypeDecl(ScriptEntry, UserEntry, UserExpander)
    monkeypatch.setattr(
        Plugin, "execution_adapter", lambda _: nullcontext((decl, "fixture"))
    )
    work = ScriptExpander(root, task_manager)
    monkeypatch.setattr(work._prefetch, "start", AsyncMock())
    monkeypatch.setattr(work._prefetch, "prepare", AsyncMock(return_value={}))
    a_running, a_done, b_arrived, closing, closed = (asyncio.Event() for _ in range(5))
    b_login, allow_b_login = asyncio.Event(), asyncio.Event()
    launches = []
    original_ready = Bound.ensure_ready

    async def pause_new_b(binding, *args, **kwargs):
        if binding.target == channel_b and closing.is_set():
            b_login.set()
            await allow_b_login.wait()
        return await original_ready(binding, *args, **kwargs)

    monkeypatch.setattr(Bound, "ensure_ready", pause_new_b)

    async def worker(lease, script, *_, stop):
        launches.append((script.name, lease.session.target, lease.session.session_id))
        if script is first:
            a_running.set()
            await a_done.wait()

    monkeypatch.setattr("app.task.script_expander.run_remote_script", worker)
    acquire = manager.acquire_session_lease

    async def observed_acquire(target, **options):
        if target == channel_b and options.get("task_name") == "B":
            b_arrived.set()
        return await acquire(target, **options)

    monkeypatch.setattr(manager, "acquire_session_lease", observed_acquire)

    async def close_old_login(session, *, mode, force):
        assert session.target == channel_b and mode == "logoff"
        closing.set()
        await closed.wait()
        return CloseResult(True)

    work.reserve_session_work()
    queue_task = asyncio.create_task(work._run_task())
    logout = None
    try:
        async with asyncio.timeout(10):
            await a_running.wait()
            assert manager.work_status(channel_a) == {
                "activeTasks": True,
                "pendingTasks": False,
                "activeTaskNames": ["A"],
            }
            assert manager.work_status(channel_b) == {
                "activeTasks": False,
                "pendingTasks": True,
                "activeTaskNames": [],
            }
            async with await acquire(channel_b, preview=True) as old:
                pass
            catalog.bindings[-1].request_close = close_old_login
            logout = asyncio.create_task(
                manager.manual_logoff(channel_b, manager.close_token(channel_b))
            )
            await closing.wait()
            a_done.set()
            await b_arrived.wait()
            assert len(launches) == 1 and not scripts[second_id].is_locked
            closed.set()
            assert (await logout).closed
            await b_login.wait()
            # Actual B has won the new generation but is still in native login.
            assert manager.work_status(channel_b) == {
                "activeTasks": True,
                "activeTaskNames": ["B"],
                "pendingTasks": False,
            }
            assert len(launches) == 1 and not scripts[second_id].is_locked
            allow_b_login.set()
            await queue_task
            assert [(name, target) for name, target, _ in launches] == [
                ("A", channel_a),
                ("B", channel_b),
            ]
            assert launches[1][2] != old.session.session_id
            assert (
                root.status == "success" and root.scripts[second_uid].info.name == "B"
            )
            assert not manager.work_status(channel_b)["pendingTasks"]
    finally:
        a_done.set()
        closed.set()
        allow_b_login.set()
        if not queue_task.done():
            queue_task.cancel()
        await asyncio.gather(
            queue_task, *([logout] if logout else []), return_exceptions=True
        )
        work.release_session_work()
        await manager.shutdown()
