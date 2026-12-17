"""远端账号配置和逐人设备票的生命周期。"""

from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Annotated, Any, Literal
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from pydantic import Field, SecretStr, model_serializer

import app.core as core
from app.config import (
    ConfigCollection,
    ConfigGroup,
    UiVisibility,
    collection,
    config_manager,
    ui,
    ui_visibility,
)
from app.core.game_manager import _GameManager
from app.execution_session.errors import SessionUnavailable, SessionUnsupported
from app.execution_session.games import mount_client
from app.execution_session.remote_runner import RemoteL3Runner
from app.execution_session.rpc_bridge import Accounts
from app.execution_session.types import WorkerLaunchSpec
from app.models.config import ScriptEntry, UserEntry
from app.models.config.game import GameDeviceEntry, GameEntry
from app.models.config.game_binding import GameBinding
from app.models.config.queue import Webhook
from app.models.task import TaskItem, TaskScriptItem, TaskUserItem
from app.plugin.base.game import DeviceSubscribeError, GameControl
from app.task.game import acquire_configured_device
from app.task.user_expander import UserExpander
from tests.support.history import store as store


class LeaseUser(UserEntry):
    class Options(ConfigGroup):
        show_game: bool = True

    options: Options = Field(default_factory=Options)

    @ui_visibility("game.game_id")
    def _game_visibility(self):
        return UiVisibility.SHOW if self.options.show_game else UiVisibility.HIDE


class LeaseScript(ScriptEntry):
    users: ConfigCollection[LeaseUser] = collection(LeaseUser)


class HiddenGameScript(LeaseScript):
    game: Annotated[GameBinding, ui(visibility=UiVisibility.HIDE)] = Field(
        default_factory=GameBinding
    )


class ClientBoundary(GameControl):
    """保留真实设备订阅和锁；不触发厂商进程。"""

    async def refresh(self):
        pass

    async def open(self, device_uid, *, ticket):
        self.check_subscription(device_uid, ticket)

    close = show = hide = minimize = maximize = open


def install_games(monkeypatch, games, manager):
    monkeypatch.setitem(config_manager._collections, "games", games)
    monkeypatch.setattr(core.Config, "GameConfig", games)
    monkeypatch.setattr(core, "GameManager", manager)


async def add_game(games, *, kind="client"):
    key = games.add(
        GameEntry, payload={"info": {"type": kind, "concurrent_execution": True}}
    )
    await games.commit()
    game = games[key]
    device = game.devices.add(GameDeviceEntry)
    await game.devices.commit()
    _GameManager.create_control(config=game, control_class=ClientBoundary)
    return game, device


async def make_runner(script_type=LeaseScript, user_type=LeaseUser):
    entry = script_type.build(uid=uuid4())
    await entry.activate()
    ids = [
        entry.users.add(user_type, payload={"info": {"name": name}})
        for name in ("账号 A", "账号 B")
    ]
    await entry.users.commit()
    task = TaskItem.build()
    await task.activate()
    sid = task.scripts.add(
        TaskScriptItem,
        payload={"info": {"name": "测试托管", "script_id": str(entry.uid)}},
    )
    await task.scripts.commit()
    script = task.scripts[sid]
    for name, uid in zip(("账号 A", "账号 B"), ids, strict=True):
        script.users.add(
            TaskUserItem, payload={"info": {"name": name, "user_id": str(uid)}}
        )
    await script.users.commit()
    return task, entry, script, RemoteL3Runner(script, entry)


class Loopback:
    def __init__(self, runner):
        self.runner = runner
        self.statistics = set()

    async def call(self, method, **data):
        return await self.runner.dispatch(method, data)


@pytest.mark.asyncio
async def test_script_runner_ignores_hidden_game_binding(monkeypatch, tmp_path):
    games = ConfigCollection.build([GameEntry])
    await games.activate()
    install_games(monkeypatch, games, _GameManager())
    game, device = await add_game(games, kind="emulator")
    _, entry, script, runner = await make_runner(HiddenGameScript)
    entry.game.game_id = game.uid
    entry.game.device_id = device
    await entry.commit()
    launch = WorkerLaunchSpec(tmp_path, tmp_path, tmp_path, tmp_path, tmp_path)
    lease = SimpleNamespace(
        session=SimpleNamespace(target=script.info.execution_session)
    )
    worker = AsyncMock()
    monkeypatch.setattr(runner, "_run_worker", worker)

    assert await acquire_configured_device(
        entry, subscriber_id=script.root.uid, usage="主桌面"
    ) == (None, None)
    await runner.run(lease, "test_plugin", launch)

    worker.assert_awaited_once_with(lease, "test_plugin", launch, None)
    assert (entry.game.game_id, entry.game.device_id) == (game.uid, device)
    assert not game.is_locked


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("grouped", "bindings"),
    [
        pytest.param(False, ("client",), id="single-no-parent-device"),
        pytest.param(True, ("client", "client"), id="serial-same-client"),
        pytest.param(True, ("@parent", "client"), id="parent-inheritance"),
        pytest.param(True, ("hidden", "disabled"), id="hidden-and-disabled"),
    ],
)
async def test_worker_dispatch_passes_leased_client_device(
    monkeypatch, grouped, bindings
):
    host_games = ConfigCollection.build([GameEntry])
    child_games = ConfigCollection.build([GameEntry])
    await host_games.activate()
    await child_games.activate()
    host_manager, child_manager = _GameManager(), _GameManager()
    install_games(monkeypatch, host_games, host_manager)
    monkeypatch.setattr(core.Config, "ScriptConfig", {})
    task, entry, script, runner = await make_runner()
    users = tuple(script.users.values())[: len(bindings)]
    client, client_device = await add_game(host_games)
    parent_frame = None
    if grouped:
        parent, parent_device = await add_game(host_games)
        entry.game.game_id = parent.uid
        entry.game.device_id = parent_device
        await entry.commit()
        parent_frame = await runner.games.reserve(
            "script", entry, subscriber=task.uid, usage="托管"
        )
    for user, binding in zip(users, bindings, strict=True):
        account = entry.users[user.info.user_id]
        account.game.game_id = "@parent" if binding == "@parent" else client.uid
        if binding != "@parent":
            account.game.device_id = client_device
        if binding == "hidden":
            account.options.show_game = False
        elif binding == "disabled":
            account.info.enabled = False
        await account.commit()
    before = entry.model_dump(context={"audience": "export"})
    calls = []

    @contextmanager
    def host_context():
        with monkeypatch.context() as patch:
            install_games(patch, host_games, host_manager)
            yield

    class GameLoopback(Loopback):
        async def call(self, method, **data):
            calls.append((method, data.get("uid")))
            with host_context():
                return await super().call(method, **data)

    install_games(monkeypatch, child_games, child_manager)
    await mount_client(parent_frame)
    worker_entry = LeaseScript.build(uid=entry.uid, payload={"game": before["game"]})
    await worker_entry.activate()
    parent_ticket, inherited = await acquire_configured_device(
        worker_entry, subscriber_id=task.uid, usage="托管"
    )
    accounts = Accounts(GameLoopback(runner), LeaseUser, script_entry=worker_entry)
    by_user = dict(zip((user.uid for user in users), bindings, strict=True))

    class GroupExpander(UserExpander):
        def build_worker(self, user, config, *, device=None):
            assert entry.users[user.info.user_id].is_locked
            binding = by_user[user.uid]
            assert binding != "disabled"
            if binding == "@parent":
                assert inherited is not None and device is inherited
            elif binding == "hidden":
                assert device is None and not client.is_locked
            else:
                assert device is not None and device.device_uid == client_device
                assert device.control.config is child_games[client.uid]
                assert config.game.game_id == client.uid
                assert client.is_locked
            return SimpleNamespace(expander=self, user_info=user, user_config=config)

        async def spawn(self, worker):
            await worker.user_info.set_state(status="完成")

    expander = GroupExpander(script, worker_entry, device=inherited)
    expander.account_scope = accounts.open
    expander.account_game_scope = accounts.game
    try:
        async with accounts.group(users) if grouped else nullcontext({}) as snapshots:
            assert not client.is_locked and client.uid not in child_games
            expander.group_entries = snapshots
            await expander.dispatch_users(users)
            assert [user.status for user in users] == [
                "跳过" if b == "disabled" else "完成" for b in bindings
            ]
            assert not client.is_locked
            if "client" in bindings:
                assert not child_games[client.uid].is_locked
            else:
                assert client.uid not in child_games
            if grouped:
                assert all(account.is_locked for account in entry.users.values())
    finally:
        if parent_ticket is not None:
            await child_manager.unsubscribe(parent_ticket)
        with host_context():
            await runner.games.release("script")

    lease_methods = ("acquire_user_game", "release_user_game")
    assert [call for call in calls if call[0] in lease_methods] == [
        (method, str(user.uid))
        for user in users
        if by_user[user.uid] == "client"
        for method in lease_methods
    ]
    assert [uid for method, uid in calls if method == "release_user"] == [
        str(user.uid) for user in reversed(users)
    ]
    assert not any(method == "patch_user" for method, _ in calls)
    assert entry.model_dump(context={"audience": "export"}) == before
    assert not any(account.is_locked for account in entry.users.values())
    assert not worker_entry.users and not runner.games.tickets


@pytest.mark.asyncio
@pytest.mark.parametrize("group", [False, True])
@pytest.mark.parametrize("stage", ["plan", "device"])
async def test_first_resource_failure_persists_once_before_release(
    group, stage, store, monkeypatch
):
    from app.task import history_core

    task, entry, script, runner = await make_runner()
    assert script.task_info is task
    first, second = tuple(script.users.values())
    uid = str(first.uid)

    async def record(record):
        assert entry.users[first.info.user_id].is_locked
        return await store.record(record)

    monkeypatch.setattr(history_core.History, "record", record)

    async def plans(config):
        if stage == "plan" and str(config.uid) == first.info.user_id:
            raise SessionUnsupported("引用的计划已删除")
        return {}

    reserve = AsyncMock(
        side_effect=DeviceSubscribeError("客户端设备申请失败")
        if stage == "device"
        else None
    )
    monkeypatch.setattr(runner, "_referenced_plans", plans)
    monkeypatch.setattr(runner.games, "reserve", reserve)
    if group:
        rows = await runner.dispatch(
            "try_group", {"uids": [str(first.uid), str(second.uid)]}
        )
        assert rows[str(second.uid)]["snapshot"]
        row = rows[uid]
    else:
        row = await runner.dispatch("try_user", {"uid": uid})
    reserve.assert_not_awaited()
    if stage == "device":
        assert "snapshot" in row
        row = await runner.dispatch("acquire_user_game", {"uid": uid})
        await runner.dispatch("release_user", {"uid": uid})
    assert "unsupported" in row
    assert not entry.users[first.info.user_id].is_locked
    assert not runner.games.tickets
    with pytest.raises(SessionUnavailable):
        await runner.dispatch("user_history", {"uid": uid, "records": [{}]})
    if group:
        await runner.dispatch("release_user", {"uid": str(second.uid)})

    today = datetime.now(timezone.utc).date()
    buckets = await store.search(start_date=today, end_date=today, mode="DAILY")
    (item,) = buckets[today.isoformat()][first.info.name].index
    result = await store.get_detail(record_id=item.id)
    assert result.status == "error"
    assert row["unsupported"] in result.message
    assert result.script_name == script.info.name
    assert result.attachments == []
    assert not any(account.is_locked for account in entry.users.values())


@pytest.mark.asyncio
@pytest.mark.parametrize("as_group", [False, True])
async def test_worker_report_flags_survive_without_notification_channels(as_group):
    import json

    from app.execution_session.remote_runner import project_worker_script

    class Reports(UserEntry.Notify):
        if_send_statistic: bool = False
        if_send_drop_statistics: bool = True
        if_send_inventory: bool = False
        push_log_mode: Literal["关闭", "逐条", "汇总"] = "汇总"

    class ReportUser(UserEntry):
        notify: Reports = Field(default_factory=Reports)
        Notify_CustomWebhooks: ConfigCollection[Webhook] = collection(Webhook)

    class ReportScript(ScriptEntry):
        class OldNotify(ConfigGroup):
            Enabled: bool = True

        notify: Reports = Field(default_factory=Reports)
        Notify: OldNotify = Field(default_factory=OldNotify)
        users: ConfigCollection[ReportUser] = collection(ReportUser)

    _, entry, script, runner = await make_runner(ReportScript, ReportUser)
    first = next(iter(script.users.values()))
    account = entry.users[first.info.user_id]
    for config in (entry, account):
        config.notify.enabled = True
        config.notify.if_send_drop_statistics = False
        config.notify.if_send_inventory = True
        config.notify.push_log_mode = "关闭"
        config.notify.to_address = "channel-private@example.invalid"
        config.notify.server_chan_key = "channel-private"
        await config.commit()
    for hooks in (account.custom_webhooks, account.Notify_CustomWebhooks):
        hooks.add(
            Webhook,
            payload={"Data": {"Url": "https://example.invalid/channel-private"}},
        )
        await hooks.commit()

    uid = str(first.uid)
    if as_group:
        row = (await runner.dispatch("try_group", {"uids": [uid]}))[uid]
    else:
        row = await runner.dispatch("try_user", {"uid": uid})
    try:
        for config, payload in (
            (entry, project_worker_script(entry)),
            (account, row["snapshot"]),
        ):
            assert payload["notify"] == {
                "enabled": True,
                "if_send_statistic": False,
                "if_send_drop_statistics": False,
                "if_send_inventory": True,
                "push_log_mode": "关闭",
            }
            assert {"Notify", "custom_webhooks", "Notify_CustomWebhooks"}.isdisjoint(
                payload
            )
            assert "channel-private" not in json.dumps(payload)
            mounted = type(config).build(uid=config.uid, payload=payload)
            await mounted.activate()
            assert mounted.notify.if_send_drop_statistics is False
            assert mounted.notify.if_send_inventory is True
            assert mounted.notify.push_log_mode == "关闭"
    finally:
        await runner.dispatch("release_user", {"uid": uid})


class ProjectionScript(LeaseScript):
    class UnsafeReports(ConfigGroup):
        enabled: bool = False
        if_send_inventory: str = "account-B-only"
        push_log_mode: str = "https://example.invalid/account-B-only"

    notify: UnsafeReports = Field(default_factory=UnsafeReports)

    class Options(ConfigGroup):
        path: str = "local-settings.json"
        retries: list[int] = Field(default_factory=lambda: [1, 2])
        secret: SecretStr = SecretStr("script-secret")
        raw: Any = Field(default_factory=lambda: {"AccountShadow": "account-B-only"})

        @model_serializer(mode="wrap")
        def _dump(self, handler):
            return {**handler(self), "foreign": "account-B-only"}

    options: Options = Field(default_factory=Options)

    @model_serializer(mode="wrap")
    def _serialize(self, handler, info):
        # MaaEnd-compatible persist/export shape: never trust its renamed collection.
        raw = super()._serialize(handler, info)
        raw["UserData"] = raw.pop("users")
        return raw


@pytest.mark.asyncio
@pytest.mark.parametrize("as_group", [False, True])
async def test_startup_projection_only_exposes_account_after_lease(
    monkeypatch, tmp_path, as_group
):
    import json

    from app.core import Config
    from app.execution_session import remote_runner as host
    from app.execution_session.types import WorkerLaunchSpec

    _, entry, script, runner = await make_runner(ProjectionScript)
    first, second = tuple(script.users.values())
    account_a = entry.users[first.info.user_id]
    account_b = entry.users[second.info.user_id]
    account_a.info.config_path = "account-A-only"
    account_b.info.config_path = "account-B-only"
    await account_a.commit()
    await account_b.commit()

    setting = SimpleNamespace(
        Notify=SimpleNamespace(IfSendStatistic=False),
        Update=SimpleNamespace(ProxyAddress=""),
    )
    monkeypatch.setattr(Config, "setting", setting)
    monkeypatch.setattr(host, "sanitize_global_setting", lambda _: {})
    monkeypatch.setattr(host, "collect_service_plugins", lambda _: ("projection", []))
    child = SimpleNamespace(session=object(), stdin=Mock(), wait=AsyncMock())
    lease = SimpleNamespace(
        session=child.session, spawn_worker=AsyncMock(return_value=child)
    )
    drive = AsyncMock()
    monkeypatch.setattr(runner, "drive", drive)
    launch = WorkerLaunchSpec(tmp_path, tmp_path, tmp_path, tmp_path, tmp_path)
    await runner._run_worker(lease, "projection", launch, None)
    request = drive.await_args.args[1]
    startup = request["config"]
    assert startup["notify"] == {"enabled": False}
    assert {"UserData", "users"}.isdisjoint(startup)
    assert startup["options"] == {"path": "local-settings.json", "retries": [1, 2]}
    serialized = json.dumps(request)
    assert "script-secret" not in serialized
    assert "account-A-only" not in serialized and "account-B-only" not in serialized
    mounted = ProjectionScript.build(uid=entry.uid, payload=startup)
    await mounted.activate()
    assert mounted.options.path == entry.options.path and not mounted.users

    account_id, other_id = str(first.uid), str(second.uid)
    if as_group:
        response = await runner.dispatch("try_group", {"uids": [account_id]})
        assert set(response) == {account_id}
        snapshot = response[account_id]
    else:
        snapshot = await runner.dispatch("try_user", {"uid": account_id})
    assert snapshot["snapshot"]["info"]["config_path"] == "account-A-only"
    assert "account-B-only" not in json.dumps(snapshot)
    assert account_a.is_locked and not account_b.is_locked
    with pytest.raises(SessionUnavailable):
        await runner.dispatch("patch_user", {"uid": other_id, "patch": {}})
    await runner.dispatch("release_user", {"uid": account_id})
    assert not account_a.is_locked
    with pytest.raises(SessionUnavailable):
        await runner.dispatch("patch_user", {"uid": account_id, "patch": {}})
