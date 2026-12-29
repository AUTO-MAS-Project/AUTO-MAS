"""执行器的受管配置视图。配置方法在原调用点等待宿主结果。"""

from __future__ import annotations

import asyncio
import inspect
import weakref
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from app.config import ConfigCollection, ConfigEntry, config_manager
from app.config.core.collection import CollectionOrderItem
from app.config.core.manager import execution_owner
from app.config.core.node import ConfigNode, LockTicket, NodeState, _dispatch
from app.config.core.remote import transaction_bridge
from app.config.core.staging import StagedOp, StageKind
from app.config.fields.encrypted import EncryptedValue
from app.config.signals import (
    CollectionChangeEvent,
    ConfigEvent,
    FieldChangeEvent,
    WrappedSignal,
)
from app.core.background_tasks import wait_until_settled
from app.utils import get_logger

from .config_wire import (
    encode_update,
    pack,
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


@dataclass
class _Observer:
    lease: str
    sender: ConfigNode
    receivers: tuple[WrappedSignal, ...]
    batch: tuple[StagedOp, ...] = ()
    members: dict[str, ConfigNode] = field(default_factory=dict)

    def capture_members(self, handles: dict[int, _Handle]) -> None:
        if isinstance(self.sender, ConfigCollection):
            for entry in self.sender.effective.data.values():
                if handle := handles.get(id(entry)):
                    self.members[handle.key] = entry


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
        self._notifying: dict[asyncio.Future, str] = {}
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
            restore_fields(target, view["fields"], trusted=True)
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

    def _deleted(self, node: ConfigNode, *, workspace: bool) -> None:
        # 仅遍历本地已装配的树。经双键集合的公开迭代器会向宿主读取已删除的成员。
        children = (
            node.effective.data.values()
            if isinstance(node, ConfigCollection)
            else node.iter_children()
        )
        for child in children:
            self._deleted(child, workspace=workspace)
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
        if method not in ("commit", "update", "invoke", "service"):
            return {}
        observers = {}
        for handle in list(self.handles.values()):
            sender = handle.node()
            if sender is None or handle.lease not in request["leases"]:
                continue
            if receivers := sender._instance_observers():
                observer = _Observer(handle.lease, sender, receivers)
                if handle.key == request.get("node") and isinstance(
                    sender, ConfigCollection
                ):
                    observer.batch = tuple(sender._current_staged())
                observer.capture_members(self.handles)
                observers[handle.key] = observer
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

    def _event(self, observer: _Observer, item: Frame) -> ConfigEvent:
        node = observer.sender
        if isinstance(node, ConfigEntry):
            group, name = item["group"], item["field"]
            spec = type(node.__dict__[group]).model_fields[name]
            old, new = unpack(item["values"], spec.annotation, trusted=True)
            return FieldChangeEvent("set", node, group, name, new, old)

        assert isinstance(node, ConfigCollection)
        uid = UUID(item["uid"]) if item["uid"] else None
        entry_type = self.types[item["node"]].get(item["type"])
        member = item["member"]
        if member is not None and member not in observer.members:
            # 同一批次内新增又删除的成员不在前后任一视图中。按实例句柄复用其已删除引用。
            assert entry_type is not None
            entry = entry_type.build(uid=uid, parent=node)
            entry._activation_state = NodeState.ACTIVE
            self._deleted(entry, workspace=False)
            observer.members[member] = entry
        index = item["op"]
        old_order, order = unpack(item["orders"], CollectionOrderItem, trusted=True)
        return CollectionChangeEvent(
            kind=item["kind"],
            collection=node,
            uid=uid,
            entry=observer.members.get(member),
            add_arguments=observer.batch[index].add_arguments
            if index is not None
            else None,
            entry_type=entry_type,
            old_order=old_order,
            order=order,
            reloaded_uids=unpack(item["reloaded"]),
        )

    def _publish_sync(self, lease: str, notify: Callable[[], object]) -> None:
        # 同步边界不能阻塞事件循环。同步接收者当场执行，异步结果由租约负责等完。
        result = notify()
        if inspect.isawaitable(result):
            task = asyncio.ensure_future(result)
            self._notifying[task] = lease
            task.add_done_callback(self._notified)

    def _notified(self, task: asyncio.Future) -> None:
        del self._notifying[task]
        if not task.cancelled() and (error := task.exception()) is not None:
            get_logger("配置观察").opt(exception=error).warning("配置事务观察回调失败")

    async def wait_observers(self, lease: str | None = None) -> None:
        pending = [
            task
            for task, key in self._notifying.items()
            if lease is None or key == lease
        ]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    async def _notify(
        self, observers: dict[str, _Observer], events: list[Frame], *, deferred: bool
    ) -> None:
        root = config_manager.current if deferred else None
        while root is not None and root.parent is not None:
            root = root.parent
        for observer in observers.values():
            observer.capture_members(self.handles)
        for item in events:
            observer = observers[item["node"]]
            event = self._event(observer, item)
            if root is None:
                await _dispatch(observer.receivers, observer.sender, event)
                continue
            # 注册到当前边界，子边界回退时通知一并丢弃，正常合并后由根事务发布。
            for receiver in observer.receivers:
                notify = partial(receiver, observer.sender, event=event)
                if root.asynchronous:
                    config_manager.on_commit(notify)
                else:
                    config_manager.on_commit(
                        partial(self._publish_sync, observer.lease, notify)
                    )

    async def _call(
        self, method: str, node: ConfigNode | None = None, **data: Any
    ) -> Any:
        caller = self._caller()
        request = self._request(caller, node, data)
        observers = self._observers(method, request)
        reply, cancelled = await self._exchange(method, request)
        pending = reply.get("pending", 0)
        if node is not None and pending:
            caller.staged.add((caller.tx, id(node)))
        if method == "commit" and isinstance(node, ConfigCollection):
            # 观察者可能立即发起下一批操作。回调前先消费本批，只留下取消时退回的后缀。
            queue = node._current_staged()
            del queue[: len(queue) - pending]
        try:
            value = self._accept(caller, reply)
        finally:
            # 部分成功也有事件。只按本次回执通知，不在镜像刷新时重放。
            if reply.get("events") and reply["seq"] == request["seq"]:
                await self._notify(
                    observers, reply["events"], deferred=request["tx"] is not None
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
        await self._call("commit", node, ops=ops)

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
        restore_update(other, result, allowed=None)
        object.__setattr__(other, "_remote_validation", validation)
        return other

    async def update(
        self, node: ConfigEntry, other: ConfigEntry, *, check_visibility: bool
    ) -> None:
        if type(node) is not type(other):
            raise TypeError("update 须为同类 Entry")
        caller = self._caller()
        self._send_pending(caller)
        handle = self._handle(node)
        validation = other.__dict__.get("_remote_validation")
        # 同类冷态对象可用于另一账号，但宿主私有的校验上下文只属于原节点。
        ref = validation.ref if validation and validation.node == handle.key else None
        visible = {group: set(names) for group, names in handle.fields.items()}
        for group, name in handle.dynamic:
            visible[group].add(name)
        await self._call(
            "update",
            node,
            ref=ref,
            check_visibility=check_visibility,
            **encode_update(other, visible),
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
