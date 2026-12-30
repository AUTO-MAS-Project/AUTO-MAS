"""执行器的受管配置视图。配置方法在原调用点等待宿主结果。"""

from __future__ import annotations

import asyncio
import weakref
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from functools import wraps
from inspect import isawaitable, iscoroutinefunction, signature
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from pydantic import BaseModel

from app.config import ConfigCollection, ConfigEntry
from app.config.core.collection import CollectionOrderItem
from app.config.core.manager import execution_owner
from app.config.core.node import ConfigNode, ExportContext, LockTicket, NodeState
from app.config.core.remote import current_bridge, transaction_bridge
from app.config.errors import DeletedNodeError
from app.config.fields.encrypted import EncryptedValue
from app.config.signals import (
    CollectionAddArguments,
    CollectionChangeEvent,
    ConfigEvent,
    FieldChangeEvent,
)
from app.core.background_tasks import wait_until_settled
from app.execution_session.errors import SessionUnavailable
from app.execution_session.protocol import Frame

from .config_methods import COLLECTION_METHODS
from .config_wire import (
    declared_entry,
    encode_update,
    pack,
    pack_error,
    restore_update,
    type_key,
    unpack,
    unpack_error,
)

if TYPE_CHECKING:
    from .clients import Bridge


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
    in_callback: bool = False
    leases: list[str] | None = None


@dataclass
class _Handle:
    node: weakref.ReferenceType[ConfigNode]
    lease: str
    key: str
    fields: dict[str, list[str]]
    workspace: str | None = None


def _arguments(args: tuple, kwargs: dict) -> Frame:
    return {
        "args": [pack(arg) for arg in args],
        "kwargs": {k: pack(v) for k, v in kwargs.items()},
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
        self._workspaces: weakref.WeakValueDictionary[tuple[str, str], ConfigNode] = (
            weakref.WeakValueDictionary()
        )
        self._references: dict[str, Any] = {}
        self._receivers: weakref.WeakValueDictionary[str, Any] = (
            weakref.WeakValueDictionary()
        )
        self._subscriptions: dict[tuple[str, int], str] = {}
        self._guards: dict[str, str] = {}
        self.bridge.config = self
        self.bridge.on_callback = self._incoming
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
        current = current_bridge()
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
            self._refresh(view)
        except Exception:
            self.release(key)
            raise

    def release(self, key: str, *, revoked: bool = False) -> None:
        self.roots.pop(key, None)
        nodes = {handle.key for handle in self.handles.values() if handle.lease == key}
        for subscription, ref in list(self._subscriptions.items()):
            if subscription[0] in nodes:
                self._subscriptions.pop(subscription)
                self._references.pop(ref, None)
                self._receivers.pop(ref, None)
        for ref, target in list(self._guards.items()):
            if target in nodes:
                self._guards.pop(ref)
                self._references.pop(ref)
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
                # 保留失效代理，归还后的引用不能变成可独立提交的本地配置。
                if revoked and (node := handle.node()) is not None:
                    node._deleted = True
                self.nodes.pop(handle.key, None)
                del self.handles[identity]

    def changed(self, views: list[Frame]) -> None:
        for state in views:
            if state["version"] > self.versions.get(state["lease"], 0):
                self._refresh(state)

    def _refresh(self, state: Frame, *, working: bool = False) -> None:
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
        )
        # 临时结构不能充当其他 Task 已缓存的发布版本。
        if working:
            self.versions.pop(key, None)
        else:
            self.versions[key] = state["version"]

    def _merge(self, node: ConfigNode, view: Frame, key: str) -> None:
        if node._remote is None:
            self._bind_exports(node)
            if isinstance(node, ConfigEntry):
                self._bind_updates(node)
            elif isinstance(node, ConfigCollection):
                self._bind_collection(node)
        node._uid = UUID(view["uid"])
        node._remote = self
        self.nodes[view["node"]] = node
        self.types.setdefault(key, {})[type_key(type(node))] = type(node)
        self.handles[id(node)] = _Handle(
            node=weakref.ref(node),
            lease=key,
            key=view["node"],
            fields=view.get("fields", {}),
        )
        children, removed = self._populate(node=node, view=view, lease=key)
        for member in removed:
            self._deleted(member)
        for child, state in children:
            self._merge(node=child, view=state, key=key)

    def _populate(
        self, node: ConfigNode, view: Frame, lease: str
    ) -> tuple[list[tuple[ConfigNode, Frame]], list[ConfigNode]]:
        """只装配宿主签发的成员和字段，工作区与暂存均由宿主保管。"""
        node._activation_state = NodeState.ACTIVE
        node._deleted = False
        if isinstance(node, ConfigEntry):
            return [
                (node.__dict__[name], state)
                for name, state in view["collections"].items()
            ], []

        assert isinstance(node, ConfigCollection)
        current = node.__dict__["data"]
        registry = self.types[lease]
        for name, cls in node._entry_types.items():
            if name in view["types"]:
                identity = type_key(cls)
                registry.setdefault(identity, cls)
        node._entry_types = {
            name: declared_entry(identity, self.roots[lease], registry)
            for name, identity in view["types"].items()
        }
        members, order = {}, []
        if view.get("partial"):
            # 已租用账号单独绑定。这里仅合并本连接主动创建的账号。
            for item in node.__dict__["order"]:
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
                or type(member) is not node._entry_types[name]
                or (old and old.key != state["node"])
            ):
                member = self.nodes.get(state["node"])
                if member is None:
                    member = node._entry_types[name].build(
                        uid=uid, parent=node, **state.get("inputs", {})
                    )
            children.append((member, state))
            members[uid] = member
            order.append(CollectionOrderItem(uid=uid, type=name))
        removed = [
            member for uid, member in current.items() if members.get(uid) is not member
        ]
        object.__setattr__(node, "data", members)
        object.__setattr__(node, "order", order)
        return children, removed

    def _deleted(self, node: ConfigNode) -> None:
        # 仅遍历本地已装配的树。经双键集合的公开迭代器会向宿主读取已删除的成员。
        children = (
            node.__dict__["data"].values()
            if isinstance(node, ConfigCollection)
            else node.iter_children()
        )
        for child in children:
            self._deleted(child)
        node._deleted = True

    def _handle(self, node: ConfigNode) -> _Handle:
        handle = self.handles.get(id(node))
        if handle is None and node._deleted:
            raise DeletedNodeError(node.uid)
        if handle is None or (
            handle.lease in self.accounts
            and handle.lease not in self.account_leases.get()
        ):
            raise SessionUnavailable("配置租约已结束")
        return handle

    def locked(self, node: ConfigNode) -> bool:
        return id(node) in self.handles and self._sync("read", node, query="locked")

    def deleted(self, node: ConfigNode) -> bool:
        if id(node) not in self.handles:
            return node._deleted
        return self._sync("read", node, query="deleted")

    def effective(self, node: ConfigNode) -> ConfigNode:
        workspace = self._sync("read", node, query="workspace")
        if workspace is None:
            return node
        handle = self._handle(node)
        identity = (handle.key, workspace)
        if (existing := self._workspaces.get(identity)) is not None:
            return existing
        # 只代理原对象和分组的身份。工作副本的内容、归属和生命周期留在宿主。
        shell = node.model_copy()
        shell._is_workspace = True
        if isinstance(shell, ConfigEntry):
            for name in type(shell)._cfg_group_fields:
                group = shell.__dict__[name].model_copy()
                object.__setattr__(group, "_entry", shell)
                object.__setattr__(shell, name, group)
        self._bind_exports(shell)
        self._workspaces[identity] = shell
        self.handles[id(shell)] = replace(
            handle, node=weakref.ref(shell), workspace=workspace
        )
        weakref.finalize(shell, self.handles.pop, id(shell), None)
        return shell

    def _bind_exports(self, node: ConfigNode) -> None:
        def bind(group: str | None, *, as_json: bool):
            def export(**options: Any) -> Any:
                if isinstance(ctx := options.get("context"), ExportContext):
                    options["context"] = vars(ctx)
                return unpack(
                    self._sync(
                        "read",
                        node,
                        query="dump",
                        group=group,
                        as_json=as_json,
                        options=pack(options),
                    ),
                    type(node),
                    trusted=True,
                )

            return export

        object.__setattr__(node, "model_dump", bind(None, as_json=False))
        object.__setattr__(node, "model_dump_json", bind(None, as_json=True))
        if isinstance(node, ConfigEntry):
            for name in type(node)._cfg_group_fields:
                group = node.__dict__[name]
                object.__setattr__(group, "model_dump", bind(name, as_json=False))
                object.__setattr__(group, "model_dump_json", bind(name, as_json=True))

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

    def _scope(self) -> list[str]:
        return [
            key
            for key in self.roots
            if key not in self.accounts or key in self.account_leases.get()
        ]

    def _request(self, caller: _Caller, node: ConfigNode | None, data: Frame) -> Frame:
        if node is not None:
            handle = self._handle(node)
            data.update(lease=handle.lease, node=handle.key, workspace=handle.workspace)
        caller.seq += 1
        leases = caller.leases or self._scope()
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
        for view in reply["views"]:
            self._refresh(view, working=reply["working"])
        if reply.get("cancelled"):
            raise asyncio.CancelledError
        error = unpack_error(reply["errors"][0]) if reply["errors"] else None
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

    def _event(self, node: ConfigNode, item: Frame) -> ConfigEvent:
        if isinstance(node, ConfigEntry):
            group, name = item["group"], item["field"]
            spec = type(node.__dict__[group]).model_fields[name]
            old, new = unpack(item["values"], spec.annotation, trusted=True)
            return FieldChangeEvent(
                kind=item["kind"],
                node=node,
                group=group,
                field=name,
                value=new,
                old_value=old,
            )

        assert isinstance(node, ConfigCollection)
        entry_type = self.types[self._handle(node).lease].get(item["type"])
        arguments = None
        if (args := item.get("addition")) is not None:
            assert entry_type is not None
            arguments = CollectionAddArguments(
                entry_type=entry_type.__name__ if args["by_name"] else entry_type,
                uid=unpack(args["uid"]),
                payload=unpack(args["payload"], entry_type, trusted=True),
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

    def subscribe_class(self, cls: type[ConfigNode], fn: Any, **options: Any) -> bool:
        # 类型属于连接，声明它的任一租约即可定位，事件可见范围由宿主逐次判断。
        identity = type_key(cls)
        for key in self._scope():
            if self.types[key].get(identity) is cls:
                self.subscribe(self.roots[key], fn, class_level=identity, **options)
                return True
        return False

    def subscribe(
        self,
        node: ConfigNode,
        fn: Any,
        *,
        disconnect: bool,
        guard: bool = False,
        class_level: str | None = None,
        **options: Any,
    ) -> None:
        target = self._handle(node).key
        ref: str | None
        if guard:
            # 原生守卫为有序强引用列表。同一绑定方法再次取值时仍指向同一个守卫。
            ref = uuid4().hex
            if disconnect:
                ref = next(
                    (
                        key
                        for key, value in self._guards.items()
                        if value == target and self._references[key] == fn
                    ),
                    ref,
                )
            self._sync("subscribe", node, ref=ref, guard=True, disconnect=disconnect)
            if disconnect:
                self._references.pop(ref)
                self._guards.pop(ref)
            else:
                self._references[ref] = fn
                self._guards[ref] = target
            return
        key = (class_level or target, id(fn))
        ref = self._subscriptions.get(key)
        if ref is None or self._receivers.get(ref) is not fn:
            ref = uuid4().hex
            self._receivers[ref] = fn
            self._subscriptions[key] = ref
        self._sync(
            "subscribe",
            node,
            ref=ref,
            guard=False,
            class_level=class_level,
            disconnect=disconnect,
            options=options,
        )

    def register(self, fn: Any, *, rollback: bool) -> None:
        ref = uuid4().hex
        self._references[ref] = fn
        try:
            self._sync(
                "register",
                ref=ref,
                rollback=rollback,
                callable=callable(fn),
                asynchronous=iscoroutinefunction(fn)
                or iscoroutinefunction(getattr(fn, "__call__", None)),
            )
        except BaseException:
            self._references.pop(ref, None)
            raise

    def _received(self, request: Frame, reply: Frame) -> None:
        if reply.get("cancelled") and "seq" not in reply:
            raise asyncio.CancelledError
        if reply["seq"] != request["seq"]:
            raise SessionUnavailable("配置回执顺序不符")
        for ref in reply.get("released", ()):
            value = self._references.pop(ref, None)
            if asyncio.iscoroutine(value):
                value.close()

    def _dispatch(self, item: Frame) -> Any:
        ref = item["ref"]
        if item.get("input"):
            return pack(self._references[ref])
        if item.get("await"):
            return self._references.pop(ref)
        if "node" not in item:
            return self._references.pop(ref)()
        sender = self.nodes.get(item["node"])
        if sender is None and "initial" in item:
            parent = self.nodes[item["parent"]]
            handle = self._handle(parent)
            state = item["initial"]
            cls: type[ConfigEntry] = self.types[handle.lease][item["entry_type"]]
            sender = cls.build(uid=state["uid"], parent=parent)
            self._merge(sender, state, handle.lease)
        if sender is None:
            raise SessionUnavailable("现场信号的配置节点已失效")
        if "remove" in item:
            return self._references[ref](
                sender, UUID(item["remove"]), self.nodes[item["member"]]
            )
        receiver = self._receivers.get(ref)
        if receiver is None:
            return None
        return receiver(sender, self._event(sender, item))

    async def _respond(
        self, caller: _Caller, reply: Frame, cancelled: asyncio.CancelledError | None
    ) -> tuple[Frame, asyncio.CancelledError | None]:
        # 在发起调用的 Task 上执行现场代码。是否等待返回的协程由宿主原生派发器决定。
        while "signal" in reply:
            previous, caller.in_callback = caller.in_callback, reply["working"]
            caller.tx = reply["tx"]
            response: Frame = {"step": reply["seq"]}
            item = reply["signal"]
            try:
                for view in reply.get("views", ()):
                    self._refresh(view, working=True)
                # 取消可能与已发出的信号交错。普通调用传播取消，宿主要求的事务收尾仍须执行。
                if cancelled is not None and not item.get("resource"):
                    raise cancelled
                result = self._dispatch(item)
                if item.get("input"):
                    response["value"] = result
                elif isawaitable(result):
                    if item.get("invoke"):
                        ref = uuid4().hex
                        self._references[ref] = result
                        response["awaitable"] = ref
                    else:
                        await result
            except asyncio.CancelledError:
                # 单个现场函数的取消由调用它的原生派发器处理，不能跳过后续回调。
                response["cancelled"] = True
            except Exception as exc:
                response["error"] = pack_error(exc)
            finally:
                caller.in_callback = previous
            request = self._request(caller=caller, node=None, data=response)
            reply, stop = await self._exchange("resume", request)
            self._received(request, reply)
            cancelled = cancelled or stop
        return reply, cancelled

    async def _incoming(self, message: Frame) -> None:
        caller = self._caller()
        caller.key = message["owner"]
        caller.leases = message["leases"]
        token = transaction_bridge.set(self)
        accounts = self.account_leases.set(tuple(message["leases"]))
        try:
            await self._respond(caller, message, None)
        finally:
            self.account_leases.reset(accounts)
            transaction_bridge.reset(token)

    async def _call(
        self, method: str, node: ConfigNode | None = None, **data: Any
    ) -> Any:
        caller = self._caller()
        request = self._request(caller=caller, node=node, data=data)
        reply, cancelled = await self._exchange(method, request)
        self._received(request, reply)
        reply, cancelled = await self._respond(caller, reply, cancelled)
        value = self._accept(caller=caller, reply=reply)
        if method == "unlock":
            self._forget_ticket(data["ticket"])
        elif method == "lock" and value is not None:
            if cancelled is not None:
                # 锁已签发，调用方却拿不到票据，必须在传播取消前原路归还。
                await self._call("unlock", node, ticket=value)
            elif data["exclusive"]:
                self._exclusive[value] = request["lease"]
                self.tickets.set((*self.tickets.get(), value))
        if cancelled is not None:
            if method == "begin" and caller.tx != request["tx"]:
                await self._call("end", commit=False)
            raise cancelled
        return value

    def in_transaction(self) -> bool:
        caller = self.callers.get(execution_owner())
        return caller is not None and (caller.tx is not None or caller.in_callback)

    async def service(self, name: str, args: Frame) -> Any:
        return await self._call("service", method_name=name, args=args)

    def _sync(self, method: str, node: ConfigNode | None = None, **data: Any) -> Any:
        caller = self._caller()
        request = self._request(caller=caller, node=node, data=data)
        reply = self.bridge.call_sync("cfg." + method, request)
        self._received(request, reply)
        while "signal" in reply:
            response: Frame = {"step": reply["seq"]}
            caller.tx = reply["tx"]
            try:
                result = self._dispatch(reply["signal"])
                if isawaitable(result):
                    if asyncio.iscoroutine(result):
                        result.close()
                    raise TypeError("同步事务资源回调不能返回 awaitable")
            except asyncio.CancelledError:
                response["cancelled"] = True
            except Exception as exc:
                response["error"] = pack_error(exc)
            request = self._request(caller=caller, node=None, data=response)
            reply = self.bridge.call_sync("cfg.resume", request)
            self._received(request, reply)
        return self._accept(caller=caller, reply=reply)

    def _bind_collection(self, node: ConfigCollection) -> None:
        def wire(value: Any) -> Any:
            if isinstance(value, type):
                return ["type", type_key(value)]
            return pack(value)

        def bind(name: str):
            @wraps(getattr(node, name))
            def forward(*args: Any, **kwargs: Any) -> Any:
                return unpack(
                    self._sync(
                        "collection",
                        node,
                        method_name=name,
                        args=[wire(arg) for arg in args],
                        kwargs={key: wire(value) for key, value in kwargs.items()},
                    )
                )

            return forward

        for name in COLLECTION_METHODS:
            object.__setattr__(node, name, bind(name))

    async def commit(self, node: ConfigNode) -> None:
        await self._call("commit", node)

    def query(
        self, node: ConfigNode, operation: str, key: UUID | str | None = None
    ) -> Any:
        result = self._sync("read", node, query=operation, key=pack(key))
        if operation == "data":
            return {UUID(uid): self.nodes[handle] for uid, handle in result.items()}
        if operation == "order":
            return unpack(result, CollectionOrderItem, trusted=True)
        if operation == "items":
            return [(UUID(uid), self.nodes[handle]) for uid, handle in result]
        if operation == "types":
            registry = self.types[self._handle(node).lease]
            return {name: registry[identity] for name, identity in result.items()}
        if operation in ("item", "get"):
            return self.nodes[result] if result is not None else None
        return result

    def read(self, node: ConfigEntry, group: str, field: str) -> Any:
        handle = self._handle(node)
        if field in handle.fields.get(group, ()):
            raw = self._sync("read", node, field=[group, field])
            spec = type(node.__dict__[group]).model_fields[field]
            value = unpack(raw, spec.annotation, trusted=True)
        elif (method := type(node)._cfg_virtual_specs.get((group, field))) is not None:
            # 设备期望等非受管现场对象。
            return getattr(node, method)()
        else:
            value = node.__dict__[group].__dict__.get(field)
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

    def write(self, node: ConfigEntry, group: str, field: str, value: object) -> None:
        ref = None
        if self._handle(node).workspace is None and isinstance(
            value, (dict, list, set, tuple, BaseModel)
        ):
            ref = uuid4().hex
            self._references[ref] = value
        try:
            self._sync(
                "write",
                node,
                field=[group, field],
                value=pack(value) if ref is None else None,
                ref=ref,
            )
        except BaseException:
            if ref is not None:
                self._references.pop(ref, None)
            raise

    def trigger(
        self,
        node: ConfigEntry,
        group: str,
        field: str,
        value: bool | None,
        *,
        direct: bool,
    ) -> UUID | None:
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
        handle = self._handle(node)
        validation = getattr(other, "_remote_validation", None)
        # 同类冷态对象可用于另一账号，但宿主私有的校验上下文只属于原节点。
        if validation is not None and validation.node != handle.key:
            validation = None
        visible = {group: set(names) for group, names in handle.fields.items()}
        result = await self._call(
            "update",
            node,
            entry_type=type_key(type(other)),
            ref=validation.ref if validation else None,
            **_arguments(args, kwargs),
            **(
                encode_update(
                    other, visible, baseline=validation.fields if validation else None
                )
                if type(node) is type(other)
                else {}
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

    async def try_lock_x(self, node: ConfigNode, *, cascade: bool) -> LockTicket | None:
        ref = await self._call(
            "lock", node, exclusive=True, cascade=cascade, try_only=True
        )
        if ref is None:
            return None
        return LockTicket(mode="x", token=UUID(ref), issuer=node.uid, cascade=cascade)

    async def unlock(self, node: ConfigNode, ticket: LockTicket) -> None:
        await self._call("unlock", node, ticket=str(ticket.token))

    async def begin(self, *, new_boundary: bool) -> None:
        await self._call("begin", sync=False, new_boundary=new_boundary)

    def begin_sync(self, *, new_boundary: bool) -> None:
        self._sync(
            "begin",
            sync=True,
            new_boundary=new_boundary,
            thread=not isinstance(execution_owner(), asyncio.Task),
        )

    async def end(self, *, commit: bool) -> None:
        await self._call("end", commit=commit)

    def end_sync(self, *, commit: bool) -> None:
        self._sync("end", commit=commit)

    async def flush(self) -> None:
        await self._call("flush")
