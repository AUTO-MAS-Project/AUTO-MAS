"""一条执行器连接的配置服务。原配置、票据、工作区和保存都留在宿主。"""

from __future__ import annotations

import asyncio
import json
import weakref
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from inspect import BoundArguments, Parameter, signature
from pathlib import Path
from typing import Any, get_type_hints
from uuid import UUID, uuid4

from app.config import ConfigCollection, ConfigEntry, config_manager
from app.config.core.collection import CollectionOrderItem
from app.config.core.manager import TriggerUnavailable, _x_tokens
from app.config.core.node import ConfigNode, LockTicket
from app.config.core.remote import (
    CommitReceipt,
    DeferredInput,
    RemoteInvocation,
    commit_receipt,
    transaction_bridge,
)
from app.config.fields import is_trigger_model_field
from app.config.signals import CollectionAddArguments, ConfigEvent, FieldChangeEvent
from app.execution_session.errors import SessionUnavailable, SessionUnsupported
from app.execution_session.protocol import Frame
from app.models.config import ScriptEntry
from app.models.task import TaskItem

from . import mirror
from .config_methods import COLLECTION_METHODS, TRANSACTION_SERVICES
from .config_view import Lease, _copy_cold
from .config_wire import (
    declared_entry,
    pack,
    pack_error,
    type_key,
    unpack,
    unpack_error,
)


class _Rollback(Exception):
    pass


@dataclass
class _Boundary:
    key: str
    manager: AbstractAsyncContextManager[None]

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
        root: ConfigNode,
        *,
        current: Callable[[], bool],
        root_types: set[type] | None = None,
        token: UUID | None = None,
        allowed: Frame | None = None,
        inputs: Frame | None = None,
        shared: bool = False,
    ) -> Frame:
        lease = Lease(
            root=root,
            current=current,
            token=token,
            allowed=allowed,
            shared=shared,
            root_types=root_types,
        )
        if isinstance(root, ConfigEntry) and not lease.runtime:
            lease.initial_plans = set(lease._plan_ids(None))
            if lease.initial_plans:
                self._check_plans(lease.initial_plans)
        if inputs:
            lease.set_inputs(inputs)
        self.leases[lease.key] = lease
        return {"epoch": self.epoch, "ticket": lease.ticket, **lease.snapshot()}

    def _check_plans(self, keys: set[UUID]) -> None:
        from app.core import Config

        plans = Config.PlanConfig
        root = next((item for item in self.leases.values() if item.root is plans), None)
        for key in keys:
            plan = plans.get(key)
            if plan is None:
                raise SessionUnsupported("引用的计划已删除")
            if (
                root is not None
                and type(plan) not in root.collection_types(plans).values()
            ):
                raise SessionUnsupported("插件未声明引用的计划类型")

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
        lease.cold.clear()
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

    def scoped(self, keys: list[str]) -> list[Lease]:
        return [self.leases[key] for key in keys if key in self.leases]

    @staticmethod
    def visible_lease(sender: ConfigNode, scope: list[Lease]) -> Lease | None:
        for lease in scope:
            if lease.current() and lease.contains(sender, scope):
                return lease
        return None

    async def callback(self, item: Frame, lease: Lease, scope: list[str]) -> Frame:
        """由触发订阅的实际 Task 等待现场，重入时仍能看到该 Task 的工作副本。"""
        if "node" in item:
            item["path"] = lease.member_path(lease.nodes[item["node"]])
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
                    "leases": list(owner.using),
                    **owner._state(),
                    "signal": item,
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
        self.collected: dict[str, UUID] | None = None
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
        step = self.last.data["seq"]
        self.last.reply.set_result(
            {
                "seq": step,
                **self._state(),
                "signal": item,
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

    def _subscribe_guard(self, lease: Lease, node: ConfigNode, data: Frame) -> None:
        ref = data["ref"]
        disconnect = data["disconnect"]
        key = data["node"]
        session = self.session
        scope = data["leases"]
        if not isinstance(node, ConfigCollection):
            raise TypeError("拒删守卫只适用于集合")

        async def guard(
            sender: ConfigCollection, uid: UUID, member: ConfigEntry
        ) -> None:
            current = session.scope.get(scope)
            owner = lease.visible(sender, member, session.scoped(current))
            if owner is not None:
                await session.callback(
                    {
                        "ref": ref,
                        "node": key,
                        "remove": str(uid),
                        "member": owner.member(member),
                    },
                    lease,
                    current,
                )

        if disconnect:
            node.unregister_remove_guard(lease.guards.get(ref, (node, guard))[1])
            lease.guards.pop(ref)
        else:
            node.register_remove_guard(guard)
            lease.guards[ref] = (node, guard)

    def _observe(
        self,
        target: ConfigNode | type[ConfigNode],
        data: Frame,
        lease: Lease | None = None,
    ) -> None:
        # 类订阅属于连接。只有实例订阅随具体租约撤销。
        session = self.session
        ref, scope = data["ref"], data["leases"]
        method = target.disconnect if data["disconnect"] else target.connect
        if name := data.get("declaration"):
            # 只复用同一专项在宿主为同一发送者登记过的函数，不按名字加载代码。
            cls = target if isinstance(target, type) else type(target)
            sender = None if lease is None else id(target)
            declared = cls._signal_declarations.get((sender, name))
            package = cls.__module__.partition(".")[0]
            if (
                declared is not None
                and package != "app"
                and name.startswith(package + ".")
            ):
                method(declared, **data["options"])
                return
        receivers = session.class_receivers if lease is None else lease.receivers

        def observe(
            sender: ConfigNode | None, event: ConfigEvent
        ) -> RemoteInvocation | None:
            # 以本次真实发送者决定可见范围，类订阅可以早于成员创建和租用。
            node = (
                event.node if isinstance(event, FieldChangeEvent) else event.collection
            )
            current = session.scope.get(scope)
            authorized = session.scoped(current)
            source = lease or session.visible_lease(node, authorized)
            if source is None or not source.writes.active or session.closing:
                return None
            if lease is not None and not source.contains(node, authorized):
                return None
            item = source.observation(event, authorized)
            if item is None:
                return None

            async def start() -> object:
                reply = await session.callback(
                    {
                        "ref": ref,
                        "node": source.handle(node),
                        "anonymous": sender is None,
                        "invoke": True,
                        **item,
                    },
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

        method(receivers.setdefault(ref, observe), **data["options"])

    @property
    def tx(self) -> str | None:
        return self.stack[-1].key if self.stack else None

    def _state(self) -> Frame:
        # 显式持有执行入口不等于开启事务。回调也可能发生在事务发布之后。
        state: Frame = {
            "tx": self.tx,
            "working": config_manager.in_transaction,
            "owns_execution": config_manager.owns_execution,
        }
        if self.collected is not None:
            state["collected"] = pack(self.collected)
        return state

    def _boundary(
        self, data: Frame, scope: list[Lease]
    ) -> AbstractAsyncContextManager[None]:
        """三种上下文共用宿主执行者和退出顺序，失联时从内到外释放。"""
        if data.get("gate"):
            return config_manager.execution_gate(wait=data["wait"])
        if data.get("collect"):
            if data["lease"] not in data["leases"]:
                raise SessionUnavailable("无效的配置租约")
            lease = self.session.leases[data["lease"]]
            entry = lease.resolve(data["node"], scope)
            if not isinstance(entry, ConfigEntry):
                raise TypeError("只能收集配置项的触发任务")
            return self._collect(entry)
        return config_manager.transaction(
            new_boundary=data.get("new_boundary", False),
            _synchronous=data["sync"],
            _wait=not data["sync"] or data.get("thread", False),
        )

    @asynccontextmanager
    async def _collect(self, entry: ConfigEntry) -> AsyncIterator[None]:
        with config_manager.collect_trigger_tasks(entry) as tasks:
            previous, self.collected = self.collected, tasks
            try:
                yield
            finally:
                self.collected = previous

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
                # 工作区中的移除仍可能回滚。只撤销已发布状态下不再存在的共享引用。
                if not config_manager.in_transaction:
                    revoked.append(lease.key)
                continue
            lease.check()
            # 读租约本身不授予写票。随任务上下文继承的票据才可恢复原生 X 锁权限。
            if lease.token is not None and lease.ticket in data.get("locks", ()):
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
            "errors": [],
            "revoked": revoked,
        }

        def on_create(
            entry: ConfigNode, source: CollectionAddArguments | ConfigNode
        ) -> None:
            for lease in authorized:
                lease.record_member(entry, source, authorized)

        receipt = CommitReceipt(asyncio.current_task(), on_create)
        token = commit_receipt.set(receipt)
        scope = self.session.scope.set(data["leases"])
        try:
            if request.cancelling:
                raise asyncio.CancelledError
            if method == "cfg.begin":
                manager = self._boundary(data, authorized)
                await manager.__aenter__()
                self.stack.append(_Boundary(key=uuid4().hex, manager=manager))
                self.using.update(data["leases"])
            elif method == "cfg.end":
                if not self.stack:
                    raise SessionUnavailable("没有打开的配置事务")
                await self.stack.pop().finish(commit=data["commit"])
            elif method == "cfg.register":
                self._register(data)
            elif method == "cfg.subscribe" and (identity := data.get("class_level")):
                # 类声明只用于定位信号。具体权限随发送者检查。
                result["value"] = False
                for lease in authorized:
                    if (
                        lease.current()
                        and (cls := lease.signal_class(identity)) is not None
                    ):
                        if issubclass(cls, TaskItem):
                            raise SessionUnavailable("父任务调度状态只允许读取")
                        self._observe(cls, data)
                        result["value"] = True
                        break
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
            elif method == "cfg.trigger_target":
                target = config_manager.trigger_target(UUID(data["uid"]))
                source = self.session.visible_lease(target, authorized)
                if source is None:
                    raise TriggerUnavailable("trigger_target_not_found")
                result["value"] = {
                    "node": source.handle(target),
                    "path": source.member_path(target),
                }
            elif method == "cfg.trigger_status":
                visible = {
                    uid
                    for uid, entry in config_manager.iter_trigger_entries()
                    if self.session.visible_lease(entry, authorized) is not None
                }
                if data["uid"] is None:
                    result["value"] = len(visible)
                else:
                    uid = UUID(data["uid"])
                    result["value"] = (
                        uid in visible and config_manager.trigger_cancelling(uid)
                    )
            elif method == "cfg.persist_roots":
                roots = {
                    id(lease.root): lease.key for lease in authorized if lease.current()
                }
                result["value"] = [
                    roots[id(root)]
                    for root in config_manager.iter_persist_roots()
                    if id(root) in roots
                ]
            elif method == "cfg.export":
                # 原生备份要求整库明文及目标目录写权限。任务租约只授予局部视图。
                if config_manager.in_transaction:
                    raise RuntimeError("事务内不能导出")
                raise PermissionError("任务租约不能导出整库明文备份")
            elif method == "cfg.flush":
                if data["report"]:
                    await self._flush(authorized, result)
                else:
                    await config_manager.flush()
            else:
                lease = self.session.leases[data["lease"]]
                if lease.key not in data["leases"]:
                    raise SessionUnavailable("无效的配置租约")
                self.using.add(lease.key)
                if method in ("cfg.commit", "cfg.update"):
                    receipt.resolve_target = lambda: lease.resolve(
                        data["node"], authorized
                    )
                result["value"] = await self._invoke(lease, request, authorized, result)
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
        result.update(self._state())
        if self.session.released:
            result["released"] = list(self.session.released)
            self.session.released.clear()
        return result

    @staticmethod
    async def _flush(scope: list[Lease], result: Frame) -> None:
        """保留部分成功的回执，不能把同轮写入的其他配置文件暴露给调用者。"""
        written: set[Path] = set()
        try:
            await config_manager.flush(written=written)
        finally:
            visible = {
                path.absolute()
                for lease in scope
                if lease.current()
                and (path := config_manager.get_file(lease.root)) is not None
            }
            result["written"] = [str(path) for path in written & visible]

    def deferred_input(self, ref: str, annotation: Any) -> DeferredInput:
        async def read_input() -> object:
            response = await self.signal({"input": True, "ref": ref})
            return unpack(response["value"], annotation)

        value = DeferredInput(read_input)
        weakref.finalize(value, self.session.released.add, ref)
        return value

    async def _invoke(
        self, lease: Lease, request: _Request, scope: list[Lease], reply: Frame
    ) -> Any:
        method, data = request.method, request.data
        if method == "cfg.read":
            return lease.read(data, scope)
        if method == "cfg.registration":
            raise PermissionError("任务租约不授予更改宿主持久化根或引用池的权限")
        if isinstance(lease.root, TaskItem):
            raise SessionUnavailable("父任务调度状态只允许读取")
        node = lease.resolve(data["node"], scope)
        if method == "cfg.subscribe":
            if data["guard"]:
                self._subscribe_guard(lease, node, data)
            else:
                self._observe(node, data, lease)
            return True
        if method == "cfg.lock":
            # 原生级联锁遍历完整子树，局部视图不能代替其他账号申请锁。
            target = node.users if isinstance(node, ScriptEntry) else node
            if data["cascade"] and not lease.complete(target, scope):
                if data.get("try_only"):
                    return None
                raise SessionUnavailable("不能通过局部集合锁定未租用成员")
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
            if ref not in self.session.locks:
                raise ValueError("无效或未持有的配置锁凭证")
            target, issuer, ticket = self.session.locks[ref]
            if target is not lease or issuer is not node:
                raise ValueError("须在签发节点解锁")
            await issuer.unlock(ticket)
            del self.session.locks[ref]
            return
        with lease.writes.bind() if not lease.shared else nullcontext():
            if method == "cfg.send":
                event = lease.sent_event(node, data["event"], scope)
                if lease.runtime and isinstance(event, FieldChangeEvent):
                    mirror.check_field(node, event.group, event.field, event.value)
                await type(node).send(
                    sender=None if data["anonymous"] else node, event=event
                )
                return
            if method == "cfg.collection":
                if not isinstance(node, ConfigCollection):
                    raise TypeError("目标不是配置集合")
                if lease.runtime:
                    mirror.check_collection(node, data["method_name"])
                return _collection(
                    owner=self, lease=lease, node=node, data=data, scope=scope
                )
            if method == "cfg.commit":
                return await _call_method(node.commit, data, scope)
            if not isinstance(node, ConfigEntry):
                raise SessionUnavailable("目标不是配置条目")
            if method == "cfg.invoke":
                operation = type(node)._cfg_host_operations.get(data["operation"])
                if operation is None:
                    raise SessionUnavailable("未登记的配置操作")
                return await _call_method(operation, data, scope, node)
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
                    value: Any = self.deferred_input(input_ref, spec.annotation)
                else:
                    value = unpack(data["value"], spec.annotation)
                if lease.runtime:
                    mirror.check_field(node, group, key, value)
                destination = lease.target(node, data)
                setattr(destination.__dict__[group], key, value)
                if lease.is_cold(node):
                    return lease.fields_set(node)
                return
            if method == "cfg.validate_update":
                lease.retire_cold(data.get("released", ()))
                raw = unpack(data["input"], type(node))
                call = _arguments(node.validate_update, data, scope, raw)
                other = node.validate_update(*call.args, **call.kwargs)
                lease.check_fields_set(other)
                return lease.register_cold(other, node)
            if method == "cfg.update":
                lease.retire_cold(data.get("released", ()))
                other, cold_lease = _resolve_update_input(
                    lease=lease, node=node, data=data, scope=scope
                )
                if lease.runtime:
                    mirror.check_update(node, other)
                try:
                    return await _call_method(node.update, data, scope, other)
                finally:
                    # 覆写可原地修改输入对象。冷态句柄在宿主原地更新只需同步字段集；
                    # 本地冷态输入只回传显式修改字段，不搬运无关配置。
                    if type(node).update is not ConfigEntry.update:
                        if cold_lease is not None:
                            reply["fields_set"] = cold_lease.fields_set(other)
                        else:
                            reply["patch"] = _pack_cold_patch(other, lease.fields(node))
        raise SessionUnavailable("不支持的配置操作")


async def _call_method(
    method: Callable[..., Awaitable[Any]], data: Frame, scope: list[Lease], *prefix: Any
) -> Any:
    """同一个入口分派原生方法及专项覆写，普通无参提交无需解析签名。"""
    if not data.get("args") and not data.get("kwargs"):
        return pack(await method(*prefix))
    call = _arguments(method, data, scope, *prefix)
    return pack(await method(*call.args, **call.kwargs))


def _arguments(
    method: Callable, data: Frame, scope: list[Lease], *prefix: Any
) -> BoundArguments:
    """跳过已由宿主还原的参数，余下的按宿主方法的声明解析。"""
    bound = signature(method).bind(*prefix, *data["args"], **data["kwargs"])
    if data["args"] or data["kwargs"]:
        hints = get_type_hints(method)
        for name in list(bound.arguments)[len(prefix) :]:
            value = bound.arguments[name]
            annotation = hints.get(name)
            kind = bound.signature.parameters[name].kind
            if kind == Parameter.VAR_KEYWORD:
                value = {
                    k: unpack(v, annotation, scope=scope) for k, v in value.items()
                }
            elif kind == Parameter.VAR_POSITIONAL:
                value = tuple(unpack(v, annotation, scope=scope) for v in value)
            else:
                value = unpack(value, annotation, scope=scope)
            bound.arguments[name] = value
    return bound


def _resolve_update_input(
    *, lease: Lease, node: ConfigEntry, data: Frame, scope: list[Lease]
) -> tuple[ConfigEntry, Lease | None]:
    """冷态句柄直接复用宿主对象；本地冷态对象只还原显式修改字段。"""
    if data["entry_type"] != type_key(type(node)):
        raise TypeError("update 须为同类 Entry")
    if (cold_node := data.get("cold_node")) is not None:
        cold_lease_key = data.get("cold_lease")
        cold_lease = next((item for item in scope if item.key == cold_lease_key), None)
        if cold_lease is None:
            raise SessionUnavailable("校验结果所属租约不在当前授权范围内")
        source = cold_lease.resolve(cold_node, scope)
        if not isinstance(source, ConfigEntry) or not cold_lease.is_cold(source):
            raise SessionUnavailable("校验结果已失效")
        if type(source) is not type(node):
            raise TypeError("update 须为同类 Entry")
        other = _copy_cold(source) if data.get("copied") else source
        lease.sync_fields_set(other, data["fields_set"])
        return other, cold_lease

    patch: Frame = data.get("patch") or {}
    allowed = lease.fields(node)
    if any(
        gname not in allowed or not set(values).issubset(allowed[gname])
        for gname, values in patch.items()
    ):
        raise SessionUnavailable("不能访问该配置字段")
    other = type(node).build()
    other.model_fields_set.clear()
    for gname in type(other)._cfg_group_fields:
        other.__dict__[gname].model_fields_set.clear()
    for gname, values in patch.items():
        group = other.__dict__[gname]
        other.model_fields_set.add(gname)
        for fname, raw in values.items():
            spec = type(group).model_fields[fname]
            group.__dict__[fname] = unpack(raw, spec.annotation)
            group.model_fields_set.add(fname)
    return other, None


def _pack_cold_patch(entry: ConfigEntry, allowed: dict) -> Frame:
    patch: Frame = {}
    for gname in entry.model_fields_set.intersection(allowed):
        group = entry.__dict__[gname]
        visible = allowed[gname]
        patch[gname] = {
            fname: pack(group.__dict__[fname])
            for fname in group.model_fields_set.intersection(visible)
        }
    return patch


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


def _collection(
    *,
    owner: _Owner,
    lease: Lease,
    node: ConfigCollection,
    data: Frame,
    scope: list[Lease],
) -> Any:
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
        # 原生替换保留参数引用，双键等覆写则在入口就会检查并复制 payload。
        if key == "payload" and name == "replace_type" and (ref := data.get("ref")):
            if type(node).replace_type is ConfigCollection.replace_type:
                args[key] = owner.deferred_input(ref, hint)
                continue
            owner.session.released.add(ref)
        args[key] = unpack(args[key], hint)

    if lease.partial(node):
        if (
            node is lease.root
            and name == "add"
            and entry_type not in lease.collection_types(node).values()
        ):
            raise SessionUnavailable("不能在根集合创建未授权类型")
        if name not in ("add", "remove") and not lease.complete(node, scope):
            raise SessionUnavailable("不能用局部视图覆盖未租用成员")
        for key in ("uid", "source_uid"):
            if (uid := args.get(key)) is not None:
                existing = node.effective.data.get(UUID(str(uid)))
                if (
                    existing is not None
                    and lease.visible(node, existing, scope) is None
                ):
                    raise SessionUnavailable("不能用局部视图覆盖未租用成员")

    result = method(*call.args, **call.kwargs)
    if name == "add":
        lease.remember_add(node, result)
    return pack(result)
