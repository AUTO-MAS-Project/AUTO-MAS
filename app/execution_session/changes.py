"""托管与账号只沿当前执行租约搬运已提交的配置差量。"""

import asyncio
import json
from uuid import UUID

from pydantic import BaseModel, TypeAdapter

from app.config import (
    ConfigAggregateError,
    FieldChangeEvent,
    TransactionContext,
    UiVisibility,
    config_manager,
)
from app.models.config import ScriptEntry, UserEntry

from .errors import SessionUnavailable
from .projection import RuntimePaths, runtime_paths, runtime_value
from .protocol import Frame
from .rpc_bridge import Bridge

type _Batch = dict[tuple[str, str], tuple[object, object]]


class RuntimeChanges:
    def __init__(
        self, entry: ScriptEntry | UserEntry, uid: str, bridge: Bridge, snapshot: Frame
    ):
        self.entry = entry
        self.uid = uid
        self.bridge = bridge
        self.failure: Exception | None = None
        paths = runtime_paths(entry, snapshot, mounted=True)
        pending: dict[TransactionContext, _Batch] = {}
        sending = asyncio.Lock()
        sender_task = None

        @entry.connect(phase="runtime", kind="set")
        async def changed(sender: object, event: FieldChangeEvent) -> None:
            key = event.group, event.field
            if key not in paths:
                return
            ctx = config_manager.current
            assert ctx is not None
            scope = ctx.root
            group, name = key
            if entry._ui_visibility(group, name) == UiVisibility.MASKED:
                raise SessionUnavailable("运行状态写回超出授权范围")
            # 普通 commit 逐操作提交，回调却等整批执行入口释放后才运行。
            # 在本事务工作区冻结线值，不能到回调时再读后续事务已改过的 live。
            current = runtime_value(entry.effective.__dict__[group].__dict__[name])
            batch = pending.setdefault(scope, {})
            first = not batch
            previous = batch.get(key)
            initial = (
                runtime_value(entry.__dict__[group].__dict__[name])
                if previous is None
                else previous[0]
            )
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
                if initial != current:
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


def _fully_supplied(value: object) -> bool:
    """差量到字段为止；嵌套文档必须完整，不能用缺省值悄悄补齐被裁掉的列。"""
    if isinstance(value, BaseModel):
        fields = type(value).model_fields.keys()
        return fields == value.model_fields_set and all(
            _fully_supplied(value.__dict__[key]) for key in fields
        )
    if isinstance(value, dict):
        return all(_fully_supplied(item) for item in value.values())
    if isinstance(value, (list, tuple, set, frozenset)):
        return all(_fully_supplied(item) for item in value)
    return True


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
    async with config_manager.transaction():
        # 等待配置执行入口期间，原票据可能已经归还。
        if token is None or entry._lock_x != token:
            raise SessionUnavailable("配置租约已失效")
        try:
            for group, fields in patch.items():
                model = type(entry.__dict__[group])
                for name, value in fields.items():
                    if entry._ui_visibility(group, name) == UiVisibility.MASKED:
                        raise SessionUnavailable("运行状态写回超出授权范围")
                    # 只校验 JSON 线型，避免 true 或 "1" 被当作整数。取值及关联约束
                    # 交给原对象的配置模型，不能拿其它字段的默认值拼成一份新配置。
                    parsed = TypeAdapter(
                        model.model_fields[name].annotation
                    ).validate_json(json.dumps(value, allow_nan=False), strict=True)
                    if not _fully_supplied(parsed):
                        raise SessionUnavailable("运行状态字段不完整")
            validated = entry.validate_update(patch)
            # 迁移别名或掩码占位不能将一笔回写改写为另一组字段或空操作。
            if validated.model_fields_set != patch.keys() or any(
                validated.__dict__[group].model_fields_set != fields.keys()
                for group, fields in patch.items()
            ):
                raise SessionUnavailable("运行状态写回超出授权范围")
            await entry.update(validated, check_visibility=False)
        except (ValueError, TypeError, ConfigAggregateError) as exc:
            raise SessionUnavailable("运行状态写回字段值非法") from exc
        if entry._lock_x != token:
            raise SessionUnavailable("配置租约已失效")
