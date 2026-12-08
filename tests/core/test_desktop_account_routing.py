"""混合队列的桌面选择不得阻止受理、预下载或后续账号检查。"""

import asyncio
import os
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from app.config import ConfigCollection, config_manager
from app.core import Config, Plugin
from app.core.background_tasks import BackgroundTaskRegistry
from app.core.desktop_session.lifecycle import _DesktopSessionLifecycle
from app.core.downloads import DownloadManager
from app.core.game_manager import _GameManager
from app.models.config import GlobalConfig, PluginRecord, QueueConfig, QueueItem
from app.models.config.game import GameDeviceEntry, GameEntry
from app.models.config.plugin_script import ScriptEntry, UserEntry
from app.models.schema import DownloadRequest, TaskSelectionNode
from app.plugin.base.game import GameControl
from app.plugin.base.script import ScriptTypeDecl
from app.plugin.calls import CallGate
from app.plugin.types import PluginState
from app.task import prefetch
from app.task.mode_worker import AutoProxyWorker
from app.task.user_expander import UserExpander
from app.utils.common.process.session import (
    DesktopProcessTarget,
    desktop_process_target,
)
from app.utils.contracts.power import PowerSignal
from tests.support.scheduler import scheduler as scheduler


def _session_id():
    target = desktop_process_target.get()
    return target.session_id if target is not None else None


@pytest_asyncio.fixture
async def routing_world(scheduler, monkeypatch, tmp_path):
    manager, scripts, queues, _ = scheduler
    seen = {
        "checks": [],
        "workers": [],
        "operations": [],
        "transfers": [],
        "subscriptions": [],
        "releases": [],
    }

    class Script(ScriptEntry):
        pass

    class Control(GameControl):
        async def refresh(self):
            pass

        async def open(self, device_uid, *, ticket):
            self.check_subscription(device_uid, ticket)
            seen["operations"].append((self.config.info.name, _session_id()))

        close = show = hide = minimize = maximize = open

        async def _on_device_subscribed(self, device_uid, expect):
            seen["subscriptions"].append((self.config.info.name, _session_id()))

        async def _on_device_unsubscribed(self, device_uid):
            seen["releases"].append((self.config.info.name, _session_id()))

    class Worker(AutoProxyWorker):
        async def main_logic(self):
            session = self.expander.game_session
            if session is not None and session.control is not None:
                assert session.device_uid is not None and session.ticket is not None
                await session.control.open(session.device_uid, ticket=session.ticket)
            paths = self.script_info.info.params["prefetch_paths"]
            assert isinstance(paths, dict)
            artifact = Path(str(next(iter(paths.values())))).read_text()
            seen["workers"].append(
                (
                    self.script_info.info.name,
                    self.user_info.name,
                    _session_id(),
                    artifact,
                )
            )
            await self.user_info.set_state(status="完成")

    class Expander(UserExpander):
        def build_worker(self, user, config):
            return Worker(self, user, config)

    async def requirements(config):
        seen["checks"].append((config.info.name, _session_id(), config.is_locked))
        return [DownloadRequest(url=f"https://example.test/{config.uid}")]

    record = PluginRecord.build(
        info={"plugin_name": "routing_probe", "state": PluginState.ENABLED}
    )
    decl = ScriptTypeDecl(
        Script,
        UserEntry,
        Expander,
        prefetch_check=requirements,
        # 旧插件可能拒绝自己的私有配置；分身资格应只由游戏实例决定。
        desktop_session=lambda _: False,
    )
    monkeypatch.setattr(Plugin, "script_types", {record.uid: decl})
    monkeypatch.setattr(Plugin, "list_plugins", lambda: [record])
    monkeypatch.setattr(Plugin, "_calls", {record.uid: CallGate()})
    monkeypatch.setattr(manager, "plugin_expander", Plugin.resolve_script_expander)
    monkeypatch.setattr("app.core.TaskManager", manager)
    scripts.add_type(Script)
    await scripts.commit()

    games = ConfigCollection[GameEntry].build([GameEntry])
    monkeypatch.setattr(Config, "GameConfig", games)
    monkeypatch.setitem(config_manager._collections, "games", games)
    await games.activate()
    monkeypatch.setattr("app.core.GameManager", _GameManager())
    game_ids = {}
    for name, kind, concurrent in (
        ("emulator", "emulator", True),
        ("pc", "client", False),
    ):
        gid = games.add(
            GameEntry,
            payload={
                "info": {"name": name, "type": kind, "concurrent_execution": concurrent}
            },
        )
        await games.commit()
        did = games[gid].devices.add(GameDeviceEntry)
        await games[gid].devices.commit()
        _GameManager.create_control(config=games[gid], control_class=Control)
        game_ids[name] = (gid, did)

    setting = GlobalConfig.build()
    await setting.activate()
    monkeypatch.setattr(Config, "setting", setting)
    service = _DesktopSessionLifecycle()
    monkeypatch.setattr(
        service,
        "_connected_target",
        lambda: DesktopProcessTarget(7, tmp_path, tmp_path),
    )

    downloads = DownloadManager()
    background = BackgroundTaskRegistry()

    async def transfer(request, path, progress):
        seen["transfers"].append((request.url, _session_id()))
        path.write_text(request.url)

    downloads.initialize(
        directory=tmp_path / "cache",
        max_running=2,
        attempts=1,
        retry_delay=0,
        background=background,
        transfer=transfer,
    )
    monkeypatch.setattr(prefetch, "Downloads", downloads)

    async def add_script(name, game_name, *, account_games=None):
        binding = {}
        if game_name is not None:
            gid, did = game_ids[game_name]
            binding = {"game_id": str(gid), "device_id": str(did)}
        sid = scripts.add(Script, payload={"info": {"name": name}, "game": binding})
        await scripts.commit()
        for index, account_game in enumerate(account_games or [None]):
            account_binding = {}
            if account_game is not None:
                gid, did = game_ids[account_game]
                account_binding = {"game_id": str(gid), "device_id": str(did)}
            scripts[sid].users.add(
                UserEntry,
                payload={"info": {"name": f"account-{index}"}, "game": account_binding},
            )
        await scripts[sid].users.commit()
        return sid

    async def add_queue(sids, *, mode="desktop", power=PowerSignal.NO_ACTION):
        qid = queues.add(
            QueueConfig,
            payload={"Info": {"ExecutionSession": mode, "AfterAccomplish": power}},
        )
        await queues.commit()
        for sid in sids:
            queues[qid].QueueItem.add(
                QueueItem, payload={"Info": {"ScriptId": str(sid)}}
            )
        await queues[qid].QueueItem.commit()
        return qid

    async def run_queue(qid):
        uid = await service.start_configured_task(TaskSelectionNode(uid=str(qid)))
        run = manager.task_handler[uid]
        await asyncio.wait_for(run.accomplish.wait(), 5)
        return run

    try:
        yield {
            "manager": manager,
            "scripts": scripts,
            "games": games,
            "setting": setting,
            "service": service,
            "seen": seen,
            "downloads": downloads,
            "add_script": add_script,
            "add_queue": add_queue,
            "run_queue": run_queue,
            "expander": Expander,
            "worker": Worker,
            "game_ids": game_ids,
        }
    finally:
        for run in list(manager.task_handler.values()):
            await run.stop()
        await downloads.shutdown_all()
        assert await background.shutdown(timeout=3)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["desktop", "follow", "main"])
@pytest.mark.parametrize("order", [("emulator", "pc"), ("pc", "emulator")])
async def test_mixed_queue_routes_accounts_and_consumes_both_prefetches(
    routing_world, mode, order
):
    """真实混合队列须先提交两项预下载，且回主桌面的项不得阻止 PC 账号进入分身。"""
    world = routing_world
    sids = [await world["add_script"](name, name) for name in order]
    world["setting"].DesktopSession.Targets = [str(sid) for sid in sids]
    await world["setting"].commit()
    qid = await world["add_queue"](sids, mode=mode)
    run = await world["run_queue"](qid)
    seen = world["seen"]

    assert run.task_info.status == "success", run.task_info.current.log
    expected = [
        (name, 7 if name == "pc" and mode != "main" else None) for name in order
    ]
    assert [(name, target) for name, _, target, _ in seen["workers"]] == expected
    assert seen["operations"] == expected
    assert seen["subscriptions"] == expected
    assert seen["releases"] == expected
    assert [artifact for _, _, _, artifact in seen["workers"]] == [
        f"https://example.test/{sid}" for sid in sids
    ]
    assert seen["checks"][:2] == [(name, None, False) for name in order]
    assert all(target is None for _, target, _ in seen["checks"])
    assert {url for url, _ in seen["transfers"]} == {
        f"https://example.test/{sid}" for sid in sids
    }
    assert all(target is None for _, target in seen["transfers"])
    assert not any(world["scripts"][sid].is_locked for sid in sids)
    assert not any(game.is_locked for game in world["games"].values())
    assert not world["downloads"].list(owner=f"task:{run.task_info.uid}")
    assert desktop_process_target.get() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("as_queue", [True, False])
async def test_settings_launch_account_selection_is_temporary(routing_world, as_queue):
    from uuid import UUID

    world = routing_world
    sid = await world["add_script"]("selected", "pc", account_games=[None, "emulator"])
    uid = await world["add_queue"]([sid]) if as_queue else sid
    entry = next(iter(Config.QueueConfig[uid].QueueItem.keys())) if as_queue else sid
    user = list(world["scripts"][sid].users.keys())[1]
    for scopes in ({uid: {entry: [user]}}, None):
        results = await world["service"].dispatch_queues(
            [uid],
            preview_only=False,
            main_session_queue_ids=set(),
            account_scopes=scopes,
        )
        run = world["manager"].task_handler[UUID(results[0]["taskId"])]
        await asyncio.wait_for(run.accomplish.wait(), 5)
    assert [(user, target) for _, user, target, _ in world["seen"]["workers"]] == [
        ("account-1", None),
        ("account-0", 7),
        ("account-1", None),
    ]


@pytest.mark.asyncio
async def test_account_override_routes_actual_game_and_restores_next_account(
    routing_world,
):
    world = routing_world
    sid = await world["add_script"](
        "shared", "pc", account_games=[None, "emulator", None]
    )
    qid = await world["add_queue"]([sid])
    run = await world["run_queue"](qid)
    assert run.task_info.status == "success", run.task_info.current.log
    assert [
        (account, target) for _, account, target, _ in world["seen"]["workers"]
    ] == [
        ("account-0", 7),
        ("account-1", None),
        ("account-2", 7),
    ]
    assert world["seen"]["operations"] == [("pc", 7), ("emulator", None), ("pc", 7)]
    assert world["seen"]["releases"] == [("pc", 7), ("emulator", None), ("pc", 7)]
    assert desktop_process_target.get() is None


@pytest.mark.asyncio
async def test_missing_binding_falls_back_and_still_runs_worker_checker(
    routing_world, monkeypatch
):
    world = routing_world
    sid = await world["add_script"]("unbound", None)
    checked = []

    async def check(expander):
        checked.append(_session_id())
        return "后续检查器拒绝运行"

    monkeypatch.setattr(world["expander"], "check", check)
    qid = await world["add_queue"]([sid])
    run = await world["run_queue"](qid)
    assert run.task_info.status == "error"
    assert checked == [None]
    assert "后续检查器拒绝运行" in run.task_info.script_list[0].log
    assert not world["seen"]["workers"]
    assert len(world["seen"]["transfers"]) == 1


@pytest.mark.asyncio
async def test_follow_without_selected_script_does_not_require_desktop(
    routing_world, monkeypatch
):
    world = routing_world
    sid = await world["add_script"]("pc", "pc")
    qid = await world["add_queue"]([sid], mode="follow")

    def unexpected_connection():
        pytest.fail("未设置分身的专项不应要求连接分身")

    monkeypatch.setattr(world["service"], "_connected_target", unexpected_connection)
    run = await world["run_queue"](qid)
    assert run.task_info.status == "success"
    assert [target for _, _, target, _ in world["seen"]["workers"]] == [None]


@pytest.mark.asyncio
async def test_follow_with_power_forces_main_and_preserves_power_request(
    routing_world, monkeypatch
):
    world = routing_world
    sid = await world["add_script"]("pc", "pc")
    world["setting"].DesktopSession.Targets = [str(sid)]
    await world["setting"].commit()
    qid = await world["add_queue"]([sid], mode="follow", power=PowerSignal.SLEEP)

    def unexpected_connection():
        pytest.fail("带完成后操作的跟随队列应全部走主桌面")

    monkeypatch.setattr(world["service"], "_connected_target", unexpected_connection)
    signal = AsyncMock()
    monkeypatch.setattr("app.core.Power.set_signal", signal)
    run = await world["run_queue"](qid)
    assert run.task_info.status == "success"
    assert run.task_info.execution.after_accomplish == PowerSignal.SLEEP
    assert [target for _, _, target, _ in world["seen"]["workers"]] == [None]
    signal.assert_awaited_once_with(PowerSignal.SLEEP, overwrite=False, delay=60)


@pytest.mark.asyncio
async def test_explicit_desktop_keeps_power_action_rejection(routing_world):
    from app.core.task_manager import UnsupportedDesktopTask

    world = routing_world
    sid = await world["add_script"]("pc", "pc")
    qid = await world["add_queue"]([sid], power=PowerSignal.SLEEP)
    with pytest.raises(UnsupportedDesktopTask):
        await world["run_queue"](qid)
    assert not world["manager"].task_info
    assert not world["seen"]["transfers"]


@pytest.mark.asyncio
async def test_follow_only_routes_selected_script_to_desktop(routing_world):
    world = routing_world
    sids = [await world["add_script"](name, "pc") for name in ("selected", "main")]
    world["setting"].DesktopSession.Targets = [str(sids[0])]
    await world["setting"].commit()
    qid = await world["add_queue"](sids, mode="follow")
    run = await world["run_queue"](qid)
    assert run.task_info.status == "success"
    assert [(name, target) for name, _, target, _ in world["seen"]["workers"]] == [
        ("selected", 7),
        ("main", None),
    ]


@pytest.mark.asyncio
async def test_concurrency_flag_controls_routing_independently_of_game_kind(
    routing_world,
):
    world = routing_world
    for name, concurrent in (("emulator", False), ("pc", True)):
        gid, _ = world["game_ids"][name]
        world["games"][gid].info.concurrent_execution = concurrent
        await world["games"][gid].commit()
    sids = [await world["add_script"](name, name) for name in ("emulator", "pc")]
    qid = await world["add_queue"](sids)
    run = await world["run_queue"](qid)
    assert run.task_info.status == "success"
    assert world["seen"]["operations"] == [("emulator", 7), ("pc", None)]


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [AttributeError, RuntimeError])
async def test_unreadable_concurrency_field_reports_main_fallback(
    routing_world, monkeypatch, error
):
    from app.core.desktop_session.lifecycle import task_unavailable_reason

    world = routing_world
    sid = await world["add_script"]("pc", "pc")
    gid, _ = world["game_ids"]["pc"]
    info = world["games"][gid].info
    original = type(info).__getattribute__

    def unreadable(group, name):
        if group is info and name == "concurrent_execution":
            raise error("无法读取游戏实例并发字段")
        return original(group, name)

    with monkeypatch.context() as patcher:
        patcher.setattr(type(info), "__getattribute__", unreadable)
        assert task_unavailable_reason(world["scripts"][sid]) == "unsupported_config"
        checked = []

        async def check(expander):
            checked.append(_session_id())

        patcher.setattr(world["expander"], "check", check)
        qid = await world["add_queue"]([sid])
        run = await world["run_queue"](qid)
        assert run.task_info.status == "success", run.task_info.current.log
        assert checked == [None]
        assert world["seen"]["operations"] == [("pc", None)]
        assert not world["games"][gid].is_locked
    assert task_unavailable_reason(world["scripts"][sid]) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["configured", "card"])
@pytest.mark.parametrize("with_later_desktop", [False, True])
async def test_stopping_desktop_keeps_main_work_and_redirects_remaining_accounts(
    routing_world, monkeypatch, entry, with_later_desktop
):
    world = routing_world
    sids = [await world["add_script"]("emulator", "emulator")]
    if with_later_desktop:
        sids.append(await world["add_script"]("pc", "pc"))
    qid = await world["add_queue"](sids)
    entered, resume = asyncio.Event(), asyncio.Event()
    original = world["worker"].main_logic

    async def block_first(worker):
        if worker.script_info.info.name == "emulator":
            entered.set()
            await resume.wait()
        await original(worker)

    monkeypatch.setattr(world["worker"], "main_logic", block_first)
    service = world["service"]
    if entry == "configured":
        uid = await service.start_configured_task(TaskSelectionNode(uid=str(qid)))
    else:
        results = await service.dispatch_queues(
            [qid], preview_only=False, main_session_queue_ids=set()
        )
        from uuid import UUID

        uid = UUID(results[0]["taskId"])
    run = world["manager"].task_handler[uid]
    await asyncio.wait_for(entered.wait(), 3)
    idle, _, pending = await service.execution_state()
    assert idle
    assert pending is with_later_desktop
    assert await service.stop_tasks()
    assert (await service.execution_state())[2] is False
    assert run.running and run.task_info.status == "running"
    resume.set()
    await asyncio.wait_for(run.accomplish.wait(), 3)
    assert run.task_info.status == "success", run.task_info.current.log
    assert world["seen"]["operations"] == [
        ("emulator", None),
        *([("pc", None)] if with_later_desktop else []),
    ]
    assert all(target is None for _, target in world["seen"]["releases"])


@pytest.mark.asyncio
@pytest.mark.parametrize("disconnect", [False, True])
async def test_desktop_detach_during_main_override_restores_main_context(
    routing_world, monkeypatch, disconnect
):
    world = routing_world
    sid = await world["add_script"](
        "mixed", "pc", account_games=[None, "emulator", None]
    )
    qid = await world["add_queue"]([sid])
    entered, resume = asyncio.Event(), asyncio.Event()
    original = world["worker"].main_logic
    finishes = []

    async def block_middle(worker):
        if worker.user_info.name == "account-1":
            entered.set()
            await resume.wait()
        await original(worker)

    async def finish(expander):
        finishes.append(_session_id())

    monkeypatch.setattr(world["worker"], "main_logic", block_middle)
    monkeypatch.setattr(world["expander"], "finish", finish)
    service = world["service"]
    service.scope_state = (7, False)
    uid = await service.start_configured_task(TaskSelectionNode(uid=str(qid)))
    run = world["manager"].task_handler[uid]
    await asyncio.wait_for(entered.wait(), 3)
    assert (await service.execution_state())[0] is True
    if disconnect:
        service.set_process_scope(session_id=None, connecting=False)
    else:
        assert await service.stop_tasks()
    resume.set()
    await asyncio.wait_for(run.accomplish.wait(), 3)
    assert run.task_info.status == "success", run.task_info.current.log
    assert world["seen"]["operations"] == [("pc", 7), ("emulator", None), ("pc", None)]
    assert world["seen"]["releases"] == [("pc", 7), ("emulator", None), ("pc", None)]
    assert finishes == [None]


@pytest.mark.skipif(os.name != "nt", reason="分身注销使用 Windows WTS")
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("outcome", "native_id", "state", "expected"),
    [
        ("reserved", 7, 0, None),
        ("released", 7, 0, 7),
        ("expired", 7, 0, 7),
        ("released", None, 0, None),
        ("expired", None, 0, None),
        ("released", 8, 0, None),
        ("expired", 7, 4, None),
        ("released", 7, None, None),
    ],
)
async def test_close_reservation_redirects_main_account_without_cancellation(
    routing_world, monkeypatch, outcome, native_id, state, expected
):
    from uuid import uuid4

    from app.core.desktop_session import lifecycle
    from app.utils.windows.desktop_session import inventory, native

    world = routing_world
    sid = await world["add_script"]("mixed", "pc", account_games=["emulator", None])
    qid = await world["add_queue"]([sid])
    entered, resume = asyncio.Event(), asyncio.Event()
    original = world["worker"].main_logic

    async def block_first(worker):
        if worker.user_info.name == "account-0":
            entered.set()
            await resume.wait()
        await original(worker)

    monkeypatch.setattr(world["worker"], "main_logic", block_first)
    current_id, current_state = 7, 0

    def query_state(_):
        if current_state is None:
            raise OSError("WTS query failed")
        return current_state

    monkeypatch.setattr(native, "child_session", lambda: current_id)
    monkeypatch.setattr(inventory, "has_unmanaged_processes", lambda _: False)
    service = world["service"]
    monkeypatch.delattr(service, "_connected_target")
    monkeypatch.setattr(native, "session_state", query_state)
    service.scope_state = (7, False)
    uid = await service.start_configured_task(TaskSelectionNode(uid=str(qid)))
    run = world["manager"].task_handler[uid]
    await asyncio.wait_for(entered.wait(), 3)
    assert await service.close_status(7, "inspect") == (False, False, False)
    # 暂时回主桌面时仍等待后续分身账号，自动关闭不能抢先注销。
    assert await service.close_status(7, "idle", attempt_id=uuid4()) == (
        False,
        False,
        False,
    )
    attempt = uuid4()
    assert await service.close_status(7, "confirmed", attempt_id=attempt) == (
        False,
        None,
        True,
    )
    assert await service.stop_tasks()
    # 模拟原生关闭完成、process-scope 更新丢失；后端仍记录会话 7。
    current_id, current_state = native_id, state
    if outcome == "expired":
        later = lifecycle.monotonic() + lifecycle._CLOSE_RESERVATION_SECONDS + 1
        monkeypatch.setattr(lifecycle, "monotonic", lambda: later)
    if outcome == "released":
        await service.close_status(7, "release", attempt_id=attempt)
    resume.set()
    await asyncio.wait_for(run.accomplish.wait(), 3)
    assert run.task_info.status == "success", run.task_info.current.log
    assert world["seen"]["operations"] == [
        ("emulator", None),
        ("pc", expected),
    ]


@pytest.mark.asyncio
async def test_stopping_desktop_still_cancels_active_desktop_account(
    routing_world, monkeypatch
):
    world = routing_world
    sid = await world["add_script"]("pc", "pc")
    qid = await world["add_queue"]([sid])
    entered = asyncio.Event()
    finished = []

    async def block(worker):
        entered.set()
        await asyncio.Event().wait()

    async def finish(worker):
        finished.append(_session_id())

    monkeypatch.setattr(world["worker"], "main_logic", block)
    monkeypatch.setattr(world["worker"], "finish", finish)
    service = world["service"]
    uid = await service.start_configured_task(TaskSelectionNode(uid=str(qid)))
    run = world["manager"].task_handler[uid]
    await asyncio.wait_for(entered.wait(), 3)
    assert (await service.execution_state())[0] is False
    assert await service.stop_tasks()
    assert run.task_info.status == "cancelled"
    assert finished == [7]
    assert world["seen"]["releases"] == [("pc", 7)]
    assert not world["scripts"][sid].is_locked


@pytest.mark.asyncio
async def test_cancelled_desktop_account_finishes_in_original_scope_and_releases_locks(
    routing_world, monkeypatch
):
    world = routing_world
    sid = await world["add_script"]("pc", "pc")
    qid = await world["add_queue"]([sid])
    entered = asyncio.Event()
    finished = []

    async def block(worker):
        entered.set()
        await asyncio.Event().wait()

    async def finish(worker):
        finished.append(_session_id())

    monkeypatch.setattr(world["worker"], "main_logic", block)
    monkeypatch.setattr(world["worker"], "finish", finish)
    uid = await world["service"].start_configured_task(TaskSelectionNode(uid=str(qid)))
    run = world["manager"].task_handler[uid]
    await asyncio.wait_for(entered.wait(), 3)
    await asyncio.wait_for(world["manager"].stop(uid), 3)

    assert run.task_info.status == "cancelled"
    assert finished == [7]
    assert world["seen"]["releases"] == [("pc", 7)]
    assert not world["scripts"][sid].is_locked
    assert not any(game.is_locked for game in world["games"].values())
    assert not world["downloads"].list(owner=f"task:{run.task_info.uid}")
    assert desktop_process_target.get() is None


@pytest.mark.asyncio
async def test_legacy_accounts_share_routing_and_main_desktop_prefetch(routing_world):
    from app.core.notify.lifecycle import NotificationTaskBase
    from app.models.config import GeneralConfig, GeneralUserConfig
    from app.task.general.registration import build_config_handler
    from app.task.legacy import TaskExecuteBase
    from tests.support.scheduler import Builtin

    world = routing_world
    scripts = world["scripts"]
    gid, did = world["game_ids"]["pc"]
    sid = scripts.add(
        GeneralConfig,
        payload={
            "Game": {"Enabled": True, "Type": "Client"},
            "game": {"game_id": str(gid), "device_id": str(did)},
        },
    )
    await scripts.commit()
    for index, game_name in enumerate((None, "emulator", None)):
        binding = {}
        if game_name is not None:
            gid, did = world["game_ids"][game_name]
            binding = {"game_id": str(gid), "device_id": str(did)}
        scripts[sid].UserData.add(
            GeneralUserConfig,
            payload={"Info": {"Name": str(index), "Status": True}, "game": binding},
        )
    await scripts[sid].UserData.commit()
    final_targets = []

    class Account(TaskExecuteBase):
        def __init__(self, user):
            super().__init__()
            self.user = user

        async def main_task(self):
            await self.user.set_state(status="完成")

        async def final_task(self):
            final_targets.append(_session_id())

        async def on_crash(self, exc):
            raise exc

    class Manager(Builtin, NotificationTaskBase):
        @staticmethod
        async def check_prefetch(config):
            assert _session_id() is None
            return [DownloadRequest(url=f"https://example.test/{config.uid}")]

        async def main_task(self):
            ticket = await self.lock_script_config(scripts[sid])
            try:
                paths = self.script_info.info.params["prefetch_paths"]
                assert Path(next(iter(paths.values()))).read_text().endswith(str(sid))
                for index, user in enumerate(self.script_info.user_list):
                    await self.script_info.set_current_index(index)
                    await self.spawn(Account(user))
                await self.script_info.set_state(status="完成")
            finally:
                await scripts[sid].unlock(ticket)

    with pytest.MonkeyPatch.context() as patcher:
        patcher.setitem(
            Config._script_config_handlers, GeneralConfig, build_config_handler()
        )
        patcher.setattr(world["manager"], "manager_factories", {GeneralConfig: Manager})
        qid = await world["add_queue"]([sid])
        run = await world["run_queue"](qid)
    assert run.task_info.status == "success", run.task_info.current.log
    assert final_targets == [7, None, 7]
    assert world["seen"]["subscriptions"] == [("pc", 7), ("emulator", None), ("pc", 7)]
    assert world["seen"]["releases"] == [("pc", 7), ("emulator", None), ("pc", 7)]
    assert not scripts[sid].is_locked
    assert desktop_process_target.get() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("card", [False, True])
async def test_disconnect_during_admission_invalidates_original_session(
    routing_world, monkeypatch, card
):
    from app.core import Publisher
    from app.core.ws import protocol

    world = routing_world
    sid = await world["add_script"]("client", "pc")
    qid = await world["add_queue"]([sid])
    service = world["service"]
    service.set_process_scope(session_id=7, connecting=False)
    send = Publisher.send
    entered, resume = asyncio.Event(), asyncio.Event()

    async def wait_at_creation(**kwargs):
        if kwargs["type"] == protocol.TASK_CREATED:
            entered.set()
            await resume.wait()
        return await send(**kwargs)

    monkeypatch.setattr(Publisher, "send", wait_at_creation)
    admission = asyncio.create_task(
        service.dispatch_queues([qid], preview_only=False, main_session_queue_ids=set())
        if card
        else service.start_configured_task(TaskSelectionNode(uid=str(qid)))
    )
    await asyncio.wait_for(entered.wait(), 3)
    service.set_process_scope(session_id=None, connecting=False)
    service.set_process_scope(session_id=7, connecting=False)
    resume.set()
    await admission
    run = next(iter(world["manager"].task_handler.values()))
    await asyncio.wait_for(run.accomplish.wait(), 3)
    assert world["seen"]["operations"] == [("pc", None)]
    assert service.admitted == 0
