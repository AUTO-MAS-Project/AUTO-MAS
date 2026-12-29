"""一条执行器连接的配置服务。原配置、票据、工作区和保存都留在宿主。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass, replace
from inspect import signature
from typing import Any, get_type_hints
from uuid import UUID, uuid4

from app.config import ConfigCollection, ConfigEntry, config_manager
from app.config.core.manager import _x_tokens
from app.config.core.node import ConfigNode, LockTicket
from app.config.core.remote import CommitReceipt, commit_receipt, transaction_bridge
from app.config.fields import is_trigger_model_field, is_virtual_model_field
from app.config.signals import CollectionChangeEvent, FieldChangeEvent
from app.config.task_fields import _task_writes

from .config_view import Lease
from .config_wire import encode_update, pack, pack_error, restore_update, unpack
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
    cancelling: bool = False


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
        lease = Lease(root, current, token, allowed, shared)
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

    async def detach(self, key: str) -> None:
        lease = self.leases.pop(key)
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
        self.active = False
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
                    if self.active:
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
        request = _Request(method, data, asyncio.get_running_loop().create_future())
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

    async def _run(self) -> None:
        transaction_bridge.set(None)
        _x_tokens.set(frozenset())
        try:
            while not self.closing:
                request = await self.queue.get()
                self.active = True
                try:
                    result = await self._execute(request)
                except Exception as exc:
                    request.reply.set_exception(exc)
                else:
                    request.reply.set_result(result)
                finally:
                    self.active = False
                    if request.cancelling and not self.closing:
                        self.task.uncancel()
        finally:
            while self.stack:
                await self.stack.pop().finish(commit=False)

    @property
    def tx(self) -> str | None:
        return self.stack[-1].key if self.stack else None

    async def _execute(self, request: _Request) -> Frame:
        method, data = request.method, request.data
        if data.get("tx") != self.tx:
            raise SessionUnavailable("配置事务不属于当前执行者或已结束")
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
        _x_tokens.set(frozenset(tokens))
        result: Frame = {
            "seq": data["seq"],
            "views": [],
            "errors": [],
            "revoked": revoked,
        }
        receipt = CommitReceipt(asyncio.current_task())
        requested = set(data.get("observe", ()))
        watched = {
            id(lease.nodes[key]): (lease, key)
            for key in requested
            for lease in authorized
            if key in lease.nodes and lease.key not in revoked
        }
        receipt.watched.update(watched)
        token = commit_receipt.set(receipt)
        try:
            if request.cancelling:
                raise asyncio.CancelledError
            if method == "cfg.begin":
                sync = data["sync"] and not data.get("thread")
                nested = bool(self.stack)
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
                self.stack.append(_Boundary(uuid4().hex, manager, sync))
                self.using.update(data["leases"])
            elif method == "cfg.end":
                if not self.stack:
                    raise SessionUnavailable("没有打开的配置事务")
                await self.stack.pop().finish(commit=data["commit"])
            elif method == "cfg.service":
                if (
                    not self.stack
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
                try:
                    if method in ("cfg.commit", "cfg.update"):
                        receipt.target = lease.resolve(data["node"])
                        # 局部账号视图也靠实际成功的新增事件确认成员归属。
                        if lease.partial(receipt.target):
                            watched[id(receipt.target)] = lease, data["node"]
                            receipt.watched.add(id(receipt.target))
                    result["value"] = await self._invoke(lease, method, data)
                finally:
                    if not self.stack:
                        self.using.clear()
        except asyncio.CancelledError:
            if self.closing or not request.cancelling:
                raise
            result["cancelled"] = True
        except Exception as exc:
            result["errors"].append(pack_error(exc))
        finally:
            commit_receipt.reset(token)
        if receipt.target is not None:
            result["pending"] = len(receipt.target._current_staged())
        result["items"] = [
            {"index": index, "ok": ok} for index, ok in enumerate(receipt.results)
        ]
        result["effect"] = _effect(
            method,
            data,
            receipt,
            failed=bool(result["errors"] or result.get("cancelled")),
            working=bool(self.tx),
        )
        result["tx"] = self.tx
        if method == "cfg.end" and not self.stack:
            self.using.clear()
        result["events"] = _collect_events(receipt, watched, requested)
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
                    if state := lease.snapshot(working=bool(self.stack), force=force):
                        result["views"].append(state)
        return result

    async def _invoke(self, lease: Lease, method: str, data: Frame) -> Any:
        node = lease.resolve(data["node"])
        if method == "cfg.resolve":
            from app.core import Config

            if not isinstance(node, ConfigEntry):
                raise SessionUnavailable("引用源不属于当前租约")
            group, field = data["field"]
            lease.spec(node, group, field)
            reference = type(node)._cfg_ref_specs[group, field]
            key = getattr(node.__dict__[group], field)
            if reference.target != "PlanConfig" or not isinstance(key, UUID):
                raise SessionUnavailable("仅能解析真实的公开计划引用")
            plan = Config.PlanConfig.get(key)
            if plan is None:
                raise SessionUnavailable("引用的计划已删除")
            return self.session.plan_view(plan, working=bool(self.stack))
        if method == "cfg.read":
            if isinstance(node, ConfigEntry):
                group, name = data["field"]
                lease.spec(node, group, name)
                return pack(getattr(node.__dict__[group], name))
            return lease.snapshot(working=bool(self.stack), force=True)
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
        with _task_writes(lease.root) if not lease.shared else nullcontext():
            if method in ("cfg.stage", "cfg.commit"):
                previous = len(node._current_staged())
                try:
                    for op in data["ops"]:
                        _stage(lease, node, op)
                except Exception:
                    del node._current_staged()[previous:]
                    raise
                if method == "cfg.commit":
                    # 等待期间取消时，原生暂存仍然属于当前执行者。
                    async with config_manager.execution_gate():
                        lease.resolve(data["node"])
                        await node.commit()
                return
            if not isinstance(node, ConfigEntry):
                raise SessionUnavailable("目标不是配置条目")
            if method == "cfg.invoke":
                operation = type(node)._cfg_host_operations.get(data["operation"])
                if operation is None:
                    raise SessionUnavailable("未登记的配置操作")
                hints = get_type_hints(operation)
                bound = signature(operation).bind(node, *data["args"], **data["kwargs"])
                for name in list(bound.arguments)[1:]:
                    bound.arguments[name] = unpack(
                        bound.arguments[name], hints.get(name)
                    )
                return pack(await operation(*bound.args, **bound.kwargs))
            if method == "cfg.trigger":
                group, key = data["field"]
                if not is_trigger_model_field(lease.spec(node, group, key)):
                    raise ValueError("目标不是触发器")
                if data["direct"]:
                    return pack(node.write_trigger(group, key, data["value"]))
                setattr(node.__dict__[group], key, data["value"])
                return
            if method == "cfg.assign":
                group, key = data["field"]
                spec = lease.spec(node, group, key)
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
                other = node.validate_update(raw)
                result = encode_update(other, lease.fields(node))
                validation = uuid4().hex
                lease.validated[validation] = node, other
                return {"ref": validation, **result}
            if method == "cfg.update":
                other = _update_input(lease, node, data)
                await node.update(other, check_visibility=data["check_visibility"])
                return
        raise SessionUnavailable("不支持的配置操作")


def _collect_events(
    receipt: CommitReceipt,
    watched: dict[int, tuple[Lease, str]],
    requested: set[str],
) -> list[Frame]:
    """在生成视图前确认新成员归属，再按订阅返回事件。原始新增参数留在调用方。"""
    events = []
    for event in receipt.events:
        sender = event.node if isinstance(event, FieldChangeEvent) else event.collection
        lease, key = watched[id(sender)]
        index = None
        if isinstance(event, CollectionChangeEvent):
            index = receipt.additions.get(id(event.add_arguments))
            if index is not None and lease.partial(sender) and event.entry is not None:
                lease.created.add(lease.handle(event.entry))
        if (
            key in requested
            and lease.current()
            and (item := lease.observation(event)) is not None
        ):
            events.append({"node": key, "op": index, **item})
    return events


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
        spec = lease.spec(node, group, name)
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
    if kind == "collection_add":
        uid_arg = unpack(op["uid_arg"])
        if uid_arg is not None and (
            not isinstance(uid_arg, (str, UUID))
            or UUID(str(uid_arg)) != UUID(op["uid"])
        ):
            raise ValueError("新增参数与成员 UID 不符")
        node.add(
            op["type"] if op["type_by_name"] else node.entry_types[op["type"]],
            uid=uid_arg if uid_arg is not None else UUID(op["uid"]),
            payload=unpack(op["payload"]),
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
        node.add_type(lease.registered[lease.handles[id(node)]][op["type"]])
    elif kind == "collection_remove_type":
        node.remove_type(op["type"])
    elif kind == "collection_reload_type":
        node.reload_type(op["type"])
    elif kind == "collection_replace_type":
        node.replace_type(
            op["uid"], node.entry_types[op["type"]], payload=unpack(op["payload"])
        )
    else:
        raise TypeError("未知集合操作")
