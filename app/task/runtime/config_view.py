"""宿主按实际对象签发短期句柄。子会话只收到本轮可见值和句柄。"""

from __future__ import annotations

import json
import weakref
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

from app.config import ConfigCollection, ConfigEntry, config_manager
from app.config.core.node import ConfigNode, ExportContext
from app.config.fields import is_trigger_model_field, is_virtual_model_field
from app.config.fields.exposure import _has_opaque_type, is_secret_field
from app.config.signals import CollectionChangeEvent, ConfigEvent, FieldChangeEvent
from app.config.task_fields import _private_task_inputs, _same_task_value, _TaskWrites
from app.config.task_projection import _blocked, _has_projected_reference
from app.execution_session.errors import SessionUnavailable
from app.execution_session.protocol import Frame
from app.models.config import ScriptEntry

from .config_wire import pack, type_key, unpack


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
    # 本轮设备解析可能与账号的持久选择不同，随设备释放而失效。
    device: tuple[UUID, UUID] | None = None
    registered: dict[str, type] = field(default_factory=dict)
    receivers: dict[str, Callable] = field(default_factory=dict)
    guards: dict[str, tuple[ConfigCollection, Callable]] = field(default_factory=dict)
    additions: set[int] = field(default_factory=set)
    created: set[str] = field(default_factory=set)
    hidden_fields: dict[int, set[tuple[str, str]]] = field(default_factory=dict)
    hidden_collections: set[int] = field(default_factory=set)
    inputs: dict[int, Frame] = field(default_factory=dict)
    revision: int = 0
    previous: Frame | None = None

    writes: _TaskWrites = field(init=False)

    def __post_init__(self) -> None:
        self.writes = _TaskWrites(self.root)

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

    def resolve(self, handle: str, *, status_only: bool = False) -> ConfigNode:
        self.check()
        node = self.nodes.get(handle)
        if node is None:
            raise SessionUnavailable("配置节点已失效")
        if status_only:
            # 删除信号仍可观察原节点状态。字段、导出和写操作始终要求节点仍在授权树中。
            return node
        if node.deleted:
            from app.config.errors import DeletedNodeError

            raise DeletedNodeError(node.uid)
        current = node
        while current is not self.root:
            parent = current.parent
            if isinstance(parent, ConfigCollection):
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

    def restrict_projection(
        self, projection: Frame, node: ConfigEntry | None = None
    ) -> None:
        """按实例限制按需读、写、导出和信号，避免子节点绕过初次导出。"""
        if node is None:
            node = self.root
        hidden = self.hidden_fields.setdefault(id(node), set())
        for group, names in _fields(
            node, self.allowed if node is self.root else None
        ).items():
            for name, spec in names.items():
                if (
                    not is_virtual_model_field(spec)
                    and not is_trigger_model_field(spec)
                    and name not in projection.get(group, {})
                ):
                    hidden.add((group, name))
        for group, name in type(node)._cfg_ref_specs:
            value = node.effective.__dict__[group].__dict__.get(name)
            if isinstance(value, UUID) and not _has_projected_reference(
                projection, group, name, value
            ):
                hidden.add((group, name))
        # 启动快照单独携带根输入。成员尚未挂载，保留其已裁剪的动态输入。
        if node is not self.root:
            inputs = {}
            for group in node._cfg_group_fields:
                for name, spec in type(node.__dict__[group]).model_fields.items():
                    if name in projection.get(group, {}) and _has_opaque_type(
                        spec.annotation
                    ):
                        inputs.setdefault(group, {})[name] = projection[group][name]
            if inputs:
                self.inputs[id(node)] = inputs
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

    def fields(self, node: ConfigEntry) -> dict:
        fields = _fields(node, self.allowed if node is self.root else None)
        for group, name in self.hidden_fields.get(id(node), ()):
            fields.get(group, {}).pop(name, None)
        return fields

    def spec(self, node: ConfigEntry, group: str, key: str):
        spec = self.fields(node).get(group, {}).get(key)
        if spec is None:
            raise SessionUnavailable("不能访问该配置字段")
        return spec

    def partial(self, node: ConfigNode) -> bool:
        return isinstance(self.root, ScriptEntry) and node is self.root.users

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

    def signal_class(self, identity: str) -> type[ConfigNode]:
        if identity in self.registered:
            return self.registered[identity]
        for node in self.nodes.values():
            if type_key(type(node)) == identity:
                return type(node)
        raise SessionUnavailable("配置类型不属于当前租约")

    def contains(self, node: ConfigNode) -> bool:
        # 类订阅可能先于成员创建。沿真实父链验证，不能越过未授权的账号集合。
        while node is not self.root:
            parent = node.parent
            if parent is None or self.partial(parent) and not self.owns(node):
                return False
            if isinstance(parent, ConfigEntry) and id(node) not in self.handles:
                return False
            node = parent
        return True

    def handle(self, node: ConfigNode) -> str:
        """句柄跟随实例，包括同一次提交中创建又删除的中间成员。"""
        handle = self.handles.get(id(node))
        if handle is None:
            handle = self.handles[id(node)] = uuid4().hex
            self.nodes[handle] = node
        return handle

    def owns(self, entry: ConfigNode | None) -> bool:
        return entry is not None and self.handles.get(id(entry)) in self.created

    def remember_add(self, collection: ConfigCollection, uid: UUID) -> None:
        # 仅原申请者可读回自己的新增参数。操作被消费或放弃后释放来源标记。
        for op in reversed(collection._current_staged()):
            if op.uid == uid and (args := op.add_arguments) is not None:
                self.additions.add(id(args))
                weakref.finalize(args, self.additions.discard, id(args))
                return

    def record_member(self, event: ConfigEvent) -> None:
        if (
            isinstance(event, CollectionChangeEvent)
            and self.partial(event.collection)
            and id(event.add_arguments) in self.additions
            and event.entry is not None
        ):
            member = self.handle(event.entry)
            self.created.add(member)
            config_manager.on_rollback(lambda: self.created.discard(member))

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
                source: Frame = {}
                if self.initializing(event.node) and isinstance(
                    event.node.parent, ConfigCollection
                ):
                    source["initial"] = self._describe(event.node)
                    source["parent"] = self.handle(event.node.parent)
                    source["entry_type"] = type_key(type(event.node))
                return {
                    **source,
                    "kind": event.kind,
                    "group": event.group,
                    "field": event.field,
                    "values": pack((event.old_value, event.value)),
                }
            except TypeError:
                return None
        if self.partial(event.collection) and not self.owns(event.entry):
            return None
        addition = None
        if (args := event.add_arguments) is not None:
            # 宿主方法内的新增没有调用端暂存。只传复制元数据，原始载荷可能含私有字段。
            addition = {
                "payload": pack(args.payload) if id(args) in self.additions else None,
                "by_name": isinstance(args.entry_type, str),
                "uid": pack(args.uid),
                "source_uid": pack(args.source_uid),
                "regenerate_uuids": args.regenerate_uuids,
            }
        return {
            "addition": addition,
            "kind": event.kind,
            "uid": str(event.uid) if event.uid else None,
            "member": self.handle(event.entry) if event.entry is not None else None,
            "type": type_key(event.entry_type) if event.entry_type else None,
            "orders": pack((event.old_order, event.order)),
            "reloaded": pack(event.reloaded_uids),
        }

    def visible(
        self, node: ConfigCollection, member: ConfigEntry, scope: list[Lease]
    ) -> Lease | None:
        """局部账号集合只包含本连接创建的成员及当前调用实际租用的账号。"""
        if not node._visible(member):
            return None
        if not self.partial(node) or self.owns(member):
            return self
        return next((lease for lease in scope if lease.root is member), None)

    def read(self, data: Frame, scope: list[Lease]) -> Any:
        query = data.get("query")
        node = self.resolve(
            data["node"],
            status_only=query
            in ("deleted", "locked", "activation", "persisted", "persist_root"),
        )
        if query == "deleted":
            return node.deleted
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
        if query == "persist_root":
            return config_manager.is_persist_root(source)
        if query == "dump":
            return self._dump(node, source, scope, data)
        if isinstance(node, ConfigEntry):
            group, name = data["field"]
            self.spec(node=node, group=group, key=name)
            if node is self.root and group == "game" and self.device is not None:
                game_id, device_id = self.device
                binding = {
                    "game_id": game_id,
                    "device_id": device_id,
                    "unavailable_reason": "",
                }
                if name in binding:
                    return pack(binding[name])
            return pack(getattr(node.__dict__[group], name))
        assert isinstance(node, ConfigCollection)
        assert isinstance(source, ConfigCollection)
        if query == "types":
            return {name: type_key(cls) for name, cls in source.entry_types.items()}

        def visible(member: ConfigEntry) -> str | None:
            owner = self.visible(node, member, scope)
            return owner.handle(member) if owner is not None else None

        if query == "len" and not self.partial(node):
            return len(source)
        if query in ("order", "data"):
            if query == "data":
                return {
                    str(uid): key
                    for uid, member in source.data.items()
                    if (key := visible(member))
                }
            return pack(
                [
                    item
                    for item in source.order
                    if visible(source.data[item.uid]) is not None
                ]
            )
        if query in ("items", "len"):
            items = [
                (str(uid), key)
                for uid, member in source.items()
                if (key := visible(member))
            ]
            return len(items) if query == "len" else items
        if query in ("item", "get"):
            uid = unpack(data["key"])
            member = source[uid] if query == "item" else source.get(uid)
            handle = visible(member) if member is not None else None
            if query == "item" and handle is None:
                raise KeyError(uid)
            return handle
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
        options = unpack(data["options"])
        if isinstance(context := options.get("context"), dict):
            options["context"] = ExportContext(**context)
        group = data["group"]
        if group is not None:
            if not isinstance(node, ConfigEntry) or group not in self.fields(node):
                raise SessionUnavailable("不能访问该配置分组")
            target = source.__dict__[group]
        else:
            target = source
        if data["as_json"]:
            raw = json.loads(target.model_dump_json(**options))
        else:
            raw = target.model_dump(**options)
        if group is not None:
            value = self.project(node, {group: raw}, scope)[group]
        else:
            working = ExportContext.from_dump(options.get("context")).use_workspace
            value = self.project(
                node,
                raw,
                scope,
                working=working,
                source=source.effective if working else source,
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
    ) -> Frame:
        """裁剪真实导出结果，字段与成员的可见范围和挂载视图一致。"""
        if isinstance(node, ConfigEntry):
            result = {
                group: {
                    key: value for key, value in data[group].items() if key in fields
                }
                for group, fields in self.fields(node).items()
                if group in data
            }
            for name in node._cfg_collection_fields:
                child = node.__dict__[name]
                if name in data and id(child) in self.handles:
                    result[name] = self.project(
                        child, data[name], scope, working=working
                    )
            return result
        assert isinstance(node, ConfigCollection)
        if source is None:
            source = node.effective if working else node
        assert isinstance(source, ConfigCollection)
        members = {}
        for uid, value in data["data"].items():
            entry = source.data.get(UUID(uid))
            if entry is not None and (owner := self.visible(node, entry, scope)):
                members[uid] = owner.project(entry, value, scope, working=working)
        return {
            "data": members,
            "order": [row for row in data["order"] if row["uid"] in members],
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
            "tree": view,
        }

    def _describe(self, node: ConfigNode) -> Frame:
        handle = self.handle(node)
        result: Frame = {
            "node": handle,
            "uid": str(node.uid),
            "type": type(node).__name__,
        }
        if isinstance(node, ConfigEntry):
            fields = self.fields(node)
            if id(node) in self.inputs:
                result["inputs"] = self.inputs[id(node)]
            # 结构回执只携带字段范围。字段值和导出在真实调用点读取，工作值不进共享代理。
            result["fields"] = {name: list(specs) for name, specs in fields.items()}
            excluded = _private_task_inputs(node, masked=True)
            result["collections"] = {
                name: self._describe(node.__dict__[name])
                for name in type(node)._cfg_collection_fields
                if not _blocked(excluded, name)
                and id(node.__dict__[name]) not in self.hidden_collections
                and (
                    node is not self.root
                    or self.allowed is None
                    or name in self.allowed
                )
            }
        elif isinstance(node, ConfigCollection):
            collection = node.effective
            result["types"] = {}
            for name, cls in collection._entry_types.items():
                # 身份来自租约内实际声明的类，不按对端传入的路径导入插件。
                identity = type_key(cls)
                self.registered[identity] = cls
                result["types"][name] = identity
            result["partial"] = self.partial(node)
            result["members"] = [
                self._describe(collection.data[x.uid])
                for x in collection.order
                if self.visible(node, collection.data[x.uid], []) is not None
            ]
        return result
