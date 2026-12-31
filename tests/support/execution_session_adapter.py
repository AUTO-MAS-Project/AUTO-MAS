"""主桌面与真实子进程共同运行的测试专项，每轮由宿主按独立模块名加载。"""

import asyncio
from decimal import Decimal
from enum import Enum
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal

from auto_mas_core import Config, EmulatorExpect, host_operation, virtual_field
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    SerializeAsAny,
    model_validator,
)

from app.config import (
    ConfigAggregateError,
    ConfigCollection,
    ConfigEntry,
    ConfigGroup,
    Trigger,
    collection,
    config_manager,
    trigger_field,
)
from app.config.core.manager import TriggerUnavailable
from app.config.errors import (
    ConfigPersistenceError,
    ConfigRemoveRejected,
    DeletedNodeError,
)
from app.config.task_fields import _TaskField
from app.models.config import ScriptEntry, UserEntry
from app.models.config.plan import PlanEntry
from app.models.task import LogRecord
from app.plugin.base.script import ScriptAdapterPlugin, ScriptTypeDecl
from app.task.mode_worker import AutoProxyWorker
from app.task.run_flow import begin_attempt
from app.task.user_expander import UserExpander


class Reports(UserEntry.Notify):
    if_send_six_star: bool = False


class Primary:
    class Policy(BaseModel):
        enabled: bool = True


class Alternate:
    class Policy(BaseModel):
        enabled: bool = True


class Choice(str, Enum):
    OPEN = "open"
    CLOSED = "closed"


class Policy(BaseModel):
    model_config = ConfigDict(use_enum_values=True)
    mode: Choice


class TaggedPolicy(Policy):
    tags: list[str]


class Profile(ConfigGroup):
    name: str
    label: str = Field(default_factory=lambda data: data["name"].upper())
    policy: SerializeAsAny[Policy] | None = None
    device_path: PurePosixPath = PurePosixPath("/sdcard/before")


class Runtime(ConfigGroup):
    choice: Literal[Choice.OPEN, Choice.CLOSED] = Choice.OPEN
    policy: Primary.Policy | Alternate.Policy | None = None
    mixed: dict[int | str, int] = Field(default_factory=dict)
    number: Decimal | str = "initial"
    checkpoint: int = 0
    derived_result: int = 0
    derive_on_host: Annotated[bool, _TaskField.INPUT] = False
    host_multiplier: Annotated[int, _TaskField.HOST] = 0

    @model_validator(mode="after")
    def derive_result(self, info):
        if (info.context or {}).get("entry") is None:
            return self
        if self.__dict__["derive_on_host"]:
            # 这项宿主配置不下发，分身无结果差量，宿主却会另行算出一个值。
            multiplier = self.__dict__["host_multiplier"]
        else:
            return self
        object.__setattr__(
            self, "derived_result", self.__dict__["checkpoint"] * multiplier
        )
        return self


class Sample(ConfigEntry):
    value: Runtime = Field(default_factory=Runtime)


class Period(ConfigGroup):
    start: int | None = None
    end: int | None = None

    @model_validator(mode="after")
    def require_pair(self):
        if (self.start is None) != (self.end is None):
            raise ValueError("起止时间须同时给出")
        return self


class Delay(BaseModel):
    delay_ms: Annotated[int, BeforeValidator(lambda seconds: seconds * 1000)] = 0


class Timing(ConfigGroup):
    slot: int = Field(default=0, validation_alias="slotNumber")
    retry: Delay = Field(default_factory=Delay)


class Counter(ConfigEntry):
    samples: ConfigCollection[Sample] = collection(Sample)
    value: Runtime = Field(default_factory=Runtime)
    timing: Timing = Field(default_factory=Timing)


class ExtendedCounter(Counter):
    pass


class Records(ConfigCollection[Counter]):
    pass


class Commands(ConfigGroup):
    run: Trigger = None


class SyntheticPlan(PlanEntry):
    pass


class SyntheticUserConfig(UserEntry):
    profile: Profile = Field(default_factory=lambda: Profile(name="initial"))
    commands: Commands = Field(default_factory=Commands)

    @trigger_field("commands.run")
    async def run_command(self):
        raise AssertionError("持锁账号不能启动触发器")

    timing: Timing = Field(default_factory=Timing)
    period: Period = Field(default_factory=Period)
    records: Records = collection(Counter, collection_type=Records)
    notify: Reports = Field(default_factory=Reports)
    result: Runtime = Field(default_factory=Runtime)

    @virtual_field("game.expect")
    def _get_game_expect(self) -> EmulatorExpect:
        from app.execution_session.services import is_worker

        assert not is_worker()
        return EmulatorExpect(width=1280 + self.result.checkpoint, height=720)

    @host_operation
    async def observe(self, checkpoint: int, *, factor: Decimal) -> Decimal:
        from app.execution_session.services import is_worker

        assert not is_worker()
        self.result.checkpoint = checkpoint
        await self.commit()
        return factor * self.result.checkpoint

    @host_operation
    async def period_start(self, previous: Period) -> int | None:
        return previous.start

    @host_operation
    async def apply_series(self) -> int:
        async def write(value):
            self.result.checkpoint = value
            await self.commit()

        await write(31)
        await write(32)
        await asyncio.create_task(write(33))
        try:
            async with config_manager.transaction():
                await write(34)
                raise ValueError("回退本项")
        except ValueError:
            return self.result.checkpoint

    @host_operation
    async def add_records(self) -> None:
        # 同一回执里的两次新增之间，已有成员的值也能改变。
        item = self.records.add(Counter, payload={"value": {"checkpoint": 9}})
        await self.records.commit()
        self.records[item].value.checkpoint = 10
        await self.records[item].commit()
        self.records.add(Counter, source_uid=item, regenerate_uuids=True)
        await self.records.commit()

    def validate_update(self, data, *, scale=1):
        if scale != 1:
            data = {
                "result": {"derived_result": data["result"]["derived_result"] * scale}
            }
        return super().validate_update(data)

    async def commit(self, *, expected_status=None):
        from app.execution_session.services import is_worker

        assert not is_worker()
        if expected_status is None:
            return await super().commit()
        committed = []

        @self.connect(phase="runtime", group="result", field="number")
        def observe(sender, event):
            config_manager.on_commit(lambda: committed.append(event.value))

        await super().commit()
        # 专项在 super 返回后可依据独立根提交的结果继续工作。
        assert self.info.proxy_status == expected_status
        assert committed == [self.result.number]

    async def update(self, other, *, check_visibility=True, increment=0):
        if increment:
            other.result.derived_result += increment
        from app.execution_session.services import is_worker

        assert not is_worker()
        await super().update(other, check_visibility=check_visibility)


class SyntheticScriptConfig(ScriptEntry):
    class ExtraInfo(ConfigGroup):
        RootPath: str = ""

    Info: ExtraInfo = Field(default_factory=ExtraInfo)
    notify: Reports = Field(default_factory=Reports)
    users: ConfigCollection[SyntheticUserConfig] = collection(SyntheticUserConfig)

    @host_operation
    async def add_user(self) -> None:
        self.users.add(SyntheticUserConfig, payload={"info": {"name": "拒绝"}})
        await self.users.commit()


async def check_new_user_before_lock(script):
    @script.users.connect(phase="runtime", kind="add")
    def reject_user(sender, event):
        if event.entry.info.name == "拒绝":
            raise ValueError("拒绝宿主方法新增成员")

    before = list(script.users.keys())
    try:
        await script.add_user()
        raise AssertionError("宿主方法内的新增也应通知现场观察者")
    except ConfigAggregateError:
        assert list(script.users.keys()) == before
    finally:
        script.users.disconnect(reject_user, phase="runtime", kind="add")


async def check_host_signals(account):
    @account.connect(phase="runtime", group="result", field="choice")
    def reject_choice(sender, event):
        if event.value is Choice.CLOSED:
            raise ValueError("拒绝变更")

    account.result.choice = Choice.CLOSED
    try:
        await account.commit()
        raise AssertionError("Literal 枚举在信号中丢失成员身份")
    except ConfigAggregateError:
        assert account.result.choice is Choice.OPEN
    finally:
        account.disconnect(
            reject_choice, phase="runtime", group="result", field="choice"
        )


async def check_record_observations(account):
    records = account.records
    added = []
    changes = []

    @records.connect(phase="runtime")
    def observe_types(sender, event):
        added.append((event.kind, event.entry_type))

    @ExtendedCounter.connect(group="value", field="checkpoint", phase="runtime")
    def observe_extra(sender, event):
        changes.append(event.value)

    # 新类型只在本次登记。无需先读 entry_types 或成员预热观察回调。
    records.add_type(ExtendedCounter)
    await records.commit()
    uid = records.add(ExtendedCounter)
    await records.commit()
    assert added == [("add_type", ExtendedCounter), ("add", ExtendedCounter)]
    records[uid].value.checkpoint = 5
    await records[uid].commit()
    assert changes == [5]
    assert records.entry_types["ExtendedCounter"] is ExtendedCounter
    records.disconnect(observe_types, phase="runtime")
    ExtendedCounter.disconnect(
        observe_extra, group="value", field="checkpoint", phase="runtime"
    )
    records.remove_type(ExtendedCounter)
    await records.commit()
    assert uid not in records

    activated = []
    select = dict(phase="init", group="value", field="checkpoint")

    @Counter.connect(**select)
    def on_create(sender, event):
        if event.value == 9:
            activated.append((sender, sender.value.checkpoint))

    initial = []

    @account.records.connect(kind="add", phase="runtime")
    def read_initial(sender, event):
        assert sender[event.uid] is event.entry
        if initial:
            assert event.add_arguments.source_uid == next(sender.keys())
            assert event.add_arguments.regenerate_uuids
        initial.append([entry.value.checkpoint for entry in sender.values()])

    async with config_manager.transaction():
        await account.add_records()
        assert (
            len(account.records) == 2
            and not account.records.data
            and not account.records.order
        )
        assert len(account.records.effective.model_dump()["data"]) == 2
        first, _ = account.records.values()
        first.value.checkpoint = 12
        await first.commit()
    Counter.disconnect(on_create, **select)
    assert len(activated) == 1 and activated[0][0] is first and activated[0][1] == 9, (
        activated
    )
    account.records.disconnect(read_initial, kind="add", phase="runtime")
    assert initial == [[9], [10, 0]] and first.value.checkpoint == 12

    async def protect(sender, uid, entry):
        assert sender[uid] is entry is first
        raise ConfigRemoveRejected("记录仍在使用")

    @account.records.connect(kind="add", phase="runtime")
    def protect_after_add(sender, event):
        sender.register_remove_guard(protect)

    account.records.add(Counter)
    account.records.remove(first.uid)
    try:
        await account.records.commit()
        raise AssertionError("拒删守卫没有执行")
    except ConfigAggregateError as exc:
        assert isinstance(exc.errors[0], ConfigRemoveRejected)
    finally:
        account.records.disconnect(protect_after_add, kind="add", phase="runtime")
        account.records.unregister_remove_guard(protect)
    assert account.records[first.uid] is first and not first.deleted


async def check_replacements(records, uid, changes):
    import gc

    old = records[uid]
    sample_id = old.samples.add(Sample, payload={"value": {"checkpoint": 37}})
    await old.samples.commit()
    # 只保留 UUID。事务中的删除不能导致已发布集合的成员丢失。
    async with config_manager.transaction(new_boundary=True):
        old.samples.remove(sample_id)
        await old.samples.commit()
        gc.collect()
        assert sample_id in old.samples.data and not old.samples.effective.data
        old.samples.add(Sample, uid=sample_id, payload={"value": {"checkpoint": 37}})
        await old.samples.commit()
    sample = old.samples[sample_id]
    try:
        async with config_manager.transaction():
            records.remove(uid)
            await records.commit()
            assert old.deleted and old.effective.deleted and sample.deleted
            assert old.samples.deleted and old.samples.get(sample_id) is None
            assert sample_id not in old.samples and len(old.samples) == 0
            raise RuntimeError("撤销级联删除")
    except RuntimeError as exc:
        assert str(exc) == "撤销级联删除"
    assert records[uid] is old and sample.value.checkpoint == 37

    # 遍历时联动删除后续项，同 UID 重建的成员应保留在原遍历位置。
    dropped = old.samples.add(Sample)
    replaced = old.samples.add(Sample)
    last_sample = old.samples.add(Sample)
    await old.samples.commit()
    async with config_manager.transaction():
        pending = old.samples.items()
        assert next(pending) == (sample_id, sample)
        old.samples.remove(dropped)
        old.samples.remove(replaced)
        old.samples.add(Sample, uid=replaced, payload={"value": {"checkpoint": 42}})
        await old.samples.commit()
        assert [(key, row.value.checkpoint) for key, row in pending] == [
            (replaced, 42),
            (last_sample, 0),
        ]

        # 已有工作区时，追加的成员也只参与下一轮遍历。
        keys = old.samples.keys()
        assert next(keys) == sample_id
        added = old.samples.add(Sample)
        await old.samples.commit()
        assert list(keys) == [last_sample, replaced]
        assert list(old.samples.keys()) == [sample_id, last_sample, replaced, added]

    changes.clear()
    observed = []

    @records.connect(phase="runtime", kind="add")
    def read_added(sender, event):
        assert sender[uid] is event.entry
        observed.append(
            (sender[uid].value.checkpoint, event.entry.timing.retry.delay_ms)
        )

    for point in (2, 3):
        records.remove(uid)
        records.add(
            Counter,
            uid=uid,
            payload={
                "value": {"checkpoint": point},
                "timing": {"retry": Delay(delay_ms=point)},
            },
        )
    await records.commit()
    assert observed == [(2, 2000), (3, 3000)]
    records.disconnect(read_added, kind="add", phase="runtime")
    removed, first, discarded, last = changes
    assert removed.entry is old and first.entry is discarded.entry
    assert (
        first.entry.deleted
        and last.entry is records[uid]
        and first.entry is not last.entry
    )
    assert [e.add_arguments.payload["value"]["checkpoint"] for e in (first, last)] == [
        2,
        3,
    ]
    try:
        _ = sample.value.checkpoint
        raise AssertionError("已删除记录的子项仍可读取")
    except DeletedNodeError as exc:
        assert exc.uid == sample_id
    records.reload_type("Counter")
    records.remove(uid)
    records.add(Counter, uid=uid)
    await records.commit()
    reloaded, removed_again, added = changes[-3:]
    assert reloaded.kind == "reload_type" and removed_again.entry.deleted
    assert removed_again.entry is not last.entry and added.entry is records[uid]


async def check_published_failure(account, user):
    # 触发器在根事务发布后才因账号锁被拒绝。调用方要收到错误，也要保留已提交的结果。
    callbacks = []
    observed = []

    @account.connect(group="result", field="checkpoint", phase="runtime")
    def record(sender, event):
        observed.append(event.value)

    try:
        async with config_manager.transaction():
            config_manager.on_commit(lambda: callbacks.append("commit"))
            config_manager.on_rollback(lambda: callbacks.append("rollback"))
            account.result.checkpoint = 89
            await account.commit()
            await user.set_state(status="完成")
            account.commands.run = True
    except ConfigAggregateError as error:
        assert isinstance(error.errors[0], TriggerUnavailable)
    else:
        raise AssertionError("触发器拒绝必须在事务退出时报告")
    assert callbacks == ["commit"] and observed == [89]
    assert account.result.checkpoint == 89 and user.status == "完成"


async def check_independent_commits(account):
    history = []
    select = dict(phase="runtime", group="result", field="checkpoint")

    @account.connect(**select)
    def observe(sender, event):
        history.append(event.value)
        if event.value == 35:
            return
        if event.value == 36 and history.count(36) == 1:
            config_manager.on_rollback(lambda: history.append("undone"))
            asyncio.current_task().cancel()

            async def later():
                await asyncio.sleep(0)
                history.append("late")

            return later()
        config_manager.on_commit(lambda: history.append(("done", event.value)))
        if event.value == 34:

            @config_manager.on_rollback
            async def restore():
                sender.result.checkpoint = 35
                await sender.commit()

    try:
        # 一次宿主调用内多次提交，第三次来自新 Task，回退收尾还会重入配置。
        assert await account.apply_series() == 35
        assert history == [
            31,
            ("done", 31),
            32,
            ("done", 32),
            33,
            ("done", 33),
            34,
            35,
        ], history
        # 现场函数取消不应结束整个配置执行者，原暂存可由同一 Task 重试。
        account.result.checkpoint = 36
        try:
            await account.commit()
        except asyncio.CancelledError:
            assert account.result.checkpoint == 35
        await account.commit()
        assert history[-4:] == [36, "undone", 36, ("done", 36)], history
    finally:
        account.disconnect(observe, **select)


async def check_plans(account):
    plans = Config.PlanConfig
    seed = plans[account.info.plan_id]
    await check_rejected_plan(plans, seed)
    try:
        async with config_manager.transaction():
            plans.remove(seed.uid)
            await plans.commit()
            assert seed.deleted and seed.uid not in plans
            uid = plans.add(SyntheticPlan)
            await plans.commit()
            assert uid in plans
            raise RuntimeError("取消计划")
    except RuntimeError as exc:
        assert str(exc) == "取消计划"
    assert uid not in plans and plans[seed.uid] is seed and not seed.deleted
    assert account.info.plan_id == seed.uid
    plans.remove(seed.uid)
    await plans.commit()
    assert seed.uid not in plans and seed.deleted and account.info.plan_id == "-"
    uid = plans.add(SyntheticPlan, payload={"info": {"name": "新计划"}})
    await plans.commit()
    original = plans[uid]
    await check_rejected_plan(plans, original)
    plans.reload_type(SyntheticPlan.__name__)
    await plans.commit()
    assert original.deleted and plans[uid] is not original
    account.info.plan_id = uid
    await account.commit()
    assert account.info.plan_id == uid and plans[uid].info.name == "新计划"


async def check_rejected_plan(plans, original):
    uid = original.uid

    @plans.connect(kind="replace_type")
    def reject(sender, event):
        if event.entry.info.name == "拒绝":
            raise ValueError("拒绝替换")

    payload = {"info": {"name": "初始值"}}
    plans.replace_type(uid, SyntheticPlan, payload=payload)
    # 普通集合的替换在应用时读取 payload，新增则在调用时复制。
    payload["info"]["name"] = "拒绝"
    try:
        await plans.commit()
        raise AssertionError("替换时应执行新实例的观察回调")
    except ConfigAggregateError:
        assert plans[uid] is original and not original.deleted
    finally:
        plans.disconnect(reject, kind="replace_type")


async def check_signal_boundaries(account, other, user):
    patch = account.validate_update({"result": {"derived_result": 4}}, scale=3)
    await account.update(patch, increment=1)
    assert patch.result.derived_result == account.result.derived_result == 13
    await account.update(patch, increment=1)
    assert patch.result.derived_result == account.result.derived_result == 14

    # 没有显式事务时，失败的观察者也不能独立发布运行树状态。
    previous = user.status
    statuses = []
    select = dict(group="info", field="status")

    @type(user).connect(**select)
    def observe_status(sender, event):
        assert sender is user and config_manager.in_transaction
        statuses.append(event)

    uid = user.logs.add(LogRecord)
    await user.logs.commit()
    log = user.logs[uid]
    await log.append_content("开始", "继续")

    @account.connect(phase="runtime", group="result", field="derived_result")
    async def reject(sender, event):
        await user.set_state(status="异常")
        await log.append_content("撤销")
        assert log.info.content[-1] == "撤销"
        raise ValueError("拒绝本次进度")

    account.result.derived_result = 15
    try:
        await account.commit()
        raise AssertionError("未传播进度异常")
    except ConfigAggregateError:
        assert user.status == previous and account.result.derived_result == 14
        assert log.info.content == ["开始", "继续"]
    account.disconnect(reject, phase="runtime", group="result", field="derived_result")
    type(user).disconnect(observe_status, **select)
    assert [event.value for event in statuses] == ["异常"]

    # 在宿主重发原事件。只通知当前仍订阅的接收者，不重新写入已回滚的状态。
    replayed = []

    @user.connect(**select)
    async def replay(sender, event):
        assert event.node is sender is user
        other.result.derived_result = 23
        await other.commit()
        replayed.append((event.value, other.result.derived_result))
        raise ValueError("本次手动派发失败")

    try:
        async with config_manager.transaction():
            await type(user).send(sender=user, event=statuses[0])
            raise AssertionError("显式派发未调用实例接收者")
    except ValueError:
        assert replayed == [("异常", 23)]
        assert other.result.derived_result == 0 and user.status == previous
    user.disconnect(replay, **select)
    assert len(statuses) == 1

    # 前项回调只暂存就失败，后两项仍生效。收尾读取整批最终状态。
    completed = []

    @account.connect(phase="runtime", group="result", field="derived_result")
    async def progress(sender, event):
        if event.value == 15:
            user.info.status = "完成"
            raise ValueError("进度无效")
        await user.set_state(status="执行中" if event.value == 16 else "完成")
        config_manager.on_commit(lambda: completed.append((event.value, user.status)))

    account.result.derived_result = 15
    account.result.derived_result = 16
    account.result.derived_result = 17
    try:
        await account.commit()
        raise AssertionError("未传播进度异常")
    except ConfigAggregateError as exc:
        assert [type(error) for error in exc.errors] == [ValueError]
    assert account.result.derived_result == 17
    assert completed == [(16, "完成"), (17, "完成")]
    account.disconnect(
        progress, phase="runtime", group="result", field="derived_result"
    )

    seen = []
    select = dict(phase="runtime", group="info", field="proxy_status")

    async def observe(sender, event):
        seen.append(
            (
                event.value,
                next(
                    tag.text
                    for tag in sender.info.tags
                    if tag.text.startswith("代理：")
                ),
            )
        )
        config_manager.on_commit(lambda: seen.append("commit"))
        config_manager.on_rollback(lambda: seen.append("rollback"))
        sender.disconnect(observe, **select)
        if event.value != "accepted":
            other.result.derived_result = 46
            raise ValueError("拒绝本次修改")
        await user.set_state(status="执行中")
        try:
            async with config_manager.transaction(new_boundary=True):
                other.result.derived_result = 77
                await other.commit()
                assert other.result.derived_result == 77
                raise RuntimeError("撤销内层修改")
        except RuntimeError as exc:
            assert str(exc) == "撤销内层修改"

    account.connect(observe, **select)
    account.info.proxy_status = "first"
    account.info.proxy_status = "second"
    try:
        await account.commit()
        raise AssertionError("未传播观察者异常")
    except ConfigAggregateError as exc:
        assert [type(error) for error in exc.errors] == [ValueError, ValueError]
    await other.commit()
    assert not account.info.proxy_status and other.result.derived_result == 0
    account.info.proxy_status = "accepted"
    await account.commit()
    assert user.status == "执行中"
    account.info.proxy_status = ""
    await account.commit()
    assert seen == [
        ("first", "代理：first"),
        "rollback",
        ("second", "代理：second"),
        "rollback",
        ("accepted", "代理：accepted"),
        "commit",
    ]
    assert other.result.derived_result == 0


def reject_checkpoint(sender, event):
    if event.value == 17:
        raise ValueError("宿主的原订阅没有解除")


async def check_subscriptions(account):
    first, second = [], []
    delivered = asyncio.Event()

    def before(sender, event):
        first.append(event.value)

    def after(sender, event):
        second.append(event.value)

    async def published(sender, event):
        if event.value == 11:
            delivered.set()

    select = dict(phase="runtime", group="result", field="checkpoint")
    for sender in (type(account), account):
        try:
            sender.connect(reject_checkpoint, **select)
        except ValueError:
            pass
        else:
            raise AssertionError("宿主已登记过同一接收者")
        sender.disconnect(reject_checkpoint, **select)

    class Subscriber:
        def receive(self, sender, event):
            first.append(event.value)

    try:
        account.connect(Subscriber().receive, **select)
    except TypeError:
        pass
    else:
        raise AssertionError("拒绝无法附着弱订阅的绑定方法")
    account.connect(before, **select)
    account.connect(published, **select)
    with config_manager.transaction_sync():
        account.result.checkpoint = 11
        await account.commit()
    assert first == [11]
    await asyncio.wait_for(delivered.wait(), 2)
    account.disconnect(published, **select)
    async with config_manager.transaction():
        account.result.checkpoint = 17
        await account.commit()
        account.disconnect(before, **select)
        account.connect(after, **select)
        account.result.checkpoint = 19
        await account.commit()
    assert first == [11, 17] and second == [19]
    account.disconnect(after, **select)


class SyntheticWorker(AutoProxyWorker):
    async def check(self) -> str | None:
        assert self.user_config.notify.if_send_six_star
        assert self.user_config.notify.to_address == ""
        exe = Path(self.expander.script_config.Info.RootPath) / "synthetic_app.exe"
        if not exe.exists():
            return f"缺少可执行文件：{exe.name}"
        return None

    async def main_logic(self) -> None:
        if (Path(self.expander.script_config.Info.RootPath) / "clients").exists():
            assert self.device.device_uid == self.user_config.game.device_id
            devices = self.device.control.config.devices
            order = list(devices.keys())
            devices.set_order(order[::-1])
            await devices.commit()
            assert list(devices.keys()) == order[::-1]
        if (Path(self.expander.script_config.Info.RootPath) / "logflow").exists():
            from tests.support.log_flow_functions import exercise_remote_analysis

            await exercise_remote_analysis(self)
        elif (Path(self.expander.script_config.Info.RootPath) / "task_retry").exists():
            begin_attempt(self, 1, phase="work", limit=3)
            begin_attempt(self, 2, phase="work", limit=3)
            begin_attempt(self, 3, phase="work", limit=3)
        result = self.user_config.result
        assert result.host_multiplier == 0
        if result.derive_on_host:
            patch = self.user_config.validate_update({"result": {"checkpoint": 2}})
            patch.result.checkpoint = 6
            assert (
                patch.result.derived_result == 18 and patch.result.host_multiplier == 0
            )
            await self.user_config.update(patch)
            assert result.derived_result == 18
        else:
            # 现场值由执行端作为显式输入交给宿主，宿主依赖则在宿主计算。
            result.derived_result = 7 * 3
        result.checkpoint = 7
        await self.user_config.commit()
        assert result.derived_result == 21
        if (Path(self.expander.script_config.Info.RootPath) / "unrelated").is_file():
            try:
                await config_manager.flush()
                raise AssertionError("显式保存应返回宿主的写盘错误")
            except ConfigAggregateError as exc:
                assert any(
                    isinstance(error, ConfigPersistenceError) for error in exc.errors
                )
        await self.user_info.set_state(status="完成")


class SyntheticExpander(UserExpander):
    def __init__(self, script, config, *, device=None):
        super().__init__(script, config, device=device)
        config.info.name = "构造器暂存"
        self.constructor_check = asyncio.create_task(self._probe_constructor_scope())
        self.checkpoints = []

        @Counter.connect(group="value", field="checkpoint")
        def before_lease(sender, event):
            self.checkpoints.append(event.value)
            if event.value == 42:
                raise ValueError("拒绝本次进度")

        self.before_lease = before_lease
        self.added = []

        @Records.connect(kind="add")
        def before_add(sender, event):
            self.added.append(event.uid)

        self.before_add = before_add

    async def _probe_constructor_scope(self):
        from contextvars import Context

        async def without_ticket():
            try:
                self.script_config.info.name = "无票写入"
            except ValueError:
                return
            raise AssertionError("清空上下文不应继承脚本写票")

        await asyncio.create_task(without_ticket(), context=Context())
        self.script_config.info.name = "构造器后台写设置"
        await self.script_config.commit()
        assert self.script_config.info.name == "构造器后台写设置"

    async def check(self) -> str | None:
        await self.constructor_check
        assert self.script_config.info.name == "构造器后台写设置"
        await self.script_config.commit()
        assert self.script_config.info.name == "构造器暂存"
        assert self.script_config.notify.if_send_six_star
        if self.account_group_scope is not None:
            assert self.script_config.notify.to_address == ""
        if not self.script_config.Info.RootPath:
            return "未配置安装目录"
        return None

    async def dispatch_users(self, users):
        root = Path(self.script_config.Info.RootPath)
        if (root / "stop").exists() or (root / "stop_gate").exists():
            from contextlib import nullcontext

            from app.utils.common.process.scope import current_process_scope

            async def save():
                self.script_config.info.name = "停止检查已保存"
                await self.script_config.commit()

            current_process_scope.get().add_check("save", save, timeout=3)
            gate = (
                config_manager.execution_gate()
                if (root / "stop_gate").exists()
                else nullcontext()
            )
            async with gate:
                (root / "ready").touch()
                await asyncio.Event().wait()
        if not (root / "parity").exists():
            return await super().dispatch_users(users)
        await check_new_user_before_lock(self.script_config)
        group = self.account_group_scope or self.lock_user_group
        async with group(users) as accounts:
            a, b = (
                accounts.values()
                if self.account_group_scope
                else (row for _, row in accounts)
            )
            assert a.is_locked and b.is_locked
            assert a.game.expect == EmulatorExpect(
                width=1280 + a.result.checkpoint, height=720
            )
            if (Path(self.script_config.Info.RootPath) / "disconnect").exists():
                import os

                async with config_manager.transaction():
                    a.info.enabled = False
                    await a.commit()
                    assert a.info.last_result == "disabled"
                    os._exit(18)  # 仅终止当前测试启动的临时执行器。
            if self.account_group_scope is not None:
                # 消息在入队前就因 UTF-8 编码失败。回滚和下一次事务仍应正常执行。
                try:
                    async with config_manager.transaction():
                        a.info.last_result = "暂存"
                        await a.commit()
                        a.info.last_result = chr(0xDC80)
                except UnicodeEncodeError:
                    assert not a.info.last_result
                else:
                    raise AssertionError("不可编码的配置值应当场报错")
            user = users[0]
            previous = user.status
            try:
                async with config_manager.transaction():
                    a.info.enabled = False
                    await a.commit()
                    await user.set_state(status="异常")
                    assert user.status == "异常"
                    assert a.info.last_result == "disabled"

                    async def external():
                        assert user.status == previous
                        assert a.info.model_dump()["enabled"]
                        assert a.effective.info.model_dump()["enabled"]
                        return a.info.enabled

                    assert a.info.model_dump()["enabled"]
                    assert (
                        a.effective is a.effective
                        and not a.effective.info.model_dump()["enabled"]
                    )
                    assert await asyncio.create_task(external())
                    b.info.proxy_status = "bad"
                    await b.commit()
                    raise AssertionError("拒绝操作应当场抛错")
            except ConfigAggregateError:
                pass
            assert a.info.enabled and not a.info.last_result
            assert user.status == previous
            observed_results = []

            @b.connect(phase="runtime", group="info", field="last_result")
            def result_changed(sender, event):
                observed_results.append(event.value)

            b.info.proxy_status = "bad"
            b.info.last_result = "kept"
            try:
                await b.commit()
                raise AssertionError("普通提交没有汇总错误")
            except ConfigAggregateError:
                assert b.info.last_result == "kept" and not b.info.proxy_status
                assert observed_results == ["kept"]
            retry = asyncio.Event()
            cancelled = asyncio.Event()

            async def concurrent():
                b.info.name = "并发修改"
                try:
                    await b.commit()
                except asyncio.CancelledError:
                    cancelled.set()
                    await retry.wait()
                    await b.commit()

            async with config_manager.transaction():
                writer = asyncio.create_task(concurrent())
                await asyncio.sleep(0)
                a.info.enabled = False
                await a.commit()
                assert not writer.done()
                writer.cancel()
                await asyncio.wait_for(cancelled.wait(), 3)
                try:
                    async with config_manager.transaction(new_boundary=True):
                        b.info.last_result = "drop"
                        await b.commit()
                        raise ValueError("撤销内层")
                except ValueError:
                    pass
                assert b.info.last_result == "kept"
            retry.set()
            await asyncio.wait_for(writer, 3)
            assert a.info.last_result == "disabled" and b.info.name == "并发修改"

            def inspect_account():
                assert a.is_locked and a.info.last_result == "disabled"
                try:
                    a.info.name = "不继承写票"
                except ValueError:
                    return
                raise AssertionError("普通线程不应继承账号写票")

            await asyncio.get_running_loop().run_in_executor(None, inspect_account)
            # 复位旧设备引用的内部事务不能消费外层暂存的改名。
            a.info.name = "保留改名"
            await a.update(type(a).model_validate({"game": {"game_id": "-"}}))
            assert not a.game.unavailable_reason and a.info.name != "保留改名"
            await a.commit()
            assert a.info.name == "保留改名"
            collection_changes = []

            @a.records.connect(phase="runtime")
            def records_changed(sender, event):
                if event.kind == "remove":
                    assert (
                        event.entry.deleted
                        and event.entry.activation_state.name == "ACTIVE"
                    )
                    assert not config_manager.is_persisted(event.entry)
                    assert not config_manager.is_persist_root(event.entry)
                collection_changes.append(event)

            item = a.records.add(Counter, payload={"value": {"checkpoint": 9}})
            duplicate = a.records.add(Counter)
            await a.records.commit()
            assert self.added[-2:] == [item, duplicate]
            Records.disconnect(self.before_add, kind="add")
            a.records[item].value.checkpoint = 42
            try:
                await a.records[item].commit()
            except ConfigAggregateError:
                assert (
                    self.checkpoints[-1] == 42 and a.records[item].value.checkpoint == 9
                )
            else:
                raise AssertionError("账号租用前的类订阅未生效")
            Counter.disconnect(self.before_lease, group="value", field="checkpoint")
            added = collection_changes[0]
            assert (
                added.entry is a.records[item]
                and added.add_arguments.entry_type is Counter
            )
            assert added.add_arguments.uid is None
            assert added.add_arguments.payload == {"value": {"checkpoint": 9}}
            a.records.set_order([duplicate, item])
            await a.records.commit()
            assert list(a.records.keys()) == [duplicate, item]
            removed = a.records[duplicate]
            async with config_manager.transaction():
                a.records.remove(duplicate)
                await a.records.commit()
                async with config_manager.transaction(new_boundary=True):
                    a.records.add("Counter", uid=str(duplicate), source_uid=item)
                    await a.records.commit()
                    replacement = a.records[duplicate]
                a.records.remove(duplicate)
                await a.records.commit()
            assert removed.deleted and list(a.records.keys()) == [item]
            assert [(e.kind, e.uid) for e in collection_changes] == [
                ("add", item),
                ("add", duplicate),
                ("set_order", None),
                ("remove", duplicate),
                ("add", duplicate),
                ("remove", duplicate),
            ]
            assert removed is not replacement and collection_changes[3].entry is removed
            assert (
                collection_changes[4].entry is replacement
                and collection_changes[5].entry is replacement
            )
            args = collection_changes[4].add_arguments
            assert (
                args.uid == str(duplicate)
                and args.entry_type == "Counter"
                and args.source_uid == item
            )
            await check_replacements(
                records=a.records, uid=item, changes=collection_changes
            )
            await check_host_signals(b)
            await check_record_observations(b)
            await check_signal_boundaries(account=a, other=b, user=users[0])
            await check_plans(a)
            await check_subscriptions(b)
            await check_independent_commits(b)
            await check_published_failure(b, users[1])
            accounts = self.script_config.users
            order = list(accounts.keys())
            orders = []

            @accounts.connect(kind="set_order")
            def reordered(sender, event):
                orders.append([item.uid for item in event.order])

            accounts.set_order(order[::-1])
            await accounts.commit()
            assert orders == [order[::-1]] and list(accounts.keys()) == order[::-1]
            try:
                accounts.remove(a.uid)
            except ValueError:
                pass
            else:
                raise AssertionError("全员可见仍须遵守成员锁")
            key = accounts.add(SyntheticUserConfig, source_uid=a.uid)
            await accounts.commit()
            previous = accounts[key]
            initialized = []

            @SyntheticUserConfig.connect(phase="init", group="info", field="name")
            def validate_account(sender, event):
                initialized.append((sender.uid, sender.info.name))
                if event.value == "拒绝账号":
                    raise ValueError("账号不可用")

            denied = accounts.add(
                SyntheticUserConfig, payload={"info": {"name": "拒绝账号"}}
            )
            accounts.remove(key)
            accounts.add(
                SyntheticUserConfig, uid=key, payload={"info": {"name": "替换账号"}}
            )
            try:
                await accounts.commit()
            except ConfigAggregateError:
                assert denied not in accounts
            else:
                raise AssertionError("新增账号绕过了初始化校验")
            assert initialized == [(denied, "拒绝账号"), (key, "替换账号")]
            assert previous.deleted and accounts[key].info.name == "替换账号"
            a.records[item].value.checkpoint = 7
            await a.records[item].commit()
            assert a.records[item].value.checkpoint == 7
            assert a.profile.label == "INITIAL"
            assert a.profile.device_path.is_absolute()
            a.profile.device_path = PurePosixPath("/sdcard/after")
            a.profile.policy = TaggedPolicy(mode=Choice.CLOSED, tags=["selected"])
            a.result.policy = Alternate.Policy()
            a.result.mixed = {1: 1, "1": 2}
            a.result.number = Decimal("1.25")
            await a.commit(expected_status=a.info.proxy_status)
            assert a.profile.device_path == PurePosixPath("/sdcard/after")
            assert isinstance(a.profile.policy, TaggedPolicy)
            assert a.profile.policy.tags == ["selected"]
            assert type(a.profile.policy.mode) is str
            assert a.profile.model_dump()["policy"] == {
                "mode": "closed",
                "tags": ["selected"],
            }
            assert type(a.result.policy) is Alternate.Policy
            assert type(a.result.number) is Decimal and a.result.mixed == {1: 1, "1": 2}
            a.result.number = "1.25"
            await a.commit()
            assert type(a.result.number) is str

            def synchronous():
                with config_manager.transaction_sync():
                    assert not a.info.enabled

            synchronous()
            await asyncio.to_thread(synchronous)
            # 当前异步事务占用入口。事件循环回调不能像普通线程一样阻塞排队。
            conflicts = []

            def compete():
                try:
                    synchronous()
                except RuntimeError as exc:
                    conflicts.append(type(exc))

            async with config_manager.transaction():
                asyncio.get_running_loop().call_soon(compete)
                await asyncio.sleep(0)
                assert conflicts == [RuntimeError]
            periods = []

            @a.connect(phase="runtime", group="period", field="start")
            def read_period(sender, event):
                periods.append((sender.period.start, sender.period.end))

            async with config_manager.transaction():
                await a.update(
                    type(a).model_validate({"period": {"start": 3, "end": 7}})
                )
                assert (a.period.start, a.period.end) == (3, 7)
                try:
                    async with config_manager.transaction(new_boundary=True):
                        await a.update(
                            type(a).model_validate(
                                {"period": {"start": None, "end": None}}
                            )
                        )
                        assert a.period.start is None and a.period.end is None
                        raise RuntimeError("撤销内层修改")
                except RuntimeError as exc:
                    assert str(exc) == "撤销内层修改"
                    assert (a.period.start, a.period.end) == (3, 7)
            a.disconnect(read_period, phase="runtime", group="period", field="start")
            assert periods[0] == (3, 7)
            cold = type(a).model_validate(
                {
                    "period": {"start": 5, "end": 9},
                    "timing": {"slotNumber": 27, "retry": {"delay_ms": 8}},
                }
            )
            cold.period.model_fields_set.remove("end")
            await a.update(cold)
            assert (a.period.start, a.period.end) == (5, 7)

            async def prepare():
                return a.validate_update({"period": {"start": 4}})

            prepared = await asyncio.create_task(prepare())
            copied = prepared.model_copy()
            await a.update(copied)
            assert (a.period.start, a.period.end) == (4, 7)
            await a.update(a.validate_update({"period": {"start": 5}}))
            await a.update(prepared)
            assert (a.period.start, a.period.end) == (4, 7)
            await a.update(prepared)
            async with config_manager.transaction():
                await b.update(
                    type(b).model_validate({"period": {"start": 6, "end": 11}})
                )
                await b.update(prepared)
            assert (b.period.start, b.period.end) == (4, 11) and a.period.end == 7
            assert await b.period_start(a.period) == 4
            assert a.period == Period(start=4, end=7)
            assert a.period != Period()
            patch = a.validate_update({"info": {"name": "更新账号", "tags": []}})
            assert patch.info.model_fields_set == {"name", "tags"}
            a.info.enabled = True
            await a.commit()
            # 和校验时的补全值相同，仍是调用者显式给出的字段。
            patch.info.enabled = False
            # 分组内显式赋值可单独导出。只有父对象也选中该组，update 才会应用它。
            patch.period.start = 5
            assert patch.period.model_dump(exclude_unset=True) == {"start": 5}
            assert "period" not in patch.model_fields_set
            await asyncio.gather(a.update(patch))
            assert a.info.name == "更新账号" and not a.info.enabled
            assert a.period.start == 4
            patch.model_fields_set.add("period")
            await a.update(patch)
            assert (a.period.start, a.period.end) == (5, 7)
            seen = []

            @a.connect(phase="runtime", group="result", field="checkpoint")
            async def progress(sender, event):
                seen.append((event.old_value, event.value, sender.result.checkpoint))

            async with config_manager.transaction():
                a.result.checkpoint = 2
                await a.commit()
                assert seen == [(0, 2, 2)]
            assert seen == [(0, 2, 2)]
            observed = await a.observe(6, factor=Decimal("3.5"))
            assert (
                type(observed) is Decimal
                and observed == 21
                and a.result.checkpoint == 6
            )
            assert seen == [(0, 2, 2), (2, 6, 6)]
            async with config_manager.transaction():
                a.result.checkpoint = 11
                a.result.checkpoint = 17
                await a.commit()
            assert seen[-2:] == [(6, 11, 11), (11, 17, 17)]
            for user in users:
                await user.set_state(status="完成")

    def build_worker(self, user, config, *, device):
        return SyntheticWorker(self, user, config, device=device)

    async def finish(self) -> None:
        from app.core import Notify
        from app.models.notification.report import TaskResultReport

        if (Path(self.script_config.Info.RootPath) / "parity").exists():
            self.script_config.info.name = "收尾已提交"
            await self.script_config.commit()
            self.script_config.info.name = "未确认的暂存"
        await Notify.push_proxy_result(
            title="SyntheticL3",
            report=TaskResultReport(
                start_time="2026-01-01 00:00:00",
                end_time="2026-01-01 00:00:01",
                completed_count=0,
                uncompleted_count=1,
                result="异常",
            ),
            task_info=self.task_info,
        )


class PLUGIN(ScriptAdapterPlugin):
    script_type_key = "SyntheticL3"
    decl = ScriptTypeDecl(
        script_type=SyntheticScriptConfig,
        user_type=SyntheticUserConfig,
        plan_type=SyntheticPlan,
        expander_class=SyntheticExpander,
        execution_session_check=lambda config, ctx: None,
    )
