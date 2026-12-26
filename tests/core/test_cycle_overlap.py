"""Regression: an automatic cycle waits for its own preceding queue run."""

import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import pytest

from app.core.notify.lifecycle import NotificationTaskBase
from app.models.config import GeneralConfig, QueueConfig, QueueItem, TimeSet
from app.models.task import TaskMode, TaskTriggerReason
from tests.support.scheduler import Builtin
from tests.support.scheduler import scheduler as scheduler


async def eventually(predicate):
    async def loop():
        while not predicate():
            await asyncio.sleep(0.01)

    await asyncio.wait_for(loop(), 4)


class CycleProbe:
    """Only the wall clock and external specialty body are substituted."""

    def __init__(self, scheduler, monkeypatch, *, outcome="success"):
        from app.core import task_manager, timer

        self.manager, self.scripts, self.queues, self.sid = scheduler
        self.now = datetime.now().astimezone().replace(second=3, microsecond=0)
        self.attempted = []
        self.entered = []
        self.release = asyncio.Event()
        self.outcome = outcome
        self.clock = timer._MainTimer()
        probe = self

        class ClockDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                if tz is None:
                    return probe.now.replace(tzinfo=None)
                return probe.now.astimezone(tz)

        class HeldBuiltin(Builtin):
            async def main_task(self):
                probe.attempted.append(self.task_info.uid)
                # Use the real manager's lock-wait path before substituting
                # the external business work with a controlled event.
                ticket = await NotificationTaskBase.lock_script_config(
                    self, probe.scripts[probe.sid]
                )
                try:
                    probe.entered.append(self.task_info.uid)
                    await probe.release.wait()
                    if len(probe.entered) == 1 and probe.outcome == "failure":
                        await self.script_info.set_state(status="异常")
                        raise RuntimeError("fixture script failed")
                    await super().main_task()
                finally:
                    await probe.scripts[probe.sid].unlock(ticket)

        monkeypatch.setenv("AUTO_MAS_DEVELOPER_AUTOMATION", "1")
        monkeypatch.setattr("app.core.TaskManager", self.manager)
        monkeypatch.setattr(timer, "_local_now", lambda: self.now)
        monkeypatch.setattr(task_manager, "datetime", ClockDatetime)
        monkeypatch.setattr(
            self.manager, "manager_factories", {GeneralConfig: HeldBuiltin}
        )

    async def add_queue(self, *, timed=False):
        qid = self.queues.add(
            QueueConfig,
            payload={
                "Info": {"CycleEnabled": True, "TimeEnabled": timed},
                "Cycle": {"IntervalMinutes": 1},
            },
        )
        await self.queues.commit()
        queue = self.queues[qid]
        queue.QueueItem.add(QueueItem, payload={"Info": {"ScriptId": str(self.sid)}})
        await queue.QueueItem.commit()
        queue.advance_cycle_timer(self.now - timedelta(minutes=1))
        await queue.commit()
        return queue

    def runs(self, queue):
        return [
            run
            for run in self.manager.task_handler.values()
            if run.target_id == str(queue.uid)
        ]

    def cycles(self, queue):
        return [
            run
            for run in self.runs(queue)
            if run.task_info.info.trigger == TaskTriggerReason.CYCLE
        ]

    async def step(self):
        self.now += timedelta(minutes=1)
        await self.clock.timed_start()

    async def drain(self):
        await eventually(lambda: not self.manager.task_info)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["success", "cancel", "failure"])
async def test_cycle_does_not_accumulate_and_resumes_after_settlement(
    isolated_app_paths, scheduler, monkeypatch, outcome
):
    from app.core.ws import Publisher
    from app.core.ws.protocol import TASK_CREATED

    probe = CycleProbe(scheduler, monkeypatch, outcome=outcome)
    queue = await probe.add_queue()
    try:
        await probe.clock.timed_start()
        await eventually(lambda: len(probe.entered) == 1)
        (first,) = probe.cycles(queue)
        accepted = queue.Cycle.LastRunAt
        for i in range(10):
            if i == 4:
                # A user moves the next cycle while the old round is active.
                queue.Cycle.NextRunAtOverride = probe.now
                await queue.commit()
            await probe.step()
            assert probe.cycles(queue) == [first]
            assert len(probe.manager.get_runtime_snapshot().tasks) == 1
            assert len(probe.attempted) == 1
            assert queue.Cycle.LastRunAt == accepted
            if i >= 4:
                assert queue.Cycle.NextRunAtOverride is not None
        created = [
            call
            for call in Publisher.send.call_args_list
            if call.kwargs.get("type") == TASK_CREATED
        ]
        assert len(created) == 1
        if outcome == "cancel":
            await asyncio.wait_for(probe.manager.stop(first.task_info.uid), 4)
            assert first.task_info.status == "cancelled"
        else:
            probe.release.set()
            await asyncio.wait_for(first.accomplish.wait(), 4)
            assert first.task_info.status == (
                "error" if outcome == "failure" else "success"
            )
        await probe.drain()
        probe.release.set()
        # No catch-up burst: the next overdue scan starts exactly one round.
        await probe.clock.timed_start()
        (next_round,) = probe.cycles(queue)
        assert queue.Cycle.LastRunAt == probe.now
        assert queue.Cycle.NextRunAtOverride is None
        assert queue.Cycle.NextRunAt > probe.now
        await probe.clock.timed_start()
        assert len(probe.cycles(queue)) <= 1
        await asyncio.wait_for(next_round.accomplish.wait(), 4)
        await probe.drain()
        assert len(probe.attempted) == 2
    finally:
        probe.release.set()


@pytest.mark.asyncio
async def test_cycle_waiting_for_manual_run_does_not_block_other_triggers(
    isolated_app_paths, scheduler, monkeypatch
):
    probe = CycleProbe(scheduler, monkeypatch)
    first = await probe.add_queue(timed=True)
    other = await probe.add_queue()
    try:
        manual_uid = await probe.manager.start(
            TaskMode.AUTO_PROXY, {0: {"uid": str(first.uid)}}
        )
        await eventually(lambda: len(probe.entered) == 1)
        assert probe.entered == [manual_uid]
        # Both auto cycles can be accepted even though the same script is
        # locked by a manual run. The first cycle is a pending run, too.
        await probe.clock.timed_start()
        await eventually(lambda: len(probe.attempted) == 3)
        assert len(probe.cycles(first)) == len(probe.cycles(other)) == 1
        (first_cycle,) = probe.cycles(first)
        (other_cycle,) = probe.cycles(other)
        # The fixed timed trigger still fires while its own cycle waits.
        scheduled = probe.now + timedelta(minutes=1)
        first.TimeSet.add(TimeSet, payload={"Info": {"Time": scheduled}})
        await first.TimeSet.commit()
        await probe.step()
        assert len(probe.runs(first)) == 3
        assert len(probe.runs(other)) == 1
        await eventually(lambda: len(probe.attempted) == 4)
        assert {run.task_info.info.trigger for run in probe.runs(first)} == {
            TaskTriggerReason.MANUAL,
            TaskTriggerReason.CYCLE,
            TaskTriggerReason.TIMED,
        }
        assert probe.cycles(first) == [first_cycle]
        assert probe.cycles(other) == [other_cycle]
        # An explicit manual start is not swallowed by the cycle policy.
        await probe.manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(first.uid)}})
        await eventually(lambda: len(probe.attempted) == 5)
        assert len(probe.runs(first)) == 4
        assert len(probe.runs(other)) == 1
        probe.release.set()
        await probe.drain()
    finally:
        probe.release.set()


@pytest.mark.asyncio
async def test_cycle_is_counted_before_worker_starts(
    isolated_app_paths, scheduler, monkeypatch
):
    from app.core import timer
    from app.core.ws import Publisher
    from app.core.ws.protocol import TASK_CREATED

    probe = CycleProbe(scheduler, monkeypatch)
    queue = await probe.add_queue()
    created, publish = asyncio.Event(), asyncio.Event()
    original = Publisher.send

    async def delayed_send(**kwargs):
        if kwargs.get("type") == TASK_CREATED and not created.is_set():
            created.set()
            await publish.wait()
        return await original(**kwargs)

    monkeypatch.setattr(Publisher, "send", AsyncMock(side_effect=delayed_send))
    scan = asyncio.create_task(probe.clock.timed_start())
    try:
        await asyncio.wait_for(created.wait(), 4)
        (first,) = probe.cycles(queue)
        assert not probe.attempted
        accepted = queue.Cycle.LastRunAt
        probe.now += timedelta(minutes=1)
        # The admission has registered, although its worker cannot start yet.
        await timer._MainTimer().timed_start()
        assert probe.cycles(queue) == [first]
        assert queue.Cycle.LastRunAt == accepted
        # The timer fast path does not replace the in-transaction check:
        # a direct concurrent admission must still reject this queue.
        from app.core.task_manager import CycleRunPending

        with pytest.raises(CycleRunPending):
            await probe.manager.start(
                TaskMode.AUTO_PROXY,
                {0: {"uid": str(queue.uid)}},
                trigger=TaskTriggerReason.CYCLE,
            )
        assert probe.cycles(queue) == [first]
        assert queue.Cycle.LastRunAt == accepted
        publish.set()
        await asyncio.wait_for(scan, 4)
        await eventually(lambda: len(probe.entered) == 1)
        probe.release.set()
        await probe.drain()
    finally:
        publish.set()
        probe.release.set()
        await asyncio.wait_for(scan, 4)


@pytest.mark.asyncio
async def test_finished_status_does_not_retire_unsettled_cycle(
    isolated_app_paths, scheduler, monkeypatch
):
    from app.core import timer
    from app.core.ws import Publisher
    from app.core.ws.protocol import TASK_COMPLETED

    probe = CycleProbe(scheduler, monkeypatch)
    queue = await probe.add_queue()
    completing, publish = asyncio.Event(), asyncio.Event()
    original = Publisher.send

    async def delayed_send(**kwargs):
        if kwargs.get("type") == TASK_COMPLETED and not completing.is_set():
            completing.set()
            await publish.wait()
        return await original(**kwargs)

    monkeypatch.setattr(Publisher, "send", AsyncMock(side_effect=delayed_send))
    try:
        # Concurrent scans for one slot are already serialized by admission.
        await asyncio.gather(
            probe.clock.timed_start(), timer._MainTimer().timed_start()
        )
        await eventually(lambda: len(probe.entered) == 1)
        (first,) = probe.cycles(queue)
        probe.release.set()
        await asyncio.wait_for(completing.wait(), 4)
        assert first.task_info.status == "success"
        assert not first.accomplish.is_set()
        # The existing lifecycle, rather than a displayed success status, owns
        # the run until finalization and drop finish.
        await probe.step()
        assert probe.cycles(queue) == [first]
        publish.set()
        await probe.drain()
        await probe.clock.timed_start()
        (resumed,) = probe.cycles(queue)
        assert resumed is not first
        await asyncio.wait_for(resumed.accomplish.wait(), 4)
        assert len(probe.entered) == 2
    finally:
        publish.set()
        probe.release.set()


@pytest.mark.asyncio
async def test_overdue_cycle_scans_do_not_create_work_or_emit_updates(
    isolated_app_paths, scheduler, monkeypatch
):
    from loguru import logger

    from app.config import config_manager
    from app.core import timer
    from app.core.ws import Publisher
    from app.models.task import TaskItem

    probe = CycleProbe(scheduler, monkeypatch)
    queue = await probe.add_queue()
    try:
        await probe.clock.timed_start()
        await eventually(lambda: len(probe.entered) == 1)
        await config_manager.flush()
        (first,) = probe.cycles(queue)
        accepted = queue.Cycle.LastRunAt
        pending_since = queue.Cycle.NextRunAt
        activation_calls = []
        queue_commits = []
        ui_commits = []
        save_requests = []
        timer_logs = []
        activate = TaskItem.activate
        commit = QueueConfig.commit
        publish = config_manager._publish_ui_commit
        settled = config_manager._transaction_settled

        async def observe_activate(self, *args, **kwargs):
            activation_calls.append(self)
            return await activate(self, *args, **kwargs)

        async def observe_queue_commit(self, *args, **kwargs):
            queue_commits.append(self)
            return await commit(self, *args, **kwargs)

        def observe_ui_commit(sources):
            ui_commits.append(sources)
            return publish(sources)

        def observe_settled(*, need_save):
            save_requests.append(need_save)
            return settled(need_save=need_save)

        monkeypatch.setattr(TaskItem, "activate", observe_activate)
        monkeypatch.setattr(QueueConfig, "commit", observe_queue_commit)
        monkeypatch.setattr(config_manager, "_publish_ui_commit", observe_ui_commit)
        monkeypatch.setattr(config_manager, "_transaction_settled", observe_settled)
        send_count = Publisher.send.call_count

        sink = logger.add(
            lambda message: timer_logs.append(str(message)),
            level="DEBUG",
            filter=lambda record: record["name"] == timer.__name__,
        )
        try:
            probe.now += timedelta(minutes=1)
            for _ in range(60):
                await probe.clock.timed_start()
                probe.now += timedelta(seconds=1)
            assert probe.cycles(queue) == [first]
            assert queue.Cycle.LastRunAt == accepted
            assert queue.Cycle.NextRunAt == pending_since
            assert not activation_calls
            assert not queue_commits
            assert not ui_commits
            assert not any(save_requests)
            assert Publisher.send.call_count == send_count
            assert not timer_logs
        finally:
            logger.remove(sink)
        probe.release.set()
        await probe.drain()
        await probe.clock.timed_start()
        (resumed,) = probe.cycles(queue)
        assert resumed is not first
        await asyncio.wait_for(resumed.accomplish.wait(), 4)
        assert len(probe.entered) == 2
    finally:
        probe.release.set()


@pytest.mark.asyncio
@pytest.mark.parametrize("power_origin", ["queue", "global"])
async def test_pending_cycle_scan_does_not_hide_last_task_power_completion(
    isolated_app_paths, scheduler, monkeypatch, power_origin
):
    from app import core
    from app.config import config_manager
    from app.core.power import _PowerManager
    from app.core.ws import Publisher
    from app.core.ws.protocol import TASK_COMPLETED
    from app.utils.contracts.power import PowerSignal

    probe = CycleProbe(scheduler, monkeypatch)
    queue = await probe.add_queue()
    controller = core.Power
    # Real countdown and L1 event chain; no operating-system power action or quit.
    forbidden_power = AsyncMock(side_effect=AssertionError("no real power operations"))
    monkeypatch.setattr(_PowerManager, "set_power", forbidden_power)
    if power_origin == "queue":
        queue.Info.AfterAccomplish = PowerSignal.SLEEP
        await queue.commit()
    else:
        assert await controller.set_signal(PowerSignal.SLEEP, overwrite=True, delay=120)
    completing, publish = asyncio.Event(), asyncio.Event()
    original = Publisher.send

    async def delayed_send(**kwargs):
        if kwargs.get("type") == TASK_COMPLETED and not completing.is_set():
            completing.set()
            await publish.wait()
        return await original(**kwargs)

    monkeypatch.setattr(Publisher, "send", AsyncMock(side_effect=delayed_send))
    scan = None
    try:
        await probe.clock.timed_start()
        await eventually(lambda: len(probe.entered) == 1)
        (first,) = probe.cycles(queue)
        probe.release.set()
        # The production finalizer has settled the status, and the pending
        # power signal is set, but the first run is still registered.
        await asyncio.wait_for(completing.wait(), 4)
        assert first.task_info.status == "success"
        assert controller.signal == PowerSignal.SLEEP
        probe.now += timedelta(minutes=1)

        # A real competing configuration transaction can hold the admission
        # gate precisely while the production task-completed message flushes.
        async with config_manager.transaction():
            scan = asyncio.create_task(probe.clock.timed_start())
            await eventually(lambda: scan.done() or probe.manager._creating != 0)
            creating = probe.manager._creating
            publish.set()
            await asyncio.wait_for(first.accomplish.wait(), 4)
            assert not probe.manager._running
            # Before releasing the transaction, observe the actual power
            # subscriber's decision, not merely eventual countdown on a later run.
            countdown_started = controller.power_task is not None
            pending_at_completion = controller.signal
            scan_done_at_completion = scan.done()
        await asyncio.wait_for(scan, 4)
        from app.core.ws.protocol import TASK_CREATED

        created = sum(
            call.kwargs.get("type") == TASK_CREATED for call in original.await_args_list
        )
        assert countdown_started, (
            f"last completion lost: creating={creating}, "
            f"pending={pending_at_completion}, scan_done={scan_done_at_completion}, "
            f"accepted_rounds={created}"
        )
        assert creating == 0
        assert pending_at_completion == PowerSignal.NO_ACTION
        assert created == 1
        assert len(probe.entered) == 1
        assert probe.manager.idle
    finally:
        publish.set()
        probe.release.set()
        if scan is not None:
            await asyncio.wait_for(scan, 4)
        await controller.cancel_power_task()
        forbidden_power.assert_not_awaited()


@pytest.mark.asyncio
async def test_different_due_queue_still_delays_power_until_its_completion(
    isolated_app_paths, scheduler, monkeypatch
):
    from app import core
    from app.config import config_manager
    from app.core.power import _PowerManager
    from app.core.ws import Publisher
    from app.core.ws.protocol import TASK_COMPLETED
    from app.utils.contracts.power import PowerSignal

    probe = CycleProbe(scheduler, monkeypatch)
    queue = await probe.add_queue()
    controller = core.Power
    forbidden_power = AsyncMock(side_effect=AssertionError("no real power operations"))
    monkeypatch.setattr(_PowerManager, "set_power", forbidden_power)
    assert await controller.set_signal(PowerSignal.SLEEP, overwrite=True, delay=120)
    completing, publish = asyncio.Event(), asyncio.Event()
    original = Publisher.send

    async def delayed_send(**kwargs):
        if kwargs.get("type") == TASK_COMPLETED and not completing.is_set():
            completing.set()
            await publish.wait()
        return await original(**kwargs)

    monkeypatch.setattr(Publisher, "send", AsyncMock(side_effect=delayed_send))
    scan = None
    try:
        await probe.clock.timed_start()
        await eventually(lambda: len(probe.entered) == 1)
        (first,) = probe.cycles(queue)
        probe.release.set()
        await asyncio.wait_for(completing.wait(), 4)
        # Only the different queue is due. Its admission must remain genuine
        # work even though the previous task finishes inside the gate window.
        probe.now += timedelta(minutes=1)
        queue.Cycle.NextRunAtOverride = probe.now + timedelta(minutes=5)
        await queue.commit()
        other = await probe.add_queue()
        async with config_manager.transaction():
            scan = asyncio.create_task(probe.clock.timed_start())
            await eventually(lambda: probe.manager._creating == 1)
            publish.set()
            await asyncio.wait_for(first.accomplish.wait(), 4)
            assert not probe.manager.idle
            assert controller.power_task is None
            assert controller.signal == PowerSignal.SLEEP
            probe.release.clear()
        await asyncio.wait_for(scan, 4)
        await eventually(lambda: len(probe.entered) == 2)
        assert not probe.cycles(queue)
        (second,) = probe.cycles(other)
        assert not second.accomplish.is_set()
        assert controller.power_task is None
        probe.release.set()
        await asyncio.wait_for(second.accomplish.wait(), 4)
        assert probe.manager.idle
        assert controller.power_task is not None
        assert controller.signal == PowerSignal.NO_ACTION
    finally:
        publish.set()
        probe.release.set()
        if scan is not None:
            await asyncio.wait_for(scan, 4)
        await controller.cancel_power_task()
        forbidden_power.assert_not_awaited()
