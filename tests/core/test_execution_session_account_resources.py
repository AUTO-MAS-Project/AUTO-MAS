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
    ("grouped", "bindings", "write_status"),
    [
        pytest.param(False, ("client",), False, id="single-no-parent-device"),
        pytest.param(True, ("client", "client"), False, id="serial-same-client"),
        pytest.param(True, ("@parent", "client"), False, id="parent-inheritance"),
        pytest.param(True, ("hidden", "disabled"), False, id="hidden-and-disabled"),
        pytest.param(False, ("client",), True, id="status-after-rebinding"),
    ],
)
async def test_worker_dispatch_passes_leased_client_device(
    monkeypatch, grouped, bindings, write_status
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
            if method == "patch_user":
                assert data["patch"] == {"info": {"proxy_status": "完成"}}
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
    assert sum(method == "patch_user" for method, _ in calls) == int(write_status)
    if write_status:
        row = before["users"]["data"][users[0].info.user_id]
        row["info"]["proxy_status"] = "完成"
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
    from app.models.notification import report_view

    class Reports(UserEntry.Notify):
        if_send_statistic: bool = False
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
            if "notify" in raw:
                raw["delivery_copy"] = raw["notify"]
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
                assert report_view.SOURCE_GROUPS.isdisjoint(row["snapshot"])
                assert row["report_policy"] == expected
                assert "channel-private" not in json.dumps(row)
            return result

    config = project_worker_script(entry)
    assert report_view.SOURCE_GROUPS.isdisjoint(config)
    assert "channel-private" not in json.dumps(config)
    accounts = Accounts(ReportsBridge(runner), ReportUser)
    async with accounts.group((first,)) if as_group else accounts.open(first) as leased:
        mounted = leased[first.info.user_id] if as_group else leased
        assert mounted.notify.if_send_drop_statistics is False
        assert mounted.notify.if_send_inventory and mounted.notify.if_send_six_star
        assert mounted.notify.push_log_mode == "关闭"
        assert not mounted.notify.to_address and not mounted.notify.server_chan_key
        with pytest.raises(SessionUnavailable):
            await runner.dispatch(
                "patch_user",
                {
                    "uid": str(first.uid),
                    "patch": {"notify": {"if_send_inventory": False}},
                },
            )
    assert account.notify.if_send_inventory


@pytest.mark.asyncio
async def test_account_snapshot_supports_custom_exporter_renaming_webhooks():
    """配套导出器会改名 custom_webhooks；宿主先保住序列化契约再清理来源。"""
    import json

    from pydantic import model_serializer

    from app.config.core.node import ExportContext, NodeState

    class HsrLikeUser(UserEntry):
        @model_serializer(mode="wrap")
        def _serialize(self, handler, info):
            document = super()._serialize(handler, info)
            if (
                info.mode == "json"
                and self.activation_state == NodeState.ACTIVE
                and ExportContext.from_dump(info.context).audience
                in ("persist", "export")
            ):
                document["Notify_CustomWebhooks"] = document.pop("custom_webhooks")
            return document

    class HsrLikeScript(ScriptEntry):
        users: ConfigCollection[HsrLikeUser] = collection(HsrLikeUser)

    _, entry, script, runner = await make_runner(HsrLikeScript, HsrLikeUser)
    first = next(iter(script.users.values()))
    account = entry.users[first.info.user_id]
    account.notify.to_address = "private@example.invalid"
    account.notify.server_chan_key = "channel-private-key"
    await account.commit()
    account.custom_webhooks.add(
        Webhook,
        payload={"Data": {"Url": "https://example.invalid/hook-private"}},
    )
    await account.custom_webhooks.commit()

    captured = []

    class SnapshotBridge(Loopback):
        async def call(self, method, **data):
            result = await super().call(method, **data)
            if method == "try_user":
                captured.append(result)
            return result

    async with Accounts(SnapshotBridge(runner), HsrLikeUser).open(first) as mounted:
        assert mounted is not None
        assert mounted.notify.enabled is False
    snapshot = captured[0]
    text = json.dumps(snapshot)
    assert "custom_webhooks" not in snapshot["snapshot"]
    assert "Notify_CustomWebhooks" not in snapshot["snapshot"]
    assert "private@example.invalid" not in text
    assert "channel-private-key" not in text
    assert "hook-private" not in text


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
    assert "notify" not in startup
    assert request["report_policy"] == {"enabled": False}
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


@pytest.mark.asyncio
async def test_worker_commits_only_projected_changes_on_the_original_lease(
    monkeypatch, tmp_path
):
    import asyncio
    from io import BytesIO
    from pathlib import Path

    from pydantic import BaseModel, field_validator

    from app.config import Trigger
    from app.execution_session import remote_runner as host
    from app.execution_session.changes import RuntimeChanges
    from app.execution_session.protocol import encode, read_frame

    class Record(BaseModel):
        count: int = 0

    class PrivateRecord(BaseModel):
        key: SecretStr = SecretStr("private")

    class Attachment(BaseModel):
        count: int = 0
        blob: bytes = b""

    class Progress(ConfigGroup):
        limit: int = 1
        cursor: Annotated[int, ui(visibility=UiVisibility.HIDE)] = 0
        records: list[Record] = Field(default_factory=list)
        private: PrivateRecord = Field(default_factory=PrivateRecord)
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
        progress: Progress = Field(default_factory=Progress)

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
    monkeypatch.setattr(host, "collect_service_plugins", lambda _: ("progress", []))
    child = SimpleNamespace(session=object(), stdin=Mock(), wait=AsyncMock())
    lease = SimpleNamespace(
        session=child.session, spawn_worker=AsyncMock(return_value=child)
    )
    patches = []
    sent, release = asyncio.Event(), asyncio.Event()

    class WireLoopback(Loopback):
        async def call(self, method, **data):
            assert not config_manager.in_transaction
            message = read_frame(BytesIO(encode({"type": method, "data": data})))
            if method in ("patch_script", "patch_user"):
                patches.append(message["data"]["patch"])
            result = await super().call(method, **message["data"])
            if data.get("patch") == {"progress": {"cursor": 1}}:
                sent.set()
                await release.wait()
            return result

    async def verify(local, locked, method, uid):
        original = locked.progress
        with pytest.raises(RuntimeError):
            async with config_manager.transaction():
                local.progress.cursor = 2
                await local.commit()
                raise RuntimeError("撤销整笔")
        assert not patches and locked.progress.cursor == 0
        async with config_manager.transaction():
            local.progress.cursor = 3
            local.progress.cursor = 4
            await local.commit()
            with pytest.raises(RuntimeError):
                async with config_manager.transaction(new_boundary=True):
                    local.progress.limit = 10
                    local.progress.cursor = 9
                    await local.commit()
                    raise RuntimeError("只撤销内层")
            local.progress.records = [Record(count=2)]
            local.progress.credential = "local-only"
            local.progress.attachment = Attachment(count=2)
            local.progress.mixed = {"1": 4}
            await local.commit()
            assert not patches and locked.progress.cursor == 0
        assert patches == [{"progress": {"cursor": 4, "records": [{"count": 2}]}}]
        patches.clear()
        assert locked.is_locked and locked.progress is original
        assert original.cursor == 4 and original.records == [Record(count=2)]
        assert original.limit == 7 and original.credential == ""
        for invalid in (
            {"progress": {"unknown": True}},
            {"progress": {"credential": "private"}},
            {"progress": {"private": {"key": "private"}}},
            {"progress": {"attachment": {"count": 2}}},
            {"progress": {"mixed": {"1": 4}}},
            {"progress": {"masked": "private"}},
            {"progress": {"directory": "test"}},
            {"progress": {"ignored": "test"}},
            {"progress": {"opaque": True}},
            {"progress": {"action": True}},
            {"progress": {"records": [{}]}},
            {"progress": {"records": [], "cursor": 8}},
            {"game": {"device_id": "-"}},
            {"info": {"name": "替换"}},
        ):
            with pytest.raises(SessionUnavailable):
                await runner.dispatch(method, {"uid": uid, "patch": invalid})
        assert original.cursor == 4 and original.records == [Record(count=2)]
        assert original.attachment == Attachment(count=1, blob=b"original")
        assert original.mixed == {1: 2, "1": 3}

        # 普通提交释放入口前有三次独立发布，不能提前把最后一个值送到第一笔。
        async def advance():
            local.progress.cursor = 1
            local.progress.limit = 10
            local.progress.cursor = 9
            await local.commit()

        published = asyncio.Event()

        async def follow():
            async with config_manager.transaction():
                config_manager.on_commit(published.set)
                local.progress.cursor = 6
                await local.commit()

        sent.clear()
        release.clear()
        async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
            tasks.create_task(advance())
            await sent.wait()
            tasks.create_task(follow())
            await published.wait()
            release.set()
        assert patches == [
            {"progress": {"cursor": 1}},
            {"progress": {"limit": 10}},
            {"progress": {"cursor": 9}},
            {"progress": {"cursor": 6}},
        ]
        patches.clear()
        assert (original.cursor, original.limit) == (6, 10)

    async def drive(process, request):
        assert script.task_info is task
        config = request["config"]
        local = ProgressScript.build(uid=entry.uid, payload=config)
        await local.activate()
        bridge = WireLoopback(runner)
        changes = RuntimeChanges(local, str(script.uid), bridge, config)
        await verify(local, entry, "patch_script", str(script.uid))
        assert changes.failure is None
        async with Accounts(bridge, ProgressUser, script_entry=local).open(user) as row:
            await verify(row, account, "patch_user", str(user.uid))

    ticket = await entry.lock_x(cascade=False)
    runner = RemoteL3Runner(script, entry)
    monkeypatch.setattr(runner, "drive", drive)
    launch = WorkerLaunchSpec(tmp_path, tmp_path, tmp_path, tmp_path, tmp_path)
    try:
        await runner._run_worker(lease, "progress", launch, None)
    finally:
        await entry.unlock(ticket)
    assert not entry.is_locked and not account.is_locked
    for method, uid in (("patch_script", script.uid), ("patch_user", user.uid)):
        with pytest.raises(SessionUnavailable):
            await runner.dispatch(
                method, {"uid": str(uid), "patch": {"progress": {"cursor": 5}}}
            )


@pytest.mark.asyncio
async def test_host_rejection_rolls_back_entire_patch_and_fails_account_scope():
    task, entry, script, runner = await make_runner()
    user = next(iter(script.users.values()))
    host = entry.users[user.info.user_id]

    @host.connect(phase="runtime", group="info", field="proxy_status")
    async def refuse(sender, event):
        raise ValueError("宿主拒绝本次提交")

    with pytest.raises(SessionUnavailable):
        async with Accounts(Loopback(runner), LeaseUser).open(user) as local:
            async with config_manager.transaction():
                local.info.last_result = "未确认"
                local.info.proxy_status = "已提交"
                await local.commit()
    assert script.task_info is task
    assert not host.is_locked
    assert host.info.last_result == host.info.proxy_status == ""


@pytest.mark.asyncio
async def test_shared_runtime_fields_and_private_editor_documents_keep_their_owners():
    from app.config import JsonDictString, Virtual, virtual_field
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
        document: JsonDictString = "{}"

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
    async with Accounts(Loopback(runner), SharedUser).open(user) as local:
        local.Info.RemainedDay -= 1
        local.Data.events = '{"finished":true}'
        local.options.document = '{"editor":"private"}'
        await local.commit()
        assert host.Info.RemainedDay == 2
        assert host.Data.events == '{"finished":true}'
        for patch in (
            {"Info": {"Name": "替换"}},
            {"Info": {"Status": False}},
            {"Info": {"IfScriptAfterTask": True}},
            {"options": {"document": '{"editor":"bypassed"}'}},
        ):
            with pytest.raises(SessionUnavailable):
                await runner.dispatch(
                    "patch_user", {"uid": str(user.uid), "patch": patch}
                )
    assert script.task_info is task
    assert host.info.name == name and host.info.enabled
    assert host.options.document == "{}"


@pytest.mark.asyncio
async def test_history_record_is_bound_to_leased_runtime_user(
    store, monkeypatch, tmp_path
):
    from app.execution_session.rpc_bridge import HistorySession
    from app.execution_session.services import history_user_uid
    from app.models.schema import HistoryAttachmentInput, HistoryWrite

    task, entry, script, runner = await make_runner()
    assert script.task_info is task
    user = next(iter(script.users.values()))
    uid = str(user.uid)
    monkeypatch.setattr(core, "History", store)
    session = HistorySession(Loopback(runner))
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
        await runner.dispatch("try_user", {"uid": uid})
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
            await runner.dispatch("release_user", {"uid": uid})
        with pytest.raises(SessionUnavailable):
            await session.record(record)
    finally:
        history_user_uid.reset(token)
