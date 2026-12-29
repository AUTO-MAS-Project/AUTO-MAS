"""执行器的受管配置视图。配置方法在原调用点等待宿主结果。"""

from __future__ import annotations

import asyncio
import weakref
from contextlib import ExitStack
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
from inspect import signature
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from blinker import ANY

from app.config import ConfigCollection, ConfigEntry, config_manager
from app.config.core.collection import CollectionOrderItem
from app.config.core.manager import TransactionContext, execution_owner
from app.config.core.node import ConfigNode, LockTicket, NodeState, _dispatch
from app.config.core.remote import transaction_bridge
from app.config.core.staging import StagedOp, StageKind
from app.config.fields.encrypted import EncryptedValue
from app.config.signals import (
    CollectionAddArguments,
    CollectionChangeEvent,
    ConfigEvent,
    FieldChangeEvent,
)
from app.core.background_tasks import wait_until_settled

from .config_wire import (
    encode_update,
    pack,
    pack_error,
    restore_fields,
    restore_update,
    unpack,
    unpack_error,
)
from .errors import SessionUnavailable
from .protocol import Frame

if TYPE_CHECKING:
    from .rpc_bridge import Bridge


@dataclass(frozen=True)
class _Validation:
    node: str
    ref: str
    fields: Frame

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
    observing: bool = False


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


def _arguments(args: tuple, kwargs: dict) -> Frame:
    return {
        "args": [pack(arg) for arg in args],
        "kwargs": {k: pack(v) for k, v in kwargs.items()},
    }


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


class ConfigClient:
    def __init__(self, bridge: Bridge):
        self.bridge = bridge
        self.epoch = ""
        self.roots: dict[str, ConfigEntry] = {}
        self.handles: dict[int, _Handle] = {}
        self.versions: dict[str, int] = {}
        self._retired: dict[str, set[str]] = {}
        self.types: dict[str, dict[str, type]] = {}
        self.nodes: weakref.WeakValueDictionary[str, ConfigNode] = (
            weakref.WeakValueDictionary()
        )
        self._class_receivers: dict[type, weakref.WeakSet] = {}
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

    def release(self, key: str, *, revoked: bool = False) -> None:
        self.roots.pop(key, None)
        for caller in list(self.callers.values()):
            if (
                caller.pending is not None
                and self.handles[id(caller.pending)].lease == key
            ):
                caller.pending, caller.operations = None, []
        self.versions.pop(key, None)
        self.types.pop(key, None)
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
                    if revoked:
                        # 宿主撤销整棵树，旧引用不能退化成可独立提交的本地配置。
                        node._deleted = True
                    else:
                        node._remote = None
                        if isinstance(node, ConfigEntry):
                            node.__dict__.pop("validate_update", None)
                            node.__dict__.pop("update", None)
                self.nodes.pop(handle.key, None)
                del self.handles[identity]

    def changed(self, views: list[Frame]) -> None:
        for state in views:
            if state["version"] > self.versions.get(state["lease"], 0):
                self._refresh(state)

    def _refresh(
        self, state: Frame, *, initial: bool = False, working: bool = False
    ) -> None:
        key = state["lease"]
        if (
            key not in self.roots
            or not working
            and state["version"] < self.versions.get(key, 0)
        ):
            return
        self._merge(
            node=self.roots[key],
            view=state["tree"],
            key=key,
            shared=state["shared"],
            workspace=not initial and config_manager.in_transaction,
        )
        if not working:
            self.versions[key] = state["version"]

    def _merge(
        self, node: ConfigNode, view: Frame, key: str, *, shared: bool, workspace: bool
    ) -> None:
        # 随模型载入的类级联动由宿主执行，挂载后专项登记的现场回调留在原进程。
        cls = type(node)
        if cls not in self._class_receivers:
            self._class_receivers[cls] = weakref.WeakSet(
                cls.signal_effective().receivers_for(ANY)
            )
        if node._remote is None and isinstance(node, ConfigEntry):
            self._bind_updates(node)
        node._uid = UUID(view["uid"])
        node._remote = self
        self.nodes[view["node"]] = node
        self.handles[id(node)] = _Handle(
            node=weakref.ref(node),
            lease=key,
            key=view["node"],
            shared=shared,
            dynamic={tuple(pair) for pair in view.get("dynamic", [])},
            fields=view.get("fields", {}),
            locked=view["locked"],
            exclusive=view["exclusive"],
        )
        if workspace and view.get("workspace", True):
            node._build_workspace()
        children, removed = self._populate(
            node=node, target=node.effective, view=view, lease=key
        )
        for member in removed:
            self._deleted(member, workspace=workspace)
        for child, state in children:
            self._merge(
                node=child, view=state, key=key, shared=shared, workspace=workspace
            )

    def _populate(
        self, node: ConfigNode, target: ConfigNode, view: Frame, lease: str
    ) -> tuple[list[tuple[ConfigNode, Frame]], list[ConfigNode]]:
        """只填充指定副本。镜像与事件视图共用成员身份规则，只有镜像会使旧引用失效。"""
        target._activation_state = NodeState.ACTIVE
        target._deleted = False
        if isinstance(target, ConfigEntry):
            restore_fields(target, view["fields"], trusted=True)
            return [
                (node.__dict__[name], state)
                for name, state in view["collections"].items()
            ], []

        assert isinstance(target, ConfigCollection)
        current = target.data
        registry = self.types.setdefault(lease, {})
        for name, cls in target._entry_types.items():
            if name in view["types"]:
                registry.setdefault(view["types"][name], cls)
        target._entry_types = {
            name: registry[identity]
            for name, identity in view["types"].items()
            if identity in registry
        }
        members, order = {}, []
        if view.get("partial"):
            # 已租用账号单独绑定。这里仅合并本连接主动创建的账号。
            for item in target.order:
                member = current[item.uid]
                handle = self.handles.get(id(member))
                if handle is None or handle.lease != lease:
                    members[item.uid] = member
                    order.append(item)

        children = []
        for state in view["members"]:
            uid, name = UUID(state["uid"]), state["type"]
            member = current.get(uid)
            old = self.handles.get(id(member))
            if (
                member is None
                or type(member).__name__ != name
                or (old and old.key != state["node"])
            ):
                member = self.nodes.get(state["node"])
                if member is None:
                    member = target._entry_types[name].build(uid=uid, parent=node)
            children.append((member, state))
            members[uid] = member
            order.append(CollectionOrderItem(uid=uid, type=name))
        removed = [
            member for uid, member in current.items() if members.get(uid) is not member
        ]
        object.__setattr__(target, "data", members)
        object.__setattr__(target, "order", order)
        return children, removed

    def _deleted(self, node: ConfigNode, *, workspace: bool) -> None:
        # 仅遍历本地已装配的树。经双键集合的公开迭代器会向宿主读取已删除的成员。
        children = (
            node.effective.data.values()
            if isinstance(node, ConfigCollection)
            else node.iter_children()
        )
        for child in children:
            self._deleted(child, workspace=workspace)
        # 发布通知可能已删除 live 节点，当前信号仍持有它在上一步的工作副本。
        # 此时直接失效该副本，不再从已删除的 live 重新创建工作区。
        if workspace and not node._deleted:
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

    def _accept(self, caller: _Caller, method: str, reply: Frame) -> Any:
        if reply.get("cancelled") and "seq" not in reply:
            raise asyncio.CancelledError
        if reply["seq"] != caller.seq:
            raise SessionUnavailable("配置回执顺序不符")
        caller.tx = reply["tx"]
        for key in reply.get("revoked", ()):
            root = self.roots.get(key)
            if root is not None:
                self.release(key, revoked=True)
                uid = root.uid
                if self.plans is not None and self.plans.data.get(uid) is root:
                    del self.plans.data[uid]
                    self.plans.order[:] = [
                        item for item in self.plans.order if item.uid != uid
                    ]
        # 宿主回退时，本地事务还没有退出。写入待撤销工作区的内容不能确认成已同步版本。
        working = (
            caller.tx is not None
            or caller.observing
            or reply["effect"] == "rolled_back"
        )
        for view in reply["views"]:
            self._refresh(view, working=working)
        error = unpack_error(reply["errors"][0]) if reply["errors"] else None
        if method == "end" and reply["effect"] == "published":
            # 触发器在发布后才受理。错误必须在本地完成同一次提交后交给调用者。
            return error
        if reply.get("cancelled"):
            raise asyncio.CancelledError
        if error is not None:
            raise error
        return reply.get("value")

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

    def _event(
        self, node: ConfigNode, item: Frame, batch: tuple[StagedOp, ...]
    ) -> ConfigEvent:
        if isinstance(node, ConfigEntry):
            group, name = item["group"], item["field"]
            spec = type(node.__dict__[group]).model_fields[name]
            old, new = unpack(item["values"], spec.annotation, trusted=True)
            return FieldChangeEvent(
                kind="set", node=node, group=group, field=name, value=new, old_value=old
            )

        assert isinstance(node, ConfigCollection)
        entry_type = self.types[self._handle(node).lease].get(item["type"])
        arguments = None
        if (index := item["op"]) is not None:
            arguments = batch[index].add_arguments
        elif (args := item.get("addition")) is not None:
            assert entry_type is not None
            arguments = CollectionAddArguments(
                entry_type=entry_type.__name__ if args["by_name"] else entry_type,
                uid=unpack(args["uid"]),
                payload=None,
                regenerate_uuids=args["regenerate_uuids"],
                source_uid=unpack(args["source_uid"]),
            )
        old_order, order = unpack(item["orders"], CollectionOrderItem, trusted=True)
        return CollectionChangeEvent(
            kind=item["kind"],
            collection=node,
            uid=UUID(item["uid"]) if item["uid"] else None,
            entry=self.nodes.get(item["member"]),
            add_arguments=arguments,
            entry_type=entry_type,
            old_order=old_order,
            order=order,
            reloaded_uids=unpack(item["reloaded"]),
        )

    def _receivers(self, sender: ConfigNode):
        shared = self._class_receivers[type(sender)]
        signal = type(sender).signal_effective()
        if signal.is_muted:
            return ()
        return tuple(fn for fn in signal.receivers_for(sender) if fn not in shared)

    def _observed_nodes(self, leases: list[str]) -> list[str]:
        return [
            key
            for key, sender in list(self.nodes.items())
            if self.handles[id(sender)].lease in leases
            and (
                self._receivers(sender)
                or isinstance(sender, ConfigCollection)
                and sender._remove_guards
            )
        ]

    async def _dispatch_signal(self, reply: Frame, batch: tuple[StagedOp, ...]) -> None:
        for view in reply["views"]:
            self._refresh(view, working=True)
        item = reply["signal"]
        sender = self.nodes[item["node"]]
        if "remove" in item:
            assert isinstance(sender, ConfigCollection)
            await sender._check_remove(sender[item["remove"]])
        else:
            event = self._event(node=sender, item=item, batch=batch)
            await _dispatch(
                receivers=self._receivers(sender), sender=sender, event=event
            )

    async def _signals(
        self,
        caller: _Caller,
        reply: Frame,
        cancelled: asyncio.CancelledError | None,
        batch: tuple[StagedOp, ...],
        effects: dict[int, TransactionContext],
    ) -> tuple[Frame, asyncio.CancelledError | None]:
        # 只装配宿主传来的视图。需要保留回调或订阅时分开等待各自的事务结果。
        observing, caller.observing = caller.observing, True
        try:
            with ExitStack() as stack:
                scope = None
                discarded = []
                while "signal" in reply:
                    if scope is None:
                        parent = next(
                            reversed(effects.values()), config_manager.current
                        )
                        scope = stack.enter_context(config_manager._signal_view(parent))
                    step = reply["seq"]
                    response: Frame = {"step": step}
                    if cancelled is None:
                        try:
                            await self._dispatch_signal(reply, batch)
                            config_manager._check_staged(scope)
                        except asyncio.CancelledError as exc:
                            cancelled = exc
                        except Exception as exc:
                            response["error"] = pack_error(exc)
                    if cancelled is not None:
                        response["cancelled"] = True
                    if scope.has_signal_effects:
                        response["track"] = True
                        effects[step] = scope
                        scope = None
                    resume = self._request(caller=caller, node=None, data=response)
                    resume["observe"] = self._observed_nodes(resume["leases"])
                    reply, stop = await self._exchange("resume", resume)
                    cancelled = cancelled or stop
                    if reply.get("rollbacks"):
                        # 在下一项派发前撤销失败项的退订和资源，读取宿主回退当时的值。
                        stack.close()
                        scope = None
                        for undo in reply["rollbacks"]:
                            for snapshot in undo["views"]:
                                self._refresh(snapshot, working=True)
                            await config_manager._rollback_signal(
                                effects.pop(undo["step"])
                            )
                for view in [*effects.values(), scope]:
                    if view is not None:
                        discarded.extend(
                            unit
                            for unit in view.registered
                            if isinstance(unit, ConfigNode) and unit.deleted
                        )
            for node in discarded:
                if node.activation_state == NodeState.INACTIVE:
                    node._deleted = True
        finally:
            caller.observing = observing
        return reply, cancelled

    async def _call(
        self, method: str, node: ConfigNode | None = None, **data: Any
    ) -> Any:
        caller = self._caller()
        request = self._request(caller=caller, node=node, data=data)
        if method in ("commit", "update", "invoke", "service"):
            request["observe"] = self._observed_nodes(request["leases"])
        reply, cancelled = await self._exchange(method, request)
        effects: dict[int, TransactionContext] = {}
        if "signal" in reply:
            batch = (
                tuple(node._current_staged())
                if isinstance(node, ConfigCollection)
                else ()
            )
            reply, cancelled = await self._signals(
                caller=caller,
                reply=reply,
                cancelled=cancelled,
                batch=batch,
                effects=effects,
            )
        try:
            value = self._accept(caller=caller, method=method, reply=reply)
        finally:
            if isinstance(node, ConfigCollection) and "pending" in reply:
                # 集合保留参数供事件和双键索引使用。只消费宿主已处理的前缀。
                queue = node._current_staged()
                del queue[: len(queue) - reply["pending"]]
            if effects:
                await config_manager._commit_signals(
                    [
                        effects[step]
                        for step, outcome in reply["outcomes"]
                        if outcome in ("working", "published")
                    ]
                )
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
            if method == "end" and data["commit"]:
                # 宿主已发布或已合并至父边界，取消也不能撤销单侧工作区。
                return cancelled
            raise cancelled
        return value

    def in_transaction(self) -> bool:
        caller = self.callers.get(execution_owner())
        return caller is not None and (caller.tx is not None or caller.observing)

    async def service(self, name: str, args: Frame) -> Any:
        self._send_pending(self._caller())
        return await self._call("service", method_name=name, args=args)

    def _sync(self, method: str, node: ConfigNode | None = None, **data: Any) -> Any:
        caller = self._caller()
        request = self._request(caller=caller, node=node, data=data)
        reply = self.bridge.call_sync("cfg." + method, request)
        return self._accept(caller=caller, method=method, reply=reply)

    def _send_pending(self, caller: _Caller) -> None:
        if caller.pending is not None:
            node = caller.pending
            self._sync("stage", node, ops=caller.operations)
            caller.pending, caller.operations = None, []

    def stage(self, node: ConfigNode, op: StagedOp) -> None:
        caller = self._caller()
        if caller.pending is not node:
            self._send_pending(caller)
        handle = self._handle(node)
        operation = _operation(op)
        if op.kind == StageKind.COLLECTION_ADD_TYPE:
            registry = self.types[handle.lease]
            identity = next(
                (key for key, cls in registry.items() if cls is op.entry_type), None
            )
            if identity is None:
                raise ValueError("集合类型未在当前配置租约中声明")
            operation["identity"] = identity
        if (
            op.kind == StageKind.FIELD_SET
            and not caller.observing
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

    async def commit(self, node: ConfigNode) -> None:
        # 宿主的 update、嵌套事务及取消都可能改变暂存队列，空提交也由原生入口判断。
        caller = self._caller()
        if caller.pending is not node:
            self._send_pending(caller)
        ops = caller.operations
        caller.pending, caller.operations = None, []
        await self._call("commit", node, ops=ops)

    def refresh_collection(self, node: ConfigCollection) -> None:
        # 独占集合的结构只随本次提交改变。信号回调使用宿主在派发点给出的视图。
        if self._handle(node).exclusive:
            return
        caller = self._caller()
        if caller.observing:
            return
        self._send_pending(caller)
        view = self._sync("read", node)
        if view is not None:
            self._refresh(view, working=caller.tx is not None)

    def read(self, node: ConfigEntry, group: str, field: str) -> Any:
        handle = self._handle(node)
        # 级联锁只覆盖取锁时的成员。新成员即使属于同一租约，也可能被宿主独立修改。
        if (
            (group, field) in handle.dynamic
            or not handle.exclusive
            and field in handle.fields.get(group, {})
            and not self._caller().observing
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
                    cls=self.plans.entry_types[name],
                    view=state,
                    snapshot={},
                    parent=self.plans,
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

    def _bind_updates(self, node: ConfigEntry) -> None:
        """只代理已挂载的实例。保留专项方法的签名和缺省参数，覆写逻辑仅在宿主运行。"""
        validate_sig, update_sig = (
            signature(node.validate_update),
            signature(node.update),
        )

        @wraps(node.validate_update)
        def validate(*args: Any, **kwargs: Any) -> ConfigEntry:
            call = validate_sig.bind(*args, **kwargs)
            return self._validate(node, *call.args, **call.kwargs)

        @wraps(node.update)
        async def update(*args: Any, **kwargs: Any) -> Any:
            call = update_sig.bind(*args, **kwargs)
            return await self._update(node, *call.args, **call.kwargs)

        object.__setattr__(node, "validate_update", validate)
        object.__setattr__(node, "update", update)

    def _validate(
        self, node: ConfigEntry, data: Frame, /, *args: Any, **kwargs: Any
    ) -> ConfigEntry:
        self._send_pending(self._caller())
        handle = self._handle(node)
        retired = self._retired.setdefault(handle.lease, set())
        released = list(retired)
        result = self._sync(
            "validate_update",
            node,
            input=pack(data),
            released=released,
            **_arguments(args, kwargs),
        )
        retired.difference_update(released)
        validation = _Validation(
            node=handle.key, ref=result["ref"], fields=result["fields"]
        )
        # 回收时不发 RPC，随同租约的下次校验一并归还。租约结束由宿主兜底回收。
        weakref.finalize(validation, retired.add, validation.ref)
        other = type(node).build()
        restore_update(other, result, allowed=None)
        object.__setattr__(other, "_remote_validation", validation)
        return other

    async def _update(
        self, node: ConfigEntry, other: ConfigEntry, /, *args: Any, **kwargs: Any
    ) -> Any:
        if type(node) is not type(other):
            raise TypeError("update 须为同类 Entry")
        caller = self._caller()
        self._send_pending(caller)
        handle = self._handle(node)
        validation = other.__dict__.get("_remote_validation")
        # 同类冷态对象可用于另一账号，但宿主私有的校验上下文只属于原节点。
        if validation is not None and validation.node != handle.key:
            validation = None
        visible = {group: set(names) for group, names in handle.fields.items()}
        for group, name in handle.dynamic:
            visible[group].add(name)
        result = await self._call(
            "update",
            node,
            ref=validation.ref if validation else None,
            **_arguments(args, kwargs),
            **encode_update(
                other, visible, baseline=validation.fields if validation else None
            ),
        )

        return unpack(result, trusted=True)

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
            **_arguments(args, kwargs),
        )
        return unpack(reply, result_type, trusted=True)

    async def lock(
        self, node: ConfigNode, *, exclusive: bool, cascade: bool
    ) -> LockTicket:
        ref = await self._call("lock", node, exclusive=exclusive, cascade=cascade)
        return LockTicket(
            mode="x" if exclusive else "s",
            token=UUID(ref),
            issuer=node.uid,
            cascade=cascade,
        )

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

    async def end(self, *, commit: bool) -> BaseException | None:
        try:
            self._finish(commit=commit)
        except BaseException:
            self._finish(commit=False)
            await self._call("end", commit=False)
            raise
        return await self._call("end", commit=commit)

    def end_sync(self, *, commit: bool) -> BaseException | None:
        try:
            self._finish(commit=commit)
        except BaseException:
            self._finish(commit=False)
            self._sync("end", commit=False)
            raise
        return self._sync("end", commit=commit)

    async def flush(self) -> None:
        await self._call("flush")
