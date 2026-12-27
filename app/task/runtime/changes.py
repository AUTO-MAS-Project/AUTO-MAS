"""托管与账号只沿当前执行租约搬运已提交的配置差量。"""

import asyncio
from uuid import UUID

from app.config import (
    ConfigAggregateError,
    FieldChangeEvent,
    TransactionContext,
    config_manager,
)
from app.config.task_fields import (
    _capture_task_values,
    _checked_task_changes,
    _in_temporary_binding,
    _is_task_result,
    _task_writes,
)
from app.config.task_values import (
    RuntimePaths,
    parse_runtime_value,
    runtime_matches,
    runtime_paths,
    runtime_value,
    same_wire,
)
from app.execution_session.errors import SessionUnavailable
from app.execution_session.protocol import Frame
from app.models.config import ScriptEntry, UserEntry

from .clients import Bridge

type _Batch = dict[tuple[str, str], tuple[object, object]]


class RuntimeChanges:
    def __init__(
        self, entry: ScriptEntry | UserEntry, uid: str, bridge: Bridge, snapshot: Frame
    ):
        self.entry = entry
        self.uid = uid
        self.bridge = bridge
        self.failure: Exception | None = None
        paths = runtime_paths(entry, snapshot)
        pending: dict[TransactionContext, _Batch] = {}
        sending = asyncio.Lock()
        sender_task = None

        @entry.connect(phase="runtime", kind="set")
        async def changed(sender: object, event: FieldChangeEvent) -> None:
            key = group, name = event.group, event.field
            if _in_temporary_binding() or not _is_task_result(entry, group, name):
                return
            if key not in paths:
                raise SessionUnavailable(
                    f"运行结果未完整下发，无法保存：{group}.{name}"
                )
            ctx = config_manager.current
            assert ctx is not None
            scope = ctx.root
            field = type(entry.__dict__[group]).model_fields[name]
            # 先冻结本次工作区，不能在根事务回调中读到未来提交的值。
            current = runtime_value(
                field, entry.effective.__dict__[group].__dict__[name]
            )
            batch = pending.get(scope, {})
            first = not batch
            previous = batch.get(key)
            initial = (
                runtime_value(field, entry.__dict__[group].__dict__[name])
                if previous is None
                else previous[0]
            )
            pending[scope] = batch
            batch[key] = initial, current

            # 子边界可能单独回退，包括再次写入父事务已改动的同一字段。
            @config_manager.on_rollback
            def discard() -> None:
                if previous is None:
                    del batch[key]
                else:
                    batch[key] = previous
                if not batch:
                    del pending[scope]

            if first:

                @config_manager.on_commit
                async def sync() -> None:
                    nonlocal sender_task
                    if scope not in pending:
                        return
                    if sender_task is asyncio.current_task():
                        self.failure = SessionUnavailable("运行状态写回回执重入")
                        pending.pop(scope)
                        return
                    # 一个执行入口内可能已发布多笔根事务。释放入口后，按发布顺序
                    # 发送这一批，不能在等待第一笔 ACK 时让其它 Task 抢到第二笔前面。
                    try:
                        async with sending:
                            if scope not in pending:
                                return
                            published = [root for root in pending if root.committed]
                            sender_task = asyncio.current_task()
                            try:
                                for root in published:
                                    await self.sync(pending[root])
                                    del pending[root]
                            finally:
                                sender_task = None
                    except asyncio.CancelledError:
                        self.failure = SessionUnavailable("运行状态写回未确认")
                        raise

        self.changed = changed

    async def sync(self, batch: _Batch) -> None:
        if self.failure:
            return
        try:
            patch: Frame = {}
            for (group, name), (initial, current) in batch.items():
                if not same_wire(initial, current):
                    patch.setdefault(group, {})[name] = current
            if patch:
                method = (
                    "patch_user"
                    if isinstance(self.entry, UserEntry)
                    else "patch_script"
                )
                await self.bridge.call(method, uid=self.uid, patch=patch)
        except Exception as exc:
            # 配置框架记录回调失败后会继续收尾，必须在释放账号前向 L3 报告。
            self.failure = exc


async def apply_patch(
    entry: ScriptEntry | UserEntry, patch: Frame, paths: RuntimePaths, token: UUID
) -> None:
    if (
        not isinstance(patch, dict)
        or not patch
        or any(
            not isinstance(fields, dict)
            or not fields
            or any((group, name) not in paths for name in fields)
            for group, fields in patch.items()
        )
    ):
        raise SessionUnavailable("运行状态写回超出授权范围")
    async with config_manager.transaction(new_boundary=True):
        # 等待配置执行入口期间，原票据可能已经归还。
        if token is None or entry._lock_x != token:
            raise SessionUnavailable("配置租约已失效")
        try:
            typed: Frame = {}
            for group, fields in patch.items():
                model = type(entry.__dict__[group])
                typed[group] = {}
                for name, value in fields.items():
                    if not _is_task_result(entry, group, name):
                        raise SessionUnavailable("运行状态写回超出授权范围")
                    typed[group][name] = parse_runtime_value(
                        model.model_fields[name], value
                    )
            # 模型继续校验已还原的类型，不再靠 Python 的宽松模式猜联合类型。
            validated = entry.validate_update(typed)
            # 迁移别名或掩码占位不能将一笔回写改成别列或空操作。
            if validated.model_fields_set != patch.keys() or any(
                validated.__dict__[group].model_fields_set != fields.keys()
                for group, fields in patch.items()
            ):
                raise SessionUnavailable("运行状态写回超出授权范围")
            with _task_writes(entry):
                before = _capture_task_values(entry)
                await entry.update(validated, check_visibility=False)
                actual = _checked_task_changes(entry, before)
                # 宿主热校验或订阅不能把分身未提交的结果一并保存。
                if any(name not in patch.get(group, {}) for group, name in actual):
                    raise SessionUnavailable("宿主产生了未提交的运行结果字段")
            # 宿主的真实模型及信号若把值改成另一个结果，回退而不是给虚假 ACK。
            for group, fields in patch.items():
                storage = entry.effective.__dict__[group]
                for name, value in fields.items():
                    field = type(storage).model_fields[name]
                    if not runtime_matches(field, storage.__dict__[name], value):
                        raise SessionUnavailable("宿主无法原样保存运行结果字段")
        except (ValueError, TypeError, ConfigAggregateError) as exc:
            raise SessionUnavailable("运行状态写回字段值非法") from exc
        if entry._lock_x != token:
            raise SessionUnavailable("配置租约已失效")
