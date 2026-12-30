"""L1 配置集合 ``ConfigCollection``：管理多个 ConfigEntry 成员。

公开文档字段仅 ``order`` + ``data``（§3.9）。

Entry 类型表：构造时由 ``entry_types`` / ``_default_entry_types`` 灌入；
运行时经 ``add_type`` / ``remove_type`` / ``reload_type`` 变更（全 Collection 通用，见规格 §5.4）。
"""

from __future__ import annotations

import weakref
from collections.abc import Awaitable, Callable, Sequence
from copy import deepcopy
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Generic, Iterator, Self, TypeVar, cast
from uuid import UUID, uuid4

from pydantic import (
    BaseModel,
    Field,
    PrivateAttr,
    SerializationInfo,
    ValidationError,
    model_serializer,
)
from pydantic_core.core_schema import SerializerFunctionWrapHandler

from ..errors import ConfigAggregateError, ConfigError, DeletedNodeError
from ..signals import CollectionAddArguments, CollectionChangeEvent
from ..task_fields import _check_task_access, _under_task_writes
from .manager import TransactionContext, config_manager, execution_owner
from .node import ConfigNode, ExportContext, NodeState, _ActivationState
from .remote import DeferredInput, commit_receipt
from .staging import StagedOp, StageKind

if TYPE_CHECKING:
    from .entry import ConfigEntry

TEntry = TypeVar("TEntry", bound=ConfigNode)

type RemoveGuard[E: ConfigNode] = Callable[
    [ConfigCollection[E], UUID, E], Awaitable[None]
]
"""commit 应用 remove 前的异步守卫；抛错则本笔事务失败回滚。"""


class CollectionOrderItem(BaseModel):
    """Collection 索引项：``{ uid, type }``。"""

    uid: UUID
    type: str  # Entry 子类名，如 "ExampleQueue"


def _member_type(op: StagedOp) -> type[ConfigEntry]:
    from .entry import ConfigEntry

    assert op.entry_type is not None
    if not issubclass(op.entry_type, ConfigEntry):
        raise TypeError(f"Collection 成员须为 ConfigEntry 子类: {op.entry_type!r}")
    return op.entry_type


def _describe_error(exc: BaseException) -> str:
    """单个错误的描述：只有类型名、字段路径和错误类别，不带任何输入值。

    异常正文（尤其 pydantic 的校验错误）会带着配置原值，里面可能有密码、令牌、
    Webhook 地址，不能进界面和日志。
    """
    if isinstance(exc, ValidationError):
        parts = []
        for error in exc.errors(include_url=False, include_input=False):
            loc = ".".join(str(part) for part in error.get("loc", ())) or "<根>"
            parts.append(f"{loc}（{error.get('type', 'unknown')}）")
        if parts:
            return f"{type(exc).__name__}: " + "，".join(parts)
    return f"TypeError: {exc}" if isinstance(exc, TypeError) else type(exc).__name__


def _error_summary(exc: BaseException, limit: int = 300) -> str:
    """配置加载失败的简短原因，保留定位并隐藏校验输入值。"""
    errors: list[BaseException] = []
    pending: list[BaseException] = [exc]
    while pending:
        # 逐层提交会把同一个错误包几层聚合，摘要只留最里面的。
        current = pending.pop(0)
        if isinstance(current, ConfigAggregateError) and current.errors:
            pending[:0] = current.errors
        else:
            errors.append(current)
    text = "; ".join(_describe_error(e) for e in errors) or type(exc).__name__
    return text if len(text) <= limit else text[: limit - 1] + "…"


class ConfigCollection(ConfigNode, Generic[TEntry]):
    """L1 配置集合。"""

    # 类型化子类（如 FastAPI response_model）可声明默认成员类型用于热态调度
    _default_entry_types: ClassVar[tuple[type[ConfigNode], ...]] = ()
    # 本实例允许的成员类型：类名 → 类型（构造灌入；运行时 add/remove/reload_type）
    _entry_types: dict[str, type[TEntry]] = PrivateAttr(default_factory=dict)
    # remove 守卫（挂 live；不经工作区拷贝语义影响读路径）
    _remove_guards: list[RemoveGuard[TEntry]] = PrivateAttr(default_factory=list)
    order: list[CollectionOrderItem] = Field(default_factory=list)
    data: dict[UUID, TEntry] = Field(default_factory=dict)

    def __getattribute__(self, name: str) -> Any:
        # order / data 是公开的原始结构，包含被可见性规则过滤的成员。
        if name in ("order", "data"):
            private = object.__getattribute__(self, "__pydantic_private__")
            if private and (remote := private.get("_remote")) is not None:
                return remote.query(self, name)
        return super().__getattribute__(name)

    def __init__(
        self,
        entry_types: type[TEntry] | list[type[TEntry]] | None = None,
        *,
        parent: ConfigNode | None = None,
        uid: UUID | str | None = None,
        payload: dict[str, Any] | None = None,
        file: Path | str | None = None,
        name: str | None = None,
        _activation: _ActivationState | None = None,
        **field_values: object,
    ) -> None:
        # 未激活导入（官方）：field_values 承接 model_validate 注入的 order/data；
        # 热化仍走 activate（add+commit），不在构造时落成员生命周期。
        # 嵌套字段须经 collection() 声明，不经本构造的 name=/file= 登记路径。
        super().__init__(**field_values)
        self._parent_ref = weakref.ref(parent) if parent is not None else None
        if payload is not None and file is not None:
            raise ValueError("payload 与 file 互斥")
        # 登记前确定最终 UUID，激活只加载成员。
        if uid is not None:
            self._uid = uid if isinstance(uid, UUID) else UUID(uid)
        if file is not None:
            config_manager.register_root(self, Path(file))
        resolved_types: list[type[TEntry]]
        if entry_types is None:
            resolved_types = cast(
                list[type[TEntry]], list(type(self)._default_entry_types)
            )
        elif isinstance(entry_types, type):
            resolved_types = [cast(type[TEntry], entry_types)]
        else:
            resolved_types = entry_types
        types_by_name: dict[str, type[TEntry]] = {}
        for entry_cls in resolved_types:
            type_name = entry_cls.__name__
            prev = types_by_name.get(type_name)
            if prev is not None and prev is not entry_cls:
                raise ValueError(
                    f"Entry 类型名冲突: {type_name!r} 对应多个类型，"
                    f"add(str) 无法区分（{prev!r} vs {entry_cls!r}）"
                )
            types_by_name[type_name] = entry_cls
        self._entry_types = types_by_name
        if name is not None:
            if not self.is_root:
                raise ValueError(
                    "嵌套 Collection 禁止 name=；请事后 register_collection"
                )
            config_manager.register_collection(name, self)
        self._pending_payload = payload
        if _activation is None and parent is not None:
            _activation = parent._activation
        self._activation = (
            _activation if _activation is not None and _activation.active else None
        )

    @classmethod
    def build(
        cls,
        entry_types: type[TEntry] | list[type[TEntry]] | None = None,
        *,
        parent: ConfigNode | None = None,
        uid: UUID | str | None = None,
        payload: dict[str, Any] | None = None,
        file: Path | str | None = None,
        name: str | None = None,
        **field_values: object,
    ) -> Self:
        """类型友好的构造入口（语义同 ``ConfigEntry.build``）。"""
        self = object.__new__(cls)
        # ``ConfigCollection.__init__`` 在 unbound 调用时 TEntry 退化为 Unknown；
        # 经 cls 绑定后与 build 的 TypeVar 一致。
        cls.__init__(
            self,
            entry_types,
            parent=parent,
            uid=uid,
            payload=payload,
            file=file,
            name=name,
            **cast("dict[str, Any]", field_values),
        )
        return self

    async def _create_member(
        self,
        entry_type: type[ConfigEntry],
        *,
        uid: UUID,
        payload: dict[str, Any] | None,
        source: CollectionAddArguments | ConfigNode,
    ) -> TEntry:
        """初始化即会发信号。新增按原申请归属，替换和重载只继承被替换实例的归属。"""
        entry = cast(TEntry, entry_type.build(uid=uid, payload=payload, parent=self))
        receipt = commit_receipt.get()
        if receipt is not None and receipt.owner is execution_owner():
            receipt.on_create(entry, source)
        if isinstance(source, CollectionAddArguments):
            await entry.activate(regenerate_uuids=source.regenerate_uuids)
        else:
            await entry.activate()
        return entry

    async def _commit_op(self, op: StagedOp) -> None:
        use_init = (
            op.kind == StageKind.COLLECTION_ADD
            and self.activation_state == NodeState.INITIALIZING
        )
        task_write = not use_init and _under_task_writes(self)
        if task_write:
            _check_task_access(self)
        async with config_manager.transaction(_local=True, new_boundary=task_write):
            self._build_workspace()
            if await self._apply_op(op, use_init=use_init):
                config_manager.mark_ui_changed(self)
            if self._current_staged():
                raise RuntimeError(
                    "信号回调须在返回前 commit 当次 stage，"
                    f"残留 {len(self._current_staged())} 条"
                )

    async def _apply_op(self, op: StagedOp, *, use_init: bool) -> bool:
        """在本次操作的工作区内应用变更并发送信号。返回是否需要刷新。"""
        match op.kind:
            case StageKind.COLLECTION_ADD:
                assert op.uid is not None
                if op.uid in self.effective.data:
                    raise ValueError(f"成员 uid 已存在: {op.uid}")
                entry_type = _member_type(op)
                # commit 时再核类型表（同批 remove_type / reload 可能导致 stage 时合法、此刻已失效）
                registered = self.effective._entry_types.get(entry_type.__name__)
                if registered is not entry_type:
                    raise ValueError(f"不支持的 Entry 类型: {entry_type.__name__}")
                assert op.add_arguments is not None
                entry = await self._create_member(
                    entry_type,
                    uid=op.uid,
                    payload=op.payload,
                    source=op.add_arguments,
                )
                self.effective.data[entry.uid] = entry
                self.effective.order.append(
                    CollectionOrderItem(uid=entry.uid, type=entry_type.__name__)
                )
                await type(self).send(
                    sender=self,
                    event=CollectionChangeEvent(
                        kind="init_add" if use_init else "add",
                        collection=self,
                        uid=entry.uid,
                        entry=entry,
                        entry_type=entry_type,
                        add_arguments=op.add_arguments,
                    ),
                )
            case StageKind.COLLECTION_REMOVE:
                assert op.uid is not None
                entry = self.effective.data[op.uid]
                if entry.is_locked:
                    raise ValueError(f"成员已锁定，无法删除: {op.uid}")
                # 先跑 remove_guard，再 mutate / send(remove)
                await self._check_remove(entry)
                await entry._delete()
                del self.effective.data[op.uid]
                self.effective.order = [
                    item for item in self.effective.order if item.uid != op.uid
                ]
                await type(self).send(
                    sender=self,
                    event=CollectionChangeEvent(
                        kind="remove", collection=self, uid=op.uid, entry=entry
                    ),
                )
            case StageKind.COLLECTION_SET_ORDER:
                assert op.order is not None
                old_order = self.effective.order
                old_uids = [item.uid for item in old_order]
                if set(old_uids) != set(op.order) or len(old_uids) != len(op.order):
                    raise ValueError("顺序列表必须与现有成员一致，且无重复")
                by_uid = {item.uid: item for item in old_order}
                new_order = [by_uid[uid] for uid in op.order]
                self.effective.order = new_order
                await type(self).send(
                    sender=self,
                    event=CollectionChangeEvent(
                        kind="set_order",
                        collection=self,
                        old_order=old_order,
                        order=new_order,
                    ),
                )
                return old_uids != list(op.order)
            case StageKind.COLLECTION_ADD_TYPE:
                assert op.entry_type is not None
                name = op.entry_type.__name__
                self.effective._entry_types[name] = cast(type[TEntry], op.entry_type)
                await type(self).send(
                    sender=self,
                    event=CollectionChangeEvent(
                        kind="add_type",
                        collection=self,
                        entry_type=op.entry_type,
                    ),
                )
            case StageKind.COLLECTION_REMOVE_TYPE:
                assert op.entry_type is not None
                type_name = op.entry_type.__name__
                removed_cls = self.effective._entry_types.get(type_name)
                if removed_cls is not op.entry_type:
                    raise ValueError(f"未登记的 Entry 类型: {type_name}")
                # 级联删除该类全部成员（同一事务内，不再开子事务）
                doomed = [
                    item.uid for item in self.effective.order if item.type == type_name
                ]
                for uid in doomed:
                    entry = self.effective.data[uid]
                    if entry.is_locked:
                        raise ValueError(f"成员已锁定，无法 remove_type: {uid}")
                    await self._check_remove(entry)
                    await entry._delete()
                    del self.effective.data[uid]
                    self.effective.order = [
                        item for item in self.effective.order if item.uid != uid
                    ]
                    await type(self).send(
                        sender=self,
                        event=CollectionChangeEvent(
                            kind="remove",
                            collection=self,
                            uid=uid,
                            entry=entry,
                        ),
                    )
                del self.effective._entry_types[type_name]
                await type(self).send(
                    sender=self,
                    event=CollectionChangeEvent(
                        kind="remove_type",
                        collection=self,
                        entry_type=removed_cls,
                    ),
                )
            case StageKind.COLLECTION_REPLACE_TYPE:
                assert op.uid is not None
                entry_type = _member_type(op)
                name = entry_type.__name__
                if self.effective._entry_types.get(name) is not entry_type:
                    raise ValueError(f"未登记的 Entry 类型: {name}")
                old = self.effective.data[op.uid]
                if self.is_locked or old.is_locked:
                    raise ValueError(f"成员已锁定，无法 replace_type: {op.uid}")
                snapshot_order = list(self.effective.order)
                # 与 reload_type 一致：软删旧子树，不跑 remove_guard、不发 remove。
                await old._delete()
                del self.effective.data[op.uid]
                self.effective.order = [
                    item for item in snapshot_order if item.uid != op.uid
                ]
                payload = (
                    await op.value.read()
                    if isinstance(op.value, DeferredInput)
                    else op.payload
                )
                if not isinstance(payload, dict):
                    raise TypeError("替换成员的 payload 须为字典")
                replacement = await self._create_member(
                    entry_type, uid=op.uid, payload=payload, source=old
                )
                self.effective.data[op.uid] = replacement
                self.effective.order = [
                    CollectionOrderItem(uid=item.uid, type=name)
                    if item.uid == op.uid
                    else item
                    for item in snapshot_order
                ]
                await type(self).send(
                    sender=self,
                    event=CollectionChangeEvent(
                        kind="replace_type",
                        collection=self,
                        uid=op.uid,
                        entry=replacement,
                        entry_type=entry_type,
                    ),
                )
            case StageKind.COLLECTION_RELOAD_TYPE:
                # 导出 → 删 → 换类 → 原位重建
                entry_type = _member_type(op)
                name = entry_type.__name__
                if name not in self.effective._entry_types:
                    raise ValueError(f"未登记的 Entry 类型: {name}")
                snapshot_order = list(self.effective.order)
                originals: dict[UUID, tuple[TEntry, dict[str, Any]]] = {}
                for item in snapshot_order:
                    if item.type != name:
                        continue
                    entry = self.effective.data[item.uid]
                    if entry.is_locked:
                        raise ValueError(f"成员已锁定，无法 reload_type: {item.uid}")
                    originals[item.uid] = entry, await entry.to_dict()
                # 删除阶段（不跑 remove_guard、不发 remove）
                for item in snapshot_order:
                    if item.type != name:
                        continue
                    entry = self.effective.data[item.uid]
                    await entry._delete()
                    del self.effective.data[item.uid]
                self.effective.order = [
                    item for item in self.effective.order if item.type != name
                ]
                self.effective._entry_types[name] = cast(type[TEntry], entry_type)
                # 按 snapshot 原位重建
                rebuilt_order: list[CollectionOrderItem] = []
                reloaded: list[UUID] = []
                for item in snapshot_order:
                    if item.type != name:
                        rebuilt_order.append(item)
                        continue
                    old, payload = originals[item.uid]
                    new_entry = await self._create_member(
                        entry_type, uid=item.uid, payload=payload, source=old
                    )
                    self.effective.data[item.uid] = new_entry
                    rebuilt_order.append(CollectionOrderItem(uid=item.uid, type=name))
                    reloaded.append(item.uid)
                self.effective.order = rebuilt_order
                await type(self).send(
                    sender=self,
                    event=CollectionChangeEvent(
                        kind="reload_type",
                        collection=self,
                        entry_type=entry_type,
                        reloaded_uids=tuple(reloaded),
                    ),
                )
            case _:
                raise TypeError(f"Collection 不支持: {op.kind.value}")
        return True

    # ──────────────── 访问 ────────────────

    def _read_view(self) -> Self:
        return self.effective

    def _key_uid(self, key: UUID | str) -> UUID:
        return UUID(key) if isinstance(key, str) else key

    def _visible(self, entry: TEntry) -> bool:
        return not entry.deleted

    def _lookup(self, key: UUID | str) -> TEntry:
        if self.deleted:
            raise DeletedNodeError(self.uid)
        uid = self._key_uid(key)
        entry = self.data.get(uid)
        if entry is None:
            raise KeyError(uid)
        if not self._visible(entry):
            raise DeletedNodeError(entry.uid)
        return entry

    def __getitem__(self, uid: UUID | str) -> TEntry:
        if (remote := self._remote) is not None:
            return remote.query(self, "item", uid)
        return self._read_view()._lookup(uid)

    def __contains__(self, uid: UUID | str) -> bool:
        return self.get(uid) is not None

    def get(self, uid: UUID | str) -> TEntry | None:
        """按 uid 取成员；不存在或已软删时返回 None。"""
        if (remote := self._remote) is not None:
            return remote.query(self, "get", uid)
        view = self._read_view()
        try:
            return view._lookup(uid)
        except (ValueError, KeyError, DeletedNodeError):
            return None

    def items(self) -> Iterator[tuple[UUID, TEntry]]:
        if (remote := self._remote) is not None:
            yield from remote.query(self, "items")
            return
        # 遍历只固定起始时可见的 UID 顺序。提交可能切换工作区或以同一 UID 重建成员。
        view = self._read_view()
        uids = [
            item.uid
            for item in view.order
            if (entry := view.data.get(item.uid)) is not None and view._visible(entry)
        ]
        for uid in uids:
            if (entry := self.get(uid)) is not None:
                yield uid, entry

    def keys(self) -> Iterator[UUID]:
        """可见（未软删）成员 uid，顺序同 order。"""
        for uid, _ in self.items():
            yield uid

    def __len__(self) -> int:
        if (remote := self._remote) is not None:
            return remote.query(self, "len")
        return sum(1 for _ in self.keys())

    def values(self) -> Iterator[TEntry]:
        for _, entry in self.items():
            yield entry

    def iter_children(self) -> Iterator[ConfigNode]:
        yield from self.values()

    def list_entry_types(self) -> list[dict[str, str]]:
        """当前可选 Entry 类型（与 ``add`` 解析同一张表）。只读，不进事务。"""
        return [
            {"name": name, "qualname": cls.__qualname__}
            for name, cls in sorted(self.entry_types.items(), key=lambda item: item[0])
        ]

    # ── 结构写：同步 stage，运行时须 await commit() ──

    def add(
        self,
        entry_type: type[TEntry] | str,
        *,
        uid: UUID | str | None = None,
        payload: dict[str, Any] | None = None,
        regenerate_uuids: bool = False,
        source_uid: UUID | None = None,
    ) -> UUID:
        """新增成员；``source_uid`` 仅记录复制来源，嵌套身份由 ``regenerate_uuids`` 控制。"""
        arguments = CollectionAddArguments(
            entry_type, uid, deepcopy(payload), regenerate_uuids, source_uid
        )
        self._read_view()
        return self._stage_add(
            entry_type=entry_type,
            uid=uid,
            payload=deepcopy(arguments.payload),
            arguments=arguments,
        )

    def _stage_add(
        self,
        entry_type: type[TEntry] | str,
        uid: UUID | str | None,
        payload: dict[str, Any] | None,
        arguments: CollectionAddArguments,
    ) -> UUID:
        # ACTIVE：运行时追加；INITIALIZING：activate 热化复用本路径（→ init_add）
        if self.activation_state == NodeState.INACTIVE:
            raise ValueError("须先 activate")
        # 经 effective：同事务内 add_type 已写入 ws 后，信号回调即可 add 新类型
        types = self.effective._entry_types
        if isinstance(entry_type, str):
            etype = types.get(entry_type)
            if etype is None:
                raise ValueError(f"不支持的 Entry 类型: {entry_type}")
        else:
            if entry_type not in types.values():
                raise ValueError(
                    f"不支持的 Entry 类型: {getattr(entry_type, '__name__', entry_type)}"
                )
            etype = entry_type
        resolved = uid if isinstance(uid, UUID) else UUID(uid) if uid else uuid4()
        self._stage(
            StagedOp.collection_add(
                etype,
                uid=resolved,
                payload=payload,
                arguments=arguments,
            )
        )
        return resolved

    def remove(self, uid: UUID | str) -> None:
        if self.activation_state != NodeState.ACTIVE:
            raise ValueError("须先 activate")
        if isinstance(uid, str):
            uid = UUID(uid)
        if uid not in self:
            raise KeyError(uid)
        entry = self.effective.data[uid]
        if entry.is_locked:
            raise ValueError(f"成员已锁定，无法删除: {uid}")
        self._stage(StagedOp.collection_remove(uid))

    def set_order(self, order: Sequence[UUID | CollectionOrderItem]) -> None:
        if self.activation_state != NodeState.ACTIVE:
            raise ValueError("须先 activate")
        new_uids = [item if isinstance(item, UUID) else item.uid for item in order]
        self._stage(StagedOp.collection_set_order(new_uids))

    @property
    def entry_types(self) -> dict[str, type[TEntry]]:
        """当前类型表的只读快照，修改仍须走声明或提交入口。"""
        if (remote := self._remote) is not None:
            return remote.query(self, "types")
        return dict(self._read_view()._entry_types)

    def register_initial_type(self, entry_cls: type[TEntry]) -> None:
        """激活前登记插件类型，按类名替换冷态声明。"""
        if self.activation_state != NodeState.INACTIVE:
            raise ValueError("须在 activate 前声明类型")
        self._check_entry_type(entry_cls)
        self._entry_types[entry_cls.__name__] = entry_cls

    def remove_initial_type(self, entry_type: type[TEntry] | str) -> None:
        """撤销尚未激活的类型声明，不删除配置成员。"""
        if self.activation_state != NodeState.INACTIVE:
            raise ValueError("须在 activate 前撤销类型声明")
        name = entry_type if isinstance(entry_type, str) else entry_type.__name__
        self._entry_types.pop(name, None)

    def _check_entry_type(self, entry_cls: type[TEntry]) -> None:
        """冷态声明和热态登记共享集合静态上界约束。"""
        from .entry import ConfigEntry

        if not issubclass(entry_cls, ConfigEntry):
            raise TypeError(f"须为 ConfigEntry 子类: {entry_cls!r}")
        # 解析 ConfigCollection[TEntry]：pydantic 专化基类挂在 MRO 的
        # __pydantic_generic_metadata__['args']（类上 __orig_bases__ 会被改写）
        bound: type = ConfigNode
        for base in type(self).__mro__:
            meta = getattr(base, "__pydantic_generic_metadata__", None)
            if not isinstance(meta, dict):
                continue
            args = meta.get("args") or ()
            if not args:
                continue
            arg0 = args[0]
            if isinstance(arg0, type):
                bound = arg0
            elif isinstance(arg0, TypeVar):
                tb = getattr(arg0, "__bound__", None)
                if isinstance(tb, type):
                    bound = tb
            break
        if not issubclass(entry_cls, bound):
            raise TypeError(f"须为集合静态上界 {bound.__name__} 的子类: {entry_cls!r}")

    def add_type(self, entry_cls: type[TEntry]) -> None:
        """登记新 Entry 类型；须为集合静态上界 ``TEntry`` 的子类。"""
        if self.activation_state != NodeState.ACTIVE:
            raise ValueError("须先 activate")
        self._check_entry_type(entry_cls)
        name = entry_cls.__name__
        cur = self._read_view()._entry_types.get(name)
        if cur is not None and cur is not entry_cls:
            raise ValueError(
                f"Entry 类型名冲突: {name!r} 已登记为 {cur!r}，与 {entry_cls!r} 不同"
            )
        if cur is entry_cls:
            return
        self._stage(StagedOp.collection_add_type(entry_cls))

    def remove_type(self, entry_type: type[TEntry] | str) -> None:
        """卸类型并级联删除该类全部成员（单 op 单事务，见 §5.4）。

        ``str`` 在 stage 前从表解析为已登记类型再 stage。
        """
        if self.activation_state != NodeState.ACTIVE:
            raise ValueError("须先 activate")
        view = self._read_view()
        if isinstance(entry_type, str):
            resolved = view._entry_types.get(entry_type)
            if resolved is None:
                raise ValueError(f"未登记的 Entry 类型: {entry_type}")
        else:
            resolved = view._entry_types.get(entry_type.__name__)
            if resolved is None:
                raise ValueError(f"未登记的 Entry 类型: {entry_type.__name__}")
            if resolved is not entry_type:
                raise ValueError(
                    f"类型名 {entry_type.__name__!r} 已登记为 {resolved!r}，"
                    f"与传入 {entry_type!r} 不同"
                )
        name = resolved.__name__
        for item in view.order:
            if item.type != name:
                continue
            entry = view.data[item.uid]
            if entry.is_locked:
                raise ValueError(f"成员已锁定，无法 remove_type: {item.uid}")
        self._stage(StagedOp.collection_remove_type(resolved))

    def reload_type(self, entry_type: type[TEntry] | str) -> None:
        """同名换类 / 按表内类 rematerialize；保留原 uid/order 位。

        ``str`` 在 stage 前解析为当前已登记类型再 stage（强制按该类重建）。
        传入类型对象时：须 ``__name__`` 已在表中；与表内为同一对象则幂等跳过。
        """
        if self.activation_state != NodeState.ACTIVE:
            raise ValueError("须先 activate")
        view = self._read_view()
        if isinstance(entry_type, str):
            resolved = view._entry_types.get(entry_type)
            if resolved is None:
                raise ValueError(f"类型未登记，请先 add_type: {entry_type}")
        else:
            from .entry import ConfigEntry

            if not issubclass(entry_type, ConfigEntry):
                raise TypeError(f"须为 ConfigEntry 子类: {entry_type!r}")
            bound: type = ConfigNode
            for base in type(self).__mro__:
                meta = getattr(base, "__pydantic_generic_metadata__", None)
                if not isinstance(meta, dict):
                    continue
                args = meta.get("args") or ()
                if not args:
                    continue
                arg0 = args[0]
                if isinstance(arg0, type):
                    bound = arg0
                elif isinstance(arg0, TypeVar):
                    tb = getattr(arg0, "__bound__", None)
                    if isinstance(tb, type):
                        bound = tb
                break
            if not issubclass(entry_type, bound):
                raise TypeError(
                    f"须为集合静态上界 {bound.__name__} 的子类: {entry_type!r}"
                )
            name = entry_type.__name__
            if name not in view._entry_types:
                raise ValueError(f"类型未登记，请先 add_type: {name}")
            if view._entry_types[name] is entry_type:
                return
            resolved = entry_type
        name = resolved.__name__
        for item in view.order:
            if item.type != name:
                continue
            entry = view.data[item.uid]
            if entry.is_locked:
                raise ValueError(f"成员已锁定，无法 reload_type: {item.uid}")
        self._stage(StagedOp.collection_reload_type(resolved))

    def replace_type(
        self, uid: UUID | str, entry_type: type[TEntry], *, payload: dict[str, Any]
    ) -> None:
        """暂存单个成员的类型替换，须再调用 ``commit()`` 生效。

        目标类型须已登记；保留成员 uid、order 位置和 payload 中的嵌套 uid。
        payload 由调用方转换。与 ``reload_type`` 一致，旧实例软删、订阅不转移，
        不触发 remove 守卫或事件；成功重建后发送 ``replace_type`` 事件。
        """
        if self.activation_state != NodeState.ACTIVE:
            raise ValueError("须先 activate")
        if isinstance(uid, str):
            uid = UUID(uid)
        old = self[uid]
        if self.is_locked or old.is_locked:
            raise ValueError(f"集合或成员已锁定，无法 replace_type: {uid}")
        if self.effective._entry_types.get(entry_type.__name__) is not entry_type:
            raise ValueError(f"未登记的 Entry 类型: {entry_type.__name__}")
        self._stage(
            StagedOp.collection_replace_type(entry_type, uid=uid, payload=payload)
        )

    async def _check_remove(self, entry: TEntry) -> None:
        for guard in self._remove_guards:
            await guard(self, entry.uid, entry)

    def register_remove_guard(self, guard: RemoveGuard[TEntry]) -> None:
        """注册异步拒删守卫；在 commit 应用 remove 前依次 await。"""
        if (remote := self._remote) is not None:
            remote.subscribe(self, guard, disconnect=False, guard=True)
            return
        self._require_lifecycle_access()
        self._remove_guards.append(guard)

    def unregister_remove_guard(self, guard: RemoveGuard[TEntry]) -> None:
        """移除已注册的拒删守卫。"""
        if (remote := self._remote) is not None:
            remote.subscribe(self, guard, disconnect=True, guard=True)
            return
        self._require_lifecycle_access()
        self._remove_guards.remove(guard)

    # ──────────────── 激活 ────────────────

    async def _activate_from_payload(
        self, payload: dict[str, Any], *, regenerate_uuids: bool = False
    ) -> None:
        payload = payload or {}
        order = payload.get("order")
        if order is not None and not isinstance(order, list):
            raise TypeError(f"order 须为 list，收到 {type(order).__name__}")
        data_raw = payload.get("data")
        if data_raw is not None and not isinstance(data_raw, dict):
            raise TypeError(f"data 须为 dict，收到 {type(data_raw).__name__}")
        data = data_raw or {}
        if any(not isinstance(key, str) for key in data):
            raise TypeError("data 的 UUID 键须为字符串")

        # 清空冷态残留（写 effective / ws；外层 activate 已建工作区）
        object.__setattr__(self.effective, "order", [])
        object.__setattr__(self.effective, "data", {})
        seen: set[UUID] = set()
        errors: list[Exception] = []
        for item in order or ():
            member_uid: UUID | None = None
            type_name = ""
            try:
                if not isinstance(item, dict):
                    raise TypeError(f"order 项须为 dict，收到 {type(item).__name__}")
                uid = item["uid"]
                if isinstance(uid, str):
                    uid = UUID(uid)
                elif not isinstance(uid, UUID):
                    raise TypeError(
                        f"order 的 uid 须为 UUID，收到 {type(uid).__name__}"
                    )
                member_uid = uid
                type_name = item["type"]
                if uid in seen:
                    raise ValueError(f"集合索引重复使用 UID: {uid}")
                seen.add(uid)
                key = str(uid)
                if key not in data:
                    raise ValueError(f"order 的 uid {uid} 缺少对应的 data 条目")
                raw = data[key]
                if isinstance(raw, ConfigNode):
                    payload = raw.model_dump(
                        mode="json",
                        context=ExportContext(audience="persist"),
                    )
                elif raw is None:
                    payload = {}
                elif isinstance(raw, dict):
                    payload = cast(dict[str, Any], raw)
                else:
                    raise TypeError(
                        f"data[{uid}] 须为 ConfigNode 或 dict，收到 {type(raw).__name__}"
                    )
                async with config_manager.transaction(_local=True, new_boundary=True):
                    self.add(
                        type_name,
                        uid=None if regenerate_uuids else uid,
                        payload=payload,
                        regenerate_uuids=regenerate_uuids,
                        source_uid=uid if regenerate_uuids else None,
                    )
                    await self.commit()
            except Exception as exc:  # noqa: BLE001
                # 保留成员身份与字段定位，不把凭据等配置原值写入启动错误。
                errors.append(
                    ConfigError(
                        f"配置成员 {type_name} {member_uid} 加载失败：{_error_summary(exc)}"
                    )
                )

        if not errors and len(seen) != len(data):
            # 每个已读取的 UID 都已在 data 中校验过。遗漏成员时不能把部分索引写回原文件。
            errors.append(ConfigError("集合 data 中存在未列入 order 的成员"))
        if errors:
            raise ConfigAggregateError(errors)

    # ──────────────── 工作区 ────────────────

    def _make_workspace_shell(self, source: ConfigNode) -> Self:
        src = cast(Self, source)
        ws = src.model_copy()
        ws._staged_by_owner = weakref.WeakKeyDictionary()
        ws._workspace = {}
        object.__setattr__(ws, "order", list(src.order))
        object.__setattr__(ws, "data", dict(src.data))
        ws._entry_types = dict(src._entry_types)
        ws._is_workspace = True
        return ws

    def _COMMIT(self, ctx: TransactionContext) -> None:
        source = self._workspace.pop(ctx.scope_id, None)
        if source is None:
            return
        shell = cast(Self, source)
        target = self
        if ctx.parent is not None:
            parent = self._workspace.get(ctx.parent.scope_id)
            if parent is None:
                self._workspace[ctx.parent.scope_id] = self._make_workspace_shell(
                    source
                )
                return
            target = cast(Self, parent)
        object.__setattr__(target, "order", list(shell.order))
        object.__setattr__(target, "data", dict(shell.data))
        target._entry_types = dict(shell._entry_types)
        target._deleted = shell._deleted
        target._activation_state = shell._activation_state
        target._activation = shell._activation
        target._pending_payload = shell._pending_payload

    # ──────────────── 导出（官方 model_serializer）────────────────

    @model_serializer(mode="wrap")
    def _serialize(
        self,
        handler: SerializerFunctionWrapHandler,
        info: SerializationInfo,
    ) -> dict[str, Any]:
        """Collection 文档：``{ order, data }``；跳过已软删成员。"""
        if self._remote is not None:
            return self._remote.dump_nested(self, info)
        _ = handler
        ctx = ExportContext.from_dump(info.context)
        dump_mode = info.mode if info.mode in ("json", "python") else "json"
        return {
            "order": [
                {"uid": str(item.uid), "type": item.type}
                for item in self.order
                if (entry := self.data.get(item.uid)) is not None and not entry.deleted
            ],
            "data": {
                str(uid): entry.model_dump(mode=dump_mode, context=ctx)
                for uid, entry in self.data.items()
                if not entry.deleted
            },
        }
