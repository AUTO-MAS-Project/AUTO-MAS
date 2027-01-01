"""宿主按实际对象签发短期句柄。子会话只收到本轮可见值和句柄。"""

from __future__ import annotations

import weakref
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

from app.config import ConfigCollection, ConfigEntry, ConfigGroup, config_manager
from app.config.core.dual_key import DualKeyEntry
from app.config.core.node import ConfigNode
from app.config.fields import is_trigger_model_field, is_virtual_model_field
from app.config.signals import CollectionAddArguments, ConfigEvent, FieldChangeEvent
from app.config.task_fields import (
    _TaskWrites,
    authorized_collections,
    authorized_fields,
    can_read_credential,
)
from app.config.task_projection import dump_for_task, safe_placeholder
from app.execution_session.errors import SessionUnavailable
from app.execution_session.protocol import Frame
from app.models.config import ScriptEntry, UserEntry
from app.models.config.game import GameEntry
from app.models.config.plan import PlanEntry
from app.models.task import TaskScriptItem

from .config_wire import (
    find_entry,
    pack,
    pack_event,
    register_entry,
    type_key,
    unpack,
    unpack_event,
)


def _copy_cold(entry: ConfigEntry) -> ConfigEntry:
    copy = entry.model_copy()
    for name in type(copy)._cfg_group_fields:
        group = copy.__dict__[name].model_copy()
        object.__setattr__(group, "_entry", copy)
        object.__setattr__(copy, name, group)
    return copy


def _retained(entry: ConfigEntry) -> bool:
    # 双键集合的墓碑只用于宿主持久化。事务中移除的普通节点仍可从已发布视图读取。
    return isinstance(entry, DualKeyEntry) and entry._tombstone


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
    # 宿主校验生成的冷态对象仅签发轻量句柄，按需读写，不搬运整份配置。
    cold: dict[str, ConfigEntry] = field(default_factory=dict)
    registered: dict[str, type] = field(default_factory=dict)
    receivers: dict[str, Callable] = field(default_factory=dict)
    guards: dict[str, tuple[ConfigCollection, Callable]] = field(default_factory=dict)
    additions: set[int] = field(default_factory=set)
    created: set[str] = field(default_factory=set)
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
        if status_only or handle in self.cold:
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

    def _reference_entries(self, node: ConfigNode) -> Iterator[ConfigEntry]:
        """只遍历本租约拥有的配置。账号由各自的租约提供计划引用。"""
        if isinstance(node, ConfigEntry):
            if type(node)._cfg_ref_specs:
                yield node
            for child in self.collections(node).values():
                yield from self._reference_entries(child)
            return
        assert isinstance(node, ConfigCollection)
        members = node.effective.data
        if self.partial(node):
            for key in self.created:
                item = self.nodes[key]
                if item.parent is node and members.get(item.uid) is item:
                    yield from self._reference_entries(item)
            return
        for entry in members.values():
            if node._visible(entry):
                yield from self._reference_entries(entry)

    def _plan_ids(self, target: UUID | None) -> Iterator[UUID]:
        """保留租用时已交付的计划。新引用只在本次查询所在的宿主工作区中生效。"""
        if target is None:
            yield from self.initial_plans
        elif target in self.initial_plans:
            yield target
            return
        if self.runtime:
            return
        for entry in self._reference_entries(self.root):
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

    def is_cold(self, node: ConfigNode) -> bool:
        return self.handles.get(id(node), "") in self.cold

    def register_cold(self, entry: ConfigEntry, source: ConfigEntry) -> Frame:
        handle = self.handle(entry)
        self.cold[handle] = source
        return {
            "node": handle,
            "uid": str(entry.uid),
            "type": type(entry).__name__,
            "fields_set": self.fields_set(entry),
        }

    def retire_cold(self, handles: Iterable[str]) -> None:
        for key in handles:
            if key in self.cold:
                self.cold.pop(key, None)
                if (node := self.nodes.pop(key, None)) is not None:
                    self.handles.pop(id(node), None)

    def fields(self, node: ConfigEntry) -> dict:
        origin = self.cold.get(self.handles.get(id(node), ""), node)
        return authorized_fields(
            node,
            allowed=self.allowed if origin is self.root else None,
        )

    def fields_set(self, entry: ConfigEntry) -> Frame:
        allowed = self.fields(entry)
        return {
            "groups": sorted(entry.model_fields_set.intersection(allowed)),
            "supplied": {
                group: sorted(
                    entry.__dict__[group].model_fields_set.intersection(fields)
                )
                for group, fields in allowed.items()
                if entry.__dict__[group].model_fields_set.intersection(fields)
            },
        }

    def check_fields_set(
        self,
        entry: ConfigEntry,
        *,
        groups: set[str] | None = None,
        supplied: dict[str, list[str] | set[str]] | None = None,
    ) -> None:
        allowed = self.fields(entry)
        if groups is None:
            groups = entry.model_fields_set.intersection(type(entry)._cfg_group_fields)
        if supplied is None:
            supplied = {
                gname: entry.__dict__[gname].model_fields_set
                for gname in type(entry)._cfg_group_fields
                if entry.__dict__[gname].model_fields_set
            }
        if not groups.issubset(allowed) or any(
            gname not in allowed or not set(names).issubset(allowed[gname])
            for gname, names in supplied.items()
        ):
            raise SessionUnavailable("不能访问该配置字段")

    def sync_fields_set(self, entry: ConfigEntry, state: Frame) -> None:
        groups = set(state.get("groups", ()))
        supplied = state.get("supplied", {})
        self.check_fields_set(entry, groups=groups, supplied=supplied)
        entry.model_fields_set.clear()
        entry.model_fields_set.update(groups)
        for gname in type(entry)._cfg_group_fields:
            group = entry.__dict__[gname]
            group.model_fields_set.clear()
            group.model_fields_set.update(supplied.get(gname, ()))

    def set_inputs(self, values: Frame) -> None:
        """只补充宿主提供的只读输入，受管字段始终访问原对象。"""
        root = self.root
        assert isinstance(root, ConfigEntry)
        visible = self.fields(root)
        for group in type(root)._cfg_group_fields:
            if isinstance(supplied := values.get(group), dict):
                for name in type(root.__dict__[group]).model_fields:
                    if name in supplied and name not in visible.get(group, {}):
                        self.inputs[group, name] = supplied[name]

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
        if name in self.fields(node).get(group, {}):
            return pack(getattr(node.__dict__[group], name))
        if node is self.root and (group, name) in self.inputs:
            value = self.inputs[group, name]
            return pack(value() if callable(value) else value)
        if group not in type(node)._cfg_group_fields:
            raise SessionUnavailable("不能访问该配置分组")
        spec = type(node.__dict__[group]).model_fields[name]
        # 只有当前账号或设备的根租约可按需只读其运行凭据。凭据不进入导出和启动帧。
        if (
            node is self.root
            and isinstance(node, (UserEntry, GameEntry))
            and can_read_credential(node, group, name)
        ):
            return pack(getattr(node.__dict__[group], name))
        # 未授权的字段只给出声明的占位值，不读取实例或调用插件的自定义工厂。
        return pack(safe_placeholder(spec))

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

    def _dump(
        self, node: ConfigNode, source: ConfigNode, scope: list[Lease], data: Frame
    ) -> Any:
        group = data["group"]
        if group is not None and (
            not isinstance(node, ConfigEntry) or group not in self.fields(node)
        ):
            raise SessionUnavailable("不能访问该配置分组")
        target = source
        if (
            isinstance(node, ConfigEntry)
            and self.is_cold(node)
            and (state := data.get("fields_set")) is not None
        ):
            assert isinstance(source, ConfigEntry)
            target = _copy_cold(source)
            self.sync_fields_set(target, state)
        ancestors = {
            id(lease.root): lease
            for lease in scope
            if isinstance(lease.root, ConfigEntry) and lease.current()
        }
        value = dump_for_task(
            node,
            target,
            group=group,
            access=self,
            owners=lambda lease, collection: lease._owners(collection, scope),
            options=unpack(data["options"]),
            as_json=data["as_json"],
            ancestor=lambda entry: ancestors.get(id(entry)),
        )
        return pack(value)

    def collections(self, node: ConfigEntry) -> dict[str, ConfigCollection]:
        origin = self.cold.get(self.handles.get(id(node), ""), node)
        return authorized_collections(
            node,
            allowed=self.allowed if origin is self.root else None,
        )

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
