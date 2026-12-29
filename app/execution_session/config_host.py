"""一条执行器连接的配置服务。原配置、票据、工作区和保存都留在宿主。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass, field, replace
from inspect import BoundArguments, Parameter, signature
from typing import Any, get_type_hints
from uuid import UUID, uuid4

from app.config import ConfigCollection, ConfigEntry, config_manager
from app.config.core.manager import _x_tokens
from app.config.core.node import ConfigNode, LockTicket
from app.config.core.remote import (
    BeforeRemove,
    CommitReceipt,
    commit_receipt,
    transaction_bridge,
)
from app.config.fields import is_trigger_model_field, is_virtual_model_field
from app.config.signals import ConfigEvent

from .config_view import Lease
from .config_wire import (
    encode_update,
    pack,
    pack_error,
    restore_update,
    unpack,
    unpack_error,
)
from .errors import SessionUnavailable
from .protocol import TRANSACTION_SERVICES, Frame


@asynccontextmanager
async def _thread_transaction(*, new_boundary: bool) -> AsyncIterator[None]:
    # 普通线程的同步入口允许排队。宿主先异步取得入口，再按同步事务规则执行。
    async with config_manager.execution_gate():
        with config_manager.transaction_sync(new_boundary=new_boundary):
            yield


class _Rollback(Exception):
    pass


@dataclass
class _Boundary:
    key: str
    manager: Any
    sync: bool

    async def finish(self, *, commit: bool) -> None:
        exc = None if commit else _Rollback()
        args = (None if commit else _Rollback, exc, None)
        if self.sync:
            self.manager.__exit__(*args)
        else:
            await self.manager.__aexit__(*args)


@dataclass
class _Request:
    method: str
    data: Frame
    reply: asyncio.Future[Frame]
    watching: set[str]
    cancelling: bool = False
    effects: dict[int, str] = field(default_factory=dict)
    rollbacks: list[Frame] = field(default_factory=list)

    def track(self, step: int, leases: list[Lease]) -> None:
        """宿主原生事务决定资源归属。外层仍在执行时，资源随调用者移交父边界。"""
        effects, rollbacks = self.effects, self.rollbacks
        effects[step] = "working"

        @config_manager.on_commit
        def published() -> None:
            if step in effects:
                effects[step] = "published"

        @config_manager.on_rollback
        def rolled_back() -> None:
            # 下一项可能立即触发信号，回退现场只能在这一刻取得。
            if effects.pop(step, None) is not None:
                rollbacks.append({"step": step, "views": _working_views(leases)})

    def take_rollbacks(self) -> list[Frame]:
        result = self.rollbacks.copy()
        self.rollbacks.clear()
        return result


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
        self.epoch = uuid4().hex
        self.leases: dict[str, Lease] = {}
        self.owners: dict[str, _Owner] = {}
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
            lease.restrict_references(projection)
        self.leases[lease.key] = lease
        initial = lease.snapshot(force=True)
        assert initial is not None
        return {"epoch": self.epoch, **initial}

    def plan_view(self, plan: ConfigEntry, *, working: bool = False) -> Frame:
        from app.core import Config

        for lease in self.leases.values():
            if lease.root is plan and lease.current():
                view = lease.snapshot(working=working, force=True)
                assert view is not None
                return {"epoch": self.epoch, **view}
        return self.attach(
            plan, current=lambda: Config.PlanConfig.get(plan.uid) is plan, shared=True
        )

    @property
    def waiting_owner(self) -> str | None:
        # 全局写入口同一时间只属于一个执行者。
        for key, owner in self.owners.items():
            if owner.waiting_for_worker:
                return key
        return None

    async def detach(self, key: str) -> None:
        lease = self.leases.pop(key)
        lease.writes.active = False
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
        owners = list(self.owners.values())
        for owner in owners:
            owner.request_close()
        await asyncio.gather(*(owner.task for owner in owners), return_exceptions=True)
        for key in list(self.leases):
            await self.detach(key)
        self.owners.clear()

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

    def __init__(self, session: ConfigSession):
        self.session = session
        self.queue: asyncio.Queue[_Request] = asyncio.Queue()
        self.last: _Request | None = None
        self.stack: list[_Boundary] = []
        self.using: set[str] = set()
        self.active: _Request | None = None
        self.waiting_for_worker = False
        self.closing = False
        self.task = asyncio.create_task(self._run())
        self.task.add_done_callback(self._settle_pending)

    def _settle_pending(self, _: asyncio.Task) -> None:
        # 调度后、首次运行前断线，协程体的 finally 也不会执行。
        if self.last and not self.last.reply.done():
            self.last.reply.set_result({"cancelled": True})

    async def submit(self, method: str, data: Frame) -> Frame:
        if self.closing:
            raise SessionUnavailable("配置执行者已结束")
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
            watching=set(data.get("observe", ())),
        )
        self.last = request
        self.queue.put_nowait(request)
        return await asyncio.shield(request.reply)

    def request_close(self) -> None:
        # 发布后的回调可以处理并消耗 CancelledError。断线后仍须退出循环、释放事务和锁。
        if not self.closing:
            self.closing = True
            self.task.cancel()

    async def close(self) -> None:
        self.request_close()
        await asyncio.gather(self.task, return_exceptions=True)

    async def _next_request(self) -> _Request:
        # 在持有事务的 Task 内判断。普通提交等待信号续传时也持有写入口，
        # 而处理嵌套请求时是执行器在等宿主，不应要求业务线程回应。
        self.waiting_for_worker = config_manager.in_transaction
        try:
            return await self.queue.get()
        finally:
            self.waiting_for_worker = False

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

    async def _signal(self, item: Frame, leases: list[Lease]) -> None:
        # 回调可能同步读虚拟字段，或嵌套修改其它节点。沿用当前工作区和执行者，
        # 不在持有事务入口时等待另一个宿主 Task 重新获取同一入口。
        assert self.last is not None and self.active is not None
        parent = self.active
        step = self.last.data["seq"]
        self.last.reply.set_result(
            {
                "seq": step,
                "signal": item,
                "views": _working_views(leases),
                "rollbacks": parent.take_rollbacks(),
            }
        )
        self.active = None
        depth = len(self.stack)
        while True:
            follow = await self._next_request()
            if follow.method == "cfg.resume":
                self.active = parent
                if follow.data["step"] != step or len(self.stack) != depth:
                    raise SessionUnavailable("信号回执与当前调用不符")
                # 回调中可以建立新的订阅或守卫。保留先前的路由，退订回滚后仍能继续派发。
                parent.watching.update(follow.watching)
                if follow.data.get("track"):
                    parent.track(step, leases)
                if follow.cancelling or follow.data.get("cancelled"):
                    parent.cancelling = True
                    raise asyncio.CancelledError
                if error := follow.data.get("error"):
                    raise unpack_error(error)
                return
            if follow.method == "cfg.end" and len(self.stack) <= depth:
                follow.reply.set_exception(
                    SessionUnavailable("不能在回调中关闭外层事务")
                )
                continue
            await self._serve(follow)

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
        tokens = set()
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

        async def observe(
            sender: ConfigNode, event: ConfigEvent | BeforeRemove
        ) -> None:
            for lease in authorized:
                key = lease.handles.get(id(sender))
                if key is not None and lease.current():
                    if item := lease.callback(
                        key=key,
                        event=event,
                        receipt=receipt,
                        watched=key in request.watching,
                    ):
                        await self._signal(item, authorized)
                    return

        receipt = CommitReceipt(asyncio.current_task(), observe)
        token = commit_receipt.set(receipt)
        try:
            # 合并传输的字段赋值发生在调用 commit 之前，取消提交仍要接收这些暂存。
            if request.cancelling and method != "cfg.commit":
                raise asyncio.CancelledError
            if method == "cfg.begin":
                sync = data["sync"] and not data.get("thread")
                nested = config_manager.in_transaction
                if sync:
                    manager: Any = config_manager.transaction_sync(new_boundary=nested)
                    manager.__enter__()
                else:
                    manager = (
                        _thread_transaction(new_boundary=nested)
                        if data["sync"]
                        else config_manager.transaction(new_boundary=nested)
                    )
                    await manager.__aenter__()
                self.stack.append(
                    _Boundary(key=uuid4().hex, manager=manager, sync=sync)
                )
                self.using.update(data["leases"])
            elif method == "cfg.end":
                if not self.stack:
                    raise SessionUnavailable("没有打开的配置事务")
                await self.stack.pop().finish(commit=data["commit"])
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
            if self.closing or not request.cancelling:
                raise
            result["cancelled"] = True
        except Exception as exc:
            result["errors"].append(pack_error(exc))
        finally:
            commit_receipt.reset(token)
            _x_tokens.reset(locks)
        if receipt.target is not None:
            result["pending"] = len(receipt.target._current_staged())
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
        result["rollbacks"] = request.take_rollbacks()
        result["outcomes"] = list(request.effects.items())
        request.effects.clear()
        if method not in (
            "cfg.begin",
            "cfg.read",
            "cfg.resolve",
            "cfg.stage",
            "cfg.validate_update",
            "cfg.flush",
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
        node = lease.resolve(data["node"])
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
        if method == "cfg.read":
            if isinstance(node, ConfigEntry):
                group, name = data["field"]
                lease.spec(node=node, group=group, key=name)
                return pack(getattr(node.__dict__[group], name))
            # 已发出的变更通知可能还在途中，以发起读取时的版本为准。
            return lease.snapshot(
                working=config_manager.in_transaction,
                force=data.get("versions", {}).get(lease.key) != lease.revision,
            )
        if method == "cfg.lock":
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
            if method in ("cfg.stage", "cfg.commit"):
                previous = len(node._current_staged())
                try:
                    for op in data["ops"]:
                        _stage(lease=lease, node=node, op=op)
                except Exception:
                    del node._current_staged()[previous:]
                    raise
                if method == "cfg.stage":
                    return
                if request.cancelling:
                    raise asyncio.CancelledError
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
            if method == "cfg.assign":
                group, key = data["field"]
                spec = lease.spec(node=node, group=group, key=key)
                if node.effective is node:
                    raise ValueError("没有工作副本")
                setattr(
                    node.effective.__dict__[group],
                    key,
                    unpack(data["value"], spec.annotation),
                )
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
    return "staged" if method == "cfg.stage" else "unchanged"


def _stage(lease: Lease, node: ConfigNode, op: Frame) -> None:
    kind = op["kind"]
    if isinstance(node, ConfigEntry) and kind == "field_set":
        group, name = op["group"], op["field"]
        spec = lease.spec(node=node, group=group, key=name)
        if is_trigger_model_field(spec) or is_virtual_model_field(spec):
            raise AttributeError("不能暂存响应式字段")
        setattr(node.__dict__[group], name, unpack(op["value"], spec.annotation))
        return
    if not isinstance(node, ConfigCollection):
        raise TypeError("操作不适用于该配置节点")
    if lease.partial(node):
        if kind not in ("collection_add", "collection_remove"):
            raise SessionUnavailable("不能用局部账号视图覆盖未租用成员")
        # 只检查成员归属。是否重复由原生提交按队列顺序判定，允许先删后加。
        member = node.effective.data.get(UUID(op["uid"]))
        if member is not None and not lease.owns(member):
            raise SessionUnavailable("不能用局部账号视图覆盖未租用成员")
    if kind in ("collection_add", "collection_replace_type"):
        entry_type = node.entry_types[op["type"]]
        payload = unpack(op["payload"], entry_type)
        if kind == "collection_replace_type":
            node.replace_type(op["uid"], entry_type, payload=payload)
            return
        uid_arg = unpack(op["uid_arg"])
        if uid_arg is not None and (
            not isinstance(uid_arg, (str, UUID))
            or UUID(str(uid_arg)) != UUID(op["uid"])
        ):
            raise ValueError("新增参数与成员 UID 不符")
        node.add(
            op["type"] if op["type_by_name"] else entry_type,
            uid=uid_arg if uid_arg is not None else UUID(op["uid"]),
            payload=payload,
            regenerate_uuids=op["regenerate_uuids"],
            source_uid=UUID(op["source_uid"]) if op["source_uid"] else None,
        )
        if uid_arg is None:
            # 分身已将预分配的 UID 返回给调用者，但原始 add 并未指定 UID。
            staged = node._current_staged()
            added = staged[-1]
            assert added.add_arguments is not None
            staged[-1] = replace(
                added, add_arguments=replace(added.add_arguments, uid=None)
            )
    elif kind == "collection_remove":
        node.remove(UUID(op["uid"]))
    elif kind == "collection_set_order":
        node.set_order([UUID(uid) for uid in op["order"]])
    elif kind == "collection_add_type":
        node.add_type(lease.registered[op["identity"]])
    elif kind == "collection_remove_type":
        node.remove_type(op["type"])
    elif kind == "collection_reload_type":
        node.reload_type(op["type"])
    else:
        raise TypeError("未知集合操作")
