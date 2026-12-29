"""宿主按实际对象签发短期句柄。子会话只收到本轮可见值和句柄。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

from app.config import ConfigCollection, ConfigEntry, config_manager
from app.config.core.node import ConfigNode
from app.config.fields import is_trigger_model_field, is_virtual_model_field
from app.config.fields.exposure import _has_opaque_type, is_secret_field
from app.config.signals import CollectionChangeEvent, ConfigEvent, FieldChangeEvent
from app.config.task_fields import _private_task_inputs, _same_task_value
from app.config.task_projection import _blocked, _has_projected_reference
from app.models.config import ScriptEntry

from .config_wire import changed_fields, encode_fields, pack
from .errors import SessionUnavailable
from .protocol import Frame


def _fields(entry: ConfigEntry, allowed: Frame | None) -> dict[str, dict[str, Any]]:
    """私有值、掩码及不可整体替换的文档不从通用通道暴露。"""
    excluded = _private_task_inputs(entry, masked=True)
    fields = {}
    for group in type(entry)._cfg_group_fields:
        if _blocked(excluded, group):
            continue
        model = entry.__dict__[group]
        fields[group] = {
            key: spec
            for key, spec in type(model).model_fields.items()
            if not _blocked(excluded, group, key)
            and not spec.exclude
            and not _has_opaque_type(spec.annotation)
            and not is_secret_field(spec)
            and (allowed is None or key in allowed.get(group, {}))
        }
    return fields


@dataclass
class Lease:
    root: ConfigEntry
    current: Callable[[], bool]
    token: UUID | None = None
    allowed: Frame | None = None
    shared: bool = False
    key: str = field(default_factory=lambda: uuid4().hex)
    nodes: dict[str, ConfigNode] = field(default_factory=dict)
    handles: dict[int, str] = field(default_factory=dict)
    # 冷态校验结果可在同一租约的不同 Task 间传递，不携带执行者的事务或锁。
    validated: dict[str, tuple[ConfigEntry, ConfigEntry]] = field(default_factory=dict)
    registered: dict[str, dict[str, type]] = field(default_factory=dict)
    created: set[str] = field(default_factory=set)
    hidden_refs: set[tuple[str, str]] = field(default_factory=set)
    revision: int = 0
    previous: Frame | None = None

    def check(self) -> None:
        if (
            not self.current()
            or self.root.deleted
            or (self.token is not None and self.root._lock_x != self.token)
        ):
            raise SessionUnavailable("配置租约已失效")

    def resolve(self, handle: str) -> ConfigNode:
        self.check()
        node = self.nodes.get(handle)
        if node is None or node.deleted:
            raise SessionUnavailable("配置节点已失效")
        current = node
        while current is not self.root:
            parent = current.parent
            if isinstance(parent, ConfigCollection):
                if parent.effective.data.get(current.uid) is not current:
                    raise SessionUnavailable("配置成员已被替换")
            elif isinstance(parent, ConfigEntry):
                if not any(
                    parent.__dict__[key] is current
                    for key in type(parent)._cfg_collection_fields
                ):
                    raise SessionUnavailable("配置集合已被替换")
            else:
                raise SessionUnavailable("配置节点已脱离租约")
            current = parent
        return node

    def restrict_references(self, projection: Frame) -> None:
        # 专项可以通过导出契约进一步隐藏引用。类型视图和按需解析必须遵循同一范围。
        for group, name in type(self.root)._cfg_ref_specs:
            value = self.root.effective.__dict__[group].__dict__.get(name)
            if isinstance(value, UUID) and not _has_projected_reference(
                self.root, projection, group, name, value
            ):
                self.hidden_refs.add((group, name))

    def fields(self, node: ConfigEntry) -> dict:
        fields = _fields(node, self.allowed if node is self.root else None)
        if node is self.root:
            for group, name in self.hidden_refs:
                fields.get(group, {}).pop(name, None)
        return fields

    def spec(self, node: ConfigEntry, group: str, key: str):
        spec = self.fields(node).get(group, {}).get(key)
        if spec is None:
            raise SessionUnavailable("不能访问该配置字段")
        return spec

    def partial(self, node: ConfigNode) -> bool:
        return isinstance(self.root, ScriptEntry) and node is self.root.users

    def handle(self, node: ConfigNode) -> str:
        """句柄跟随实例，包括同一次提交中创建又删除的中间成员。"""
        handle = self.handles.get(id(node))
        if handle is None:
            handle = self.handles[id(node)] = uuid4().hex
            self.nodes[handle] = node
        return handle

    def owns(self, entry: ConfigNode | None) -> bool:
        return entry is not None and self.handles.get(id(entry)) in self.created

    def observation(self, event: ConfigEvent) -> Frame | None:
        """沿用视图权限，仅投递公开值和成员身份，绝不透传新增载荷。"""
        if isinstance(event, FieldChangeEvent):
            spec = self.fields(event.node).get(event.group, {}).get(event.field)
            if (
                spec is None
                or is_virtual_model_field(spec)
                or is_trigger_model_field(spec)
            ):
                return None
            try:
                return {
                    "group": event.group,
                    "field": event.field,
                    "values": pack((event.old_value, event.value)),
                }
            except TypeError:
                return None
        if self.partial(event.collection) and not self.owns(event.entry):
            return None
        return {
            "kind": event.kind,
            "uid": str(event.uid) if event.uid else None,
            "member": self.handle(event.entry) if event.entry is not None else None,
            "type": event.entry_type.__name__ if event.entry_type else None,
            "orders": pack((event.old_order, event.order)),
            "reloaded": pack(event.reloaded_uids),
        }

    def snapshot(self, *, working: bool = False, force: bool = False) -> Frame | None:
        view = self._describe(self.root)
        if not working:
            if _same_task_value(self.previous, view):
                if not force:
                    return None
            else:
                self.revision += 1
                self.previous = view
        return {
            "lease": self.key,
            "version": self.revision,
            "shared": self.shared,
            "tree": view,
        }

    def _describe(self, node: ConfigNode) -> Frame:
        handle = self.handle(node)
        result = {
            "node": handle,
            "uid": str(node.uid),
            "type": type(node).__name__,
            "locked": node.is_locked,
            "exclusive": self.token is not None and node._lock_x == self.token,
        }
        result["workspace"] = node.effective is not node
        if isinstance(node, ConfigEntry):
            fields = self.fields(node)
            result["fields"] = encode_fields(node, fields)
            result["dynamic"] = [
                [group, key]
                for group, specs in fields.items()
                for key, spec in specs.items()
                if is_trigger_model_field(spec) or is_virtual_model_field(spec)
            ]
            excluded = _private_task_inputs(node, masked=True)
            result["collections"] = {
                name: self._describe(node.__dict__[name])
                for name in type(node)._cfg_collection_fields
                if not _blocked(excluded, name)
                and (
                    node is not self.root
                    or self.allowed is None
                    or name in self.allowed
                )
            }
        elif isinstance(node, ConfigCollection):
            collection = node.effective
            self.registered.setdefault(handle, {}).update(collection._entry_types)
            result["types"] = list(collection._entry_types)
            result["partial"] = self.partial(node)
            result["members"] = [
                self._describe(collection.data[x.uid])
                for x in collection.order
                if not result["partial"] or self.owns(collection.data[x.uid])
            ]
        return result


class Observations:
    """一次请求的可见事件。按信号发生时的实例取值，按实际提交结果发布。"""

    def __init__(self, requested: set[str], leases: list[Lease]) -> None:
        self.requested = requested
        self.watched: dict[int, tuple[Lease, str]] = {}
        self.events: list[tuple[Lease, str, ConfigEvent, Frame]] = []
        self.changed_members: dict[int, set[UUID]] = {}
        for lease in leases:
            for key in requested.intersection(lease.nodes):
                self.watch(lease, key)

    def watch(self, lease: Lease, key: str) -> None:
        self.watched[id(lease.nodes[key])] = lease, key

    def _members(
        self, lease: Lease, sender: ConfigCollection, event: CollectionChangeEvent
    ) -> list[Frame]:
        """首次通知确定成员基线，此后只取新增、重载及其子树发生变化的成员。"""
        data = sender.effective.data
        changed = self.changed_members.get(id(sender))
        if changed is None:
            uids = list(data)
        else:
            changed.update(event.reloaded_uids or ())
            if event.entry is not None:
                changed.add(event.entry.uid)
            uids = list(changed)
        self.changed_members[id(sender)] = set()
        return [
            lease._describe(member)
            for uid in uids
            if (member := data.get(uid)) is not None
            and (
                not lease.partial(sender) or member is event.entry or lease.owns(member)
            )
        ]

    def _rollback(self) -> None:
        self.events.pop()
        # 下次以回滚后的成员重建基线，不能用已撤销事件作增量的起点。
        self.changed_members.clear()

    def capture(self, sender: ConfigNode, event: ConfigEvent) -> None:
        # 宿主方法内可以连续提交多次。即便没有订阅成员自身，其变化对集合观察者也可见。
        node = sender
        while self.changed_members and (parent := node.parent) is not None:
            if (changed := self.changed_members.get(id(parent))) is not None:
                changed.add(node.uid)
            node = parent
        target = self.watched.get(id(sender))
        if target is None:
            return
        lease, key = target
        state: Frame = {}
        if key in self.requested:
            if isinstance(sender, ConfigEntry):
                # 同一补丁和热校验衍生的值在首个信号前已经一起生效。
                state["fields"] = encode_fields(sender, lease.fields(sender))
            elif isinstance(sender, ConfigCollection) and isinstance(
                event, CollectionChangeEvent
            ):
                state["members"] = self._members(lease, sender, event)
        self.events.append((lease, key, event, state))
        config_manager.on_rollback(self._rollback)

    def collect(self, additions: dict[int, int]) -> list[Frame]:
        result = []
        previous: dict[str, Frame] = {}
        for lease, key, event, state in self.events:
            index = None
            if isinstance(event, CollectionChangeEvent):
                index = additions.get(id(event.add_arguments))
                if (
                    index is not None
                    and lease.partial(event.collection)
                    and event.entry is not None
                ):
                    lease.created.add(lease.handle(event.entry))
            if key not in self.requested or not lease.current():
                continue
            item = lease.observation(event)
            if item is None:
                continue
            # 回滚会撤销记录。只在最终投递序列内复用上一次可见状态。
            if "fields" in state:
                fields = state["fields"]
                item["fields"] = (
                    changed_fields(fields, previous[key]) if key in previous else fields
                )
                previous[key] = fields
            else:
                item.update(state)
            result.append({"node": key, "op": index, **item})
        return result
