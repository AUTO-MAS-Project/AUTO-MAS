"""远端账号配置和逐人设备票的生命周期。"""

from contextlib import ExitStack, contextmanager, nullcontext
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Annotated, Any, Literal
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from pydantic import Field, SecretStr, model_serializer

import app.core as core
from app.config import (
    ConfigAggregateError,
    ConfigCollection,
    ConfigGroup,
    DualKeyCollection,
    UiVisibility,
    collection,
    config_manager,
    ui,
    ui_visibility,
    virtual_field,
)
from app.core.game_manager import _GameManager
from app.core.plugin.extensions import GameAdapterRuntime
from app.execution_session.errors import SessionUnavailable, SessionUnsupported
from app.execution_session.types import WorkerLaunchSpec
from app.models.config import ScriptEntry, UserEntry
from app.models.config.game import GameDeviceEntry, GameEntry
from app.models.config.game_binding import GameBinding
from app.models.config.plugin import PluginRecord, PluginRegistryCollection
from app.models.config.queue import Webhook
from app.models.task import TaskItem, TaskScriptItem, TaskUserItem
from app.plugin.base.game import (
    DeviceSubscribeError,
    GameAdapterPlugin,
    GameControl,
    GameTypeDecl,
)
from app.task.game import acquire_configured_device
from app.task.runtime.clients import Accounts
from app.task.runtime.games import mount_client
from app.task.runtime.host import RemoteL3Runner
from app.task.runtime.services import WorkerPlugin
from app.task.user_expander import UserExpander, _run_with_task_config
from tests.support.history import store as store


class LeaseUser(UserEntry):
    class Options(ConfigGroup):
        show_game: bool = True
        width: int = 1280

    options: Options = Field(default_factory=Options)

    @ui_visibility("game.game_id")
    def _game_visibility(self):
        return UiVisibility.SHOW if self.options.show_game else UiVisibility.HIDE

    @virtual_field("game.expect")
    def _get_game_expect(self):
        return {"width": self.options.width}


class LeaseScript(ScriptEntry):
    users: ConfigCollection[LeaseUser] = collection(LeaseUser)


class HiddenGameScript(LeaseScript):
    game: Annotated[GameBinding, ui(visibility=UiVisibility.HIDE)] = Field(
        default_factory=GameBinding
    )


class ClientDevice(GameDeviceEntry):
    pass


class LeaseClient(GameEntry):
    class Info(GameEntry.Info):
        arguments: list[str] = Field(default_factory=list)

    info: Info = Field(default_factory=Info)
    devices: DualKeyCollection[ClientDevice] = collection(
        ClientDevice, collection_type=DualKeyCollection
    )


class ClientBoundary(GameControl):
    """保留真实设备订阅和锁；不触发厂商进程。"""

    async def refresh(self):
        pass

    async def open(self, device_uid, *, ticket):
        self.check_subscription(device_uid, ticket)

    close = show = hide = minimize = maximize = open


async def register_client(monkeypatch):
    async def search():
        return []

    class ClientAdapter(GameAdapterPlugin):
        game_type_key = "lease_client"
        decl = GameTypeDecl(LeaseClient, ClientDevice, ClientBoundary, search)

    registry = PluginRegistryCollection.build()
    await registry.activate()
    uid = registry.add(PluginRecord, payload={"info": {"plugin_name": "lease_client"}})
    await registry.commit()
    record = registry[uid]
    record._plugin_cls = ClientAdapter
    monkeypatch.setattr(core.Config, "plugin_registry", registry)
    monkeypatch.setattr(core.Plugin, "game_types", {})
    await GameAdapterRuntime(ClientAdapter(record=record)).system_enable()


def install_games(monkeypatch, games, manager):
    monkeypatch.setitem(config_manager._collections, "games", games)
    monkeypatch.setattr(core.Config, "GameConfig", games)
    monkeypatch.setattr(core, "GameManager", manager)


async def add_game(games, *, kind="client"):
    key = games.add(
        LeaseClient if kind == "client" else GameEntry,
        payload={"info": {"type": kind, "concurrent_execution": True}},
    )
    await games.commit()
    game = games[key]
    device = game.devices.add(ClientDevice if kind == "client" else GameDeviceEntry)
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


def _account_write(view, group, field, value):
    return {
        "epoch": view["epoch"],
        "owner": "account-write",
        "locks": [view["ticket"]] if view.get("ticket") else [],
        "lease": view["lease"],
        "leases": [view["lease"]],
        "node": view["tree"]["node"],
        "seq": 1,
        "field": [group, field],
        "value": value,
    }


class Loopback:
    def __init__(self, runner):
        self.runner = runner
        self.statistics = set()

    async def call(self, method, **data):
        return await self.runner.dispatch(method, data)

    def close_owner(self, epoch, owner):
        pass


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
    ("grouped", "bindings", "write_status", "different_device"),
    [
        pytest.param(False, ("client",), False, False, id="single-no-parent-device"),
        pytest.param(True, ("client", "client"), False, False, id="serial-same-client"),
        pytest.param(
            False, ("client", "client"), False, False, id="serial-fresh-authority"
        ),
        pytest.param(False, ("client", "wide"), False, False, id="changed-expect"),
        pytest.param(False, ("busy", "hidden"), False, False, id="local-failure"),
        pytest.param(
            True, ("@parent", "client"), False, False, id="parent-inheritance"
        ),
        pytest.param(
            True, ("hidden", "disabled"), False, False, id="hidden-and-disabled"
        ),
        pytest.param(False, ("client",), True, False, id="status-after-rebinding"),
        pytest.param(False, ("client",), True, True, id="resolved-device-stays-local"),
    ],
)
async def test_worker_dispatch_passes_leased_client_device(
    config_loopback, monkeypatch, grouped, bindings, write_status, different_device
):
    host_games = ConfigCollection.build([GameEntry])
    child_games = ConfigCollection.build([GameEntry])
    await host_games.activate()
    await child_games.activate()
    host_manager, child_manager = _GameManager(), _GameManager()
    install_games(monkeypatch, host_games, host_manager)
    await register_client(monkeypatch)
    monkeypatch.setattr(core.Config, "ScriptConfig", {})
    task, entry, script, runner = await make_runner()
    users = tuple(script.users.values())[: len(bindings)]
    client, client_device = await add_game(host_games)
    subscribed = AsyncMock()
    if "busy" in bindings:
        subscribed.side_effect = DeviceSubscribeError("客户端安装目录被占用")
        monkeypatch.setattr("app.task.history_core.History.record", AsyncMock())
    monkeypatch.setattr(ClientBoundary, "_on_device_subscribed", subscribed)
    type_key = host_manager.game_type_key(client)
    assert type_key == "lease_client"
    resolved_device = client_device
    if different_device:
        resolved_device = client.devices.add(
            ClientDevice, payload={"info": {"index": "alternate"}}
        )
        await client.devices.commit()
        reserve = runner.games.reserve

        async def reserve_current(key, owner, *, subscriber, usage):
            # 模拟已有解析方给出的本轮不同设备；继续用实际设备租约，不改账号快照。
            resolved_owner = SimpleNamespace(
                game=SimpleNamespace(game_id=client.uid, device_id=resolved_device),
                _ui_visibility=owner._ui_visibility,
            )
            return await reserve(
                key, resolved_owner, subscriber=subscriber, usage=usage
            )

        monkeypatch.setattr(runner.games, "reserve", reserve_current)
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
        elif binding == "wide":
            account.options.width = 1920
        elif binding == "disabled":
            account.info.enabled = False
        await account.commit()
    before = entry.model_dump(context={"audience": "export"})
    calls = []
    launch_arguments = []
    # 回环共用一个解释器，只有主机处理 RPC 时可访问完整插件注册表。
    host_plugin = core.Plugin

    @contextmanager
    def host_context():
        with monkeypatch.context() as patch:
            install_games(patch, host_games, host_manager)
            patch.setattr(core, "Plugin", host_plugin)
            yield

    class GameLoopback(Loopback):
        async def call(self, method, **data):
            calls.append((method, data.get("uid")))
            if method == "cfg.write":
                assert data["field"] == ["info", "proxy_status"]
                assert data["value"] == "完成"
            with host_context():
                if method == "acquire_user_game" and bindings == ("client", "client"):
                    # 同一段占用只取一次快照，不能在两个账号之间释放设备。
                    argument = "first" if data["uid"] == str(users[0].uid) else "second"
                    await host_manager.update(
                        client.uid, {"info": {"arguments": [argument]}}
                    )
                return await super().call(method, **data)

    runner._bind_game("script", parent_frame)
    install_games(monkeypatch, child_games, child_manager)
    monkeypatch.setattr(core, "Plugin", WorkerPlugin())
    scope = ExitStack()
    worker_entry = LeaseScript.build(uid=entry.uid, payload={"game": before["game"]})
    accounts = Accounts(
        config_loopback(GameLoopback(runner), runner),
        LeaseUser,
        script_entry=worker_entry,
    )
    await mount_client(parent_frame, client=accounts.config, scope=scope)
    await worker_entry.activate()
    parent_ticket, inherited = await acquire_configured_device(
        worker_entry, subscriber_id=task.uid, usage="托管"
    )
    by_user = dict(zip((user.uid for user in users), bindings, strict=True))

    overlay_callbacks = []

    @LeaseUser.connect(phase="runtime", group="game", field="device_id")
    async def local_binding_effect(sender, event):
        if different_device and sender.parent and sender.parent.parent is worker_entry:
            overlay_callbacks.append(event.field)
            # 与下方真正 L4 写入相同：如果补绑先写了这个结果，后续就会被当作无变化。
            sender.info.proxy_status = "完成"
            await sender.commit()

    class GroupExpander(UserExpander):
        def build_worker(self, user, config, *, device=None):
            assert entry.users[user.info.user_id].is_locked
            if not grouped and bindings == ("client", "client") and user is users[1]:
                assert not entry.users[users[0].info.user_id].is_locked
                assert ("release_user", str(users[0].uid)) in calls
                assert ("release_user_game", str(users[0].uid)) not in calls
                assert client.is_locked
            binding = by_user[user.uid]
            assert binding != "disabled"
            if device is not None:
                assert child_manager.game_type_key(device.control.config) == type_key
            if binding == "@parent":
                assert inherited is not None and device is inherited
            elif binding == "hidden":
                assert device is None and not client.is_locked
            else:
                assert device is not None and device.device_uid == resolved_device
                # 本轮订阅可指向解析后的设备，配置读取仍应与宿主和导出一致。
                assert config.game.device_id == client_device
                assert config.game.model_dump()["device_id"] == client_device
                assert device.control.config is child_games[client.uid]
                launch_arguments.append(device.control.config.info.arguments)
                assert config.game.game_id == client.uid
                assert client.is_locked
            return SimpleNamespace(expander=self, user_info=user, user_config=config)

        async def spawn(self, worker):
            if different_device:
                # 仅装配设备，不运行可能污染结果基线的配置回调。
                assert not overlay_callbacks
                assert worker.user_config.info.proxy_status == ""
                assert (
                    entry.users[worker.user_info.info.user_id].info.proxy_status == ""
                )
            if write_status:
                worker.user_config.info.proxy_status = "完成"
                await worker.user_config.commit()
            await worker.user_info.set_state(status="完成")

    expander = GroupExpander(script, worker_entry, device=inherited)
    expander.account_scope = accounts.open
    expander.account_game_scope = accounts.game
    try:
        async with accounts.group(users) if grouped else nullcontext({}) as snapshots:
            assert not client.is_locked and client.uid not in child_games
            expander.group_entries = snapshots
            await _run_with_task_config(
                expander, lambda: expander.dispatch_users(users)
            )
            assert [user.status for user in users] == [
                {"disabled": "跳过", "busy": "异常"}.get(b, "完成") for b in bindings
            ]
            assert not client.is_locked
            assert client.uid not in child_games
            if grouped:
                assert child_manager.game_type_key(child_games[parent.uid]) == type_key
                assert all(account.is_locked for account in entry.users.values())
    finally:
        if parent_ticket is not None:
            await child_manager.unsubscribe(parent_ticket)
        scope.close()
        with host_context():
            await runner.games.release("script")

    if grouped:
        assert parent.uid not in child_games
    if bindings == ("client", "client"):
        assert launch_arguments == [["first"], ["first"]]
    if "wide" in bindings:
        assert [call.args[1] for call in subscribed.await_args_list] == [
            {"width": 1280},
            {"width": 1920},
        ]
    lease_methods = ("acquire_user_game", "release_user_game")
    assert [call for call in calls if call[0] in lease_methods] == [
        (method, str(user.uid))
        for user in (users[:1] if bindings == ("client", "client") else users)
        if by_user[user.uid] in ("client", "wide", "busy")
        for method in lease_methods
    ]
    assert [uid for method, uid in calls if method == "release_user"] == [
        str(user.uid) for user in (reversed(users) if grouped else users)
    ]
    assert sum(method == "cfg.commit" for method, _ in calls) == int(write_status)
    if write_status:
        row = before["users"]["data"][users[0].info.user_id]
        row["info"]["proxy_status"] = "完成"
    assert entry.model_dump(context={"audience": "export"}) == before
    assert not any(account.is_locked for account in entry.users.values())
    assert not any(game.is_locked for game in host_games.values())
    assert not any(game.is_locked for game in child_games.values())
    assert not worker_entry.users and not runner.games.tickets


@pytest.mark.asyncio
@pytest.mark.parametrize("group", [False, True])
@pytest.mark.parametrize("stage", ["plan", "device"])
async def test_first_resource_failure_persists_once_before_release(
    config_loopback, group, stage, store, monkeypatch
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

    reason = "引用的计划已删除" if stage == "plan" else "客户端设备申请失败"

    if stage == "plan":
        from app.models.config.plan import PlanEntry

        plans = ConfigCollection.build([PlanEntry])
        await plans.activate()
        monkeypatch.setitem(config_manager._collections, "PlanConfig", plans)
        key = plans.add(PlanEntry)
        await plans.commit()
        account = entry.users[first.info.user_id]
        account.info.plan_id = key
        await account.commit()
        # 配置绑定后、执行器领取账号前计划已不可用。
        monkeypatch.setattr(
            core.Config, "PlanConfig", ConfigCollection.build([PlanEntry])
        )

    reserve = AsyncMock(side_effect=DeviceSubscribeError(reason))
    monkeypatch.setattr(runner.games, "reserve", reserve)
    accounts = Accounts(config_loopback(Loopback(runner), runner), LeaseUser)

    async def try_device():
        reserve.assert_not_awaited()
        async with accounts.game(first):
            pytest.fail("设备预约失败后仍进入了任务")

    if group:
        async with accounts.group((first, second)) as entries:
            if stage == "device":
                with pytest.raises(SessionUnsupported, match=reason):
                    await try_device()
            else:
                assert first.info.user_id not in entries
            assert not entry.users[first.info.user_id].is_locked
            other = entries[second.info.user_id]
            other.info.last_result = "继续"
            await other.commit()
            assert entry.users[second.info.user_id].info.last_result == "继续"
    else:
        with pytest.raises(SessionUnsupported, match=reason):
            async with accounts.open(first):
                await try_device()
    if stage == "plan":
        reserve.assert_not_awaited()
    else:
        reserve.assert_awaited_once()
    assert not entry.users[first.info.user_id].is_locked
    assert not runner.games.tickets
    with pytest.raises(SessionUnavailable):
        await runner.dispatch("user_history", {"uid": uid, "records": [{}]})
    await runner.config.close()

    today = datetime.now(timezone.utc).date()
    buckets = await store.search(start_date=today, end_date=today, mode="DAILY")
    (item,) = buckets[today.isoformat()][first.info.name].index
    result = await store.get_detail(record_id=item.id)
    assert result.status == "error"
    assert reason in result.message
    assert result.script_name == script.info.name
    assert result.attachments == []
    assert not any(account.is_locked for account in entry.users.values())


@pytest.mark.asyncio
@pytest.mark.parametrize("as_group", [False, True])
async def test_worker_report_flags_survive_without_notification_channels(
    config_loopback, as_group
):
    import json

    from app.models.notification import report_view
    from app.task.runtime.host import project_worker_script

    class Reports(UserEntry.Notify):
        if_send_statistic: bool = False
        plugin_defined_toggle: bool = True
        if_send_drop_statistics: bool = True
        if_send_inventory: bool = False
        if_send_six_star: bool = False
        push_log_mode: Literal["关闭", "逐条", "汇总"] = "汇总"

    class ReportUser(UserEntry):
        notify: Reports = Field(default_factory=Reports)
        Notify_CustomWebhooks: ConfigCollection[Webhook] = collection(Webhook)

        @model_serializer(mode="wrap")
        def _serialize(self, handler, info):
            raw = super()._serialize(handler, info)
            # 已有专项在自定义导出中无条件弹出并改名；仍须看见原完整结构。
            raw["Notify_CustomWebhooks"] = raw.pop("custom_webhooks")
            raw["delivery_copy"] = raw["notify"]
            raw["info"]["delivery_copy"] = raw["notify"]
            return raw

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
        config.notify.if_send_six_star = True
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

    expected = {
        "enabled": True,
        "if_send_statistic": False,
        "plugin_defined_toggle": True,
        "if_send_drop_statistics": False,
        "if_send_inventory": True,
        "if_send_six_star": True,
        "push_log_mode": "关闭",
    }

    class ReportsBridge(Loopback):
        async def call(self, method, **data):
            result = await super().call(method, **data)
            if method in ("try_group", "try_user"):
                row = result[str(first.uid)] if method == "try_group" else result
                self.view = row["view"]
                assert "snapshot" not in row and "report_policy" not in row
                assert report_view.task_policy(account) == expected
                assert "channel-private" not in json.dumps(row)
                assert "delivery_copy" not in json.dumps(row)
            return result

    config = project_worker_script(entry)
    assert report_view.SOURCE_GROUPS.isdisjoint(config)
    assert "channel-private" not in json.dumps(config)
    bridge = config_loopback(ReportsBridge(runner), runner)
    accounts = Accounts(bridge, ReportUser)
    async with accounts.group((first,)) if as_group else accounts.open(first) as leased:
        mounted = leased[first.info.user_id] if as_group else leased
        assert mounted.notify.if_send_drop_statistics is False
        assert mounted.notify.if_send_inventory and mounted.notify.if_send_six_star
        assert mounted.notify.push_log_mode == "关闭"
        assert not mounted.notify.to_address and not mounted.notify.server_chan_key
        request = _account_write(
            view=bridge.view, group="notify", field="if_send_inventory", value=False
        )
        denied = await runner.dispatch("cfg.write", request)
        assert denied["effect"] == "rejected" and denied["errors"]
    assert account.notify.if_send_inventory


@pytest.mark.asyncio
async def test_class_observer_uses_account_lease_at_signal_time(config_loopback):
    from app.config.core.remote import transaction_bridge
    from app.task.runtime.config_client import ConfigClient

    task, entry, script, runner = await make_runner()
    first, second = script.users.values()
    host = entry.users[first.info.user_id]
    other = entry.users[second.info.user_id]
    ticket = await entry.lock_x(cascade=False)
    view = runner.config.attach(entry, current=lambda: True, token=ticket.token)
    bridge = config_loopback(Loopback(runner), runner)
    client = ConfigClient(bridge)
    token = transaction_bridge.set(client)
    try:
        local = client.mount(type(entry), view)
        accounts = Accounts(bridge, type(host), script_entry=local)
        events = []

        @type(host).connect(group="options", field="width")
        def reject(sender, event):
            events.append((sender.uid, event.value))
            raise ValueError("拒绝修改")

        async with accounts.open(first) as current:
            assert local.users[current.uid] is current
            with pytest.raises(SessionUnavailable):
                local.users.set_order([current.uid])
            with pytest.raises(SessionUnavailable):
                local.users.add(type(host), source_uid=other.uid)
            assert list(local.model_dump()["users"]["data"]) == [str(current.uid)]
            current.options.width = 5001
            with pytest.raises(ConfigAggregateError):
                await current.commit()
            assert current.options.width == host.options.width == 1280
            # 另一账号未租用，送达它的类信号不能向当前执行器透露任何值。
            other.options.width = 1500
            await other.commit()
        assert not local.users
        assert events == [(host.uid, 5001)]
    finally:
        transaction_bridge.reset(token)
        await entry.unlock(ticket)
        await runner._cleanup.aclose()


@pytest.mark.asyncio
async def test_worker_signal_targets_follow_policy_and_account_lease(
    config_loopback, monkeypatch
):
    from app.core.notify.manager import NotificationManager
    from app.models.config import GlobalConfig
    from app.models.notification import NotifyPayload
    from app.models.notification.channel import DispatchResult, NotifyTarget
    from app.task.runtime.clients import Notifications

    class Reports(UserEntry.Notify):
        if_send_statistic: bool = True

    class ReportUser(UserEntry):
        notify: Reports = Field(default_factory=Reports)

    class ReportScript(ScriptEntry):
        users: ConfigCollection[ReportUser] = collection(ReportUser)

    task, entry, script, runner = await make_runner(ReportScript, ReportUser)
    first, second = script.users.values()
    account = entry.users[first.info.user_id]
    account.notify.enabled = True
    await account.commit()
    setting = GlobalConfig.build()
    await setting.activate()
    monkeypatch.setattr(core.Config, "setting", setting)
    host = NotificationManager()
    monkeypatch.setattr(core, "Notify", host)
    personal = NotifyTarget()
    global_target = NotifyTarget()
    monkeypatch.setattr(host, "user_target", Mock(return_value=personal))
    monkeypatch.setattr(host, "global_target", Mock(return_value=global_target))
    delivery = AsyncMock(return_value=DispatchResult(queued=True))
    monkeypatch.setattr(host, "dispatch_task_notification", delivery)
    bridge = config_loopback(Loopback(runner), runner)
    accounts = Accounts(bridge, ReportUser)
    notify = Notifications(bridge, global_statistics=False)
    payload = NotifyPayload(title="维护", text="跳过")
    setting.Notify.SendTaskResultTime = "不推送"
    await setting.commit()
    assert not notify.failure_targets()
    async with accounts.open(first) as mounted:
        targets = notify.user_statistic_targets(mounted)
        assert targets
        assert (await notify.dispatch_task_notification(payload, targets)).queued
        delivery.assert_awaited_once_with(payload, [personal], task_info=task)
        host.user_target.assert_called_with(account)
    assert not notify.user_statistic_targets(mounted)
    async with accounts.open(second) as other:
        assert not notify.user_statistic_targets(other)
        with pytest.raises(SessionUnavailable, match="账号租约已失效"):
            await notify.dispatch_task_notification(payload, targets)
    setting.Notify.SendTaskResultTime = "仅失败时"
    await setting.commit()
    failure = notify.failure_targets()
    assert failure
    await notify.dispatch_task_notification(payload, failure)
    host.global_target.assert_called_once_with(
        include_system=True, system_timeout_seconds=10
    )
    delivery.assert_awaited_with(payload, [global_target], task_info=task)
    setting.Notify.SendTaskResultTime = "不推送"
    await setting.commit()
    assert await notify.dispatch_task_notification(payload, failure) == DispatchResult()
    assert delivery.await_count == 2


class ProjectionScript(LeaseScript):
    class UnsafeReports(ConfigGroup):
        enabled: bool = False
        if_send_six_star: Annotated[bool, ui(secret=True)] = True
        if_send_drop_statistics: Annotated[
            bool, ui(visibility=lambda _: UiVisibility.MASKED)
        ] = True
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
    from app.execution_session.types import WorkerLaunchSpec
    from app.task.runtime import host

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
    monkeypatch.setattr(
        host, "collect_service_plugins", lambda _: ("projection", [], None)
    )
    child = SimpleNamespace(session=object(), stdin=Mock(), wait=AsyncMock())
    lease = SimpleNamespace(
        session=child.session, spawn_worker=AsyncMock(return_value=child)
    )
    drive = AsyncMock()
    monkeypatch.setattr(runner, "drive", drive)
    launch = WorkerLaunchSpec(tmp_path, tmp_path, tmp_path, tmp_path, tmp_path)
    await runner._run_worker(lease, "projection", launch, None)
    request = drive.await_args.args[1]
    assert "config" not in request and "report_policy" not in request
    startup = host.project_worker_script(entry)
    assert "notify" not in startup
    assert host.report_view.task_policy(entry) == {"enabled": False}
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
    assert "account-A-only" not in json.dumps(snapshot)
    assert "account-B-only" not in json.dumps(snapshot)
    read = _account_write(
        view=snapshot["view"], group="info", field="config_path", value=None
    )
    response = await runner.dispatch("cfg.read", {**read, "owner": "reader"})
    assert response["value"] == "account-A-only"
    assert account_a.is_locked and not account_b.is_locked
    write = _account_write(
        view=snapshot["view"], group="info", field="last_result", value="已受理"
    )
    assert not (await runner.dispatch("cfg.write", write))["errors"]
    accepted = await runner.dispatch("cfg.commit", {**write, "seq": 2})
    assert not accepted["errors"] and account_a.info.last_result == "已受理"
    denied = await runner.dispatch("cfg.write", {**write, "node": other_id, "seq": 3})
    assert denied["effect"] == "rejected" and denied["errors"]
    assert account_b.info.last_result != "已受理"
    await runner.dispatch(
        "release_user", {"uid": account_id, "lease": snapshot["view"]["lease"]}
    )
    assert not account_a.is_locked
    with pytest.raises(SessionUnavailable):
        await runner.dispatch("cfg.write", {**write, "seq": 4})


@pytest.mark.asyncio
async def test_runtime_view_preserves_results_and_scheduler_ownership(
    config_loopback,
):
    from app.task.runtime import mirror
    from app.task.runtime.config_client import ConfigClient
    from app.utils.common.log_flow.observation import Node, NodeAttribute

    task, entry, script, runner = await make_runner()
    client = ConfigClient(config_loopback(Loopback(runner), runner))
    local_task, local = mirror.restore(mirror.snapshot(script, runner.config), client)
    user = next(iter(local.users.values()))
    original = user.info.user_id

    assert local_task.scripts[local.uid] is local
    assert local_task.current.index == script.uid
    await script.set_log("本次托管")
    assert local_task.current.log == "本次托管"
    summary = task.info.result
    task.scripts.add(TaskScriptItem, payload={"info": {"name": "其他托管"}})
    await task.scripts.commit()
    assert "其他托管" in task.info.result and local_task.info.result == summary
    assert local_task.info.status == task.info.status
    await task.set_state(status="cancelled")
    assert local_task.info.status == "cancelled"
    with pytest.raises(SessionUnavailable):
        local_task.info.status = "running"
    assert task.info.status == "cancelled"

    with pytest.raises(SessionUnavailable):
        user.info.user_id = str(uuid4())
    with pytest.raises(SessionUnavailable):
        await user.update(
            TaskUserItem.model_validate({"info": {"user_id": str(uuid4())}})
        )
    with pytest.raises(SessionUnavailable):
        local.users.remove(user.uid)
    with pytest.raises(ValueError):
        local.current.index = uuid4()
    await user.set_state(status="执行中")
    assert local_task.uid == task.uid and original in entry.users
    assert script.users[user.uid].info.user_id == original
    assert script.users[user.uid].status == "执行中"
    node = Node(
        sequence=1,
        node_type="progress",
        text="task",
        source="push",
        attributes=(NodeAttribute(key="count", value=7),),
    )
    await user.publish_log_analysis(nodes=(node,), close_reason="complete")
    assert user.log_analysis.nodes == script.users[user.uid].log_analysis.nodes
    assert user.log_analysis.nodes[0].attributes[0].value == 7


@pytest.mark.asyncio
async def test_worker_preserves_typed_operations_on_the_original_lease(
    config_loopback, monkeypatch, tmp_path
):
    from collections.abc import Mapping, Sequence
    from decimal import Decimal
    from io import BytesIO
    from pathlib import Path

    from pydantic import (
        AfterValidator,
        BaseModel,
        HttpUrl,
        PrivateAttr,
        RootModel,
        field_serializer,
        field_validator,
    )

    from app.config import Trigger
    from app.execution_session.protocol import encode, read_frame
    from app.task.runtime import host
    from app.task.runtime.config_client import ConfigClient

    class Record(BaseModel):
        delay_ms: int = 0
        timeout_ms: int = Field(default=0, le=60)
        _unit: str = PrivateAttr(default="s")

        @field_validator("timeout_ms")
        @classmethod
        def milliseconds(cls, value):
            return value * 1000

        def model_post_init(self, context):
            self.delay_ms *= 1000
            self._unit = "ms"

        @field_serializer("delay_ms", "timeout_ms")
        def to_seconds(self, value):
            return value // 1000

    class PrivateRecord(BaseModel):
        count: int = Field(default=3, serialization_alias="total")
        key: SecretStr = Field(
            default=SecretStr("private"), serialization_alias="credential"
        )
        token: Annotated[str, ui(secret=True)] = "private"

    class DailyCounts(RootModel[dict[str, PrivateRecord]]):
        pass

    class Attachment(BaseModel):
        count: int = 0
        blob: bytes = b""
        size_bytes: Annotated[
            int, Field(ge=0, le=8), AfterValidator(lambda kib: kib * 1024)
        ] = 0

        @field_serializer("size_bytes")
        def to_kib(self, value):
            return value // 1024

    class Progress(ConfigGroup):
        limit: int = Field(default=1, serialization_alias="max")
        cursor: Annotated[int, ui(visibility=UiVisibility.HIDE)] = 0
        records: list[Record] = Field(default_factory=list)
        mixed_scalar: Decimal | str = "plain"
        measurement: float = 0
        private: PrivateRecord = Field(default_factory=PrivateRecord)
        variants: dict[int, dict[str, int] | PrivateRecord] = Field(
            default_factory=lambda: {
                7: {"steps": 3, "remaining": 2},
                8: PrivateRecord(),
            }
        )
        recent: list[PrivateRecord | dict[str, int]] = Field(
            default_factory=lambda: [PrivateRecord(count=4), {"steps": 5}]
        )
        counts: DailyCounts = Field(
            default_factory=lambda: DailyCounts({"today": PrivateRecord(count=6)})
        )
        history: Mapping[str, Sequence[PrivateRecord]] = Field(
            default_factory=lambda: {"today": [PrivateRecord(count=5)]}
        )
        attachment: Attachment = Field(default_factory=Attachment)
        mixed: dict[str | int, int] = Field(default_factory=dict)
        credential: Annotated[str, ui(secret=True)] = ""
        masked: Annotated[str, ui(visibility=UiVisibility.MASKED)] = ""
        directory: Path | None = None
        ignored: str = Field(default="", exclude=True)
        opaque: Any = None
        action: Trigger = None

        @field_validator("cursor")
        @classmethod
        def check_cursor(cls, value, info):
            if not 0 <= value <= info.data["limit"]:
                raise ValueError("进度超出本轮范围")
            return value

    class ProgressUser(UserEntry):
        class Detail(ConfigGroup):
            show: bool = False
            label: str = "initial"
            site: HttpUrl = HttpUrl("https://example.invalid/")

        progress: Progress = Field(default_factory=Progress)
        detail: Detail = Field(default_factory=Detail)

        @ui_visibility("detail.label")
        def show_label(self):
            return UiVisibility.SHOW if self.detail.show else UiVisibility.MASKED

    class ProgressScript(ScriptEntry):
        progress: Progress = Field(default_factory=Progress)
        users: ConfigCollection[ProgressUser] = collection(ProgressUser)

    task, entry, script, _ = await make_runner(ProgressScript, ProgressUser)
    user = next(iter(script.users.values()))
    account = entry.users[user.info.user_id]
    for config in (entry, account):
        config.progress.limit = 7
        config.progress.attachment = Attachment(count=1, blob=b"original")
        config.progress.mixed = {1: 2, "1": 3}
        await config.commit()
    monkeypatch.setattr(core.Config, "ScriptConfig", {str(entry.uid): entry})
    setting = SimpleNamespace(
        Notify=SimpleNamespace(IfSendStatistic=False),
        Update=SimpleNamespace(ProxyAddress=""),
    )
    monkeypatch.setattr(core.Config, "setting", setting)
    monkeypatch.setattr(host, "sanitize_global_setting", lambda _: {})
    monkeypatch.setattr(
        host, "collect_service_plugins", lambda _: ("progress", [], None)
    )
    child = SimpleNamespace(session=object(), stdin=Mock(), wait=AsyncMock())
    lease = SimpleNamespace(
        session=child.session, spawn_worker=AsyncMock(return_value=child)
    )
    writes = []
    assignments = []

    class WireLoopback(Loopback):
        async def call(self, method, **data):
            message = read_frame(BytesIO(encode({"type": method, "data": data})))
            result = await super().call(method, **message["data"])
            if method == "cfg.write":
                assignments.append(data["value"])
            if method == "cfg.commit":
                writes.append(message["data"])
            return read_frame(BytesIO(encode({"type": "reply", "value": result})))[
                "value"
            ]

    class Report(BaseModel):
        progress: Progress

    async def verify(local, locked):
        original = locked.progress
        previous = local.progress
        report = Report(progress=previous)
        assert (
            report.model_dump_json(
                include={"progress": {"limit"}},
                by_alias=True,
                context={"audience": "export"},
            )
            == '{"progress":{"max":7}}'
        )
        for exported in (
            previous.model_dump(),
            report.model_dump(context={"label": "report"})["progress"],
            local.model_dump(mode="python")["progress"],
            previous.model_dump(mode="json"),
        ):
            assert exported["limit"] == 7
            assert exported["private"] == {"count": 3}
            assert list(exported["variants"].values()) == [
                {"steps": 3, "remaining": 2},
                {"count": 3},
            ]
            assert exported["recent"] == [{"count": 4}, {"steps": 5}]
            assert exported["history"] == {"today": [{"count": 5}]}
            assert exported["counts"] == {"today": {"count": 6}}

        exported = previous.model_dump(by_alias=True, include={"limit", "recent"})
        assert exported == {"max": 7, "recent": [{"total": 4}, {"steps": 5}]}
        assert previous.model_dump(include={"recent": {1}}) == {
            "recent": [{"steps": 5}]
        }
        assert (
            previous.model_dump_json(
                by_alias=True, include={"private"}, context={"audience": "export"}
            )
            == '{"private":{"total":3}}'
        )

        local.progress.cursor = 1
        local.progress.limit = 10
        local.progress.cursor = 9
        assert local.progress.cursor == original.cursor == 0
        await local.commit()
        assert assignments[-3:] == [1, 10, 9]
        assert locked.is_locked and locked.progress is original
        assert local.progress is previous and previous.cursor == original.cursor == 9

        local.progress.records = [Record(delay_ms=2, timeout_ms=3)]
        local.progress.attachment = Attachment(count=2, blob=b"updated", size_bytes=2)
        local.progress.mixed = {1: 4, "1": 2}
        local.progress.mixed_scalar = Decimal("1.25")
        await local.commit()
        for value in (original, previous):
            record = value.records[0]
            assert record.delay_ms == 2000 and record._unit == "ms"
            assert record.timeout_ms == 3000
            assert record.model_dump() == {"delay_ms": 2, "timeout_ms": 3}
            assert value.attachment == Attachment(
                count=2, blob=b"updated", size_bytes=2
            )
            assert value.attachment.size_bytes == 2048
            assert value.mixed == {1: 4, "1": 2}
            assert type(value.mixed_scalar) is Decimal
        local.progress.mixed_scalar = "1.25"
        await local.commit()
        assert type(original.mixed_scalar) is str and previous.mixed_scalar == "1.25"

        local.progress.cursor = 11
        local.progress.limit = 20
        with pytest.raises(ConfigAggregateError):
            await local.commit()
        # 经真实会话对象重发相同序号不能重复触发校验。
        request = writes[-1]
        receipt = await runner.dispatch("cfg.commit", request)
        assert receipt["errors"] and receipt["effect"] == "partial"
        assert receipt["items"] == [{"index": 0, "ok": False}, {"index": 1, "ok": True}]
        assert await runner.dispatch("cfg.status", request) == receipt
        with pytest.raises(SessionUnavailable):
            await runner.dispatch(
                "cfg.write", {**request, "field": ["progress", "limit"], "value": 0}
            )
        assert original.limit == previous.limit == 20
        assert original.cursor == previous.cursor == 9
        request = {**request, "owner": uuid4().hex, "seq": 0}
        for name in ("credential", "masked", "ignored", "opaque", "action", "unknown"):
            request = {
                **request,
                "seq": request["seq"] + 1,
                "field": ["progress", name],
                "value": "private",
            }
            reply = await runner.dispatch("cfg.write", request)
            assert reply["errors"] and "private" not in str(reply["errors"])
        assert original.credential == "" and original.masked == ""

    async def drive(process, request):
        assert script.task_info is task
        bridge = config_loopback(WireLoopback(runner), runner)
        client = ConfigClient(bridge)
        local = client.mount(ProgressScript, request["script_view"])
        await verify(local, entry)
        async with Accounts(bridge, ProgressUser, script_entry=local).open(user) as row:
            await verify(row, account)
            assert row._ui_visibility("detail", "label") == UiVisibility.MASKED
            assert "label" not in row.detail.model_dump()
            row.detail.show = True
            await row.commit()
            row.detail.label = "visible"
            await row.commit()
            assert row.detail.label == row.detail.model_dump()["label"] == "visible"
            await row.update(ProgressUser.build(detail={"label": "updated"}))
            assert row.detail.label == account.detail.label == "updated"
            await row.update(row.validate_update({"detail": {"label": "validated"}}))
            assert row.detail.label == account.detail.label == "validated"
            row.detail.show = False
            await row.commit()
            assert "label" not in row.detail.model_dump()

            rejected = []

            @row.connect(phase="runtime", group="detail", field="site")
            async def reject_site(sender, event):
                rejected.append(event.value)
                raise ValueError("地址不可用")

            original = account.detail.site
            row.detail.site = "https://example.invalid/reject"
            with pytest.raises(ConfigAggregateError):
                await row.commit()
            assert rejected == [HttpUrl("https://example.invalid/reject")]
            assert row.detail.site == account.detail.site == original
            assert row.detail.model_dump(exclude={"show": ...}) == {"site": original}
        with pytest.raises(SessionUnavailable):
            row.progress.limit = 2
        await runner.config.close()

    ticket = await entry.lock_x(cascade=False)
    runner = RemoteL3Runner(script, entry)
    monkeypatch.setattr(runner, "drive", drive)
    launch = WorkerLaunchSpec(tmp_path, tmp_path, tmp_path, tmp_path, tmp_path)
    try:
        await runner._run_worker(lease, "progress", launch, None)
    finally:
        await entry.unlock(ticket)
    assert not entry.is_locked and not account.is_locked


@pytest.mark.asyncio
@pytest.mark.parametrize("normalize", [False, True])
async def test_host_returns_normalized_value_or_raises_at_commit(
    config_loopback,
    normalize,
):
    task, entry, script, runner = await make_runner()
    user = next(iter(script.users.values()))
    host = entry.users[user.info.user_id]

    @host.connect(phase="runtime", group="info", field="proxy_status")
    async def refuse(sender, event):
        if not normalize:
            raise ValueError("宿主拒绝本次提交")
        if event.value == "已提交":
            sender.info.proxy_status = "宿主变换"
            await sender.commit()

    async with Accounts(config_loopback(Loopback(runner), runner), LeaseUser).open(
        user
    ) as local:
        local.info.last_result = "已提交"
        local.info.proxy_status = "已提交"
        if normalize:
            await local.commit()
            assert local.info.proxy_status == host.info.proxy_status == "宿主变换"
        else:
            with pytest.raises(ConfigAggregateError):
                await local.commit()
            assert local.info.proxy_status == host.info.proxy_status == ""
            local.info.last_result = "继续"
            await local.commit()
            assert host.info.last_result == "继续"
    assert script.task_info is task and not host.is_locked
    await runner.config.close()


@pytest.mark.asyncio
async def test_automatic_tasks_can_commit_inputs_and_json_documents(
    config_loopback,
):
    from app.config import JsonDictString, Virtual, virtual_field
    from app.config.task_fields import _TaskField
    from app.models.config.shared import (
        AccountNameFields,
        AccountRunFields,
        AccountScriptHookFields,
    )

    class Identity(AccountNameFields, AccountScriptHookFields):
        pass

    class History(AccountRunFields):
        events: JsonDictString = "{}"

    class Options(ConfigGroup):
        document: Annotated[JsonDictString, _TaskField.PREPARED] = "{}"
        unmigrated_editor_document: JsonDictString = "{}"
        recent_results: Annotated[JsonDictString, _TaskField.RESULT] = "{}"

    class SharedUser(UserEntry):
        class Metadata(UserEntry.Info):
            name: Virtual[str] = None
            enabled: Virtual[bool] = None

        info: Metadata = Field(default_factory=Metadata)
        Info: Identity = Field(default_factory=Identity)
        Data: History = Field(default_factory=History)
        options: Options = Field(default_factory=Options)

        @virtual_field("info.name")
        def _name(self):
            return self.Info.Name

        @virtual_field("info.enabled")
        def _enabled(self):
            return self.Info.Status

        async def update(self, other, *, check_visibility=True):
            if check_visibility and "document" in other.options.model_fields_set:
                raise ValueError("私有配置需要专项准备")
            await super().update(other, check_visibility=check_visibility)

    class SharedScript(ScriptEntry):
        users: ConfigCollection[SharedUser] = collection(SharedUser)

    task, entry, script, runner = await make_runner(SharedScript, SharedUser)
    user = next(iter(script.users.values()))
    host = entry.users[user.info.user_id]
    host.Info.RemainedDay = 3
    await host.commit()
    name = host.info.name
    async with Accounts(config_loopback(Loopback(runner), runner), SharedUser).open(
        user
    ) as local:
        local.Info.RemainedDay -= 1
        local.Data.events = '{"finished":true}'
        local.options.document = '{"editor":"private"}'
        local.options.recent_results = '{"actual": 2}'
        local.options.unmigrated_editor_document = '{"also":"private"}'
        await local.commit()
        assert host.Info.RemainedDay == 2
        assert host.Data.events == '{"finished":true}'
        assert host.options.recent_results == '{"actual": 2}'
    assert script.task_info is task
    assert host.info.name == name and host.info.enabled
    assert host.options.document == '{"editor":"private"}'
    assert host.options.unmigrated_editor_document == '{"also":"private"}'
    await runner.config.close()


@pytest.mark.asyncio
async def test_real_l3_shares_task_results_without_using_editor_rules(
    config_loopback, tmp_path
):
    import asyncio
    from contextvars import Context

    from pydantic import BaseModel

    from app.config import ConfigEntry, JsonDictString, legacy
    from app.config.task_fields import _TaskField
    from app.core.task_manager import _TaskManager
    from app.models.task import TaskMode
    from app.task.mode_worker import AutoProxyWorker
    from app.task.runtime.host import project_worker_script
    from app.task.script_expander import ScriptExpander
    from app.utils import io as config_io

    class InternalRecord(BaseModel):
        counters: int = 0
        vault: Annotated[str, _TaskField.HOST] = ""

    class Parameters(ConfigGroup):
        limit: Annotated[int, _TaskField.INPUT] = 10
        checkpoint: int = 0
        tri_state: int | bool = 0
        observations: list[int | bool] = Field(default_factory=lambda: [0])
        input_types: Annotated[list[int | bool], _TaskField.INPUT] = Field(
            default_factory=lambda: [0]
        )
        backup: InternalRecord = Field(default_factory=InternalRecord)
        prepared: Annotated[JsonDictString, _TaskField.PREPARED] = "{}"
        archive: Annotated[
            str, _TaskField.HOST, legacy(group="old_box", name="vault")
        ] = ""

    class OldBox(ConfigGroup):
        vault: str = ""

    class PrivateSection(ConfigGroup):
        token: str = ""

    class NestedRecord(ConfigEntry):
        class Attributes(ConfigGroup):
            count: int = 0
            vault: Annotated[str, _TaskField.HOST] = ""

        attributes: Attributes = Field(default_factory=Attributes)

    class OwnerUser(UserEntry):
        guarded: PrivateSection = Field(default_factory=PrivateSection, exclude=True)

    class TaskUser(OwnerUser):
        class Metadata(UserEntry.Info):
            name: str = "旧名"
            # 重声明成普通字符串也不能接管上界已声明的引用用途。
            plan_id: str = "-"

        guarded: PrivateSection = Field(default_factory=PrivateSection)
        info: Metadata = Field(default_factory=Metadata)
        recipe: Parameters = Field(default_factory=Parameters)
        old_box: OldBox = Field(default_factory=OldBox)
        records: ConfigCollection[NestedRecord] = collection(NestedRecord)

    class TaskScript(ScriptEntry):
        recipe: Parameters = Field(default_factory=Parameters)
        users: ConfigCollection[TaskUser] = collection(TaskUser)

    task, entry, script, runner = await make_runner(TaskScript, TaskUser)
    user = next(iter(script.users.values()))
    account = entry.users[user.info.user_id]
    path = tmp_path / "managed.yaml"
    config_manager.register_root(entry, path)
    try:
        entry.recipe.archive = "script-private"
        account.recipe.archive = "user-private"
        account.old_box.vault = "old-private"
        account.recipe.backup = InternalRecord(counters=7, vault="nested-private")
        account.guarded.token = "group-private"
        await entry.commit()
        await account.commit()
        record_id = account.records.add(
            NestedRecord,
            payload={"attributes": {"count": 7, "vault": "member-private"}},
        )
        await account.records.commit()
        hook_id = account.custom_webhooks.add(
            Webhook, payload={"Data": {"Template": "original"}}
        )
        await account.custom_webhooks.commit()

        def stored():
            return config_io.read_dict_file(path)["users"]["data"][user.info.user_id]

        class ProbeWorker(AutoProxyWorker):
            async def main_logic(self):
                config = self.user_config
                assert config is not None and config.is_locked
                assert config.recipe.checkpoint == self.expander.expected
                assert config.recipe.limit == (
                    10 if self.expander.expected == 0 else 11
                )
                record = config.records[record_id]
                assert record.attributes.count == (
                    7 if self.expander.expected == 0 else 100
                )
                if self.expander.remote:
                    assert config.recipe.archive == config.old_box.vault == ""
                    assert config.recipe.backup == InternalRecord()
                    assert config.guarded.token == record.attributes.vault == ""
                    assert not config.custom_webhooks
                if self.expander.expected == 5:
                    assert config.recipe.tri_state is False
                    assert config.recipe.observations[0] is False
                if self.expander.expected == 0:
                    record.attributes.count = 100
                    await record.commit()
                    config.records.add(NestedRecord)
                    await config.records.commit()

                async def settings_editor():
                    with pytest.raises(ConfigAggregateError, match="配置已锁定"):
                        await account.update(
                            account.validate_update({"recipe": {"limit": 70}})
                        )

                await asyncio.create_task(settings_editor(), context=Context())
                if self.expander.change:
                    config.recipe.checkpoint = self.expander.change
                    if self.expander.remote:
                        config.recipe.tri_state = False
                        config.recipe.observations = [False]
                    config.recipe.limit = 11
                    config.recipe.input_types = [False]
                    config.info.name = "改名"
                    config.recipe.prepared = '{"private":true}'
                    await config.commit()
                    assert (
                        config.recipe.limit == 11
                        and config.recipe.input_types[0] is False
                    )
                    assert config.info.name == "改名"
                await self.user_info.set_state(status="完成")

        class ProbeExpander(UserExpander):
            def __init__(self, config, expected, change=0, *, remote=False):
                super().__init__(script, config)
                self.expected = expected
                self.change = change
                self.remote = remote

            async def main_task(self):
                await self.dispatch_users((user,))

            def build_worker(self, user, config, *, device=None):
                return ProbeWorker(self, user, config, device=device)

        from app.plugin.base.script import ScriptTypeDecl

        decl = ScriptTypeDecl(TaskScript, TaskUser, ProbeExpander)
        l2 = ScriptExpander(task, _TaskManager())

        async def main(expected, change=0):
            probe = ProbeExpander(entry, expected, change)
            ticket = await entry.lock_x(cascade=False)
            try:
                await l2._run_plugin(probe, decl, {})
                assert probe.error is None and user.status == "完成"
            finally:
                await entry.unlock(ticket)

        await main(0, 3)
        await config_manager.flush()
        assert stored()["recipe"]["checkpoint"] == 3

        snapshot = project_worker_script(entry)
        assert {"archive", "backup"}.isdisjoint(snapshot["recipe"])
        local = TaskScript.build(uid=entry.uid, payload=snapshot)
        await local.activate()
        accounts = Accounts(
            config_loopback(Loopback(runner), runner), TaskUser, script_entry=local
        )
        probe = ProbeExpander(local, 3, 5, remote=True)
        probe.account_scope = accounts.open
        await _run_with_task_config(probe, probe.run)
        assert probe.error is None and user.status == "完成"
        assert not account.is_locked and not local.users
        await config_manager.flush()
        assert stored()["recipe"] == {
            "limit": 11,
            "checkpoint": 5,
            "tri_state": False,
            "observations": [False],
            "input_types": [False],
            "prepared": '{"private":true}',
            "archive": "user-private",
            "backup": {"counters": 7, "vault": "nested-private"},
        }
        assert stored()["recipe"]["tri_state"] is False
        assert stored()["recipe"]["observations"][0] is False
        assert stored()["recipe"]["input_types"][0] is False
        assert stored()["old_box"]["vault"] == "old-private"
        assert len(account.records) == 2 and len(account.custom_webhooks) == 1
        assert account.records[record_id].attributes.vault == "member-private"
        assert account.custom_webhooks[hook_id].Data.Template == "original"

        await main(5)

        class Editor(ProbeExpander):
            async def main_task(self):
                ticket = await account.lock_x()
                try:
                    await account.update(
                        account.validate_update(
                            {"recipe": {"limit": 12, "prepared": '{"ok":true}'}}
                        )
                    )
                finally:
                    await account.unlock(ticket)

        task.info.mode = TaskMode.SCRIPT_CONFIG
        await task.commit()
        editor = Editor(entry, 5)
        await l2._run_plugin(editor, decl, {})
        assert editor.error is None and account.recipe.prepared == '{"ok":true}'
        # 普通设置保存仍走原入口。
        await account.update(account.validate_update({"recipe": {"limit": 14}}))
        await config_manager.flush()
        assert stored()["recipe"]["limit"] == 14
    finally:
        config_manager.unregister_root(entry)


@pytest.mark.asyncio
async def test_plan_lease_follows_only_readable_references(
    monkeypatch, config_loopback
):
    from uuid import UUID

    from app.config import ConfigEntry, ref
    from app.config.core.remote import transaction_bridge
    from app.config.task_fields import _TaskField
    from app.models.config.plan import PlanEntry
    from app.task.runtime.config_client import ConfigClient

    class Inputs(ConfigGroup):
        marker: str = ""
        private: Annotated[str, _TaskField.HOST] = ""

    class Plan(PlanEntry):
        inputs: Inputs = Field(default_factory=Inputs)

    class PlanRefs(ConfigGroup):
        primary: Annotated[
            UUID | Literal["-"], ref("PlanConfig", default="-", entry_types=(Plan,))
        ] = "-"
        archive: Annotated[
            UUID | Literal["-"],
            ref("PlanConfig", default="-", entry_types=(Plan,)),
            _TaskField.HOST,
        ] = "-"
        masked: Annotated[
            UUID | Literal["-"],
            ref("PlanConfig", default="-", entry_types=(Plan,)),
            ui(visibility=UiVisibility.MASKED),
        ] = "-"
        credential: Annotated[
            UUID | Literal["-"],
            ref("PlanConfig", default="-", entry_types=(Plan,)),
            ui(secret=True),
        ] = "-"
        excluded: Annotated[
            UUID | Literal["-"],
            ref("PlanConfig", default="-", entry_types=(Plan,)),
        ] = Field(default="-", exclude=True)
        omitted: Annotated[
            UUID | Literal["-"],
            ref("PlanConfig", default="-", entry_types=(Plan,)),
        ] = "-"

    class Step(ConfigEntry):
        choices: PlanRefs = Field(default_factory=PlanRefs)

    class PlanUser(UserEntry):
        choices: PlanRefs = Field(default_factory=PlanRefs)
        steps: ConfigCollection[Step] = collection(Step)

        @model_serializer(mode="wrap")
        def _serialize(self, handler, info):
            raw = super()._serialize(handler, info)
            raw["choices"].pop("omitted", None)
            return raw

    class PlanScript(ScriptEntry):
        users: ConfigCollection[PlanUser] = collection(PlanUser)

    plans = ConfigCollection.build([Plan])
    await plans.activate()
    monkeypatch.setitem(config_manager._collections, "PlanConfig", plans)
    monkeypatch.setattr(core.Config, "PlanConfig", plans)
    public = plans.add(
        Plan, payload={"inputs": {"marker": "usable", "private": "plan-private"}}
    )
    hidden = plans.add(Plan, payload={"inputs": {"marker": "host-archive"}})
    await plans.commit()

    _, entry, script, runner = await make_runner(PlanScript, PlanUser)
    first = next(iter(script.users.values()))
    account = entry.users[first.info.user_id]
    account.choices.primary = public
    account.choices.archive = hidden
    account.choices.masked = hidden
    account.choices.credential = hidden
    account.choices.excluded = hidden
    account.choices.omitted = hidden
    await account.commit()
    step_uid = account.steps.add(Step, payload={"choices": {"archive": hidden}})
    await account.steps.commit()
    local = ConfigCollection.build([Plan])
    await local.activate()
    view = runner.config.attach(
        plans, current=lambda: True, root_types={Plan}, shared=True
    )
    bridge = config_loopback(Loopback(runner), runner)
    client = ConfigClient(bridge)
    client.bind(local, view)
    token = transaction_bridge.set(client)
    try:
        async with Accounts(bridge, PlanUser).open(first) as user:
            assert user.choices.primary == public and user.choices.omitted == "-"
            assert list(local.keys()) == [public]
            assert local[public].inputs.model_dump() == {"marker": "usable"}
            assert local.get(hidden) is None
            observed = []

            step = user.steps[step_uid]

            @step.connect(group="choices", field="primary")
            @user.connect(group="choices", field="primary")
            def inspect_plan(sender, event):
                # 直接用信号的新值查集合。不能依赖重读 sender.choices.primary 来扩大视图。
                observed.append(local[event.value].inputs.marker)

            with pytest.raises(RuntimeError, match="撤销引用"):
                async with config_manager.transaction():
                    step.choices.primary = hidden
                    await step.commit()
                    target = local[hidden]
                    assert {p.uid for p in local.values()} == {public, hidden}
                    target.inputs.marker = "temporary"
                    await target.commit()
                    raise RuntimeError("撤销引用")
            assert hidden not in local and plans[hidden].inputs.marker == "host-archive"
            with pytest.raises(SessionUnavailable):
                _ = target.inputs.marker

            user.choices.primary = hidden
            await user.commit()
            assert observed == ["host-archive", "host-archive"]
            target = local[hidden]
            target.inputs.marker = "changed"
            await target.commit()
            assert plans[hidden].inputs.marker == "changed"
            plans[hidden].inputs.marker = "host-change"
            await plans[hidden].commit()
            assert target.inputs.marker == "host-change"
        assert not local
        with pytest.raises(SessionUnavailable):
            _ = target.inputs.marker
        with pytest.raises(SessionUnavailable):
            target.inputs.marker = "stale"
        assert plans[hidden].inputs.marker == "host-change"
    finally:
        transaction_bridge.reset(token)
        await runner._cleanup.aclose()
    assert not plans[public].is_locked


@pytest.mark.asyncio
async def test_account_patch_signal_does_not_shadow_parent_task_settings(
    config_loopback,
):
    from app.config.task_fields import _task_writes

    _, entry, script, runner = await make_runner()
    user = next(iter(script.users.values()))
    host = entry.users[user.info.user_id]
    old_name = entry.info.name

    @host.connect(phase="runtime", group="info", field="proxy_status")
    async def derived_config_write(sender, event):
        assert entry.is_locked and sender.is_locked
        entry.info.name = "不应趁账号回执改托管设置"
        await entry.commit()

    ticket = await entry.lock_x(cascade=False)
    try:
        with _task_writes(entry):
            async with Accounts(
                config_loopback(Loopback(runner), runner), LeaseUser
            ).open(user) as child:
                child.info.proxy_status = "已完成"
                with pytest.raises(ConfigAggregateError):
                    await child.commit()
        assert entry.info.name == old_name
        assert host.info.proxy_status == "" and not host.is_locked
    finally:
        await entry.unlock(ticket)


@pytest.mark.asyncio
async def test_history_record_is_bound_to_leased_runtime_user(
    config_loopback, store, monkeypatch, tmp_path
):
    from app.models.schema import HistoryAttachmentInput, HistoryWrite
    from app.task.runtime.clients import HistorySession
    from app.task.runtime.services import history_user_uid

    task, entry, script, runner = await make_runner()
    assert script.task_info is task
    user = next(iter(script.users.values()))
    uid = str(user.uid)
    monkeypatch.setattr(core, "History", store)
    session = HistorySession(config_loopback(Loopback(runner), runner))
    original = tmp_path / "local.mp4"
    original.write_bytes(b"host")
    record = HistoryWrite(
        time=datetime.now(timezone.utc),
        username="forged",
        script_name="forged",
        status="error",
        message="failed",
        logs="worker",
        attachments=[
            HistoryAttachmentInput(
                path=original,
                kind="video",
                role="failure_replay",
                display_name="file",
                archive_mode="move",
            )
        ],
    )
    with pytest.raises(SessionUnavailable):
        await session.record(record)
    token = history_user_uid.set(uid)
    try:
        row = await runner.dispatch("try_user", {"uid": uid})
        try:
            saved = await session.record(record)
            assert (saved.username, saved.script_name) == (
                user.info.name,
                script.info.name,
            )
            assert not saved.attachments and original.read_bytes() == b"host"
            assert (await store.get_detail(record_id=saved.id)).log_content == "worker"

            from app.core.history import HistorySaveError
            from app.models.schema import HistoryStorageIssue

            for persisted in (True, False):
                issue = HistoryStorageIssue(
                    stage="write_log" if persisted else "database",
                    error_type="OSError",
                    message=str(original),
                    target_path=str(original),
                )
                failure = HistorySaveError(
                    record_id=saved.id, record_saved=persisted, errors=[issue]
                )
                monkeypatch.setattr(store, "record", AsyncMock(side_effect=failure))
                with pytest.raises(HistorySaveError) as caught:
                    await session.record(record)
                assert caught.value.record_saved is persisted
                assert caught.value.record_id == saved.id
                assert caught.value.errors[0].stage == issue.stage
                assert caught.value.errors[0].target_path is None
                assert str(original) not in str(caught.value)
        finally:
            await runner.dispatch(
                "release_user", {"uid": uid, "lease": row["view"]["lease"]}
            )
        with pytest.raises(SessionUnavailable):
            await session.record(record)
    finally:
        history_user_uid.reset(token)


@pytest.mark.asyncio
async def test_public_group_uses_host_leases_and_releases_after_cancellation(
    config_loopback,
):
    import asyncio

    class Expander(UserExpander):
        def build_worker(self, user, config, *, device=None):
            raise AssertionError

    task, entry, script, runner = await make_runner()
    other = entry.users.add(LeaseUser)
    await entry.users.commit()
    worker = LeaseScript.build(uid=entry.uid)
    await worker.activate()
    accounts = Accounts(
        config_loopback(Loopback(runner), runner), LeaseUser, script_entry=worker
    )
    expander = Expander(script, worker)
    expander.account_scope = accounts.open
    expander.account_group_scope = accounts.group
    users = tuple(script.users.values())
    for cancel in (True, False):
        try:
            async with expander.lock_user_group(users) as locked:
                assert [user for user, _ in locked] == list(users)
                assert not entry.users[other].is_locked
                for user, snapshot in locked:
                    assert entry.users[user.info.user_id].is_locked
                    assert expander.resolve_user(user) is snapshot
                    assert snapshot.is_locked
                if cancel:
                    raise asyncio.CancelledError
        except asyncio.CancelledError:
            assert cancel
        assert not any(user.is_locked for user in entry.users.values())
        assert not worker.users and not expander.group_entries


@pytest.mark.asyncio
async def test_visibility_invalidates_only_selected_account_scope():
    from app.task.runtime.temporary import candidate_scope

    task, entry, script, runner = await make_runner()
    x, y = entry.users.values()
    before = candidate_scope(None, entry, [x.uid])
    y.options.show_game = False
    await y.commit()
    assert candidate_scope(None, entry, [x.uid]) == before
    x.options.show_game = False
    await x.commit()
    assert x._ui_visibility("game", "game_id") == UiVisibility.HIDE
    assert candidate_scope(None, entry, [x.uid]) != before


@pytest.mark.asyncio
@pytest.mark.parametrize("stall", ["hello", "run"])
async def test_worker_initial_write_has_a_deadline(monkeypatch, stall):
    import asyncio
    from io import BytesIO

    from app.execution_session import transport
    from app.execution_session.protocol import encode, read_frame

    _, _, _, runner = await make_runner()
    reader = asyncio.StreamReader()
    sent = []

    def write(payload):
        message = read_frame(BytesIO(payload))
        sent.append(message["type"])
        if message["type"] == "hello":
            reader.feed_data(encode({**message, "type": "ready", "pid": 42}))

    async def drain():
        if sent[-1] == stall:
            await asyncio.Event().wait()

    monkeypatch.setattr(transport, "_WRITE_TIMEOUT", 0.02)
    process = SimpleNamespace(
        pid=42, stdout=reader, stdin=SimpleNamespace(write=write, drain=drain)
    )
    with pytest.raises(SessionUnavailable, match="写入超时"):
        await asyncio.wait_for(runner.drive(process, {"type": "run"}), 2)
    assert sent[-1] == stall


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["integer_keys", "union", "dynamic"])
async def test_account_values_survive_repeated_leases_and_real_frames(
    case, config_loopback
):
    from decimal import Decimal
    from io import BytesIO

    from app.execution_session.protocol import encode, read_frame

    class Options(ConfigGroup):
        counts: dict[int, int] = Field(default_factory=dict)
        credential: Annotated[str, ui(secret=True)] = ""
        price: Decimal | str = "initial"
        params: dict[str, Any] = Field(default_factory=dict)

    class Account(UserEntry):
        options: Options = Field(default_factory=Options)

    class Script(ScriptEntry):
        users: ConfigCollection[Account] = collection(Account)

    def transfer(data):
        return read_frame(BytesIO(encode({"type": "rpc", "value": data})))["value"]

    class Framed(Loopback):
        async def call(self, method, **data):
            return transfer(await super().call(method, **transfer(data)))

    task, entry, script, runner = await make_runner(Script, Account)
    user = next(iter(script.users.values()))
    original = entry.users[user.info.user_id]
    params = {"$mas.frame": "map", "data": [False, 0, None, {"插件": "原文"}]}
    original.options.params = params
    original.options.credential = "leased-A"
    original.options.price = Decimal("1.200")
    await original.commit()
    other = list(entry.users.data.values())[1]
    other.options.credential = "unleased-B"
    await other.commit()
    from app.config.task_projection import task_snapshot

    assert "credential" not in task_snapshot(original, "service")["options"]
    accounts = Accounts(config_loopback(Framed(runner), runner), Account)
    for turn in (1, 2, 3):
        async with accounts.open(user) as local:
            assert local.options.credential == "leased-A"
            assert not other.is_locked
            if case == "integer_keys":
                assert local.options.counts == original.options.counts
                local.options.counts = {1: turn}
                await local.commit()
                assert original.options.counts == {1: turn}
            elif case == "union":
                assert type(local.options.price) is type(original.options.price)
                assert str(local.options.price) == str(original.options.price)
                new = "1.200" if turn == 1 else Decimal("1.200")
                local.options.price = new
                await local.commit()
                assert type(original.options.price) is type(new)
                assert str(original.options.price) == str(new)
            else:
                view = runner._user_views[str(user.uid)]
                root = runner.config.leases[view]
                for name in ("credential", "params"):
                    request = _account_write(
                        {
                            "epoch": runner.config.epoch,
                            "lease": view,
                            "tree": {"node": root.handle(original)},
                        },
                        "options",
                        name,
                        "forged",
                    )
                    request["owner"] = uuid4().hex
                    assert (await runner.dispatch("cfg.write", request))["errors"]
                assert original.options.credential == "leased-A"
                assert local.options.params == params
                assert local.options.params["data"][0] is False
                assert type(local.options.params["data"][1]) is int
        assert not original.is_locked
    assert script.task_info is task


@pytest.mark.asyncio
async def test_same_account_reacquired_cannot_use_previous_lease():
    task, entry, script, runner = await make_runner()
    user = next(iter(script.users.values()))
    uid = str(user.uid)
    original = entry.users[user.info.user_id]
    previous = (await runner.dispatch("try_user", {"uid": uid}))["view"]
    stale = {"uid": uid, "lease": previous["lease"]}
    await runner.dispatch("release_user", stale)
    fresh = (await runner.dispatch("try_user", {"uid": uid}))["view"]
    try:
        assert fresh["lease"] != previous["lease"]
        with pytest.raises(SessionUnavailable):
            await runner.dispatch(
                "cfg.write", _account_write(previous, "info", "last_result", "stale")
            )
        for method in ("release_user", "acquire_user_game"):
            with pytest.raises(SessionUnavailable):
                await runner.dispatch(method, stale)
        reply = await runner.handle_message(
            {
                "type": "call",
                "id": 1,
                "method": "user_history",
                "data": {
                    "uid": uid,
                    "records": [],
                    "account_leases": [previous["lease"]],
                },
            }
        )
        assert "error" in reply
        assert original.is_locked and original.info.last_result != "stale"
    finally:
        await runner.dispatch("release_user", {"uid": uid, "lease": fresh["lease"]})
        await runner.config.close()
    assert not original.is_locked and task is script.task_info


@pytest.mark.asyncio
async def test_dynamic_export_cannot_be_expanded_by_view_or_callback(config_loopback):
    class Options(ConfigGroup):
        nested: dict[str, Any] | str = "default"
        omitted: str = "default"

    class Account(UserEntry):
        options: Options = Field(default_factory=Options)

        @model_serializer(mode="wrap")
        def _serialize(self, handler, info):
            public = super()._serialize(handler, info)
            public["options"].pop("omitted", None)
            nested = public["options"]["nested"]
            if isinstance(nested, dict):
                nested["rows"][0].pop("private", None)
            return public

    class Script(ScriptEntry):
        users: ConfigCollection[Account] = collection(Account)

    task, entry, script, runner = await make_runner(Script, Account)
    user = next(iter(script.users.values()))
    original = entry.users[user.info.user_id]
    original.options.nested = {
        "rows": [{"visible": False, "private": "do-not-transfer"}]
    }
    original.options.omitted = "do-not-transfer"
    await original.commit()

    class Inspect(Loopback):
        async def call(self, method, **data):
            result = await super().call(method, **data)
            assert "do-not-transfer" not in repr(result)
            return result

    accounts = Accounts(config_loopback(Inspect(runner), runner), Account)
    async with accounts.open(user) as local:
        assert local.options.nested == {"rows": [{"visible": False}]}
        assert local.options.omitted == "default"
        assert "omitted" not in local.model_dump()["options"]
        with pytest.raises(SessionUnavailable):
            local.options.nested = {}
    assert original.options.nested["rows"][0]["private"] == "do-not-transfer"
    assert task is script.task_info


@pytest.mark.asyncio
async def test_config_operations_keep_union_branches_and_mapping_order(config_loopback):
    from datetime import time
    from enum import Enum
    from io import BytesIO
    from pathlib import PureWindowsPath
    from uuid import UUID

    from app.execution_session.protocol import encode, read_frame
    from app.task.runtime.config_wire import pack, unpack

    class Left:
        class Choice(Enum):
            A = "same"

    class Right:
        class Choice(Enum):
            A = "same"

    class Options(ConfigGroup):
        choice: Left.Choice | Right.Choice | str = "same"
        container: tuple[int, ...] | list[int] | set[int] = ()
        path: PureWindowsPath | str = ""
        at: time = time(1)
        mapping: dict[str, int] = Field(default_factory=lambda: {"a": 1, "b": 2})
        ids: dict[UUID, int] = Field(default_factory=lambda: {UUID(int=1): 1})

    class Account(UserEntry):
        options: Options = Field(default_factory=Options)

    class Script(ScriptEntry):
        users: ConfigCollection[Account] = collection(Account)

    class Framed(Loopback):
        async def call(self, method, **data):
            def transfer(value):
                return read_frame(BytesIO(encode({"type": "rpc", "value": value})))[
                    "value"
                ]

            return transfer(await super().call(method, **transfer(data)))

    task, entry, script, runner = await make_runner(Script, Account)
    user = next(iter(script.users.values()))
    original = entry.users[user.info.user_id]
    accounts = Accounts(config_loopback(Framed(runner), runner), Account)
    async with accounts.open(user) as local:
        assert local.options.ids == {UUID(int=1): 1}
        local.options.ids = {UUID(int=2): 2}
        local.options.choice = Right.Choice.A
        local.options.container = (1, 2)
        local.options.path = PureWindowsPath("dir/file")
        local.options.at = time(1, fold=1)
        local.options.mapping = {"b": 2, "a": 1}
        await local.commit()
        for record in (original, local):
            assert record.options.ids == {UUID(int=2): 2}
            assert record.options.choice is Right.Choice.A
            assert record.options.container == (1, 2)
            assert type(record.options.path) is PureWindowsPath
            assert record.options.at.fold == 1
            assert list(record.options.mapping) == ["b", "a"]
        local.options.container = {1, 2}
        await local.commit()
        assert local.options.container == {1, 2}
    assert task is script.task_info
    with pytest.raises(TypeError):
        unpack(pack(Right.Choice.A), Left.Choice)
    with pytest.raises(TypeError):
        unpack(["dict", [[1, 0], [1, 1]]])


@pytest.mark.asyncio
async def test_nested_member_keeps_only_the_authorized_input(config_loopback):
    from app.config import ConfigEntry

    class Detail(ConfigGroup):
        parameters: dict[str, Any] = Field(default_factory=dict)
        hidden: str = "default"
        public: str = ""

    class Row(ConfigEntry):
        detail: Detail = Field(default_factory=Detail)

    class Account(UserEntry):
        rows: ConfigCollection[Row] = collection(Row)

        @model_serializer(mode="wrap")
        def _serialize(self, handler, info):
            data = super()._serialize(handler, info)
            for row in data["rows"]["data"].values():
                row["detail"].pop("hidden", None)
            return data

    class Script(ScriptEntry):
        users: ConfigCollection[Account] = collection(Account)

    task, root, script, runner = await make_runner(Script, Account)
    user = next(iter(script.users.values()))
    account = root.users[user.info.user_id]
    key = account.rows.add(
        Row,
        payload={
            "detail": {"parameters": {"n": [None, False, 0]}, "hidden": "private"}
        },
    )
    await account.rows.commit()
    accounts = Accounts(config_loopback(Loopback(runner), runner), Account)
    async with accounts.open(user) as local:
        row = local.rows[key]
        assert row.detail.parameters == {"n": [None, False, 0]}
        assert row.detail.hidden == "default"
        assert "hidden" not in row.model_dump()["detail"]
        with pytest.raises(SessionUnavailable):
            row.detail.hidden = "forged"
        added = local.rows.add(
            Row, payload={"detail": {"hidden": "private-new", "parameters": {"n": 0}}}
        )
        await local.rows.commit()
        fresh = local.rows[added]
        assert fresh.detail.hidden == "default"
        assert fresh.detail.parameters == {"n": 0}
        assert "hidden" not in fresh.model_dump()["detail"]
        with pytest.raises(SessionUnavailable):
            fresh.detail.hidden = "forged"
        row.detail.public = "saved"
        await row.commit()
    assert account.rows[key].detail.hidden == "private"
    assert account.rows[key].detail.public == "saved"
    assert task is script.task_info


@pytest.mark.asyncio
async def test_partial_script_cannot_lock_unleased_accounts(config_loopback):
    from app.task.runtime.config_client import ConfigClient

    task, entry, script, runner = await make_runner()
    bridge = config_loopback(Loopback(runner), runner)
    client = ConfigClient(bridge)
    view = runner.config.attach(entry, current=lambda: True)
    local = client.mount(type(entry), view)
    assert not local.users
    with pytest.raises(SessionUnavailable):
        await local.users.lock_s()
    assert await local.users.try_lock_x() is None
    with pytest.raises(SessionUnavailable):
        await local.lock_s()
    assert all(not user.is_locked for user in entry.users.values())
    assert task is script.task_info


@pytest.mark.asyncio
async def test_game_reservations_do_not_read_local_device_expectations(monkeypatch):
    from app.task.runtime.games import GameReservations

    class BrokenExpectScript(LeaseScript):
        @virtual_field("game.expect")
        def _get_game_expect(self):
            raise RuntimeError("broken expect")

    games = ConfigCollection.build([LeaseClient])
    await games.activate()
    install_games(monkeypatch, games, _GameManager())
    game, device = await add_game(games)
    entry = BrokenExpectScript.build(uid=uuid4())
    await entry.activate()
    entry.game.game_id = game.uid
    entry.game.device_id = device
    await entry.commit()
    reservations = GameReservations()
    subscriber = uuid4()
    await reservations.reserve("script", entry, subscriber=subscriber, usage="测试")
    assert (
        await reservations.reserve(
            "account", entry, subscriber=subscriber, usage="复用"
        )
        is None
    )
    assert list(reservations.tickets) == ["script"]
    await reservations.release("script")
    assert not game.is_locked
    assert not reservations.tickets
    assert reservations._script_target is None
