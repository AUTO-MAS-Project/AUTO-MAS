"""Cross-provider arbitration without any real Windows or remote connection."""

import asyncio
import unittest
from dataclasses import dataclass, field
from pathlib import Path

from app.execution_session.errors import SessionConflict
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
