"""一条执行器连接的配置服务。原配置、票据、工作区和保存都留在宿主。"""

from __future__ import annotations

import asyncio
import json
import weakref
from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from inspect import BoundArguments, Parameter, signature
from typing import Any, get_type_hints
from uuid import UUID, uuid4

from app.config import ConfigCollection, ConfigEntry, config_manager
from app.config.core.collection import CollectionOrderItem
from app.config.core.manager import _x_tokens
from app.config.core.node import ConfigNode, LockTicket
from app.config.core.remote import (
    CommitReceipt,
    DeferredInput,
    RemoteInvocation,
    commit_receipt,
    transaction_bridge,
)
from app.config.fields import is_trigger_model_field
from app.config.signals import ConfigEvent
from app.execution_session.errors import SessionUnavailable
from app.execution_session.protocol import Frame

from .config_methods import COLLECTION_METHODS, TRANSACTION_SERVICES
from .config_view import Lease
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


class _Rollback(Exception):
    pass


@dataclass
class _Boundary:
    key: str
    manager: Any

    async def finish(self, *, commit: bool) -> None:
        exc = None if commit else _Rollback()
        args = (None if commit else _Rollback, exc, None)
        await self.manager.__aexit__(*args)


@dataclass
class _Request:
    method: str
    data: Frame
    reply: asyncio.Future[Frame]
    cancelling: bool = False


def _working_views(leases: list[Lease]) -> list[Frame]:
    return [
        view
        for lease in leases
        if lease.current() and (view := lease.snapshot(working=True))
    ]


class ConfigSession:
    def __init__(
        self, service: Callable[[str, Frame], Awaitable[object]] | None = None
    ) -> None:
        self.service = service
        self.send: Callable[[Frame], Awaitable[None]] | None = None
        self.released: set[str] = set()
        self.epoch = uuid4().hex
        self.leases: dict[str, Lease] = {}
        self.owners: dict[str, _Owner] = {}
        self.class_receivers: dict[str, Callable] = {}
        self.scope: ContextVar[list[str]] = ContextVar("config_lease_scope")
        self.closed: set[str] = set()
        self.closing = False
        self.locks: dict[UUID, tuple[Lease, ConfigNode, LockTicket]] = {}

    def attach(
        self,
        root: ConfigEntry,
        *,
        current: Callable[[], bool],
        token: UUID | None = None,
        allowed: Frame | None = None,
        projection: Frame | None = None,
        shared: bool = False,
    ) -> Frame:
        lease = Lease(
            root=root, current=current, token=token, allowed=allowed, shared=shared
        )
        if projection is not None:
            lease.restrict_projection(projection)
        self.leases[lease.key] = lease
        initial = lease.snapshot(force=True)
        assert initial is not None
        return {"epoch": self.epoch, **initial}

    def plan_view(self, plan: ConfigEntry, *, working: bool = False) -> Frame:
        from app.config.task_projection import task_snapshot
        from app.core import Config

        for lease in self.leases.values():
            if lease.root is plan and lease.current():
                view = lease.snapshot(working=working, force=True)
                assert view is not None
                return {"epoch": self.epoch, **view}
        return self.attach(
            plan,
            current=lambda: Config.PlanConfig.get(plan.uid) is plan,
            shared=True,
            projection=task_snapshot(plan, "plan"),
        )

    def watch_progress(self, ready: asyncio.Event) -> str | None:
        """探测只跟随持有写入口的那次等待，受理新请求或退出时结束。"""
        for key, owner in self.owners.items():
            if owner.waiting:
                owner.progress = ready
                return key
        return None

    async def detach(self, key: str) -> None:
        lease = self.leases.pop(key)
        lease.writes.active = False
        lease.unsubscribe()
        for owner in list(self.owners.values()):
            if key in owner.using:
                await owner.close()
            # 同一 Task 下一次取得相同账号时，不能消费上一代的暂存和校验引用。
            for node in lease.nodes.values():
                node._staged_by_owner.pop(owner.task, None)
        lease.validated.clear()
        for ref, (target, node, ticket) in list(self.locks.items()):
            if target is lease:
                await node.unlock(ticket)
                del self.locks[ref]
        lease.nodes.clear()
        lease.handles.clear()

    async def close(self) -> None:
        self.closing = True
        self.class_receivers.clear()
        owners = list(self.owners.values())
        for owner in owners:
            owner.request_close()
        await asyncio.gather(
            *(owner.task for owner in owners if not owner.borrowed),
            return_exceptions=True,
        )
        for key in list(self.leases):
            await self.detach(key)
        self.owners.clear()

    def visible_lease(self, sender: ConfigNode, scope: list[str]) -> Lease | None:
        for key in scope:
            lease = self.leases.get(key)
            if lease and lease.current() and lease.contains(sender):
                return lease
        return None

    async def callback(self, item: Frame, lease: Lease, scope: list[str]) -> Frame:
        """由触发订阅的实际 Task 等待现场，重入时仍能看到该 Task 的工作副本。"""
        task = asyncio.current_task()
        assert task is not None
        for owner in self.owners.values():
            if (
                task is owner.task
                and owner.active is not None
                and lease.key in owner.active.data["leases"]
            ):
                return await owner.signal(item)

        # 订阅可以由其他 Task 触发，此时没有正在等待原请求的调用者。
        if self.send is None or self.closing:
            raise SessionUnavailable("现场回调已断开")
        key = uuid4().hex
        owner = self.owners[key] = _Owner(self, borrowed=task)
        # 跨 Task 调用仍只使用订阅时已获授权且尚在租期的根。
        owner.using.update(key for key in scope if key in self.leases)
        owner.origin = lease
        try:
            await self.send(
                {
                    "type": "cfg.callback",
                    "owner": key,
                    "seq": 0,
                    "tx": None,
                    "leases": list(owner.using),
                    "working": config_manager.in_transaction,
                    "signal": item,
                    "views": _working_views([lease]),
                }
            )
            return await owner.resume(0)
        finally:
            self.owners.pop(key, None)
            if owner.last is not None and not owner.last.reply.done():
                owner.last.reply.set_result({"seq": owner.last.data["seq"]})
            while owner.stack:
                await owner.stack.pop().finish(commit=False)

    async def dispatch(self, method: str, data: Frame) -> Frame:
        if self.closing or data["epoch"] != self.epoch:
            raise SessionUnavailable("执行器已更换")
        key = data["owner"]
        if not isinstance(key, str) or not key or key in self.closed:
            raise SessionUnavailable("配置执行者已结束")
        owner = self.owners.get(key)
        if method == "cfg.close_owner":
            self.closed.add(key)
            if owner is not None:
                await owner.close()
                self.owners.pop(key, None)
            return {}
        if owner is None:
            if method in ("cfg.status", "cfg.cancel") or data["seq"] != 1:
                raise SessionUnavailable("未知配置请求")
            owner = self.owners[key] = _Owner(self)
        return await owner.submit(method, data)


class _Owner:
    """一个分身 Task 或线程对应一个宿主 Task。事务退出必须仍在原 Task。"""

    def __init__(self, session: ConfigSession, *, borrowed: asyncio.Task | None = None):
        self.session = session
        self.queue: asyncio.Queue[_Request | None] = asyncio.Queue()
        self.last: _Request | None = None
        self.stack: list[_Boundary] = []
        self.using: set[str] = set()
        self.active: _Request | None = None
        self.waiting = False
        self.progress: asyncio.Event | None = None
        self.closing = False
        self.origin: Lease | None = None
        self.borrowed = borrowed is not None
        self.task = borrowed or asyncio.create_task(self._run())
        if not self.borrowed:
            self.task.add_done_callback(self._settle_pending)

    def _settle_pending(self, _: asyncio.Task) -> None:
        # 调度后、首次运行前断线，协程体的 finally 也不会执行。
        if self.last and not self.last.reply.done():
            self.last.reply.set_result({"cancelled": True})

    async def submit(self, method: str, data: Frame) -> Frame:
        if self.closing:
            raise SessionUnavailable("配置执行者已结束")
        if self.borrowed and not set(data.get("leases", ())).issubset(self.using):
            raise SessionUnavailable("现场回调超出原租约")
        seq = data["seq"]
        last = self.last
        if last is not None and type(seq) is int and seq == last.data["seq"]:
            if any(key not in self.session.leases for key in last.data["leases"]):
                raise SessionUnavailable("配置回执已过期")
            if method == "cfg.cancel":
                if (
                    not last.reply.done()
                    and not last.cancelling
                    and last.method not in ("cfg.end", "cfg.unlock")
                ):
                    last.cancelling = True
                    if self.active is not None:
                        self.active.cancelling = True
                        if not self.borrowed:
                            self.task.cancel()
            elif method != "cfg.status" and (
                method != last.method
                or json.dumps(data, sort_keys=True)
                != json.dumps(last.data, sort_keys=True)
            ):
                raise SessionUnavailable("重复请求内容不一致")
            return await asyncio.shield(last.reply)
        if (
            method in ("cfg.status", "cfg.cancel")
            or self.task.done()
            or type(seq) is not int
            or seq != (last.data["seq"] + 1 if last else 1)
            or last is not None
            and not last.reply.done()
        ):
            raise SessionUnavailable("配置请求顺序不符")
        request = _Request(
            method=method,
            data=data,
            reply=asyncio.get_running_loop().create_future(),
        )
        self.last = request
        self.queue.put_nowait(request)
        return await asyncio.shield(request.reply)

    def request_close(self) -> None:
        # 发布后的回调可以处理并消耗 CancelledError。断线后仍须退出循环、释放事务和锁。
        if not self.closing:
            self.closing = True
            if self.borrowed:
                self.queue.put_nowait(None)
            else:
                self.task.cancel()

    async def close(self) -> None:
        self.request_close()
        if not self.borrowed:
            await asyncio.gather(self.task, return_exceptions=True)

    async def _next_request(self) -> _Request:
        # 在持有事务的 Task 内判断。普通提交等待信号续传时也持有写入口，
        # 而处理嵌套请求时是执行器在等宿主，不应要求业务线程回应。
        self.waiting = config_manager.owns_execution
        try:
            request = await self.queue.get()
            if request is None:
                raise SessionUnavailable("现场回调已断开")
            return request
        finally:
            # 只有通过 submit 序号校验的新请求或执行者退出能结束这次等待。
            # 重发、查询旧回执和其他线程的请求都不会经过这里。
            if self.progress is not None:
                self.progress.set()
                self.progress = None
            self.waiting = False

    async def _run(self) -> None:
        transaction_bridge.set(None)
        _x_tokens.set(frozenset())
        try:
            while not self.closing:
                await self._serve(await self._next_request())
                if not self.stack:
                    self.using.clear()
        finally:
            while self.stack:
                await self.stack.pop().finish(commit=False)

    async def _serve(self, request: _Request) -> None:
        """每步只应答最新的请求。信号续传仍由当前 Task 接着执行原调用。"""
        self.active = request
        try:
            result = await self._execute(request)
        except Exception as exc:
            assert self.last is not None
            self.last.reply.set_exception(exc)
        else:
            assert self.last is not None
            result["seq"] = self.last.data["seq"]
            self.last.reply.set_result(result)
        finally:
            self.active = None
            if request.cancelling and not self.closing:
                self.task.uncancel()

    async def signal(self, item: Frame) -> Frame:
        if self.closing or self.session.closing:
            raise SessionUnavailable("现场回调已断开")
        assert self.last is not None and self.active is not None
        parent = self.active
        leases = [
            self.session.leases[key]
            for key in parent.data["leases"]
            if key in self.session.leases
        ]
        step = self.last.data["seq"]
        self.last.reply.set_result(
            {
                "seq": step,
                "tx": self.tx,
                "working": config_manager.in_transaction,
                "signal": item,
                "views": [] if item.get("input") else _working_views(leases),
            }
        )
        self.active = None
        try:
            return await self.resume(step)
        finally:
            self.active = parent

    async def resume(self, step: int) -> Frame:
        depth = len(self.stack)
        while True:
            follow = await self._next_request()
            if follow.method == "cfg.resume":
                if follow.data["step"] != step or len(self.stack) != depth:
                    raise SessionUnavailable("现场回执与当前调用不符")
                if follow.cancelling or follow.data.get("cancelled"):
                    if pending := follow.data.get("awaitable"):
                        self.session.released.add(pending)
                    raise asyncio.CancelledError
                if error := follow.data.get("error"):
                    raise unpack_error(error)
                return follow.data
            if follow.method == "cfg.end" and len(self.stack) <= depth:
                follow.reply.set_exception(
                    SessionUnavailable("不能在回调中关闭外层事务")
                )
                continue
            await self._serve(follow)

    def _register(self, data: Frame) -> None:
        ref = data["ref"]

        # 被其他 Task 触发的订阅可能只在此刻借用通道，资源回调晚于订阅返回。
        origin = self.origin

        async def invoke() -> None:
            item = {"ref": ref, "resource": True}
            if origin is None:
                await self.signal(item)
            elif origin.writes.active:
                await self.session.callback(item, origin, data["leases"])

        def synchronous() -> Awaitable[None]:
            return invoke()

        # 保留原函数形态，登记是否合法以及回调在何时生效均由真实事务判断。
        callback = invoke if data["asynchronous"] else synchronous
        register = (
            config_manager.on_rollback if data["rollback"] else config_manager.on_commit
        )
        supplied: Any = callback if data["callable"] else None
        register(supplied)
        weakref.finalize(callback, self.session.released.add, ref)

    def _subscribe(self, lease: Lease, node: ConfigNode, data: Frame) -> None:
        ref = data["ref"]
        disconnect = data["disconnect"]
        key = data["node"]
        session = self.session
        scope = data["leases"]
        if data["guard"]:
            if not isinstance(node, ConfigCollection):
                raise TypeError("拒删守卫只适用于集合")

            async def guard(
                sender: ConfigCollection, uid: UUID, member: ConfigEntry
            ) -> None:
                if not lease.partial(sender) or lease.owns(member):
                    await session.callback(
                        {
                            "ref": ref,
                            "node": key,
                            "remove": str(uid),
                            "member": lease.handle(member),
                        },
                        lease,
                        scope,
                    )

            if disconnect:
                node.unregister_remove_guard(lease.guards.get(ref, (node, guard))[1])
                lease.guards.pop(ref)
            else:
                node.register_remove_guard(guard)
                lease.guards[ref] = (node, guard)
            return

        identity = data.get("class_level")
        target = lease.signal_class(identity) if identity else node
        receivers = session.class_receivers if identity else lease.receivers

        def observe(sender: ConfigNode, event: ConfigEvent) -> RemoteInvocation | None:
            # 类订阅可先于账号租用。只按触发本次信号的调用范围授权，不能由脚本根旁路账号隔离。
            current = session.scope.get(scope)
            source = session.visible_lease(sender, current) if identity else lease
            if source is None or not source.writes.active or session.closing:
                return None
            item = source.observation(event)
            if item is None:
                return None

            async def start() -> object:
                reply = await session.callback(
                    {"ref": ref, "node": source.handle(sender), "invoke": True, **item},
                    source,
                    current,
                )
                if (pending := reply.get("awaitable")) is not None:
                    wait = session.callback(
                        {"ref": pending, "await": True}, source, current
                    )
                    # 前序观察者失败时，原生派发会关闭尚未等待的协程。
                    weakref.finalize(wait, session.released.add, pending)
                    return wait
                return None

            return RemoteInvocation(start)

        receiver = receivers.setdefault(ref, observe)
        method = target.disconnect if disconnect else target.connect
        method(receiver, **data["options"])

    @property
    def tx(self) -> str | None:
        return self.stack[-1].key if self.stack else None

    async def _execute(self, request: _Request) -> Frame:
        method, data = request.method, request.data
        if data.get("tx") != self.tx:
            raise SessionUnavailable("配置事务不属于当前执行者或已结束")
        if method == "cfg.resume" or any(
            key not in self.session.leases for key in data["leases"]
        ):
            raise SessionUnavailable("配置请求已失效")
        authorized = [self.session.leases[key] for key in data["leases"]]
        # 重入原生调用时保留该 Task 在宿主代码内新取得的票据。
        tokens = set(_x_tokens.get())
        revoked = []
        for lease in authorized:
            if lease.shared and not lease.current():
                revoked.append(lease.key)
                continue
            lease.check()
            if lease.token is not None:
                tokens.add(lease.token)
        for ref in data.get("locks", []):
            # 另一 Task 可在请求途中持票解锁。已归还的票据不再授予写权限。
            held = self.session.locks.get(UUID(ref))
            if held is None:
                continue
            lease, _, ticket = held
            if lease.key not in data["leases"]:
                raise SessionUnavailable("锁引用已过期")
            if ticket.mode == "x":
                tokens.add(ticket.token)
        locks = _x_tokens.set(frozenset(tokens))
        result: Frame = {
            "seq": data["seq"],
            "views": [],
            "errors": [],
            "revoked": revoked,
        }

        def observe(sender: ConfigNode, event: ConfigEvent) -> None:
            for lease in authorized:
                if id(sender) in lease.handles:
                    lease.record_member(event)

        receipt = CommitReceipt(asyncio.current_task(), observe)
        token = commit_receipt.set(receipt)
        scope = self.session.scope.set(data["leases"])
        try:
            if request.cancelling:
                raise asyncio.CancelledError
            if method == "cfg.begin":
                manager = config_manager.transaction(
                    new_boundary=data.get("new_boundary", False),
                    _synchronous=data["sync"],
                    _wait=not data["sync"] or data.get("thread", False),
                )
                await manager.__aenter__()
                self.stack.append(_Boundary(key=uuid4().hex, manager=manager))
                self.using.update(data["leases"])
            elif method == "cfg.end":
                if not self.stack:
                    raise SessionUnavailable("没有打开的配置事务")
                await self.stack.pop().finish(commit=data["commit"])
            elif method == "cfg.register":
                self._register(data)
            elif method == "cfg.service":
                if (
                    not config_manager.in_transaction
                    or self.session.service is None
                    or data["method_name"] not in TRANSACTION_SERVICES
                ):
                    raise SessionUnavailable("事务内服务不可用")
                result["value"] = await self.session.service(
                    data["method_name"], data["args"]
                )
            elif method == "cfg.flush":
                await config_manager.flush()
            else:
                lease = self.session.leases[data["lease"]]
                if lease.key not in data["leases"]:
                    raise SessionUnavailable("无效的配置租约")
                self.using.add(lease.key)
                if method in ("cfg.commit", "cfg.update"):
                    receipt.target = lease.resolve(data["node"])
                result["value"] = await self._invoke(lease, request)
        except asyncio.CancelledError:
            if self.closing:
                raise
            result["cancelled"] = True
        except Exception as exc:
            result["errors"].append(pack_error(exc))
        finally:
            self.session.scope.reset(scope)
            commit_receipt.reset(token)
            _x_tokens.reset(locks)
        result["items"] = [
            {"index": index, "ok": ok} for index, ok in enumerate(receipt.results)
        ]
        result["effect"] = _effect(
            method=method,
            data=data,
            receipt=receipt,
            failed=bool(result["errors"] or result.get("cancelled")),
            working=config_manager.in_transaction,
        )
        result["tx"] = self.tx
        result["working"] = config_manager.in_transaction
        if self.session.released:
            result["released"] = list(self.session.released)
            self.session.released.clear()
        if method not in (
            "cfg.begin",
            "cfg.write",
            "cfg.register",
            "cfg.subscribe",
            "cfg.resolve",
            "cfg.collection",
            "cfg.validate_update",
            "cfg.flush",
        ) and (
            method != "cfg.read"
            or data.get("query") in ("item", "items", "get", "types", "order", "data")
        ):
            versions = data.get("versions", {})
            for lease in authorized:
                if lease.current():
                    force = (
                        method == "cfg.end" or versions.get(lease.key) != lease.revision
                    )
                    if state := lease.snapshot(
                        working=config_manager.in_transaction, force=force
                    ):
                        result["views"].append(state)
        return result

    async def _invoke(self, lease: Lease, request: _Request) -> Any:
        method, data = request.method, request.data
        if method == "cfg.read":
            return lease.read(
                data, [self.session.leases[key] for key in data["leases"]]
            )
        node = lease.resolve(data["node"])
        if method == "cfg.subscribe":
            self._subscribe(lease, node, data)
            return
        if method == "cfg.resolve":
            from app.core import Config

            if not isinstance(node, ConfigEntry):
                raise SessionUnavailable("引用源不属于当前租约")
            group, field = data["field"]
            lease.spec(node=node, group=group, key=field)
            reference = type(node)._cfg_ref_specs[group, field]
            key = getattr(node.__dict__[group], field)
            if reference.target != "PlanConfig" or not isinstance(key, UUID):
                raise SessionUnavailable("仅能解析真实的公开计划引用")
            plan = Config.PlanConfig.get(key)
            if plan is None:
                raise SessionUnavailable("引用的计划已删除")
            return self.session.plan_view(plan, working=config_manager.in_transaction)
        if method == "cfg.lock":
            if data.get("try_only"):
                ticket = await node.try_lock_x(cascade=data["cascade"])
                if ticket is None:
                    return None
            else:
                lock = node.lock_x if data["exclusive"] else node.lock_s
                ticket = await lock(cascade=data["cascade"])
            ref = uuid4()
            self.session.locks[ref] = lease, node, ticket
            return str(ref)
        if method == "cfg.unlock":
            ref = UUID(data["ticket"])
            target, issuer, ticket = self.session.locks[ref]
            if target is not lease or issuer is not node:
                raise SessionUnavailable("配置锁不属于当前节点")
            await issuer.unlock(ticket)
            del self.session.locks[ref]
            return
        with lease.writes.bind() if not lease.shared else nullcontext():
            if method == "cfg.collection":
                if not isinstance(node, ConfigCollection):
                    raise TypeError("目标不是配置集合")
                return _collection(lease=lease, node=node, data=data)
            if method == "cfg.commit":
                # 空提交由节点直接判断其它作用域的暂存，不排队等待无关事务。
                gate = (
                    config_manager.execution_gate()
                    if node._current_staged()
                    else nullcontext()
                )
                async with gate:
                    lease.resolve(data["node"])
                    await node.commit()
                return
            if not isinstance(node, ConfigEntry):
                raise SessionUnavailable("目标不是配置条目")
            if method == "cfg.invoke":
                operation = type(node)._cfg_host_operations.get(data["operation"])
                if operation is None:
                    raise SessionUnavailable("未登记的配置操作")
                call = _arguments(method=operation, data=data, first=node)
                return pack(await operation(*call.args, **call.kwargs))
            if method == "cfg.trigger":
                group, key = data["field"]
                if not is_trigger_model_field(
                    lease.spec(node=node, group=group, key=key)
                ):
                    raise ValueError("目标不是触发器")
                if data["direct"]:
                    return pack(
                        node.write_trigger(group=group, field=key, value=data["value"])
                    )
                setattr(node.__dict__[group], key, data["value"])
                return
            if method == "cfg.write":
                group, key = data["field"]
                spec = lease.spec(node=node, group=group, key=key)
                if (input_ref := data.get("ref")) is not None:

                    async def read_input() -> object:
                        response = await self.signal({"input": True, "ref": input_ref})
                        return unpack(response["value"], spec.annotation)

                    value: Any = DeferredInput(read_input)
                    weakref.finalize(value, self.session.released.add, input_ref)
                else:
                    value = unpack(data["value"], spec.annotation)
                destination = lease.target(node, data)
                setattr(destination.__dict__[group], key, value)
                return
            if method == "cfg.validate_update":
                for ref in data.get("released", ()):
                    lease.validated.pop(ref, None)
                raw = unpack(data["input"], type(node))
                call = _arguments(method=node.validate_update, data=data, first=raw)
                other = node.validate_update(*call.args, **call.kwargs)
                result = encode_update(other, lease.fields(node))
                validation = uuid4().hex
                lease.validated[validation] = node, other
                return {"ref": validation, **result}
            if method == "cfg.update":
                other = _update_input(lease=lease, node=node, data=data)
                call = _arguments(method=node.update, data=data, first=other)
                return pack(await node.update(*call.args, **call.kwargs))
        raise SessionUnavailable("不支持的配置操作")


def _arguments(method: Callable, data: Frame, first: Any) -> BoundArguments:
    """首参为宿主实例或已还原的更新对象，其他参数按宿主方法的声明解析。"""
    bound = signature(method).bind(first, *data["args"], **data["kwargs"])
    if data["args"] or data["kwargs"]:
        hints = get_type_hints(method)
        for name in list(bound.arguments)[1:]:
            value = bound.arguments[name]
            annotation = hints.get(name)
            kind = bound.signature.parameters[name].kind
            if kind == Parameter.VAR_KEYWORD:
                value = {k: unpack(v, annotation) for k, v in value.items()}
            elif kind == Parameter.VAR_POSITIONAL:
                value = tuple(unpack(v, annotation) for v in value)
            else:
                value = unpack(value, annotation)
            bound.arguments[name] = value
    return bound


def _update_input(lease: Lease, node: ConfigEntry, data: Frame) -> ConfigEntry:
    """还原冷态对象，写入校验交给目标节点的原生 update。"""
    if data["entry_type"] != type_key(type(node)):
        raise TypeError("update 须为同类 Entry")
    ref = data["ref"]
    if ref is None:
        other = type(node).build()
    else:
        validated = lease.validated.get(ref)
        if validated is None or validated[0] is not node:
            raise SessionUnavailable("校验结果已失效或不属于目标节点")
        # 校验结果允许跨调用复用，每次更新各自持有分组和显式字段集。
        other = validated[1].model_copy()
        for name in type(other)._cfg_group_fields:
            group_copy = other.__dict__[name].model_copy()
            object.__setattr__(group_copy, "_entry", other)
            object.__setattr__(other, name, group_copy)

    restore_update(other, data, allowed=lease.fields(node))
    return other


def _effect(
    method: str, data: Frame, receipt: CommitReceipt, *, failed: bool, working: bool
) -> str:
    if receipt.published:
        if failed and any(receipt.results) and not all(receipt.results):
            return "partial"
        return "published"
    if method == "cfg.end" and (not data["commit"] or failed):
        return "rolled_back"
    if working:
        return "working"
    if failed:
        return "rejected"
    return "staged" if method == "cfg.write" else "unchanged"


def _collection(*, lease: Lease, node: ConfigCollection, data: Frame) -> Any:
    """在原对象调用公开方法，保留按名查找与传入类、缺省与显式参数的差别。"""
    name = data["method_name"]
    if name not in COLLECTION_METHODS:
        raise SessionUnavailable("未登记的集合操作")
    method = getattr(node, name)
    call = signature(method).bind(*data["args"], **data["kwargs"])
    args = call.arguments
    for key in ("entry_type", "entry_cls"):
        if key in args:
            raw = args[key]
            args[key] = (
                declared_entry(raw[1], lease.root, lease.registered)
                if isinstance(raw, list) and raw[0] == "type"
                else unpack(raw)
            )
    entry_type = args.get("entry_type")
    if isinstance(entry_type, str):
        entry_type = node.entry_types.get(entry_type)
    for key in args.keys() - {"entry_type", "entry_cls"}:
        hint = (
            entry_type
            if key == "payload"
            else CollectionOrderItem
            if key == "order"
            else None
        )
        args[key] = unpack(args[key], hint)

    if lease.partial(node):
        if name not in ("add", "remove"):
            raise SessionUnavailable("不能用局部账号视图覆盖未租用成员")
        for key in ("uid", "source_uid"):
            if (uid := args.get(key)) is not None:
                existing = node.effective.data.get(UUID(str(uid)))
                if existing is not None and not lease.owns(existing):
                    raise SessionUnavailable("不能用局部账号视图覆盖未租用成员")

    result = method(*call.args, **call.kwargs)
    if name == "add":
        lease.remember_add(node, result)
    return pack(result)
