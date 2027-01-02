"""执行器的受管配置视图。配置方法在原调用点等待宿主结果。"""

from __future__ import annotations

import asyncio
import threading
import weakref
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import Enum
from functools import partial, wraps
from inspect import isawaitable, iscoroutinefunction, isfunction, signature
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, cast, get_type_hints
from uuid import UUID, uuid4

from pydantic import BaseModel, SerializationInfo

from app.config import ConfigCollection, ConfigEntry, ConfigGroup
from app.config.core.collection import CollectionOrderItem
from app.config.core.manager import ExecutionOwner, execution_owner
from app.config.core.node import (
    ConfigNode,
    LockTicket,
    NodeState,
    signal_store,
)
from app.config.core.remote import current_bridge, transaction_bridge
from app.config.errors import DeletedNodeError
from app.config.fields import is_reactive_model_field
from app.config.signals import (
    CollectionChangeEvent,
    ConfigEvent,
)
from app.core.background_tasks import wait_until_settled
from app.execution_session.errors import SessionUnavailable, UnsentConfigRequest
from app.execution_session.protocol import Frame

from .config_methods import COLLECTION_METHODS
from .config_wire import (
    assembled_model,
    declared_entry,
    encode_update,
    pack,
    pack_error,
    pack_event,
    register_entry,
    restore_update,
    type_key,
    unpack,
    unpack_error,
    unpack_event,
)

if TYPE_CHECKING:
    from .clients import Bridge


@dataclass(frozen=True)
class _Validation:
    lease: str
    node: str
    ref: str
    fields: Frame

    def __deepcopy__(self, memo: dict) -> _Validation:
        return self


class _ThreadLifetime:
    """只由线程局部存储持有，线程退出即释放，即使线程池还持有 Thread 对象。"""


@dataclass
class _Caller:
    key: str = field(default_factory=lambda: uuid4().hex)
    seq: int = 0
    tx: str | None = None
    working: bool = False
    owns_execution: bool = False
    collected: dict[str, UUID] | None = None
    leases: list[str] | None = None

    def receive(self, reply: Frame) -> None:
        self.tx = reply["tx"]
        self.working = reply["working"]
        self.owns_execution = reply["owns_execution"]
        if self.collected is not None and "collected" in reply:
            self.collected.update(unpack(reply["collected"]))


@dataclass
class _Handle:
    node: weakref.ReferenceType[ConfigNode]
    lease: str
    key: str
    workspace: str | None = None


def _method_result(method: Callable, raw: Any) -> Any:
    # 原生 commit / update 没有返回值。专项覆写可声明需要还原的枚举或模型。
    if raw is None:
        return None
    return unpack(raw, get_type_hints(method).get("return"), trusted=True)


def _arguments(args: tuple, kwargs: dict) -> Frame:
    return {
        "args": [pack(arg) for arg in args],
        "kwargs": {k: pack(v) for k, v in kwargs.items()},
    }


def _shell[T: ConfigEntry](cls: type[T], parent: ConfigNode | None = None) -> T:
    """只装配分组和父链。挂载已校验的宿主对象时，不应再次运行专项输入校验。"""
    members = {}
    for name in cls._cfg_group_fields:
        group_cls = cast(type[ConfigGroup], cls.model_fields[name].annotation)
        group = assembled_model(group_cls, {}, set())
        ConfigGroup.model_post_init(group, None)
        members[name] = group
    for name in cls._cfg_collection_fields:
        members[name] = cls.model_fields[name].get_default(call_default_factory=True)
    entry = assembled_model(cls, members, set())
    # 只让框架初始化运行时属性和父链。专项的 model_post_init 已在宿主执行。
    ConfigEntry.model_post_init(entry, None)
    if parent is not None:
        entry._parent_ref = weakref.ref(parent)
    return entry


class ConfigClient:
    def __init__(self, bridge: Bridge):
        self.bridge = bridge
        self.epoch = ""
        self._read_batch = object()
        self.roots: dict[str, ConfigNode] = {}
        self.handles: dict[int, _Handle] = {}
        self._retired: dict[str, set[str]] = {}
        self.types: dict[str, dict[str, type]] = {}
        # 原生 live 与工作副本可同时引用不同成员。身份跟随宿主句柄，随租约一并归还。
        self.nodes: dict[str, ConfigNode] = {}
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
        self._callers: weakref.WeakKeyDictionary[ExecutionOwner, _Caller] = (
            weakref.WeakKeyDictionary()
        )
        self._thread = threading.local()
        self.tickets: ContextVar[tuple[str, ...]] = ContextVar(
            "remote_locks", default=()
        )
        # Task 继承持锁上下文，但归还和租约撤销对所有副本立即生效。
        self._exclusive: dict[str, str] = {}
        self.account_leases: ContextVar[tuple[str, ...]] = ContextVar(
            "remote_accounts", default=()
        )
        self.accounts: set[str] = set()

    @staticmethod
    def current() -> ConfigClient | None:
        current = current_bridge()
        return current if isinstance(current, ConfigClient) else None

    def __deepcopy__(self, memo: dict[int, Any]) -> ConfigClient:
        # 远端配置客户端属于进程级连接代理，深拷贝冷态校验对象时保留原绑定引用。
        return self

    def _known_types(self, node: ConfigNode) -> list[type]:
        known: list[type] = [type(node)]
        if isinstance(node, ConfigCollection):
            known.extend(node._entry_types.values())
            for registry in self.types.values():
                known.extend(registry.values())
            return known
        if (handle := self.handles.get(id(node))) is not None:
            known.extend(self.types.get(handle.lease, {}).values())
        elif isinstance(
            validation := node.__dict__.get("_remote_validation"), _Validation
        ):
            known.extend(self.types.get(validation.lease, {}).values())
        return known

    def mount[T: ConfigEntry](
        self,
        cls: type[T],
        view: Frame,
        *,
        parent: ConfigCollection | None = None,
        account: bool = False,
    ) -> T:
        """只装配句柄和父链，读取任何字段都向宿主请求。"""
        entry = _shell(cls, parent)
        self.bind(entry, view, account=account)
        if parent is not None:
            if parent._remote is self:
                register_entry(cls, self.types[self._handle(parent).lease])
            else:
                # 只为现场父链保留引用。受管集合的成员、顺序和可见性均由宿主提供。
                if entry.uid not in parent.data:
                    parent.order.append(
                        CollectionOrderItem(uid=entry.uid, type=cls.__name__)
                    )
                parent.data[entry.uid] = entry
        return entry

    def bind(
        self,
        root: ConfigNode,
        view: Frame,
        *,
        account: bool = False,
        entry_type: type[ConfigEntry] | None = None,
    ) -> None:
        self.epoch = view["epoch"]
        key = view["lease"]
        if account:
            self.accounts.add(key)
            self.account_leases.set((*self.account_leases.get(), key))
        self.roots[key] = root
        if ticket := view.get("ticket"):
            self._remember_ticket(ticket, key)
        try:
            self._bind_node(root, view["tree"], key)
            if entry_type is not None and entry_type.__name__ in view["tree"]["types"]:
                register_entry(entry_type, self.types[key])
        except Exception:
            self.release(key)
            raise

    def release(self, key: str, *, revoked: bool = False) -> None:
        self._expire_batch()
        root = self.roots.pop(key, None)
        if root is not None and isinstance(parent := root.parent, ConfigCollection):
            uid = root.uid
            if parent._remote is None and parent.data.get(uid) is root:
                del parent.data[uid]
                parent.order[:] = [item for item in parent.order if item.uid != uid]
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

    def _bind_node(self, node: ConfigNode, view: Frame, key: str) -> None:
        self._bind_methods(node)
        if isinstance(node, ConfigEntry):
            self._bind_updates(node)
        elif isinstance(node, ConfigCollection):
            self._bind_collection(node)
        node._activation_state = NodeState.ACTIVE
        node._uid = UUID(view["uid"])
        node._remote = self
        self.nodes[view["node"]] = node
        self.types.setdefault(key, {})[type_key(type(node))] = type(node)
        self.handles[id(node)] = _Handle(
            node=weakref.ref(node),
            lease=key,
            key=view["node"],
        )
        if isinstance(node, ConfigEntry):
            for name, state in view["collections"].items():
                self._bind_node(node.__dict__[name], state, key)
        elif isinstance(node, ConfigCollection):
            for name, cls in node._entry_types.items():
                if name in view["types"]:
                    register_entry(cls, self.types[key])

    def _member(self, state: Frame) -> ConfigNode:
        if (existing := self.nodes.get(state["node"])) is not None:
            return existing
        parent = self.nodes[state["parent"]]
        lease = self._handle(parent).lease
        cls = declared_entry(state["entry_type"], self.roots[lease], self.types[lease])
        member: ConfigEntry = _shell(cls, parent)
        self._bind_node(member, state, lease)
        return member

    def _handle(self, node: ConfigNode) -> _Handle:
        handle = self.handles.get(id(node))
        if handle is not None:
            return handle
        validation = node.__dict__.get("_remote_validation")
        if isinstance(validation, _Validation) and validation.lease in self.roots:
            return _Handle(weakref.ref(node), validation.lease, validation.ref)
        if node._deleted:
            raise DeletedNodeError(node.uid)
        raise SessionUnavailable("配置租约已结束")

    def _validation(self, node: ConfigEntry) -> _Validation | None:
        validation = node.__dict__.get("_remote_validation")
        if isinstance(validation, _Validation):
            self._handle(node)  # 归还租约后，旧校验结果不能继续使用。
            return validation
        return None

    def registration(
        self, node: ConfigNode, operation: str, value: str | None = None
    ) -> None:
        self._sync("registration", node, operation=operation, value=value)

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
        self._bind_methods(shell)
        self._workspaces[identity] = shell
        self.handles[id(shell)] = replace(
            handle, node=weakref.ref(shell), workspace=workspace
        )
        weakref.finalize(shell, self.handles.pop, id(shell), None)
        return shell

    def _bind_methods(self, node: ConfigNode) -> None:
        # 在公开入口转发，不能等专项的 commit 覆写执行到 super() 再转发一次。
        @wraps(node.commit)
        async def commit(*args: Any, **kwargs: Any) -> Any:
            result = await self._call("commit", node, **_arguments(args, kwargs))
            return _method_result(type(node).commit, result)

        object.__setattr__(node, "commit", commit)

        def bind(model: ConfigNode | ConfigGroup, name: str | None) -> None:
            base = ConfigGroup if isinstance(model, ConfigGroup) else ConfigNode
            export = partial(self.dump, node, name)
            if type(model).model_dump is not base.model_dump:
                object.__setattr__(model, "model_dump", partial(export, False))
            if type(model).model_dump_json is not base.model_dump_json:
                object.__setattr__(model, "model_dump_json", partial(export, True))

        bind(node, None)
        if isinstance(node, ConfigEntry):
            for name in type(node)._cfg_group_fields:
                bind(node.__dict__[name], name)

    def dump_nested(
        self, node: ConfigNode, info: SerializationInfo, group: str | None = None
    ) -> dict[str, Any]:
        # Pydantic 嵌套模型和 TypeAdapter 直接进序列化器，跳过实例的 model_dump。
        return self.dump(
            node,
            group,
            False,
            mode=info.mode,
            context=info.context,
            include=info.include,
            exclude=info.exclude,
            by_alias=info.by_alias,
            exclude_unset=info.exclude_unset,
            exclude_defaults=info.exclude_defaults,
            exclude_none=info.exclude_none,
            round_trip=info.round_trip,
            serialize_as_any=info.serialize_as_any,
        )

    def dump(
        self, node: ConfigNode, group: str | None, as_json: bool, /, **options: Any
    ) -> Any:
        extra: Frame = {}
        if isinstance(node, ConfigEntry) and (validation := self._validation(node)):
            extra = encode_update(node, baseline=validation.fields)
            extra["ref"] = validation.ref
        result = self._sync(
            "read",
            node,
            query="dump",
            group=group,
            as_json=as_json,
            options=pack(options),
            **extra,
        )
        return unpack(
            result, type(node), trusted=True, extra_types=self._known_types(node)
        )

    def _caller(self) -> _Caller:
        owner = execution_owner()
        if (caller := self._callers.get(owner)) is not None:
            return caller

        caller = self._callers[owner] = _Caller()
        client = weakref.ref(self)

        def close(_: object = None) -> None:
            if (current := client()) is not None:
                current._callers.pop(owner, None)
                current.bridge.close_owner(current.epoch, caller.key)

        if isinstance(owner, asyncio.Task):
            owner.add_done_callback(close)
        else:
            self._thread.lifetime = _ThreadLifetime()
            weakref.finalize(self._thread.lifetime, close).atexit = False
        return caller

    def _remember_ticket(self, ref: str, lease: str) -> None:
        self._exclusive[ref] = lease
        self.tickets.set((*self.tickets.get(), ref))

    def _forget_ticket(self, ref: str) -> None:
        if self._exclusive.pop(ref, None) is not None:
            self.tickets.set(tuple(key for key in self.tickets.get() if key != ref))

    def _scope(self) -> list[str]:
        return [
            key
            for key in self.roots
            if key not in self.accounts or key in self.account_leases.get()
        ]

    @contextmanager
    def _request(
        self, caller: _Caller, node: ConfigNode | None, data: Frame
    ) -> Iterator[Frame]:
        leases = caller.leases if caller.leases is not None else self._scope()
        if node is not None:
            handle = self._handle(node)
            if handle.lease not in leases:
                # 普通线程没有继承账号上下文。仅传入对象本身的有效租约，
                # 不扩展集合枚举范围，不继承写票。写权限由宿主的原生锁判断。
                if caller.leases is not None or self.account_leases.get():
                    raise SessionUnavailable("配置不在本次授权范围内")
                leases.append(handle.lease)
            data.update(lease=handle.lease, node=handle.key, workspace=handle.workspace)
        tickets = tuple(
            ref for ref in self.tickets.get() if self._exclusive.get(ref) in leases
        )
        if tickets != self.tickets.get():
            self.tickets.set(tickets)
        caller.seq += 1
        try:
            yield {
                "epoch": self.epoch,
                "owner": caller.key,
                "seq": caller.seq,
                "tx": caller.tx,
                "leases": leases,
                "locks": list(tickets),
                **data,
            }
        except UnsentConfigRequest as exc:
            # 只有本地打包失败能确定宿主未收件。断连或回执不明时绝不复用序号。
            caller.seq -= 1
            raise exc.error from None

    def _accept(self, caller: _Caller, reply: Frame) -> Any:
        caller.receive(reply)
        for key in reply.get("revoked", ()):
            self.release(key, revoked=True)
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

    async def send(
        self, node: ConfigNode, event: ConfigEvent, *, anonymous: bool
    ) -> None:
        member = None
        if isinstance(event, CollectionChangeEvent) and event.entry is not None:
            member = {"node": self._handle(event.entry).key}
        await self._call(
            "send", node, event=pack_event(event, member=member), anonymous=anonymous
        )

    def subscribe_class(self, cls: type[ConfigNode], fn: Any, **options: Any) -> bool:
        return self._receiver(cls, fn, **options)

    def subscribe(
        self,
        node: ConfigNode,
        fn: Any,
        *,
        disconnect: bool,
        guard: bool = False,
        **options: Any,
    ) -> None:
        if guard:
            target = self._handle(node).key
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
        self._receiver(node, fn, disconnect=disconnect, **options)

    def _receiver(
        self,
        target: ConfigNode | type[ConfigNode],
        fn: Any,
        *,
        disconnect: bool,
        **options: Any,
    ) -> bool:
        if not disconnect:
            signal_store(fn)
        if isinstance(target, type):
            node, class_level = None, type_key(target)
            key = (class_level, id(fn))
        else:
            node, class_level = target, None
            key = (self._handle(target).key, id(fn))
        ref = self._subscriptions.get(key)
        if ref is None or self._receivers.get(ref) is not fn:
            ref = uuid4().hex
            self._receivers[ref] = fn
            self._subscriptions[key] = ref
        return self._sync(
            "subscribe",
            node,
            ref=ref,
            guard=False,
            class_level=class_level,
            declaration=f"{fn.__module__}.{fn.__qualname__}"
            if isfunction(fn)
            else None,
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

    def _received(self, method: str, request: Frame, reply: Frame) -> None:
        if reply.get("cancelled") and "seq" not in reply:
            raise asyncio.CancelledError
        if reply["seq"] != request["seq"]:
            raise SessionUnavailable("配置回执顺序不符")
        if method != "read":
            # 写入、边界变化和信号续传都可能使尚未消费的成员句柄失效。
            self._expire_batch()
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
        for state in item["path"]:
            self._member(state)
        sender = self.nodes.get(item["node"])
        if sender is None:
            raise SessionUnavailable("现场信号的配置节点已失效")
        if "remove" in item:
            return self._references[ref](
                sender, UUID(item["remove"]), self._member(item["member"])
            )
        receiver = self._receivers.get(ref)
        if receiver is None:
            return None
        lease = self._handle(sender).lease
        event = unpack_event(
            sender,
            item,
            root=self.roots[lease],
            registry=self.types[lease],
            member=self._member,
            trusted=True,
        )
        return receiver(None if item.get("anonymous") else sender, event)

    async def _respond(
        self, caller: _Caller, reply: Frame, cancelled: asyncio.CancelledError | None
    ) -> tuple[Frame, asyncio.CancelledError | None]:
        # 在发起调用的 Task 上执行现场代码。是否等待返回的协程由宿主原生派发器决定。
        while "signal" in reply:
            caller.receive(reply)
            response: Frame = {"step": reply["seq"]}
            item = reply["signal"]
            try:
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
            with self._request(caller=caller, node=None, data=response) as request:
                reply, stop = await self._exchange("resume", request)
            self._received("resume", request, reply)
            cancelled = cancelled or stop
        return reply, cancelled

    async def _incoming(self, message: Frame) -> None:
        self._expire_batch()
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
        self,
        method: str,
        node: ConfigNode | None = None,
        *,
        argument: ConfigEntry | None = None,
        written: set[Path] | None = None,
        **data: Any,
    ) -> Any:
        caller = self._caller()
        with self._request(caller=caller, node=node, data=data) as request:
            reply, cancelled = await self._exchange(method, request)
        self._received(method, request, reply)
        reply, cancelled = await self._respond(caller, reply, cancelled)
        if argument is not None and "argument" in reply:
            restore_update(argument, reply["argument"], allowed=None)
        # 批量保存失败时，已成功写入的文件也属于本次回执。
        if written is not None:
            written.update(map(Path, reply.get("written", ())))
        value = self._accept(caller=caller, reply=reply)
        if method == "unlock":
            self._forget_ticket(data["ticket"])
        elif method == "lock" and value is not None:
            if cancelled is not None:
                # 锁已签发，调用方却拿不到票据，必须在传播取消前原路归还。
                await self._call("unlock", node, ticket=value)
            elif data["exclusive"]:
                self._remember_ticket(value, request["lease"])
        if cancelled is not None:
            if method == "begin" and caller.tx != request["tx"]:
                await self._call("end", commit=False)
            raise cancelled
        return value

    def holds_execution_gate(self) -> bool:
        """停止检查可能写入配置。使用宿主最近确认的入口状态，覆盖事务外的持有者。"""
        return any(caller.owns_execution for caller in list(self._callers.values()))

    def in_transaction(self) -> bool:
        caller = self._callers.get(execution_owner())
        return caller is not None and caller.working

    def owns_execution(self) -> bool:
        caller = self._callers.get(execution_owner())
        return caller is not None and caller.owns_execution

    async def service(self, name: str, args: Frame) -> Any:
        return await self._call("service", method_name=name, args=args)

    def service_sync(self, name: str, args: Frame) -> Any:
        return self._sync("service", method_name=name, args=args)

    def _sync(self, method: str, node: ConfigNode | None = None, **data: Any) -> Any:
        caller = self._caller()
        with self._request(caller=caller, node=node, data=data) as request:
            reply = self.bridge.call_sync("cfg." + method, request)
        self._received(method, request, reply)
        while "signal" in reply:
            response: Frame = {"step": reply["seq"]}
            caller.receive(reply)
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
            with self._request(caller=caller, node=None, data=response) as request:
                reply = self.bridge.call_sync("cfg.resume", request)
            self._received("resume", request, reply)
        return self._accept(caller=caller, reply=reply)

    def _bind_collection(self, node: ConfigCollection) -> None:
        def bind(name: str):
            def wire(value: Any) -> Any:
                if isinstance(value, type):
                    return ["type", type_key(value)]
                if (
                    name == "set_order"
                    and isinstance(value, Sequence)
                    and type(value) not in (list, tuple)
                ):
                    value = list(value)
                return pack(value)

            @wraps(getattr(node, name))
            def forward(*args: Any, **kwargs: Any) -> Any:
                payload = kwargs.get("payload") if name == "replace_type" else None
                with self._input_ref(payload) as ref:
                    return unpack(
                        self._sync(
                            "collection",
                            node,
                            method_name=name,
                            args=[wire(arg) for arg in args],
                            kwargs={key: wire(value) for key, value in kwargs.items()},
                            ref=ref,
                        )
                    )

            return forward

        for name in COLLECTION_METHODS:
            object.__setattr__(node, name, bind(name))

    def query(
        self, node: ConfigNode, operation: str, key: UUID | str | None = None
    ) -> Any:
        if operation == "items":
            return self._items(node)
        result = self._sync("read", node, query=operation, key=pack(key))
        if operation == "file":
            return Path(result) if result is not None else None
        if operation == "data":
            return {UUID(uid): self._member(state) for uid, state in result.items()}
        if operation == "order":
            return unpack(result, CollectionOrderItem, trusted=True)
        if operation == "types":
            key = self._handle(node).lease
            registry = self.types[key]
            return {
                name: declared_entry(identity, self.roots[key], registry)
                for name, identity in result.items()
                if node is not self.roots[key] or identity in registry
            }
        if operation in ("item", "get"):
            return self._member(result) if result is not None else None
        return result

    def _items(self, node: ConfigNode) -> Iterator[tuple[UUID, ConfigNode]]:
        # 同一次连续读取共用宿主的回执。让出执行权或穿插写入后，逐项向宿主续读，
        # 以免每次回调都重传整段尚未消费的成员。
        batch = self._read_batch
        try:
            asyncio.get_running_loop().call_soon(self._expire_batch)
        except RuntimeError:
            continuous = False
        else:
            continuous = True
        for key, state in self._sync("read", node, query="items"):
            uid = UUID(key)
            if batch is self._read_batch:
                yield uid, self._member(state)
                if not continuous:
                    # 普通线程两次 next 之间可能阻塞等待其他执行者。
                    batch = None
            elif (member := self.query(node, "get", uid)) is not None:
                yield uid, member

    def _expire_batch(self) -> None:
        self._read_batch = object()

    def group_reference(self, node: ConfigEntry, group: str) -> Frame:
        handle = self._handle(node)
        return {
            "lease": handle.lease,
            "node": handle.key,
            "workspace": handle.workspace,
            "group": group,
        }

    def group_equals(self, node: ConfigEntry, group: str, other: ConfigGroup) -> bool:
        return self._sync("read", node, query="equals", group=group, other=pack(other))

    def visibility(self, node: ConfigEntry, group: str, field: str | None) -> str:
        return self._sync("read", node, query="visibility", field=[group, field])

    def read(self, node: ConfigEntry, group: str, field: str) -> Any:
        validation = self._validation(node)
        group_obj = node.__dict__[group]
        values = group_obj.__dict__
        spec = type(group_obj).model_fields[field]
        reactive = is_reactive_model_field(spec)
        if validation and not reactive and field in values:
            cached = values[field]
            if isinstance(cached, datetime):
                try:
                    return cached.astimezone(group_obj._read_zone(field))
                except OverflowError as exc:
                    raise ValueError("日期时间转为读取时区后超出范围") from exc
            return cached
        raw = self._sync("read", node, field=[group, field])
        extra = self._known_types(node)
        if isinstance(spec.default, (Enum, BaseModel)):
            extra.append(type(spec.default))
        value = unpack(raw, spec.annotation, trusted=True, extra_types=extra)
        # 校验输入按需补齐。保留存储态值供后续显式选中，不缓存虚拟/触发器字段，不因读取而标记为待更新。
        if validation and not reactive:
            values[field] = (
                ConfigGroup._utc_storage(value)
                if isinstance(value, datetime)
                else value
            )
        return value

    @contextmanager
    def _input_ref(self, value: object) -> Iterator[str | None]:
        """可变实参保留到宿主读完或放弃暂存，入队前失败则就地归还。"""
        if not isinstance(value, (dict, list, set, tuple, BaseModel)):
            yield None
            return
        ref = uuid4().hex
        self._references[ref] = value
        try:
            yield ref
        except BaseException:
            self._references.pop(ref, None)
            raise

    def write(self, node: ConfigEntry, group: str, field: str, value: object) -> None:
        if validation := self._validation(node):
            source = cast(ConfigEntry, self.nodes[validation.node])
            self._validated(
                source,
                node,
                field=[group, field],
                value=pack(value),
                ref=validation.ref,
                entry_type=type_key(type(node)),
                **encode_update(node, baseline=validation.fields),
            )
            return
        with self._input_ref(
            value if self._handle(node).workspace is None else None
        ) as ref:
            self._sync(
                "write",
                node,
                field=[group, field],
                value=pack(value) if ref is None else None,
                ref=ref,
            )

    @contextmanager
    def collect_trigger_tasks(self, entry: ConfigEntry) -> Iterator[dict[str, UUID]]:
        caller = self._caller()
        self._sync("begin", entry, collect=True)
        previous, caller.collected = caller.collected, {}
        try:
            yield caller.collected
        finally:
            caller.collected = previous
            self.end_sync(commit=True)

    def trigger_target(self, uid: UUID) -> ConfigEntry:
        result = self._sync("trigger_target", uid=str(uid))
        for state in result["path"]:
            self._member(state)
        return cast(ConfigEntry, self.nodes[result["node"]])

    def trigger_cancelling(self, uid: UUID) -> bool:
        return self._sync("trigger_status", uid=str(uid))

    def active_trigger_count(self) -> int:
        return self._sync("trigger_status", uid=None)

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
        return self._validated(node, input=pack(data), **_arguments(args, kwargs))

    def _validated(
        self, node: ConfigEntry, other: ConfigEntry | None = None, **data: Any
    ) -> ConfigEntry:
        handle = self._handle(node)
        retired = self._retired.setdefault(handle.lease, set())
        released = list(retired)
        result = self._sync("validate_update", node, released=released, **data)
        retired.difference_update(released)
        validation = _Validation(
            handle.lease, handle.key, result["ref"], result["fields"]
        )
        # 副本共享只读校验结果。最后一个副本释放后，随下一次校验归还引用。
        weakref.finalize(validation, retired.add, validation.ref)
        if other is None:
            other = _shell(type(node))
            other._uid = UUID(result["uid"])
            other._remote = self
        restore_update(other, result, allowed=None)
        object.__setattr__(other, "_remote_validation", validation)
        return other

    async def _update(
        self, node: ConfigEntry, other: ConfigEntry, /, *args: Any, **kwargs: Any
    ) -> Any:
        handle = self._handle(node)
        validation = self._validation(other)
        # 跨账号只复用显式给出的值，宿主的校验上下文只属于原节点。
        if validation and (
            validation.node != handle.key or validation.lease != handle.lease
        ):
            validation = None
        result = await self._call(
            "update",
            node,
            argument=other,
            entry_type=type_key(type(other)),
            ref=validation.ref if validation else None,
            **_arguments(args, kwargs),
            **(
                encode_update(other, baseline=validation.fields if validation else None)
                if type(node) is type(other)
                else {}
            ),
        )
        return _method_result(type(node).update, result)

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

    @asynccontextmanager
    async def execution_gate(self, *, wait: bool) -> AsyncIterator[None]:
        await self._call("begin", gate=True, wait=wait)
        try:
            yield
        finally:
            await self.end(commit=True)

    async def begin(self, *, new_boundary: bool) -> None:
        await self._call("begin", sync=False, new_boundary=new_boundary)

    def begin_sync(self, *, new_boundary: bool) -> None:
        self._sync("begin", sync=True, new_boundary=new_boundary)

    async def end(self, *, commit: bool) -> None:
        await self._call("end", commit=commit)

    def end_sync(self, *, commit: bool) -> None:
        self._sync("end", commit=commit)

    def iter_persist_roots(self) -> Iterator[ConfigNode]:
        for key in self._sync("persist_roots"):
            yield self.roots[key]

    async def export(self, target: Path) -> None:
        await self._call("export", target=str(target))

    async def flush(self, *, written: set[Path] | None) -> None:
        await self._call("flush", report=written is not None, written=written)
