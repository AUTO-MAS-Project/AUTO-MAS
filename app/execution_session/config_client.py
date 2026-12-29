"""执行器的受管配置视图。配置方法在原调用点等待宿主结果。"""

from __future__ import annotations

import asyncio
import weakref
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from app.config import (
    CollectionAddArguments,
    ConfigCollection,
    ConfigEntry,
    config_manager,
)
from app.config.core.collection import CollectionOrderItem
from app.config.core.manager import execution_owner
from app.config.core.node import ConfigNode, LockTicket, NodeState
from app.config.core.remote import transaction_bridge
from app.config.core.staging import StagedOp, StageKind
from app.config.fields.encrypted import EncryptedValue
from app.config.signals import CollectionChangeEvent, ConfigEvent, FieldChangeEvent
from app.core.background_tasks import wait_until_settled

from .config_wire import pack, unpack, unpack_error
from .errors import SessionUnavailable
from .protocol import Frame

if TYPE_CHECKING:
    from .rpc_bridge import Bridge


type _Members = dict[str, tuple[ConfigNode, CollectionAddArguments | None]]


@dataclass(frozen=True)
class _Validation:
    node: str
    ref: str

    def __deepcopy__(self, memo: dict) -> _Validation:
        # 副本共享宿主的只读校验结果，最后一个副本释放后才能回收。
        return self


@dataclass
class _Caller:
    key: str = field(default_factory=lambda: uuid4().hex)
    seq: int = 0
    tx: str | None = None
    pending: ConfigNode | None = None
    operations: list[Frame] = field(default_factory=list)
    staged: set[tuple[str | None, int]] = field(default_factory=set)
    members: _Members = field(default_factory=dict)


@dataclass
class _Handle:
    node: weakref.ReferenceType[ConfigNode]
    lease: str
    key: str
    shared: bool
    dynamic: set[tuple[str, str]]
    fields: dict[str, dict]
    locked: bool
    exclusive: bool


type _Observer = tuple[ConfigNode, Callable[[ConfigEvent], Awaitable[None]], dict]


def _operation(op: StagedOp) -> Frame:
    if op.kind == StageKind.FIELD_SET:
        return {
            "kind": op.kind.value,
            "group": op.group,
            "field": op.field,
            "value": pack(op.value),
        }
    args = op.add_arguments
    return {
        "kind": op.kind.value,
        "uid": str(op.uid) if op.uid else None,
        "type": op.entry_type.__name__ if op.entry_type else None,
        "type_by_name": args is not None and isinstance(args.entry_type, str),
        "uid_arg": pack(args.uid) if args else None,
        "payload": pack(args.payload if args else op.payload),
        "source_uid": str(args.source_uid) if args and args.source_uid else None,
        "regenerate_uuids": op.regenerate_uuids,
        "order": [str(uid) for uid in op.order or ()],
    }


def _fill(entry: ConfigEntry, content: Frame) -> None:
    for group, fields in content.items():
        model = entry.__dict__[group]
        for name, raw in fields.items():
            value = unpack(raw, type(model).model_fields[name].annotation, trusted=True)
            object.__setattr__(model, name, value)


def _event(
    node: ConfigNode, item: Frame, members: _Members, types: dict
) -> ConfigEvent:
    if isinstance(node, ConfigEntry):
        group, name = item["group"], item["field"]
        spec = type(node.__dict__[group]).model_fields[name]
        old, new = unpack(item["values"], spec.annotation, trusted=True)
        return FieldChangeEvent("set", node, group, name, new, old)
    assert isinstance(node, ConfigCollection)
    uid = UUID(item["uid"]) if item["uid"] else None
    entry, arguments = members.get(item["member"], (node.effective.data.get(uid), None))
    old_order, order = unpack(item["orders"], CollectionOrderItem, trusted=True)
    return CollectionChangeEvent(
        kind=item["kind"],
        collection=node,
        uid=uid,
        entry=entry,
        add_arguments=arguments if item["kind"] == "add" else None,
        entry_type=types.get(item["type"]),
        old_order=old_order,
        order=order,
        reloaded_uids=unpack(item["reloaded"]),
    )


class ConfigClient:
    def __init__(self, bridge: Bridge):
        self.bridge = bridge
        self.epoch = ""
        self.roots: dict[str, ConfigEntry] = {}
        self.handles: dict[int, _Handle] = {}
        self.versions: dict[str, int] = {}
        self._retired: dict[str, set[str]] = {}
        self.types: dict[str, dict[str, type]] = {}
        self.callers: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
        self.tickets: ContextVar[tuple[str, ...]] = ContextVar(
            "remote_locks", default=()
        )
        # Task 继承持锁上下文，但归还和租约撤销对所有副本立即生效。
        self._exclusive: dict[str, str] = {}
        self.account_leases: ContextVar[tuple[str, ...]] = ContextVar(
            "remote_accounts", default=()
        )
        self.accounts: set[str] = set()
        self.plans: ConfigCollection | None = None

    @staticmethod
    def current() -> ConfigClient | None:
        current = transaction_bridge.get()
        return current if isinstance(current, ConfigClient) else None

    def mount[T: ConfigEntry](
        self,
        cls: type[T],
        view: Frame,
        snapshot: Frame,
        *,
        parent: ConfigCollection | None = None,
        account: bool = False,
    ) -> T:
        """视图来自已激活的真实对象。只装配独立的执行输入，不重放加载信号。"""
        state = view["tree"]
        extra: Frame = {}
        for name in cls._cfg_group_fields:
            values = snapshot.get(name)
            if isinstance(values, dict):
                remainder = {
                    k: v
                    for k, v in values.items()
                    if k not in state["fields"].get(name, {})
                }
                if remainder:
                    extra[name] = remainder
        entry = cls.build(uid=state["uid"], parent=parent, **extra)
        self.bind(entry, view, account=account)
        return entry

    def bind(self, root: ConfigEntry, view: Frame, *, account: bool = False) -> None:
        self.epoch = view["epoch"]
        key = view["lease"]
        if account:
            self.accounts.add(key)
            self.account_leases.set((*self.account_leases.get(), key))
        self.roots[key] = root
        try:
            self._refresh(view, initial=True)
        except Exception:
            self.release(key)
            raise

    def release(self, key: str) -> None:
        self.roots.pop(key, None)
        for caller in list(self.callers.values()):
            if (
                caller.pending is not None
                and self.handles[id(caller.pending)].lease == key
            ):
                caller.pending, caller.operations = None, []
            caller.staged = {
                (tx, identity)
                for tx, identity in caller.staged
                if identity in self.handles and self.handles[identity].lease != key
            }
        self.versions.pop(key, None)
        self._retired.pop(key, None)
        for ref, lease in list(self._exclusive.items()):
            if lease == key:
                self._forget_ticket(ref)
        self.accounts.discard(key)
        self.account_leases.set(tuple(k for k in self.account_leases.get() if k != key))
        for identity, handle in list(self.handles.items()):
            if handle.lease == key:
                # 控制器会复用共享客户端。按已绑定的节点解绑，避免遍历双键集合
                # 时为筛选已删除成员而读回已经撤销的租约。
                if handle.shared and (node := handle.node()) is not None:
                    node._remote = None
                self.types.pop(handle.key, None)
                del self.handles[identity]

    def changed(self, views: list[Frame]) -> None:
        for state in views:
            if state["version"] > self.versions.get(state["lease"], 0):
                self._refresh(state)

    def _refresh(
        self, state: Frame, *, initial: bool = False, working: bool = False
    ) -> None:
        key = state["lease"]
        if key not in self.roots or state["version"] < self.versions.get(key, 0):
            return
        if not working:
            self.versions[key] = state["version"]
        self._merge(
            self.roots[key],
            state["tree"],
            key,
            shared=state["shared"],
            workspace=not initial and config_manager.in_transaction,
        )

    def _merge(
        self, node: ConfigNode, view: Frame, key: str, *, shared: bool, workspace: bool
    ) -> None:
        node._remote = self
        self.handles[id(node)] = _Handle(
            weakref.ref(node),
            key,
            view["node"],
            shared,
            {tuple(pair) for pair in view.get("dynamic", [])},
            view.get("fields", {}),
            view["locked"],
            view["exclusive"],
        )
        if workspace and view.get("workspace", True):
            node._build_workspace()
        target = node.effective
        target._activation_state = NodeState.ACTIVE
        if isinstance(node, ConfigEntry):
            target = node.effective
            _fill(target, view["fields"])
            for name, state in view["collections"].items():
                self._merge(
                    node.__dict__[name], state, key, shared=shared, workspace=workspace
                )
        elif isinstance(node, ConfigCollection):
            target = node.effective
            current = target.data
            registry = self.types.setdefault(view["node"], dict(target._entry_types))
            target._entry_types = {
                name: registry[name] for name in view["types"] if name in registry
            }
            members, order = {}, []
            if view.get("partial"):
                # 已租用账号单独绑定。这里仅合并本连接主动创建的账号。
                for item in target.order:
                    member = current[item.uid]
                    handle = self.handles.get(id(member))
                    if handle is None or handle.lease != key:
                        members[item.uid] = member
                        order.append(item)
            for state in view["members"]:
                uid, name = UUID(state["uid"]), state["type"]
                member = current.get(uid)
                old = self.handles.get(id(member))
                if (
                    member is None
                    or type(member).__name__ != name
                    or (old and old.key != state["node"])
                ):
                    if member is not None:
                        self._deleted(member, workspace=workspace)
                    member = target._entry_types[name].build(uid=uid, parent=node)
                self._merge(member, state, key, shared=shared, workspace=workspace)
                members[uid] = member
                order.append(CollectionOrderItem(uid=uid, type=name))
            for uid in current.keys() - members.keys():
                self._deleted(current[uid], workspace=workspace)
            object.__setattr__(target, "data", members)
            object.__setattr__(target, "order", order)

    @staticmethod
    def _deleted(node: ConfigNode, *, workspace: bool) -> None:
        if workspace:
            node._build_workspace()
        node.effective._deleted = True

    def _handle(self, node: ConfigNode) -> _Handle:
        handle = self.handles.get(id(node))
        if handle is None or (
            handle.lease in self.accounts
            and handle.lease not in self.account_leases.get()
        ):
            raise SessionUnavailable("配置租约已结束")
        return handle

    def locked(self, node: ConfigNode) -> bool:
        return self._handle(node).locked

    def _caller(self) -> _Caller:
        task = execution_owner()
        caller = self.callers.get(task)
        if caller is None:
            caller = self.callers[task] = _Caller()
            if isinstance(task, asyncio.Task):
                task.add_done_callback(
                    lambda _: self.bridge.close_owner(self.epoch, caller.key)
                )
        return caller

    def _forget_ticket(self, ref: str) -> None:
        if self._exclusive.pop(ref, None) is not None:
            self.tickets.set(tuple(key for key in self.tickets.get() if key != ref))

    def _request(self, caller: _Caller, node: ConfigNode | None, data: Frame) -> Frame:
        if node is not None:
            handle = self._handle(node)
            data.update(lease=handle.lease, node=handle.key)
        caller.seq += 1
        leases = [
            key
            for key in self.roots
            if key not in self.accounts or key in self.account_leases.get()
        ]
        tickets = tuple(
            ref for ref in self.tickets.get() if self._exclusive.get(ref) in leases
        )
        if tickets != self.tickets.get():
            self.tickets.set(tickets)
        return {
            "epoch": self.epoch,
            "owner": caller.key,
            "seq": caller.seq,
            "tx": caller.tx,
            "leases": leases,
            "locks": list(tickets),
            "versions": dict(self.versions),
            **data,
        }

    def _accept(self, caller: _Caller, reply: Frame) -> Any:
        if reply.get("cancelled") and "seq" not in reply:
            raise asyncio.CancelledError
        if reply["seq"] != caller.seq:
            raise SessionUnavailable("配置回执顺序不符")
        caller.tx = reply["tx"]
        for key in reply.get("revoked", ()):
            root = self.roots.get(key)
            if root is not None:
                self.release(key)
                root._deleted = True
                uid = root.uid
                if self.plans is not None and self.plans.data.get(uid) is root:
                    del self.plans.data[uid]
                    self.plans.order[:] = [
                        item for item in self.plans.order if item.uid != uid
                    ]
        for view in reply["views"]:
            self._refresh(view, working=caller.tx is not None)
        if reply.get("cancelled"):
            raise asyncio.CancelledError
        if reply["errors"]:
            if reply["effect"] == "published" and config_manager.in_transaction:
                # 根事务已发布，随后触发器受理失败。撤销本地工作区后仍以已发布内容为准。
                def restored() -> None:
                    for view in reply["views"]:
                        self._refresh(view)

                config_manager.on_rollback(restored)
            raise unpack_error(reply["errors"][0])
        return reply.get("value")

    def _observers(self, method: str, request: Frame) -> dict[str, _Observer]:
        if method not in ("commit", "update", "invoke", "service", "end"):
            return {}
        observers = {}
        for handle in list(self.handles.values()):
            sender = handle.node()
            if sender is None or handle.lease not in request["leases"]:
                continue
            if (notify := sender._instance_observer()) is not None:
                previous = (
                    sender.effective.data
                    if isinstance(sender, ConfigCollection)
                    else {}
                )
                observers[handle.key] = sender, notify, previous
        if observers:
            request["observe"] = list(observers)
        return observers

    async def _exchange(
        self, method: str, request: Frame
    ) -> tuple[Frame, asyncio.CancelledError | None]:
        rpc = asyncio.create_task(self.bridge.call("cfg." + method, **request))
        try:
            return await asyncio.shield(rpc), None
        except asyncio.CancelledError as exc:
            if rpc.cancelled() or self.bridge.disconnected:
                raise
            # 重复停止也须等到原请求和取消回执均已收尾，绝不重发业务操作。
            cancel = asyncio.create_task(
                self.bridge.call(
                    "cfg.cancel",
                    epoch=request["epoch"],
                    owner=request["owner"],
                    seq=request["seq"],
                )
            )
            try:
                await wait_until_settled(
                    asyncio.gather(cancel, rpc, return_exceptions=True)
                )
            except asyncio.CancelledError:
                pass  # 处理已确认效果后统一传播首次取消。
            return cancel.result(), exc

    def _remember_members(
        self,
        members: _Members,
        observers: dict[str, _Observer],
        target: ConfigNode | None,
        results: list[Frame],
    ) -> None:
        # 显式事务到根边界才通知。按宿主的成员句柄保留原实例，避免同 UID 重新添加时串用。
        for sender, _, previous in observers.values():
            if not isinstance(sender, ConfigCollection):
                continue
            current = sender.effective.data
            for uid, entry in previous.items():
                if current.get(uid) is not entry and (
                    handle := self.handles.get(id(entry))
                ):
                    members.setdefault(handle.key, (entry, None))
            if sender is target:
                # 原始参数仅取自调用者自己的暂存，宿主不会回传含私有字段的载荷。
                for op, result in zip(sender._current_staged(), results, strict=False):
                    if (
                        result["ok"]
                        and op.add_arguments is not None
                        and (entry := current.get(op.uid)) is not None
                    ):
                        members.setdefault(
                            self._handle(entry).key, (entry, op.add_arguments)
                        )

    async def _notify(
        self, observers: dict[str, _Observer], events: list[Frame], members: _Members
    ) -> None:
        for item in events:
            key = item["node"]
            sender, notify, _ = observers[key]
            await notify(_event(sender, item, members, self.types.get(key, {})))

    async def _call(
        self, method: str, node: ConfigNode | None = None, **data: Any
    ) -> Any:
        caller = self._caller()
        request = self._request(caller, node, data)
        observers = self._observers(method, request)
        reply, cancelled = await self._exchange(method, request)
        if node is not None and reply.get("pending"):
            caller.staged.add((caller.tx, id(node)))
        try:
            value = self._accept(caller, reply)
        finally:
            members = caller.members
            if caller.tx is None:
                caller.members = {}
            if observers:
                self._remember_members(members, observers, node, reply.get("items", []))
            if isinstance(node, ConfigCollection) and reply.get("pending"):
                # 取消后只保留宿主退回的后缀，下次提交的序号从这段的第一项重新开始。
                del node._current_staged()[: -reply["pending"]]
            # 部分成功也有已发布事件。只按本次回执通知，不在镜像刷新时重放。
            if reply.get("events") and reply["seq"] == request["seq"]:
                publish = partial(self._notify, observers, reply["events"], members)
                if (
                    method == "end"
                    and config_manager.in_transaction
                    and not reply["errors"]
                ):
                    config_manager.on_commit(publish)
                else:
                    await publish()
        if method == "unlock":
            self._forget_ticket(data["ticket"])
        elif method == "lock":
            if cancelled is not None:
                # 锁已签发，调用方却拿不到票据，必须在传播取消前原路归还。
                await self._call("unlock", node, ticket=value)
            elif data["exclusive"]:
                self._exclusive[value] = request["lease"]
                self.tickets.set((*self.tickets.get(), value))
        if cancelled is not None:
            if method == "begin" and caller.tx != request["tx"]:
                await self._call("end", commit=False)
            if method == "end" and reply.get("effect") == "published":
                # 让本地事务先合并已确认的宿主结果，再在下一次挂起时传播取消。
                task = asyncio.current_task()
                if task is not None:
                    task.cancel()
                return None
            raise cancelled
        return value

    def in_transaction(self) -> bool:
        caller = self.callers.get(execution_owner())
        return caller is not None and caller.tx is not None

    async def service(self, name: str, args: Frame) -> Any:
        self._send_pending(self._caller())
        return await self._call("service", method_name=name, args=args)

    def _sync(self, method: str, node: ConfigNode | None = None, **data: Any) -> Any:
        caller = self._caller()
        request = self._request(caller, node, data)
        reply = self.bridge.call_sync("cfg." + method, request)
        return self._accept(caller, reply)

    def _send_pending(self, caller: _Caller) -> None:
        if caller.pending is not None:
            node = caller.pending
            self._sync("stage", node, ops=caller.operations)
            caller.staged.add((caller.tx, id(node)))
            caller.pending, caller.operations = None, []

    def stage(self, node: ConfigNode, op: StagedOp) -> None:
        caller = self._caller()
        if caller.pending is not node:
            self._send_pending(caller)
        handle = self._handle(node)
        operation = _operation(op)
        if (
            op.kind == StageKind.FIELD_SET
            and handle.exclusive
            and op.group is not None
            and op.field in handle.fields.get(op.group, {})
        ):
            caller.pending = node
            caller.operations.append(operation)
            return
        self._send_pending(caller)
        self._sync("stage", node, ops=[operation])
        if isinstance(node, ConfigCollection):
            # 双键集合在下次同步调用前还要从已受理操作推导编号占用。
            node._stage_queue(config_manager.staging_scope, create=True).append(op)
        caller.staged.add((caller.tx, id(node)))

    async def commit(self, node: ConfigNode) -> None:
        caller = self._caller()
        self._handle(node)
        if caller.pending is not node:
            if not any(n == id(node) for _, n in caller.staged):
                return
            self._send_pending(caller)
        ops = caller.operations
        caller.pending, caller.operations = None, []
        caller.staged.discard((caller.tx, id(node)))
        try:
            await self._call("commit", node, ops=ops)
        finally:
            if (
                isinstance(node, ConfigCollection)
                and (caller.tx, id(node)) not in caller.staged
            ):
                node._current_staged().clear()

    def read(self, node: ConfigEntry, group: str, field: str) -> Any:
        handle = self._handle(node)
        if (
            (group, field) in handle.dynamic
            or handle.shared
            and field in handle.fields.get(group, {})
        ):
            self._send_pending(self._caller())
            raw = self._sync("read", node, field=[group, field])
            spec = type(node.__dict__[group]).model_fields[field]
            return unpack(raw, spec.annotation, trusted=True)
        if (method := type(node)._cfg_virtual_specs.get((group, field))) is not None:
            # 不可传输的现场对象（例如设备期望）仍由现场代码获取。
            return getattr(node, method)()
        value = node.effective.__dict__[group].__dict__.get(field)
        if (
            isinstance(value, UUID)
            and self.plans is not None
            and value not in self.plans
        ):
            ref = type(node)._cfg_ref_specs.get((group, field))
            if (
                ref is not None
                and ref.target == "PlanConfig"
                and field in handle.fields.get(group, {})
            ):
                state = self._sync("resolve", node, field=[group, field])
                name = state["tree"]["type"]
                plan = self.mount(
                    self.plans.entry_types[name], state, {}, parent=self.plans
                )
                self.plans.data[plan.uid] = plan
                self.plans.order.append(CollectionOrderItem(uid=plan.uid, type=name))
        return value.plaintext() if isinstance(value, EncryptedValue) else value

    def assign(self, node: ConfigEntry, group: str, field: str, value: object) -> None:
        self._send_pending(self._caller())
        self._sync("assign", node, field=[group, field], value=pack(value))

    def trigger(
        self,
        node: ConfigEntry,
        group: str,
        field: str,
        value: bool | None,
        *,
        direct: bool,
    ) -> UUID | None:
        self._send_pending(self._caller())
        return unpack(
            self._sync(
                "trigger", node, field=[group, field], value=value, direct=direct
            )
        )

    def validate(self, node: ConfigEntry, data: Frame) -> ConfigEntry:
        self._send_pending(self._caller())
        handle = self._handle(node)
        retired = self._retired.setdefault(handle.lease, set())
        released = list(retired)
        result = self._sync(
            "validate_update", node, input=pack(data), released=released
        )
        retired.difference_update(released)
        validation = _Validation(handle.key, result["ref"])
        # 回收时不发 RPC，随同租约的下次校验一并归还。租约结束由宿主兜底回收。
        weakref.finalize(validation, retired.add, validation.ref)
        other = type(node).build()
        _fill(other, result["fields"])
        for name in type(other)._cfg_group_fields:
            group = other.__dict__[name]
            group.model_fields_set.clear()
            group.model_fields_set.update(result["supplied"].get(name, []))
        other.model_fields_set.clear()
        other.model_fields_set.update(result["supplied"])
        object.__setattr__(other, "_remote_validation", validation)
        return other

    async def update(
        self, node: ConfigEntry, other: ConfigEntry, *, check_visibility: bool
    ) -> None:
        if type(node) is not type(other):
            raise TypeError("update 须为同类 Entry")
        caller = self._caller()
        self._send_pending(caller)
        validation = other.__dict__.get("_remote_validation")
        # 同类冷态对象也可用于另一账号。只传显式字段，不能挪用原账号的宿主补全值。
        ref = (
            validation.ref
            if validation and validation.node == self._handle(node).key
            else None
        )
        fields = {}
        for group in type(node)._cfg_group_fields:
            if group not in other.model_fields_set:
                continue
            model = other.__dict__[group]
            fields[group] = {
                name: pack(model.__dict__[name]) for name in model.model_fields_set
            }
        await self._call(
            "update",
            node,
            ref=ref,
            validated=validation is not None,
            fields=fields,
            check_visibility=check_visibility,
        )
        caller.staged.discard((caller.tx, id(node)))

    async def invoke(
        self,
        node: ConfigEntry,
        operation: str,
        args: tuple,
        kwargs: dict,
        result_type: Any,
    ) -> Any:
        self._send_pending(self._caller())
        reply = await self._call(
            "invoke",
            node,
            operation=operation,
            args=[pack(arg) for arg in args],
            kwargs={k: pack(v) for k, v in kwargs.items()},
        )
        return unpack(reply, result_type, trusted=True)

    async def lock(
        self, node: ConfigNode, *, exclusive: bool, cascade: bool
    ) -> LockTicket:
        ref = await self._call("lock", node, exclusive=exclusive, cascade=cascade)
        return LockTicket("x" if exclusive else "s", UUID(ref), node.uid, cascade)

    async def unlock(self, node: ConfigNode, ticket: LockTicket) -> None:
        await self._call("unlock", node, ticket=str(ticket.token))

    async def begin(self) -> None:
        self._send_pending(self._caller())
        await self._call("begin", sync=False)

    def begin_sync(self) -> None:
        self._send_pending(self._caller())
        self._sync(
            "begin", sync=True, thread=not isinstance(execution_owner(), asyncio.Task)
        )

    def _finish(self, *, commit: bool) -> None:
        caller = self._caller()
        if commit:
            self._send_pending(caller)
        caller.pending, caller.operations = None, []
        caller.staged = {key for key in caller.staged if key[0] != caller.tx}

    async def end(self, *, commit: bool) -> None:
        try:
            self._finish(commit=commit)
        except BaseException:
            self._finish(commit=False)
            await self._call("end", commit=False)
            raise
        await self._call("end", commit=commit)

    def end_sync(self, *, commit: bool) -> None:
        try:
            self._finish(commit=commit)
        except BaseException:
            self._finish(commit=False)
            self._sync("end", commit=False)
            raise
        self._sync("end", commit=commit)

    async def flush(self) -> None:
        await self._call("flush")
