"""封口、任务收尾和旧安装协议的进程内并发契约。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from loguru import logger

from app import core
from app.api import config_triggers, dispatch, plugin
from app.api import core as core_api
from app.api.community import accounts
from app.api.scripts import operations
from app.config import config_manager
from app.config.core.manager import ConfigManager
from app.core import ChangeGate, Publisher, change_drain, timer
from app.core.background_tasks import BackgroundTaskRegistry
from app.core.change_drain import ChangeConflict, TaskAdmissionClosed
from app.core.desktop_session import lifecycle as desktop_lifecycle
from app.core.desktop_session.lifecycle import DesktopSessionLifecycle
from app.core.notify.commands import execute_notification_command
from app.core.ws import protocol
from app.models.config import QueueConfig
from app.models.config.tools import GameSignAccountGroup, ToolsConfig
from app.models.task import TaskItem, TaskMode
from app.plugin.errors import PluginBusyError
from app.tools.common.community import sign as community_provider
from app.utils.contracts.power import PowerSignal
from tests.config_support import activate_config
from tests.core.test_config_triggers import CommandConfig
from tests.support.scheduler import scheduler as scheduler


@pytest.fixture(autouse=True)
def isolated_gate(monkeypatch):
    from app.utils.common import security

    monkeypatch.delenv("AUTO_MAS_BACKEND_REPO", raising=False)
    monkeypatch.setenv("AUTO_MAS_DEVELOPER_AUTOMATION", "1")
    monkeypatch.setattr(ChangeGate, "_active", None)
    monkeypatch.setattr(ChangeGate, "_stop_error", None, raising=False)
    monkeypatch.setattr(ChangeGate, "_stop_task", None, raising=False)
    monkeypatch.setattr(change_drain.config_manager, "_change_pending", False)
    monkeypatch.setattr(security, "dpapi_encrypt", lambda value: value.encode().hex())
    monkeypatch.setattr(
        security, "dpapi_decrypt", lambda value: bytes.fromhex(value).decode()
    )
    monkeypatch.setattr(security, "looks_like_dpapi_blob", lambda _: False)


@pytest.fixture
def change_client(monkeypatch):
    token = "test-desktop-control-token"
    monkeypatch.setattr(desktop_lifecycle, "_control_token", token)

    def connect(app, peer="127.0.0.1"):
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=(peer, 41000)),
            base_url="http://127.0.0.1:36164",
            headers={desktop_lifecycle.CONTROL_HEADER: token},
        )

    return connect


def selection(sid):
    return {0: {"uid": "-", "children": {0: {"uid": str(sid)}}}}


async def completed(manager, sid):
    uid = await manager.start(TaskMode.AUTO_PROXY, selection(sid))
    run = manager.task_handler[uid]
    await asyncio.wait_for(run.accomplish.wait(), 4)
    assert run.task_info.status == "success"
    return uid


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["wait", "stop"])
async def test_change_drains_startup_community_sign(scheduler, monkeypatch, policy):
    manager, _, _, _ = scheduler
    monkeypatch.setattr(core, "TaskManager", manager)
    clock = timer._MainTimer()
    monkeypatch.setattr(core, "MainTimer", clock)
    monkeypatch.setattr(
        core.Config,
        "ToolsConfig",
        SimpleNamespace(GameSign=SimpleNamespace(Enabled=True, RunOnStartup=True)),
    )
    entered, release = asyncio.Event(), asyncio.Event()

    async def sign(*, source):
        assert source == "startup"
        entered.set()
        await release.wait()

    monkeypatch.setattr(clock, "try_community_for_task", sign)
    clock.schedule_community_for_startup()
    task = clock.community_sign_task
    assert task is not None
    try:
        await asyncio.wait_for(entered.wait(), 2)
        ChangeGate.begin("update", policy)
        assert ChangeGate.snapshot()["activeCommunitySignCount"] == 1
        assert not ChangeGate.is_drained
        if policy == "stop":
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(asyncio.shield(task), 2)
            await manager.begin_stop_all()
        else:
            assert not task.cancelling()
            release.set()
            await task
        assert ChangeGate.snapshot()["activeCommunitySignCount"] == 0
        assert ChangeGate.is_drained
        clock.schedule_community_for_startup()
        assert clock.community_sign_task is None
    finally:
        await clock.stop()


@pytest.mark.asyncio
async def test_manual_community_sign_is_sealed_and_drains_through_save(monkeypatch):
    signing, saving = asyncio.Event(), asyncio.Event()
    finish_sign, finish_save = asyncio.Event(), asyncio.Event()

    async def sign(*, force):
        assert force
        signing.set()
        await finish_sign.wait()
        return []

    async def save(results, *, replace):
        assert results == {} and replace
        saving.set()
        await finish_save.wait()

    run_sign = AsyncMock(side_effect=sign)
    monkeypatch.setattr(core.Community, "run_community_sign_in", run_sign)
    monkeypatch.setattr(core.Config, "update_community_results", save)

    class ToolsConfig(SimpleNamespace):
        @staticmethod
        def model_validate(data):
            return data

    tools = ToolsConfig(GameSign_Accounts={}, update=AsyncMock())
    monkeypatch.setattr(core.Config, "ToolsConfig", tools)
    app = FastAPI()
    app.include_router(accounts.router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        request = asyncio.create_task(client.post("/api/tools/sign"))
        try:
            await asyncio.wait_for(signing.wait(), 2)
            busy = (await client.post("/api/tools/sign")).json()
            assert (busy["code"], busy["status"]) == (409, "error")
            assert "签到正在执行" in busy["message"]
            assert ChangeGate.begin("precheck", "wait", require_idle=True) is False
            ChangeGate.begin("update", "wait")
            assert not ChangeGate.is_drained
            denied = await client.post("/api/tools/sign")
            assert denied.status_code == 200
            assert denied.json()["code"] == 409
            assert denied.json()["status"] == "error"
            assert "暂不接受" in denied.json()["message"]
            run_sign.assert_awaited_once()
            finish_sign.set()
            await asyncio.wait_for(saving.wait(), 2)
            assert ChangeGate.snapshot()["activeCommunitySignCount"] == 1
            assert not ChangeGate.is_drained
        finally:
            finish_sign.set()
            finish_save.set()
            result = await request
        assert result.status_code == result.json()["code"] == 200
        assert ChangeGate.snapshot()["activeCommunitySignCount"] == 0
        assert ChangeGate.is_drained


@pytest.mark.asyncio
async def test_manual_community_sign_stop_cancels_network_and_preserves_save(
    scheduler, monkeypatch
):
    manager, _, _, _ = scheduler
    monkeypatch.setattr(core, "TaskManager", manager)
    signing, saving = asyncio.Event(), asyncio.Event()
    finish_sign, finish_save = asyncio.Event(), asyncio.Event()
    save_called = False

    async def slow_sign(*, force):
        assert force
        signing.set()
        await finish_sign.wait()
        return []

    async def slow_save(results, *, replace):
        nonlocal save_called
        save_called = True
        saving.set()
        await finish_save.wait()

    monkeypatch.setattr(
        core.Community, "run_community_sign_in", AsyncMock(side_effect=slow_sign)
    )
    monkeypatch.setattr(core.Config, "update_community_results", slow_save)

    class ToolsConfig(SimpleNamespace):
        @staticmethod
        def model_validate(data):
            return data

    monkeypatch.setattr(
        core.Config,
        "ToolsConfig",
        ToolsConfig(GameSign_Accounts={}, update=AsyncMock()),
    )
    app = FastAPI()
    app.include_router(accounts.router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        # 1. 等上游回复期间选 stop：立刻取消手动签到并排空，不进入落盘
        first = asyncio.create_task(client.post("/api/tools/sign"))
        await asyncio.wait_for(signing.wait(), 2)
        ChangeGate.begin("update-stop", "stop")
        first_res = await asyncio.wait_for(first, 2)
        await manager.begin_stop_all()
        assert first_res.status_code == 200
        assert first_res.json()["code"] == 200
        assert first_res.json()["status"] == "cancelled"
        assert "已取消" in first_res.json()["message"]
        assert not save_called
        assert ChangeGate.snapshot()["activeCommunitySignCount"] == 0
        assert ChangeGate.is_drained

        # 2. 取消封口后，进入落盘保存阶段再选 stop：不硬切落盘，等保存完成才排空
        ChangeGate.abort("update-stop")
        signing.clear()
        finish_sign.set()
        second = asyncio.create_task(client.post("/api/tools/sign"))
        try:
            await asyncio.wait_for(saving.wait(), 2)
            ChangeGate.begin("update-saving", "stop")
            await manager.begin_stop_all()
            assert ChangeGate.snapshot()["activeCommunitySignCount"] == 1
            assert not ChangeGate.is_drained
            finish_save.set()
            second_res = await asyncio.wait_for(second, 2)
        finally:
            finish_save.set()
        assert second_res.status_code == second_res.json()["code"] == 200
        assert save_called
        assert ChangeGate.snapshot()["activeCommunitySignCount"] == 0
        assert ChangeGate.is_drained


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["manual", "startup"])
@pytest.mark.parametrize("phase", ["write_through", "retry", "superseded"])
async def test_stop_drains_rotated_community_credential(
    scheduler, monkeypatch, tmp_path, source, phase
):
    manager, _, _, _ = scheduler
    monkeypatch.setattr(core, "TaskManager", manager)
    clock = timer._MainTimer()
    monkeypatch.setattr(core, "MainTimer", clock)
    tools = await activate_config(
        ToolsConfig(GameSign={"Enabled": True, "RunOnStartup": True}),
        tmp_path / "tools.yaml",
    )
    collection = await activate_config(
        tools.GameSign_Accounts, tmp_path / "accounts.yaml"
    )
    uid = collection.add(
        GameSignAccountGroup, payload={"GameSignAccount": {"SklandToken": "old"}}
    )
    await tools.GameSign_Accounts.commit()
    await config_manager.flush()
    account = tools.GameSign_Accounts[uid]
    monkeypatch.setattr(core.Config, "ToolsConfig", tools)
    monkeypatch.setattr(community_provider, "check_community_system_time", AsyncMock())

    writing, release, network = asyncio.Event(), asyncio.Event(), asyncio.Event()
    update = GameSignAccountGroup.update
    fail_first = phase != "write_through"

    async def write(self, other, **kwargs):
        nonlocal fail_first
        if other.GameSignAccount.SklandToken == "new":
            if fail_first:
                fail_first = False
                raise OSError("temporary save failure")
            writing.set()
            await release.wait()
        await update(self, other, **kwargs)

    async def sign(provider, token, *, on_credential_update, **kwargs):
        assert token == "old"
        try:
            await on_credential_update(provider.token_field, "new")
        except RuntimeError:
            network.set()
        await asyncio.Future()

    async def manual():
        async with ChangeGate.manual_community_sign() as scope:
            await scope.run_cancellable(
                core.Community.run_community_sign_in(force=True)
            )

    monkeypatch.setattr(GameSignAccountGroup, "update", write)
    monkeypatch.setattr(community_provider, "run_community_provider", sign)
    if source == "manual":
        signing = asyncio.create_task(manual())
    else:
        clock.schedule_community_for_startup()
        signing = clock.community_sign_task
        assert signing is not None

    try:
        async with asyncio.timeout(5):
            await (writing if phase == "write_through" else network).wait()
            if phase == "superseded":
                await update(
                    account,
                    GameSignAccountGroup(GameSignAccount={"SklandToken": "newer"}),
                    check_visibility=False,
                )
                await config_manager.flush()
            ChangeGate.begin("update", "stop")
            await manager.begin_stop_all()
            if phase != "superseded":
                await writing.wait()
                assert ChangeGate.snapshot()["activeCommunitySignCount"] == 1
                assert not ChangeGate.is_drained and not signing.done()
                release.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.shield(signing)
            assert account.GameSignAccount.SklandToken == (
                "newer" if phase == "superseded" else "new"
            )
            assert config_manager.is_persisted(collection)
            assert ChangeGate.is_drained
    finally:
        release.set()
        if not signing.done():
            signing.cancel()
        await asyncio.gather(signing, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("failed_root", ["tools.yaml", "accounts.yaml"])
async def test_credential_save_reports_only_its_own_root(
    monkeypatch, tmp_path, failed_root
):
    from app.utils import io

    tools = await activate_config(ToolsConfig(), tmp_path / "tools.yaml")
    collection = await activate_config(
        tools.GameSign_Accounts, tmp_path / "accounts.yaml"
    )
    uid = collection.add(
        GameSignAccountGroup, payload={"GameSignAccount": {"SklandToken": "old"}}
    )
    await collection.commit()
    await config_manager.flush()
    monkeypatch.setattr(core.Config, "ToolsConfig", tools)
    monkeypatch.setattr(community_provider, "check_community_system_time", AsyncMock())
    write_file = io.write_file
    failed_writes = []

    def write(path, payload):
        if path.name == failed_root:
            failed_writes.append(path)
            raise OSError("disk write failed")
        write_file(path, payload)

    monkeypatch.setattr(io, "write_file", write)
    tools.GameSign.Enabled = not tools.GameSign.Enabled
    await tools.commit()

    async def sign(provider, token, *, on_credential_update, **kwargs):
        if failed_root == "accounts.yaml":
            with pytest.raises(RuntimeError, match="凭据保存失败"):
                await on_credential_update(provider.token_field, "new")
        else:
            await on_credential_update(provider.token_field, "new")
        return community_provider._CommunityProviderRun([], (), {})

    monkeypatch.setattr(community_provider, "run_community_provider", sign)
    results = await core.Community.run_community_sign_in(force=True)
    assert failed_writes
    assert collection[uid].GameSignAccount.SklandToken == "new"
    if failed_root == "accounts.yaml":
        assert not config_manager.is_persisted(collection)
        assert any("保存失败" in result["reason"] for result in results)
    else:
        assert config_manager.is_persisted(collection)
        assert not config_manager.is_persisted(tools)
        assert results == []


@pytest.mark.asyncio
async def test_stop_drains_automatic_sign_result_save(scheduler, monkeypatch):
    manager, _, _, _ = scheduler
    monkeypatch.setattr(core, "TaskManager", manager)
    clock = timer._MainTimer()
    monkeypatch.setattr(core, "MainTimer", clock)
    monkeypatch.setattr(
        core.Config,
        "ToolsConfig",
        SimpleNamespace(
            GameSign=SimpleNamespace(Enabled=True, RunOnStartup=True),
            GameSign_Accounts={
                uuid4(): GameSignAccountGroup(GameSignAccount={"SklandToken": "old"})
            },
        ),
    )
    monkeypatch.setattr(
        core.Community,
        "run_community_sign_in",
        AsyncMock(return_value=[{"status": "成功"}]),
    )
    saving, release, saved = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def save(results):
        saving.set()
        await release.wait()
        saved.set()

    monkeypatch.setattr(core.Config, "update_community_results", save)
    clock.schedule_community_for_startup()
    signing = clock.community_sign_task
    assert signing is not None
    try:
        async with asyncio.timeout(3):
            await saving.wait()
            ChangeGate.begin("update", "stop")
            await manager.begin_stop_all()
            assert not ChangeGate.is_drained
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.shield(signing)
            assert saved.is_set() and ChangeGate.is_drained
    finally:
        release.set()
        await clock.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("cleanup", ["game", "process"])
async def test_stop_drains_in_progress_task_cleanup(scheduler, monkeypatch, cleanup):
    from app.task.game import GameSession
    from app.task.user_expander import UserExpander
    from app.utils.common.process.scope import TaskProcessScope

    manager, _, _, sid = scheduler
    monkeypatch.setattr(core, "TaskManager", manager)
    restoring, release, restored = asyncio.Event(), asyncio.Event(), asyncio.Event()

    initialize = GameSession.__init__

    def with_subscription(session, *args):
        initialize(session, *args)
        session.ticket = object()

    async def unsubscribe(ticket):
        restoring.set()
        await release.wait()
        restored.set()

    if cleanup == "game":
        monkeypatch.setattr(GameSession, "__init__", with_subscription)
        monkeypatch.setattr(core.GameManager, "unsubscribe", unsubscribe)
    else:

        class FinishedPlugin(UserExpander):
            defer_game_session = True

            async def main_task(self):
                pass

            def build_worker(self, user, config):
                pytest.fail("主流程已完成")

        monkeypatch.setattr(manager, "plugin_expander", FinishedPlugin)
        monkeypatch.setattr(
            core.Plugin,
            "script_decl",
            lambda entry: SimpleNamespace(expect_builder=None),
        )
        monkeypatch.setattr(TaskProcessScope, "force_close", unsubscribe)
    uid = await manager.start(TaskMode.AUTO_PROXY, selection(sid))
    run = manager.task_handler[uid]
    try:
        async with asyncio.timeout(4):
            await restoring.wait()
            ChangeGate.begin("update", "stop")
            # 等停止请求真正传入 L2，避免释放信号先于取消。
            while not run._task.cancelling() and not run._task.done():
                await asyncio.sleep(0)
            assert not ChangeGate.is_drained
            release.set()
            await manager.stop("ALL")
            assert restored.is_set() and ChangeGate.is_drained
    finally:
        release.set()
        await asyncio.wait_for(run.accomplish.wait(), 4)


@pytest.mark.asyncio
async def test_desktop_process_cleanup_waits_for_other_stopper_on_failure():
    from app.utils.common.process.scope import TaskProcessScope

    scope = TaskProcessScope()
    failed = asyncio.get_running_loop().create_future()
    release = asyncio.Event()
    secondary = OSError("another desktop cleanup failed")

    async def failing_stop():
        failed.set_result(asyncio.current_task())
        raise OSError("desktop cleanup failed")

    async def failing_late():
        await release.wait()
        raise secondary

    scope.retain_desktop_process(failing_stop)
    scope.retain_desktop_process(failing_late)
    messages = []
    sink = logger.add(messages.append, level="ERROR")
    cleanup = asyncio.create_task(scope.close_desktop_processes())
    try:
        try:
            await asyncio.wait({await failed})
            assert not cleanup.done()
        finally:
            release.set()
            with pytest.raises(OSError, match="^desktop cleanup failed$"):
                await cleanup
    finally:
        logger.remove(sink)
        await scope.force_close()
    assert any(message.record["exception"].value is secondary for message in messages)


@pytest.mark.asyncio
async def test_clear_power_signal_broadcasts_only_when_changed(scheduler):
    power = core.Power
    await power.set_signal(PowerSignal.SLEEP, overwrite=True, delay=20)
    Publisher.send.reset_mock()
    power.clear_pending_signal()
    power.clear_pending_signal()
    assert power.signal == PowerSignal.NO_ACTION and power.delay == 60
    Publisher.send.assert_not_awaited()
    await asyncio.sleep(0)
    Publisher.send.assert_awaited_once()
    payload = Publisher.send.await_args.kwargs
    assert payload["id"] == protocol.ID_MAIN
    assert payload["type"] == protocol.POWER_SIGN_UPDATED
    assert payload["data"].signal == PowerSignal.NO_ACTION


@pytest.mark.asyncio
async def test_change_pauses_new_calendar_reminders(monkeypatch):
    clock = timer._MainTimer()
    send = AsyncMock()
    monkeypatch.setattr(timer.GameCalendar, "has_due_reminders", lambda: True)
    monkeypatch.setattr(timer.GameCalendar, "send_due_reminders", send)
    ChangeGate.begin("update", "wait")
    try:
        await clock.schedule_calendar_notifications()
        await asyncio.sleep(0)
        send.assert_not_awaited()
    finally:
        await clock.stop()
    ChangeGate.abort("update")
    await clock.schedule_calendar_notifications()
    assert clock.calendar_send_task is not None
    await clock.calendar_send_task
    send.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("peer", "allowed"),
    [
        ("127.0.0.1", True),
        ("::1", True),
        ("::1%local", True),
        ("::ffff:127.0.0.1", True),
        ("localhost", False),
        ("testclient", False),
        ("192.0.2.10", False),
        ("::ffff:192.0.2.10", False),
        ("2001:db8::10", False),
    ],
)
async def test_change_control_requires_a_local_client(
    scheduler, change_client, peer, allowed
):
    app = FastAPI()
    app.include_router(core_api.router)
    path = "/api/core/change-drain"
    async with change_client(app, peer) as client:
        client.headers["X-Forwarded-For"] = "127.0.0.1"
        assert (await client.get(path)).status_code == (200 if allowed else 403)
        if not allowed:
            denied = await client.post(
                "/api/core/close", json={"reason": "update_restart"}
            )
            assert denied.status_code == 403
        for stage in ("begin", "stop", "abort"):
            body = {"ownerId": "local"}
            if stage == "begin":
                body["policy"] = "wait"
            response = await client.post(f"{path}/{stage}", json=body)
            assert response.status_code == (200 if allowed else 403)
        if allowed:
            await core.TaskManager.begin_stop_all()
        assert ChangeGate.active is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("header", "value", "read_status"),
    [
        ("Origin", "https://evil.example", 403),
        ("Origin", "http://[::1", 403),
        ("Host", "evil.example:36164", 403),
        ("Host", "127.0.0.1.evil.example:36164", 403),
        (desktop_lifecycle.CONTROL_HEADER, None, 200),
        (desktop_lifecycle.CONTROL_HEADER, "wrong-token", 200),
    ],
)
async def test_change_control_rejects_untrusted_requests(
    scheduler, monkeypatch, change_client, header, value, read_status
):
    manager, _, _, _ = scheduler
    monkeypatch.setattr(core, "TaskManager", manager)
    stopped = asyncio.get_running_loop().create_future()
    stopped.set_result(None)
    stop_all = Mock(return_value=stopped)
    uid = uuid4()
    monkeypatch.setattr(manager, "begin_stop_all", stop_all)
    monkeypatch.setattr(manager, "_running", {uid: SimpleNamespace()})
    app = FastAPI()
    app.include_router(core_api.router)
    path = "/api/core/change-drain"
    owner = {"ownerId": "update"}
    async with change_client(app) as client:
        if value is None:
            del client.headers[header]
        else:
            client.headers[header] = value
        try:
            assert (await client.get(path)).status_code == read_status
            assert (
                await client.post("/api/core/close", json={"reason": "update_restart"})
            ).status_code == 403
            assert (
                await client.post(f"{path}/begin", json={**owner, "policy": "stop"})
            ).status_code == 403
            assert ChangeGate.active is None and not config_manager._change_pending

            sealed = ChangeGate.begin(owner["ownerId"], "wait")
            for action in ("stop", "abort"):
                assert (
                    await client.post(f"{path}/{action}", json=owner)
                ).status_code == 403
                assert ChangeGate.active is sealed and config_manager._change_pending
            stop_all.assert_not_called()
            assert list(manager._running) == [uid] and not manager.stopping_all
        finally:
            manager._running.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "authority", ["127.0.0.1:36164", "[::1]:36164", "localhost:36164"]
)
async def test_change_control_accepts_local_host_and_origin(change_client, authority):
    app = FastAPI()
    app.include_router(core_api.router)
    async with change_client(app) as client:
        response = await client.post(
            "/api/core/change-drain/begin",
            headers={"Host": authority, "Origin": f"http://{authority}"},
            json={"ownerId": "update", "policy": "wait"},
        )
    assert response.status_code == 200 and response.json()["active"]


@pytest.mark.asyncio
async def test_plugin_lifecycle_is_blocked_by_update_seal():
    ChangeGate.begin("update", "wait")
    with pytest.raises(PluginBusyError):
        async with core.Plugin._hold():
            pytest.fail("更新封口期间进入了插件生命周期")


@pytest.mark.asyncio
async def test_legacy_plugin_seal_owner_and_readiness(monkeypatch):
    installation_id = uuid4()
    owner = f"plugin:{installation_id}"
    monkeypatch.setattr(
        "app.plugin.uv.environment.read_installation",
        lambda: SimpleNamespace(
            progress=SimpleNamespace(
                installationId=installation_id, state="waiting_restart"
            )
        ),
    )
    install = plugin.PluginInstallationRestartIn(installationId=installation_id)
    generic = ChangeGate.begin(owner, "wait")
    assert not (await plugin.prepare_plugin_installation_restart(install)).ready
    await plugin.resume_after_plugin_installation_restart(install)
    assert ChangeGate.active is generic
    ChangeGate.abort(owner)
    assert (await plugin.prepare_plugin_installation_restart(install)).ready
    assert ChangeGate.active.source == "legacy_plugin"
    for action in (ChangeGate.abort, ChangeGate.upgrade_to_stop):
        with pytest.raises(ChangeConflict):
            action(owner)
    signing = asyncio.create_task(asyncio.sleep(0))
    monkeypatch.setattr(core.MainTimer, "community_sign_task", signing)
    try:
        assert not (await plugin.prepare_plugin_installation_restart(install)).ready
    finally:
        await signing
    assert (await plugin.prepare_plugin_installation_restart(install)).ready
    await plugin.resume_after_plugin_installation_restart(install)
    assert ChangeGate.active is None


@pytest.mark.asyncio
async def test_admitted_plugin_trigger_can_finish_during_wait(monkeypatch):
    dispatcher = ConfigManager()
    dispatcher.initialize_triggers(BackgroundTaskRegistry(), max_running=1)
    monkeypatch.setattr(change_drain, "config_manager", dispatcher)
    monkeypatch.setattr("app.core.plugin.manager.config_manager", dispatcher)
    entry = CommandConfig.build()
    await entry.activate()

    async def plugin_operation(self):
        async def independent_operation():
            async with core.Plugin._hold():
                pytest.fail("子任务继承了已受理触发器的准入资格")

        with pytest.raises(PluginBusyError):
            await asyncio.create_task(independent_operation())
        async with core.Plugin._hold():
            self._calls += 1

    monkeypatch.setattr(CommandConfig, "run_command", plugin_operation)
    try:
        uid = dispatcher.submit_trigger(
            entry, group="action", field="fixed", value=True
        )
        ChangeGate.begin("update", "wait")
        with pytest.raises(PluginBusyError):
            async with core.Plugin._hold():
                pytest.fail("新操作进入了插件生命周期")
        await asyncio.wait_for(dispatcher.wait_active_triggers(), 2)
        assert dispatcher.trigger_result(uid).state == "succeeded"
        assert entry._calls == 1 and ChangeGate.is_drained
    finally:
        await dispatcher.shutdown_triggers()


@pytest.mark.asyncio
async def test_atomic_admission_and_all_finishing_windows(
    scheduler, monkeypatch, change_client
):
    manager, _, queues, sid = scheduler
    monkeypatch.setattr(core, "TaskManager", manager)
    monkeypatch.setattr(dispatch, "TaskManager", manager)
    monkeypatch.setattr(operations, "TaskManager", manager)
    qid = queues.add(
        QueueConfig,
        payload={"Info": {"Name": "分身队列", "ExecutionSession": "desktop"}},
    )
    await queues.commit()
    installation_id = uuid4()
    monkeypatch.setattr(
        "app.plugin.uv.environment.read_installation",
        lambda: SimpleNamespace(
            progress=SimpleNamespace(
                installationId=installation_id, state="waiting_restart"
            )
        ),
    )
    install = plugin.PluginInstallationRestartIn(installationId=installation_id)

    entered, release = asyncio.Event(), asyncio.Event()
    created, publish = asyncio.Event(), asyncio.Event()
    ending, finish = asyncio.Event(), asyncio.Event()
    activate = TaskItem.activate
    send = Publisher.send

    async def slow_activate(info, **kwargs):
        entered.set()
        await release.wait()
        await activate(info, **kwargs)

    async def slow_created(**kwargs):
        if kwargs["type"] == protocol.TASK_CREATED:
            created.set()
            await publish.wait()
        return await send(**kwargs)

    async def slow_ended(sender, *, task):
        ending.set()
        await finish.wait()

    monkeypatch.setattr(TaskItem, "activate", slow_activate)
    app = FastAPI()
    for router in (core_api.router, dispatch.router, operations.router):
        app.include_router(router)
    assert not any("change-drain" in path for path in app.openapi()["paths"])

    manager.task_ended.connect(slow_ended, sender=manager)
    send_patch = patch.object(Publisher, "send", slow_created)
    send_patch.start()
    creating = asyncio.create_task(manager.start(TaskMode.AUTO_PROXY, selection(sid)))
    try:
        async with (
            asyncio.timeout(6),
            change_client(app) as client,
        ):
            await entered.wait()
            assert not (await plugin.prepare_plugin_installation_restart(install)).ready
            assert not ChangeGate.active
            control = "/api/core/change-drain"
            res = await client.post(
                control + "/begin", json={"ownerId": "update", "policy": "wait"}
            )
            assert res.status_code == 200
            assert res.json()["creatingCount"] == 1 and not res.json()["isDrained"]
            refused = await client.post(
                "/api/dispatch/start",
                json={"mode": "AutoProxy", "tasks": {"0": {"uid": str(qid)}}},
            )
            assert refused.status_code == 200
            for key, value in {
                "reason": "environment_change_pending",
                "taskId": "",
                "code": 409,
                "status": "error",
            }.items():
                assert refused.json()[key] == value
            assert "环境变更" in refused.json()["message"]
            assert (
                await client.post("/operations/start", json={"targetId": str(sid)})
            ).json()["reason"] == "environment_change_pending"
            assert "环境变更" in await execute_notification_command(
                "start_queue", "分身队列"
            )
            batch = await DesktopSessionLifecycle.dispatch_queues(
                [qid], preview_only=False, main_session_queue_ids=set()
            )
            assert batch[0]["reason"] == "environment_change_pending"
            assert all(
                c.kwargs["type"] != protocol.DESKTOP_SESSION_LOGIN_NEEDED
                for c in send.await_args_list
            )
            assert (
                await client.get("/api/dispatch/runtime-snapshot")
            ).status_code == 200
            assert not (await plugin.prepare_plugin_installation_restart(install)).ready
            await plugin.resume_after_plugin_installation_restart(install)
            assert ChangeGate.active.owner_id == "update"
            assert (
                await client.post(control + "/abort", json={"ownerId": "other"})
            ).status_code == 409
            release.set()
            await created.wait()
            snap = (await client.get(control)).json()
            assert (snap["creatingCount"], snap["runningCount"], snap["isDrained"]) == (
                1,
                1,
                False,
            )
            (run,) = manager.task_handler.values()
            publish.set()
            uid = await creating
            await ending.wait()
            snap = ChangeGate.snapshot()
            assert (
                snap["runningCount"],
                snap["finishingCount"],
                snap["isDrained"],
            ) == (0, 1, False)
            assert manager.get_task_status(str(uid)).status == "success"
            task_status = await client.get(f"/api/dispatch/task/{uid}")
            assert task_status.json()["status"] == "success"
            tree = await client.post("/api/dispatch/get", json={"taskId": str(uid)})
            assert tree.json()["data"][str(uid)]["info"]["status"] == "success"
            finish.set()
            await run.accomplish.wait()
            assert ChangeGate.is_drained
            assert (
                await client.post(control + "/abort", json={"ownerId": "update"})
            ).status_code == 200
            assert await completed(manager, sid) != uid
            assert (await plugin.prepare_plugin_installation_restart(install)).ready
            assert (await plugin.prepare_plugin_installation_restart(install)).ready
            assert ChangeGate.active.owner_id == f"plugin:{installation_id}"
            await plugin.resume_after_plugin_installation_restart(install)
            assert not ChangeGate.active
    finally:
        release.set()
        publish.set()
        finish.set()
        send_patch.stop()
        manager.task_ended.disconnect(slow_ended, sender=manager)


@pytest.mark.asyncio
async def test_trigger_admission_preserves_cancel_duplicate_and_protected_cleanup(
    monkeypatch,
):
    dispatcher = ConfigManager()
    background = BackgroundTaskRegistry()
    dispatcher.initialize_triggers(background, max_running=3)
    monkeypatch.setattr(change_drain, "config_manager", dispatcher)
    monkeypatch.setattr(config_triggers, "config_manager", dispatcher)
    entry = CommandConfig.build()
    await entry.activate()
    monkeypatch.setattr(dispatcher, "trigger_target", lambda uid: entry)

    async def write(field, value):
        return await config_triggers.write_config_trigger(
            config_triggers.TriggerWriteIn(
                configUid=entry.uid, group="action", field=field, value=value
            ),
            guard=None,
        )

    try:
        fixed = (await write("fixed", True)).data
        await entry._started.wait()
        ChangeGate.begin("update", "wait")
        assert (
            ChangeGate.snapshot()["activeTriggerCount"] == 1
            and not ChangeGate.is_drained
        )
        assert (await write("fixed", True)).data == fixed
        assert (await write("run", None)).code == 200
        assert (await write("run", False)).code == 200
        refused = await write("run", True)
        assert (refused.code, refused.reason) == (409, "environment_change_pending")
        waiter = asyncio.create_task(dispatcher.wait_active_triggers())
        ChangeGate.upgrade_to_stop("update")
        await core.TaskManager.stop("ALL")
        assert not waiter.done() and not ChangeGate.is_drained
        entry._release.set()
        await waiter
        assert (
            dispatcher.trigger_result(fixed).state == "succeeded"
            and ChangeGate.is_drained
        )
        ChangeGate.abort("update")
        running = (await write("run", True)).data
        ChangeGate.begin("update", "stop")
        await dispatcher.wait_active_triggers()
        await core.TaskManager.stop("ALL")
        assert dispatcher.trigger_result(running).state == "cancelled"
    finally:
        entry._release.set()
        await dispatcher.shutdown_triggers()


@pytest.mark.asyncio
async def test_stop_settles_every_run_before_reopening(scheduler, monkeypatch):
    manager, _, _, sid = scheduler
    monkeypatch.setattr(core, "TaskManager", manager)
    waiting, release = asyncio.Event(), asyncio.Event()

    async def slow_stop():
        waiting.set()
        await release.wait()

    bad = AsyncMock(side_effect=RuntimeError("stop failed"))
    slow = AsyncMock(side_effect=slow_stop)
    monkeypatch.setattr(
        manager,
        "_running",
        {uuid4(): SimpleNamespace(stop=bad), uuid4(): SimpleNamespace(stop=slow)},
    )
    first = ChangeGate.begin("same", "wait")
    assert ChangeGate.begin("same", "wait") is first
    with pytest.raises(ChangeConflict):
        ChangeGate.upgrade_to_stop("other")
    upgraded = ChangeGate.begin("same", "stop")
    assert upgraded.policy == "stop"
    assert upgraded.sealed_at == first.sealed_at
    assert ChangeGate.begin("same", "stop") is upgraded
    with pytest.raises(ChangeConflict) as conflict:
        ChangeGate.begin("same", "wait")
    assert conflict.value.reason == "policy_downgrade"
    assert ChangeGate.active is upgraded
    worker = manager.begin_stop_all()
    ChangeGate.abort("same")
    await waiting.wait()
    with pytest.raises(RuntimeError, match="停止全部"):
        await manager.start(TaskMode.AUTO_PROXY, selection(sid))
    release.set()
    with pytest.raises(RuntimeError, match="stop failed"):
        await worker
    assert ChangeGate.snapshot()["stopError"] is None
    bad.assert_awaited_once()
    slow.assert_awaited_once()
    manager._running.clear()
    await completed(manager, sid)


@pytest.mark.asyncio
async def test_stop_all_raises_first_error_and_logs_other_task_failures(
    scheduler, monkeypatch
):
    manager, _, _, _ = scheduler
    errors = [
        RuntimeError("first failure"),
        OSError("second failure"),
        ValueError("third failure"),
    ]
    runs = {uuid4(): AsyncMock(side_effect=error) for error in errors}
    monkeypatch.setattr(
        manager,
        "_running",
        {uid: SimpleNamespace(stop=stop) for uid, stop in runs.items()},
    )
    messages = []
    sink = logger.add(messages.append, level="ERROR")
    try:
        with pytest.raises(RuntimeError) as failure:
            await manager.stop_task("ALL")
    finally:
        logger.remove(sink)
        manager._running.clear()

    assert failure.value is errors[0]
    assert not manager.stopping_all
    for stop in runs.values():
        stop.assert_awaited_once()
    assert [
        (message.record["message"], message.record["exception"].value)
        for message in messages
    ] == [
        (f"停止全部任务时另有任务失败: {uid}", error)
        for uid, error in zip(list(runs)[1:], errors[1:], strict=True)
    ]


@pytest.mark.asyncio
async def test_stop_endpoint_retries_a_failed_attempt(
    scheduler, monkeypatch, change_client
):
    manager, _, _, _ = scheduler
    monkeypatch.setattr(core, "TaskManager", manager)
    uid = uuid4()

    async def stop():
        if not retried.is_set():
            raise RuntimeError("stop failed")
        del manager._running[uid]

    retried = asyncio.Event()
    monkeypatch.setattr(manager, "_running", {uid: SimpleNamespace(stop=stop)})
    app = FastAPI()
    app.include_router(core_api.router)
    path = "/api/core/change-drain"
    async with change_client(app) as client:
        owner = {"ownerId": "update"}
        try:
            started = await client.post(
                f"{path}/begin", json={**owner, "policy": "stop"}
            )
            assert started.status_code == 200 and started.json()["stoppingAll"]
            with pytest.raises(RuntimeError, match="stop failed"):
                await manager.begin_stop_all()
            snapshot = (await client.get(path)).json()
            assert snapshot["stopError"] == "stop failed"
            assert not snapshot["isDrained"] and not snapshot["stoppingAll"]
            assert (
                await client.post(f"{path}/stop", json={"ownerId": "other"})
            ).status_code == 409
            retried.set()
            retry = await client.post(f"{path}/stop", json=owner)
            assert retry.status_code == 200 and retry.json()["stoppingAll"]
            assert retry.json()["stopError"] is None
            await manager.begin_stop_all()
            again = (await client.post(f"{path}/stop", json=owner)).json()
            assert again["isDrained"] and not again["stoppingAll"]
            assert again["stopError"] is None
        finally:
            manager._running.clear()


@pytest.mark.asyncio
async def test_power_intent_and_abort_during_running_task(scheduler, monkeypatch):
    from datetime import datetime

    from tests.support.queue import make_queue
    from tests.support.scheduler import Builtin

    manager, scripts, queues, sid = scheduler
    monkeypatch.setattr(core, "TaskManager", manager)
    power = core.Power
    await power.set_signal(PowerSignal.SLEEP, overwrite=True)
    assert await power.start_power_task()
    with pytest.raises(ChangeConflict) as conflict:
        ChangeGate.begin("owner", "wait")
    assert conflict.value.reason == "power_countdown_active" and not ChangeGate.active
    await power.cancel_power_task()

    entered, release = asyncio.Event(), asyncio.Event()

    class Waiting(Builtin):
        async def main_task(self):
            entered.set()
            await release.wait()
            await super().main_task()

    manager.manager_factories = {type(scripts[sid]): Waiting}
    qid, queue = await make_queue(
        queues, sid, now=datetime.now().astimezone(), cycle=False
    )
    queue.Info.AfterAccomplish = PowerSignal.SLEEP
    await queue.commit()
    uid = await manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(qid)}})
    run = manager.task_handler[uid]
    await entered.wait()
    await power.set_signal(PowerSignal.REBOOT, overwrite=True)
    ChangeGate.begin("owner", "wait")
    assert power.signal == PowerSignal.NO_ACTION
    with pytest.raises(TaskAdmissionClosed):
        await power.set_signal(PowerSignal.SLEEP, overwrite=True)
    ChangeGate.abort("owner")
    new = await manager.start(TaskMode.AUTO_PROXY, selection(sid))
    second = manager.task_handler[new]
    ChangeGate.begin("again", "wait")
    release.set()
    await asyncio.gather(run.accomplish.wait(), second.accomplish.wait())
    assert new != uid and second.task_info.status == "success"
    assert ChangeGate.is_drained and power.power_task is None
    ChangeGate.abort("again")
    assert power.signal == PowerSignal.NO_ACTION and not await power.start_power_task()


@pytest.mark.asyncio
async def test_desktop_batch_keeps_first_admission_and_allows_preview(
    scheduler, monkeypatch
):
    from app.api import desktop_session
    from app.core.desktop_session import lifecycle

    manager, _, queues, _ = scheduler
    monkeypatch.setattr(core, "TaskManager", manager)
    first, second = [queues.add(QueueConfig) for _ in range(2)]
    await queues.commit()
    service = lifecycle._DesktopSessionLifecycle()
    monkeypatch.setattr(desktop_session, "DesktopSessionLifecycle", service)
    monkeypatch.setattr(desktop_session, "authenticated", lambda token: token == "test")
    monkeypatch.setattr(service, "_connected_target", lambda: object())
    start = manager.start

    async def start_and_seal(*args, **kwargs):
        uid = await start(*args, **kwargs)
        ChangeGate.begin("update", "wait")
        return uid

    monkeypatch.setattr(manager, "start", start_and_seal)
    app = FastAPI()
    app.include_router(desktop_session.router)
    body = {"queueIds": [str(first), str(second)], "mainSessionQueueIds": [str(first)]}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://localhost",
        headers={lifecycle.CONTROL_HEADER: "test"},
    ) as client:
        path = "/internal/desktop-session/queues"
        result = await client.post(path, json=body)
        assert result.status_code == 200
        accepted, rejected = result.json()["results"]
        assert accepted["taskId"] and manager.get_task(accepted["taskId"])
        assert (
            rejected["taskId"] == ""
            and rejected["reason"] == "environment_change_pending"
        )
        preview = await client.post(path, json={**body, "previewOnly": True})
        assert [item["code"] for item in preview.json()["results"]] == ["", ""]


@pytest.mark.asyncio
async def test_abort_during_real_stop_preserves_its_barrier(scheduler, monkeypatch):
    from tests.support.scheduler import Builtin

    manager, scripts, _, sid = scheduler
    monkeypatch.setattr(core, "TaskManager", manager)
    monkeypatch.setattr(dispatch, "TaskManager", manager)
    started, finishing, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    class Waiting(Builtin):
        async def main_task(self):
            started.set()
            await release.wait()

    async def hold_finalizer(sender, *, task):
        finishing.set()
        await release.wait()

    manager.manager_factories = {type(scripts[sid]): Waiting}
    manager.task_ended.connect(hold_finalizer, sender=manager)
    try:
        async with asyncio.timeout(6):
            old = await manager.start(TaskMode.AUTO_PROXY, selection(sid))
            await started.wait()
            ChangeGate.begin("update", "wait")
            assert (
                await core_api.stop_change(core_api.ChangeOwnerIn(ownerId="update"))
            )["stoppingAll"]
            await finishing.wait()
            single = asyncio.create_task(
                dispatch.stop_task(dispatch.DispatchIn(taskId=str(old)))
            )
            ChangeGate.abort("update")
            assert not ChangeGate.is_drained
            with pytest.raises(RuntimeError, match="停止全部"):
                await manager.start(TaskMode.AUTO_PROXY, selection(sid))
            release.set()
            await manager.stop("ALL")
            assert (await single).code == 200
            assert manager.get_task_status(str(old)).status == "cancelled"
            assert await completed(manager, sid) != old
    finally:
        release.set()
        manager.task_ended.disconnect(hold_finalizer, sender=manager)
