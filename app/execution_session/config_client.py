"""执行器的受管配置视图。配置方法在原调用点等待宿主结果。"""

from __future__ import annotations

import asyncio
import weakref
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from app.config import ConfigCollection, ConfigEntry, config_manager
from app.config.core.collection import CollectionOrderItem
from app.config.core.manager import execution_owner
from app.config.core.node import ConfigNode, LockTicket, NodeState
from app.config.core.remote import transaction_bridge
from app.config.core.staging import StagedOp, StageKind
from app.config.fields.encrypted import EncryptedValue

from .config_wire import pack, unpack, unpack_error
from .errors import SessionUnavailable
from .protocol import Frame

if TYPE_CHECKING:
    from .rpc_bridge import Bridge


@dataclass
class _Caller:
    key: str = field(default_factory=lambda: uuid4().hex)
    seq: int = 0
    tx: str | None = None
    pending: ConfigNode | None = None
    operations: list[Frame] = field(default_factory=list)
    staged: set[tuple[str | None, int]] = field(default_factory=set)


@dataclass
class _Handle:
    lease: str
    key: str
    shared: bool
    dynamic: set[tuple[str, str]]
    fields: dict[str, dict]
    locked: bool
    exclusive: bool


def _walk(node: ConfigNode):
    yield node
    for child in node.iter_children():
        yield from _walk(child)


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


class ConfigClient:
    def __init__(self, bridge: Bridge):
        self.bridge = bridge
        self.epoch = ""
        self.roots: dict[str, ConfigEntry] = {}
        self.handles: dict[int, _Handle] = {}
        self.versions: dict[str, int] = {}
        self.types: dict[str, dict[str, type]] = {}
        self.callers: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
        self.tickets: ContextVar[tuple[str, ...]] = ContextVar(
            "remote_locks", default=()
        )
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
        self._refresh(view, initial=True)

    def release(self, key: str) -> None:
        root = self.roots.pop(key, None)
        if root is not None:
            # 共享客户端在两次设备预约之间仍由本地控制器引用。
            if (bound := self.handles.get(id(root))) and bound.shared:
                for member in _walk(root):
                    member._remote = None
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
        self.accounts.discard(key)
        self.account_leases.set(tuple(k for k in self.account_leases.get() if k != key))
        for identity, handle in list(self.handles.items()):
            if handle.lease == key:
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

    def _request(self, caller: _Caller, node: ConfigNode | None, data: Frame) -> Frame:
        if node is not None:
            handle = self._handle(node)
            data.update(lease=handle.lease, node=handle.key)
        caller.seq += 1
        return {
            "epoch": self.epoch,
            "owner": caller.key,
            "seq": caller.seq,
            "tx": caller.tx,
            "leases": [
                key
                for key in self.roots
                if key not in self.accounts or key in self.account_leases.get()
            ],
            "locks": list(self.tickets.get()),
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

    async def _call(
        self, method: str, node: ConfigNode | None = None, **data: Any
    ) -> Any:
        caller = self._caller()
        request = self._request(caller, node, data)
        rpc = asyncio.create_task(self.bridge.call("cfg." + method, **request))
        try:
            reply = await asyncio.shield(rpc)
        except asyncio.CancelledError:
            if rpc.cancelled() or self.bridge.disconnected:
                raise
            # 不取消原请求的读取。以宿主已记录的效果为准，绝不重发业务操作。
            reply = await self.bridge.call(
                "cfg.cancel", epoch=self.epoch, owner=caller.key, seq=caller.seq
            )
            await asyncio.gather(rpc, return_exceptions=True)
            if node is not None and reply.get("pending"):
                caller.staged.add((caller.tx, id(node)))
            self._accept(caller, reply)
            if method == "begin" and caller.tx != request["tx"]:
                await self._call("end", commit=False)
            if method == "end" and reply.get("effect") == "published":
                # 让本地事务先合并已确认的宿主结果，再在下一次挂起时传播取消。
                task = asyncio.current_task()
                if task is not None:
                    task.cancel()
                return None
            raise
        if node is not None and reply.get("pending"):
            caller.staged.add((caller.tx, id(node)))
        return self._accept(caller, reply)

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
        result = self._sync("validate_update", node, input=pack(data))
        other = type(node).build()
        _fill(other, result["fields"])
        for name in type(other)._cfg_group_fields:
            group = other.__dict__[name]
            group.model_fields_set.clear()
            group.model_fields_set.update(result["supplied"].get(name, []))
        other.model_fields_set.clear()
        other.model_fields_set.update(result["supplied"])
        object.__setattr__(
            other, "_remote_validation", (result["ref"], result["fields"])
        )
        return other

    async def update(
        self, node: ConfigEntry, other: ConfigEntry, *, check_visibility: bool
    ) -> None:
        if type(node) is not type(other):
            raise TypeError("update 须为同类 Entry")
        caller = self._caller()
        self._send_pending(caller)
        ref, original = other.__dict__.pop("_remote_validation", (None, {}))
        fields = {}
        for group in type(node)._cfg_group_fields:
            if group not in other.model_fields_set:
                continue
            model = other.__dict__[group]
            fields[group] = {
                name: pack(model.__dict__[name])
                for name in model.model_fields_set
                if name not in original.get(group, {})
                or pack(model.__dict__[name]) != original[group][name]
            }
        await self._call(
            "update", node, ref=ref, fields=fields, check_visibility=check_visibility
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
        self.tickets.set((*self.tickets.get(), ref))
        return LockTicket("x" if exclusive else "s", UUID(ref), node.uid, cascade)

    async def unlock(self, node: ConfigNode, ticket: LockTicket) -> None:
        ref = str(ticket.token)
        await self._call("unlock", node, ticket=ref)
        self.tickets.set(tuple(k for k in self.tickets.get() if k != ref))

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
