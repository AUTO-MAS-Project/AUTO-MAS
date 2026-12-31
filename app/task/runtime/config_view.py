"""宿主按实际对象签发短期句柄。子会话只收到本轮可见值和句柄。"""

from __future__ import annotations

import json
import weakref
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel

from app.config import ConfigCollection, ConfigEntry, ConfigGroup, config_manager
from app.config.core.dual_key import DualKeyEntry
from app.config.core.node import ConfigNode, ExportContext
from app.config.fields import is_trigger_model_field, is_virtual_model_field
from app.config.fields.exposure import (
    _has_opaque_type,
    declared_container,
    is_secret_field,
)
from app.config.signals import CollectionAddArguments, ConfigEvent, FieldChangeEvent
from app.config.task_fields import _private_task_inputs, _same_task_value, _TaskWrites
from app.config.task_projection import (
    _authorized_value,
    _blocked,
    _export_key,
    _has_projected_reference,
    _needs_filter,
    _project_model,
    member_snapshot,
)
from app.execution_session.errors import SessionUnavailable
from app.execution_session.protocol import Frame
from app.models.config import ScriptEntry, UserEntry
from app.models.config.game import GameEntry
from app.models.config.plan import PlanEntry
from app.models.task import TaskScriptItem

from .config_wire import (
    assembled_model,
    find_entry,
    pack,
    pack_event,
    register_entry,
    type_key,
    unpack,
    unpack_event,
)


def _retained(entry: ConfigEntry) -> bool:
    # 双键集合的墓碑只用于宿主持久化。事务中移除的普通节点仍可从已发布视图读取。
    return isinstance(entry, DualKeyEntry) and entry._tombstone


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
            if not _blocked(excluded=excluded, group=group, name=key)
            and not spec.exclude
            and (
                not _has_opaque_type(spec.annotation)
                or declared_container(spec.annotation)
                or is_virtual_model_field(spec)
            )
            and not is_secret_field(spec)
            and (allowed is None or key in allowed.get(group, {}))
        }
    return fields


@dataclass
class Lease:
    root: ConfigNode
    current: Callable[[], bool]
    token: UUID | None = None
    ticket: str | None = field(init=False)
    allowed: Frame | None = None
    root_types: set[type] | None = None
    shared: bool = False
    key: str = field(default_factory=lambda: uuid4().hex)
    nodes: dict[str, ConfigNode] = field(default_factory=dict)
    handles: dict[int, str] = field(default_factory=dict)
    # 冷态校验结果可在同一租约的不同 Task 间传递，不携带执行者的事务或锁。
    validated: dict[str, tuple[ConfigEntry, ConfigEntry]] = field(default_factory=dict)
    registered: dict[str, type] = field(default_factory=dict)
    receivers: dict[str, Callable] = field(default_factory=dict)
    guards: dict[str, tuple[ConfigCollection, Callable]] = field(default_factory=dict)
    additions: set[int] = field(default_factory=set)
    created: set[str] = field(default_factory=set)
    hidden_fields: dict[int, set[tuple[str, str]]] = field(default_factory=dict)
    hidden_collections: set[int] = field(default_factory=set)
    member_inputs: dict[int, Frame] = field(default_factory=dict)
    hidden_refs: dict[str, set[tuple[str, str]]] = field(default_factory=dict)
    inputs: dict[tuple[str, str], Any] = field(default_factory=dict)
    initial_plans: set[UUID] = field(default_factory=set)

    writes: _TaskWrites = field(init=False)

    def __post_init__(self) -> None:
        self.writes = _TaskWrites(self.root)
        self.ticket = uuid4().hex if self.token is not None else None

    @property
    def runtime(self) -> bool:
        return isinstance(self.root, TaskScriptItem)

    def unsubscribe(self) -> None:
        # Signal 弱持有包装函数，释放接收者即可撤下本租约的订阅。
        self.receivers.clear()
        for collection, guard in self.guards.values():
            collection.unregister_remove_guard(guard)
        self.guards.clear()

    def check(self) -> None:
        if (
            not self.current()
            or self.root.deleted
            or (self.token is not None and self.root._lock_x != self.token)
        ):
            raise SessionUnavailable("配置租约已失效")

    def resolve(
        self, handle: str, scope: list[Lease], *, query: str | None = None
    ) -> ConfigNode:
        node = self.nodes.get(handle)
        if node is None:
            raise SessionUnavailable("配置节点已失效")
        status_only = query in (
            "deleted",
            "locked",
            "activation",
            "persisted",
            "persist_root",
        )
        if node.deleted:
            if status_only:
                return node
            # 原生集合对软删后的查询返回空结果。仍须持有租约，不再沿已断开的父链找成员。
            if query == "workspace" or (
                isinstance(node, ConfigCollection) and query in ("get", "items", "len")
            ):
                self.check()
                return node
            from app.config.errors import DeletedNodeError

            raise DeletedNodeError(node.uid)
        self.check()
        if status_only:
            return node
        current = node
        while current is not self.root:
            parent = current.parent
            if isinstance(parent, ConfigCollection):
                if self.visible(parent, current, scope) is not self:
                    raise SessionUnavailable("配置成员不在当前授权范围内")
                if parent.effective.data.get(
                    current.uid
                ) is not current and not self.initializing(current):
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

    def resolve_group(self, data: Frame, scope: list[Lease]) -> ConfigGroup:
        node = self.resolve(data["node"], scope)
        name = data["group"]
        if (
            not isinstance(node, ConfigEntry)
            or name not in type(node)._cfg_group_fields
        ):
            raise SessionUnavailable("不能访问该配置分组")
        group = self.target(node, data).__dict__[name]
        visible = self.fields(node).get(name)
        if visible is None or visible.keys() != type(group).model_fields.keys():
            raise SessionUnavailable("不能整体传递局部可见的配置分组")
        return group

    def _reference_entries(
        self, node: ConfigNode, payload: Frame | None = None
    ) -> Iterator[tuple[ConfigEntry, Frame | None]]:
        """只沿本租约可见的父链查找引用。单独租用的账号由自己的租约遍历。"""
        if isinstance(node, ConfigEntry):
            if type(node)._cfg_ref_specs:
                yield node, payload
            if type(node)._cfg_collection_fields:
                for name, child in self.collections(node).items():
                    nested = payload.get(name, {}) if payload is not None else None
                    yield from self._reference_entries(child, nested)
            return
        assert isinstance(node, ConfigCollection)
        members = node.effective.data
        if self.partial(node):
            # 局部集合只需检查本连接新增且仍在当前事务中的成员。
            for key in self.created:
                item = self.nodes[key]
                if item.parent is node and members.get(item.uid) is item:
                    yield from self._reference_entries(item)
            return
        for entry in members.values():
            row = (
                payload.get("data", {}).get(str(entry.uid), {})
                if payload is not None
                else None
            )
            yield from self._reference_entries(entry, row)

    def restrict_projection(
        self, projection: Frame, node: ConfigEntry | None = None
    ) -> None:
        """按实例限制按需读、写、导出和信号，避免子节点绕过初次导出。"""
        if node is None:
            assert isinstance(self.root, ConfigEntry)
            node = self.root
        self.handle(node)
        hidden, partial = self._restrictions(node, projection)
        self.hidden_fields[id(node)] = hidden
        if partial:
            self.member_inputs[id(node)] = partial
        for name in type(node)._cfg_collection_fields:
            collection = node.__dict__[name]
            if self.partial(collection):
                continue
            if name not in projection:
                self.hidden_collections.add(id(collection))
                continue
            rows = projection[name]["data"]
            for uid, member in collection.data.items():
                # 双键集合在 data 保留墓碑，授权只比较原生集合的可见成员。
                if not collection._visible(member):
                    continue
                if str(uid) not in rows:
                    raise SessionUnavailable("不能为局部导出的集合授予完整访问权")
                self.restrict_projection(rows[str(uid)], member)

    def restrict_references(self, projection: Frame) -> None:
        self.restrict_projection(projection)
        # 专项可以通过导出契约进一步隐藏引用。类型视图和按需解析必须遵循同一范围。
        for entry, payload in self._reference_entries(self.root, projection):
            assert payload is not None
            for (group, name), ref in type(entry)._cfg_ref_specs.items():
                value = entry.effective.__dict__[group].__dict__.get(name)
                if not isinstance(value, UUID):
                    continue
                if not _has_projected_reference(
                    entry=entry, payload=payload, group=group, field=name, key=value
                ):
                    self.hidden_refs.setdefault(self.handle(entry), set()).add(
                        (group, name)
                    )
                elif ref.target == "PlanConfig":
                    self.initial_plans.add(value)

    def _plan_ids(self, target: UUID | None) -> Iterator[UUID]:
        """保留租用时已交付的计划。新引用只在本次查询所在的宿主工作区中生效。"""
        if target is None:
            yield from self.initial_plans
        elif target in self.initial_plans:
            yield target
            return
        if self.runtime:
            return
        for entry, _ in self._reference_entries(self.root):
            for (group, name), ref in type(entry)._cfg_ref_specs.items():
                if ref.target != "PlanConfig":
                    continue
                uid = entry.effective.__dict__[group].__dict__.get(name)
                if not isinstance(uid, UUID) or target is not None and uid != target:
                    continue
                if name in self.fields(entry).get(group, {}):
                    yield uid
                    if target is not None:
                        return

    def _project_new_member(self, node: ConfigEntry) -> None:
        if id(node) in self.hidden_fields or id(self.root) not in self.hidden_fields:
            return
        # 只有账号和设备按拥有者的导出授权。不要在此遍历脚本的账号集合。
        if isinstance(self.root, (UserEntry, GameEntry)):
            scope = "account" if isinstance(self.root, UserEntry) else "device"
            try:
                projection = member_snapshot(self.root, node, scope)
            except ValueError as exc:
                raise SessionUnavailable("无法确认新增配置的授权范围") from exc
            self.restrict_projection(projection, node)

    def _restrictions(self, node: ConfigEntry, projection: Frame) -> tuple[set, dict]:
        hidden = set()
        partial = {}
        for group, names in _fields(
            node, self.allowed if node is self.root else None
        ).items():
            row = projection.get(group, {})
            original = node.effective.__dict__[group].__dict__
            for name, spec in names.items():
                if name in row:
                    if not _same_task_value(original[name], row[name]):
                        hidden.add((group, name))
                        partial.setdefault(group, {})[name] = row[name]
                elif not is_virtual_model_field(spec) and not is_trigger_model_field(
                    spec
                ):
                    hidden.add((group, name))
        return hidden, partial

    def _access(self, node: ConfigEntry) -> tuple[dict, dict]:
        self._project_new_member(node)
        fields = _fields(node, self.allowed if node is self.root else None)
        hidden = self.hidden_fields.get(id(node), set())
        partial = self.member_inputs.get(id(node), {})
        if id(node) in self.hidden_fields and isinstance(
            self.root, (UserEntry, GameEntry)
        ):
            # 原生导出可能由其他字段决定。用本次调用的工作区复核，只能收窄首次授权，
            # 不把事务中的可见性缓存到其他协程或回滚后的读取。
            scope = "account" if isinstance(self.root, UserEntry) else "device"
            current = member_snapshot(self.root, node, scope)
            denied, parts = self._restrictions(node, current)
            for group, name in denied - hidden:
                parts.setdefault(group, {}).setdefault(name, None)
            for group, row in partial.items():
                for name, initial in row.items():
                    latest = current.get(group, {}).get(name)
                    # 旧租约绝不能因另一字段变化获得先前不可见的键。
                    if isinstance(initial, (dict, set, frozenset)) and type(
                        latest
                    ) is type(initial):
                        parts.setdefault(group, {})[name] = _authorized_value(
                            latest, initial
                        )
                    elif not _same_task_value(initial, latest):
                        parts.setdefault(group, {})[name] = None
            hidden = hidden | denied
            partial = parts
        for group, name in hidden:
            fields.get(group, {}).pop(name, None)
        if handle := self.handles.get(id(node)):
            for group, name in self.hidden_refs.get(handle, ()):
                fields.get(group, {}).pop(name, None)
        return fields, partial

    def fields(self, node: ConfigEntry) -> dict:
        return self._access(node)[0]

    def set_inputs(self, values: Frame) -> None:
        """补充只读执行输入。可直接读取的受管字段永不保存副本，即使之后被遮挡。"""
        assert isinstance(self.root, ConfigEntry)
        visible = self.fields(self.root)
        for group in type(self.root)._cfg_group_fields:
            if not isinstance(supplied := values.get(group), dict):
                continue
            for name in type(self.root.__dict__[group]).model_fields:
                if name in supplied and name not in visible.get(group, {}):
                    self.inputs[group, name] = supplied[name]

    def field_names(self, node: ConfigEntry) -> dict[str, list[str]]:
        return {group: list(fields) for group, fields in self.fields(node).items()}

    def spec(self, node: ConfigEntry, group: str, key: str):
        spec = self.fields(node).get(group, {}).get(key)
        if spec is None:
            raise SessionUnavailable("不能访问该配置字段")
        return spec

    def partial(self, node: ConfigNode) -> bool:
        # 顶层集合与账号集合均只呈现已租用及本连接新增的成员。
        return isinstance(node, ConfigCollection) and (
            node is self.root
            or isinstance(node.parent, ScriptEntry)
            and node is node.parent.users
        )

    def collection_types(self, node: ConfigCollection) -> dict[str, type]:
        types = node.entry_types
        if node is self.root and self.root_types is not None:
            return {key: cls for key, cls in types.items() if cls in self.root_types}
        return types

    @staticmethod
    def initializing(node: ConfigNode) -> bool:
        # add 在 activate 完成后才将成员放入 data。仅激活它的原生事务可访问该对象。
        activation = node._activation
        ctx = config_manager.current
        return bool(
            activation
            and activation.active
            and ctx
            and activation.transaction
            and activation.transaction() is ctx.root
        )

    def signal_class(self, identity: str) -> type[ConfigNode] | None:
        if identity in self.registered:
            return self.registered[identity]
        for node in self.nodes.values():
            if type_key(type(node)) == identity:
                return type(node)
        return find_entry(identity, self.root, self.registered)

    def contains(self, node: ConfigNode, scope: list[Lease]) -> bool:
        # 类订阅会查询多个租约。先确认整条父链属于本租约，再从根向下检查导出。
        collections = []
        while node is not self.root:
            parent = node.parent
            if parent is None or self.visible(parent, node, scope) is not self:
                return False
            if isinstance(parent, ConfigEntry):
                collections.append((parent, node))
            node = parent
        return all(
            any(child is item for item in self.collections(parent).values())
            for parent, child in reversed(collections)
        )

    def handle(self, node: ConfigNode) -> str:
        """句柄跟随实例，包括同一次提交中创建又删除的中间成员。"""
        handle = self.handles.get(id(node))
        if handle is None:
            handle = self.handles[id(node)] = uuid4().hex
            self.nodes[handle] = node
        return handle

    def remember_add(self, collection: ConfigCollection, uid: UUID) -> None:
        # 仅原申请者可读回自己的新增参数。操作被消费或放弃后释放来源标记。
        for op in reversed(collection._current_staged()):
            if op.uid == uid and (args := op.add_arguments) is not None:
                self.additions.add(id(args))
                weakref.finalize(args, self.additions.discard, id(args))
                return

    def record_member(
        self,
        entry: ConfigNode,
        source: CollectionAddArguments | ConfigNode,
        scope: list[Lease],
    ) -> None:
        parent = entry.parent
        if not (
            isinstance(parent, ConfigCollection)
            and self.partial(parent)
            and self.contains(parent, scope)
        ):
            return
        if isinstance(source, CollectionAddArguments):
            # 回执只来自本次调用的创建操作。认领新成员不要求取得旧成员的租约，
            # 宿主方法复制已有成员时仍按来源检查，原申请的载荷可见性另行判断。
            if type(entry) not in self.collection_types(parent).values():
                return
            if source.source_uid is not None and id(source) not in self.additions:
                original = parent.effective.data.get(source.source_uid)
                if original is None or self.visible(parent, original, scope) is None:
                    return
        elif self.visible(parent, source, scope) is None:
            # 替换或重载沿用本次调用中旧实例的可见性。
            return
        member = self.handle(entry)
        self.created.add(member)
        config_manager.on_rollback(lambda: self.created.discard(member))

    def observation(self, event: ConfigEvent, scope: list[Lease]) -> Frame | None:
        """沿用视图权限，仅投递公开值和成员身份，绝不透传新增载荷。"""
        if isinstance(event, FieldChangeEvent):
            spec = self.fields(event.node).get(event.group, {}).get(event.field)
            if (
                spec is None
                or is_virtual_model_field(spec)
                or is_trigger_model_field(spec)
            ):
                return None
            return pack_event(event)
        member = None
        if event.entry is not None:
            owner = self.visible(event.collection, event.entry, scope)
            if owner is None:
                return None
            member = owner.member(event.entry)
        elif not self.complete(event.collection, scope):
            return None
        # 宿主方法内新增的原始载荷可能含私有字段。只向调用端回传它自己的暂存参数。
        return pack_event(
            event,
            member=member,
            include_payload=id(event.add_arguments) in self.additions,
        )

    def sent_event(
        self, node: ConfigNode, item: Frame, scope: list[Lease]
    ) -> ConfigEvent:
        """显式派发沿用当前发送者和输入权限。根集合与运行名单的生命周期信号由原生操作产生。"""
        if isinstance(node, ConfigEntry):
            spec = self.spec(node, item["group"], item["field"])
            if is_virtual_model_field(spec) or is_trigger_model_field(spec):
                raise SessionUnavailable("不能手动派发虚拟字段或触发器事件")
        elif self.partial(node) or self.runtime:
            raise SessionUnavailable("不能手动派发受限集合的结构事件")

        def resolve_member(ref: Frame) -> ConfigNode:
            entry = self.resolve(ref["node"], scope)
            if entry.parent is not node:
                raise SessionUnavailable("事件成员不属于该集合")
            return entry

        return unpack_event(
            node, item, root=self.root, registry=self.registered, member=resolve_member
        )

    def _owners(
        self, node: ConfigNode, scope: list[Lease], *, target: UUID | None = None
    ) -> Callable[[ConfigNode], Lease | None]:
        """单次同步查询共用一份可见范围。只查一个成员时按目标筛选引用。"""
        if not self.partial(node):
            return lambda _: self
        roots = {id(lease.root): lease for lease in scope}
        plan_types = {
            cls for cls in self.root_types or () if issubclass(cls, PlanEntry)
        }
        plans = (
            {uid for lease in scope for uid in lease._plan_ids(target)}
            if plan_types
            else set()
        )

        def owner(member: ConfigNode) -> Lease | None:
            if self.handles.get(id(member)) in self.created:
                return self
            if type(member) in plan_types and member.uid in plans:
                return self
            return roots.get(id(member))

        return owner

    def visible(
        self, node: ConfigNode, member: ConfigNode, scope: list[Lease]
    ) -> Lease | None:
        owner = self._owners(node, scope, target=member.uid)
        return owner(member)

    def complete(self, node: ConfigNode, scope: list[Lease]) -> bool:
        """只有所有真实成员都在本次视图内，才能读写整组顺序和类型。"""
        if not self.partial(node):
            return True
        assert isinstance(node, ConfigCollection)
        owner = self._owners(node, scope)
        return all(owner(member) is not None for member in node.effective.data.values())

    def _read_field(self, node: ConfigEntry, group: str, name: str) -> Any:
        fields, partial = self._access(node)
        if name in fields.get(group, {}):
            return pack(getattr(node.__dict__[group], name))
        if name in (extra := partial.get(group, {})):
            return pack(extra[name])
        if node is self.root and (group, name) in self.inputs:
            value = self.inputs[group, name]
            return pack(value() if callable(value) else value)
        # 未授权的字段只给出声明的占位值，不读取实例或调用插件的自定义工厂。
        if group not in type(node)._cfg_group_fields:
            raise SessionUnavailable("不能访问该配置分组")
        spec = type(node.__dict__[group]).model_fields[name]
        if spec.is_required() or spec.exclude or is_secret_field(spec):
            return "" if spec.annotation is str else None
        factory = spec.default_factory
        if isinstance(factory, type) and issubclass(factory, BaseModel):
            # 只装配静态缺省值。构造整个模型可能执行嵌套的动态工厂。
            defaults = {
                key: field.get_default()
                for key, field in factory.model_fields.items()
                if not field.is_required() and field.default_factory is None
            }
            if len(defaults) != len(factory.model_fields):
                return None
            return pack(assembled_model(factory, defaults, set()), static_default=True)
        return pack(spec.get_default())

    def read(self, data: Frame, scope: list[Lease]) -> Any:
        query = data.get("query")
        node = self.resolve(data["node"], scope, query=query)
        if query == "equals":
            group = self.resolve_group(data, scope)
            return group == unpack(data["other"], type(group), scope=scope)
        if query == "deleted":
            return self.target(node, data).deleted
        if query == "locked":
            return node.is_locked
        if query == "workspace":
            current = node.effective
            if current is node:
                return None
            return next(
                str(key) for key, value in node._workspace.items() if value is current
            )
        source = self.target(node, data)
        if query == "activation":
            return source.activation_state.value
        if query == "persisted":
            return config_manager.is_persisted(source)
        if query == "registered_collection":
            return config_manager.is_registered_collection(source)
        if query == "persist_root":
            return config_manager.is_persist_root(source)
        if query == "file":
            path = config_manager.get_file(source)
            return str(path) if path is not None else None
        if query == "dump":
            return self._dump(node, source, scope, data)
        if isinstance(node, ConfigEntry):
            if query == "fields":
                return self.field_names(node)
            group, name = data["field"]
            if query == "visibility":
                assert isinstance(source, ConfigEntry)
                return source._ui_visibility(group, name).value
            return self._read_field(node, group, name)
        assert isinstance(node, ConfigCollection)
        assert isinstance(source, ConfigCollection)
        if query == "types":
            return {
                name: type_key(cls) for name, cls in self.collection_types(node).items()
            }

        if query in ("item", "get"):
            uid = unpack(data["key"])
            member = source[uid] if query == "item" else source.get(uid)
            if member is not None and (owner := self.visible(node, member, scope)):
                return owner.member(member)
            if query == "item":
                raise KeyError(uid)
            return None
        owner_of = self._owners(node, scope)

        def visible(member: ConfigEntry) -> Frame | None:
            owner = owner_of(member)
            return owner.member(member) if owner is not None else None

        if query == "len":
            if not self.partial(node):
                return len(source)
            return sum(owner_of(member) is not None for member in source.values())
        if query == "order":
            return pack(
                [
                    item
                    for item in source.order
                    if not _retained(source.data[item.uid])
                    and owner_of(source.data[item.uid]) is not None
                ]
            )
        if query == "data":
            return {
                str(uid): state
                for uid, member in source.data.items()
                if not _retained(member) and (state := visible(member))
            }
        if query == "items":
            return [
                (str(uid), state)
                for uid, member in source.items()
                if not _retained(member) and (state := visible(member))
            ]
        raise SessionUnavailable("未知集合查询")

    @staticmethod
    def target(node: ConfigNode, data: Frame) -> ConfigNode:
        # 已经退出的边界与原生过期分组一样，不能获得当前工作区的直写资格。
        if ref := data.get("workspace"):
            return node._workspace.get(UUID(ref), node)
        return node

    def _export_fields(self, node: ConfigEntry) -> tuple[dict, dict]:
        """含受保护嵌套成员的字段仍可按声明导出公开部分，不能整体读写。"""
        fields, partial = self._access(node)
        for group, values in partial.items():
            model = node.__dict__[group]
            raw = None
            for name, authorized in values.items():
                source = model.__dict__[name]
                if _needs_filter(source):
                    # 若账号拥有者进一步收窄了导出，不得从原始分组恢复被裁剪的数据。
                    if raw is None:
                        raw = model.model_dump(mode="python")
                    key = _export_key(type(model), name)
                    if key in raw and _same_task_value(
                        authorized, _authorized_value(source, raw[key])
                    ):
                        fields[group][name] = type(model).model_fields[name]
        return fields, partial

    def _dump(
        self, node: ConfigNode, source: ConfigNode, scope: list[Lease], data: Frame
    ) -> Any:
        options = unpack(data["options"])
        group = data["group"]
        fields = None
        target = source
        if group is not None:
            if isinstance(node, ConfigEntry):
                names, partial = self._export_fields(node)
                fields = names.get(group)
            if fields is None:
                raise SessionUnavailable("不能访问该配置分组")
            target = source.__dict__[group]
        if data["as_json"]:
            raw = json.loads(target.model_dump_json(**options))
        else:
            raw = target.model_dump(**options)
        if fields is not None:
            value = _project_model(
                raw,
                target,
                allowed=fields,
                partial=partial.get(group),
                as_json=data["as_json"] or options.get("mode") == "json",
                by_alias=options.get("by_alias"),
                selection=options,
            )
        else:
            working = ExportContext.from_dump(options.get("context")).use_workspace
            value = self.project(
                node,
                raw,
                scope,
                working=working,
                source=source.effective if working else source,
                exclude=options.get("exclude"),
            )
        if data["as_json"]:
            indent = options.get("indent")
            return json.dumps(
                value,
                ensure_ascii=options.get("ensure_ascii", False),
                indent=indent,
                separators=None if indent is not None else (",", ":"),
            )
        return pack(value)

    def project(
        self,
        node: ConfigNode,
        data: Frame,
        scope: list[Lease],
        *,
        working: bool = False,
        source: ConfigNode | None = None,
        exclude: Any = None,
    ) -> Frame:
        """裁剪真实导出结果，字段与成员的可见范围和挂载视图一致。"""
        if source is None:
            source = node.effective if working else node
        if isinstance(node, ConfigEntry):
            names, partial = self._export_fields(node)
            result = {
                group: _project_model(
                    data[group],
                    source.__dict__[group],
                    allowed=fields,
                    partial=partial.get(group),
                    selection={"exclude": exclude.get(group)}
                    if isinstance(exclude, dict)
                    else None,
                )
                for group, fields in names.items()
                if group in data
            }
            for name, child in self.collections(node).items():
                if name in data:
                    result[name] = self.project(
                        child, data[name], scope, working=working
                    )
            return result
        assert isinstance(node, ConfigCollection)
        assert isinstance(source, ConfigCollection)
        members = {}
        owner_of = self._owners(node, scope)
        for uid, value in data["data"].items():
            entry = source.data.get(UUID(uid))
            if (
                entry is not None
                and not _retained(entry)
                and (owner := owner_of(entry))
            ):
                members[uid] = owner.project(entry, value, scope, working=working)
        return {
            "data": members,
            "order": [row for row in data["order"] if row["uid"] in members],
        }

    def collections(self, node: ConfigEntry) -> dict[str, ConfigCollection]:
        self._project_new_member(node)
        excluded = _private_task_inputs(node, masked=True)
        return {
            name: node.__dict__[name]
            for name in type(node)._cfg_collection_fields
            if not _blocked(excluded, name)
            and id(node.__dict__[name]) not in self.hidden_collections
            and (node is not self.root or self.allowed is None or name in self.allowed)
        }

    def snapshot(self) -> Frame:
        return {"lease": self.key, "tree": self._describe(self.root)}

    def member(self, entry: ConfigNode) -> Frame:
        """单独租用的成员已挂载。其余成员随本次读取返回身份，不推送整棵集合。"""
        if entry is self.root:
            return {"node": self.handle(entry)}
        parent = entry.parent
        assert isinstance(parent, ConfigCollection)
        return {
            **self._describe(entry),
            "parent": self.handle(parent),
            "entry_type": type_key(type(entry)),
        }

    def member_path(self, node: ConfigNode) -> list[Frame]:
        """类观察者可先于成员被读取。沿父链补齐接收本次信号所需的对象。"""
        path = []
        while node is not self.root:
            if isinstance(node, ConfigEntry):
                path.append(self.member(node))
            parent = node.parent
            assert parent is not None
            node = parent
        return list(reversed(path))

    def _describe(self, node: ConfigNode) -> Frame:
        handle = self.handle(node)
        result: Frame = {
            "node": handle,
            "uid": str(node.uid),
            "type": type(node).__name__,
        }
        if isinstance(node, ConfigEntry):
            result["collections"] = {
                name: self._describe(child)
                for name, child in self.collections(node).items()
            }
        elif isinstance(node, ConfigCollection):
            result["types"] = {
                name: register_entry(cls, self.registered)
                for name, cls in self.collection_types(node).items()
            }
        return result
