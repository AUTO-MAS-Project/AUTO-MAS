"""L2 配置条目 ``ConfigEntry``：由若干 ConfigGroup 组成的单配置单元。"""

from __future__ import annotations

import inspect
import weakref
from collections.abc import Sequence
from contextlib import nullcontext
from functools import wraps
from pathlib import Path
from typing import (
    Annotated,
    Any,
    ClassVar,
    Iterator,
    Self,
    cast,
    get_args,
    get_origin,
)
from uuid import UUID

from pydantic import (
    BaseModel,
    Field,
    PrivateAttr,
    SerializationInfo,
    ValidationError,
    model_serializer,
    model_validator,
)
from pydantic.fields import FieldInfo
from pydantic_core.core_schema import SerializerFunctionWrapHandler

from app.utils import get_logger

from ..errors import ConfigAggregateError, DeletedNodeError
from ..fields import (
    DeclarativeBlock,
    HostBlock,
    HostBlockName,
    NestedCollectionMarker,
    PluginBlock,
    RefDeleteAction,
    RefField,
    UiBlock,
    UiHintsMap,
    UiSection,
    UiStep,
    UiVisibility,
    UiVisibilitySpec,
    Virtual,
    is_reactive_model_field,
    is_trigger_model_field,
    is_virtual_model_field,
    parse_field_path,
)
from ..fields.encrypted import EncryptedValue
from ..fields.hints import (
    ComponentHint,
    OptionHint,
    OptionValue,
    TriggerUiState,
    UiTablesList,
    hint_for_field,
    migrate_legacy_fields,
    omit_masked_placeholders,
    show_when_spec_for_field,
    visibility_spec_for_field,
)
from ..fields.ref import validate_trigger_command
from ..shortcuts import virtual_field
from ..signals import FieldChangeEvent
from ..task_fields import (
    _capture_task_values,
    _check_task_access,
    _checked_task_changes,
    _in_temporary_binding,
    _same_task_value,
    _TaskField,
    _under_task_writes,
)
from .collection import ConfigCollection
from .group import ConfigGroup, ConfigTableColumn
from .manager import TransactionContext, config_manager
from .node import ConfigNode, ExportContext, NodeState, _ActivationState
from .staging import StagedOp, StageKind

logger = get_logger("配置激活")


class _RefReceiver:
    """单 ref 字段的目标失效接收者；包装与 deleted 守卫沿用统一信号机制。"""

    def __init__(
        self, entry: "ConfigEntry", group: str, field: str, spec: RefField
    ) -> None:
        self.__self__ = entry
        self._group = group
        self._field = field
        self._spec = spec

    async def __call__(self, sender: object, event: object) -> None:
        kind = getattr(event, "kind", None)
        if kind not in ("remove", "reload_type", "replace_type"):
            return
        entry = self.__self__
        group = entry.effective.__dict__.get(self._group)
        if not isinstance(group, ConfigGroup):
            return
        text = str(group.__dict__.get(self._field))
        if text in self._spec.allow_values:
            return
        try:
            uid = UUID(text)
        except ValueError:
            return
        if kind == "reload_type":
            if uid not in (getattr(event, "reloaded_uids", None) or ()):
                return
        elif str(uid) != str(getattr(event, "uid", "")):
            return
        if kind != "remove" and self._spec.normalize(uid) == uid:
            return
        if self._spec.on_delete == RefDeleteAction.RESTRICT:
            raise RuntimeError(
                f"ref {self._group}.{self._field} 处于 restrict，禁止使引用目标失效"
            )
        if self._spec.on_delete == RefDeleteAction.SET_DEFAULT:
            entry._stage(
                StagedOp.field_set(self._group, self._field, self._spec.default)
            )
            await entry.commit()
            return
        if self._spec.on_delete == RefDeleteAction.CASCADE:
            parent = entry.parent
            if not isinstance(parent, ConfigCollection):
                raise TypeError(
                    f"ref {self._group}.{self._field}: "
                    f"on_delete=CASCADE 仅适用于 Collection 成员 Entry"
                )
            parent.remove(entry.uid)
            await parent.commit()
            return
        if self._spec.on_delete == RefDeleteAction.CUSTOM:
            callback = self._spec.on_delete_callback
            if isinstance(callback, str):
                callback = getattr(entry, callback)
            result = callback(entry, event)  # type: ignore[misc]
            if inspect.isawaitable(result):
                await result


class ConfigEntry(ConfigNode):
    """L2 配置条目；文档形状 = 各 Group 字段顶层嵌套。"""

    # 类级规格（每子类独立）
    # [已弃用，待移除] 仅兼容旧专项声明；动态 UI 统一自动保存，不再读取此值。
    ui_auto_save: ClassVar[bool] = False
    ui_steps: ClassVar[tuple[UiStep, ...]] = ()
    ui_sections: ClassVar[dict[str, UiSection]] = {}
    ui_blocks: ClassVar[tuple[UiBlock, ...] | None] = None
    _cfg_host_operations: ClassVar[dict[str, Any]] = {}
    _cfg_group_fields: ClassVar[tuple[str, ...]] = ()
    _task_host_private_groups: ClassVar[frozenset[str]] = frozenset()
    _cfg_collection_fields: ClassVar[tuple[str, ...]] = ()
    _cfg_virtual_specs: ClassVar[dict[tuple[str, str], str]] = {}
    _cfg_trigger_specs: ClassVar[dict[tuple[str, str], str]] = {}
    _cfg_ref_specs: ClassVar[dict[tuple[str, str], RefField]] = {}
    _cfg_ui_hints: ClassVar[UiHintsMap] = {}
    _cfg_ui_tables: ClassVar[UiTablesList] = []
    _cfg_ui_visibility: ClassVar[dict[tuple[str, str | None], UiVisibilitySpec]] = {}
    # 分组级实时显隐：{group: {字段路径: 允许值}}
    _cfg_ui_show_when: ClassVar[dict[str, dict[str, tuple[OptionValue, ...]]]] = {}

    @model_validator(mode="before")
    @classmethod
    def _prepare_input(cls, value: Any) -> Any:
        return omit_masked_placeholders(cls, migrate_legacy_fields(cls, value))

    class Ui(ConfigGroup):
        """前端组件与布局提示。"""

        hints: Virtual[UiHintsMap] = None
        tables: Virtual[UiTablesList] = None
        steps: Virtual[list[UiStep]] = None
        sections: Virtual[dict[str, UiSection]] = None

    ui: Annotated[Ui, _TaskField.HOST] = Field(default_factory=Ui)

    # activate 后钉住的 ref 接收者；wrapped 由 receiver.__signal_wrappers__ 挂住
    _ref_receivers: list[object] = PrivateAttr(default_factory=list)

    def __init__(
        self,
        *,
        parent: ConfigNode | None = None,
        uid: UUID | str | None = None,
        payload: dict[str, Any] | None = None,
        file: Path | None = None,
        _activation: _ActivationState | None = None,
        **field_values: object,
    ) -> None:
        # 未激活导入（官方）：field_values 承接 model_validate 注入的字段（如 info=/data=），
        # 转发给 BaseModel 冷态填充（FastAPI Body）；热化仍走 activate，不在此完成。
        super().__init__(**field_values)
        self._parent_ref = weakref.ref(parent) if parent is not None else None
        if payload is not None and file is not None:
            raise ValueError("payload 与 file 互斥")
        # 登记前确定最终 UUID，激活只加载字段。
        if uid is not None:
            self._uid = uid if isinstance(uid, UUID) else UUID(uid)
        if file is not None:
            config_manager.register_root(self, file)
        self._pending_payload = payload
        if _activation is None and parent is not None:
            _activation = parent._activation
        self._activation = (
            _activation if _activation is not None and _activation.active else None
        )

    @classmethod
    def build(
        cls,
        *,
        parent: ConfigNode | None = None,
        uid: UUID | str | None = None,
        payload: dict[str, Any] | None = None,
        file: Path | None = None,
        **field_values: object,
    ) -> Self:
        """类型友好的构造入口。

        Pydantic 插件会为具体子类合成仅含模型字段的 ``__init__``，导致 ``uid`` /
        ``payload`` / ``file`` / ``parent`` 在类型检查中「不存在」。运行时仍可用
        ``Cls(...)``；需要完整构造参数且通过类型检查时请用 ``Cls.build(...)``。
        """
        self = object.__new__(cls)
        ConfigEntry.__init__(
            self,
            parent=parent,
            uid=uid,
            payload=payload,
            file=file,
            **cast("dict[str, Any]", field_values),
        )
        return self

    # ──────────────── 类级规格收集 ────────────────

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs: object) -> None:
        super().__pydantic_init_subclass__(**kwargs)
        cls._cfg_host_operations = {
            key: method.__config_host_operation__
            for key, method in inspect.getmembers_static(cls, inspect.isfunction)
            if hasattr(method, "__config_host_operation__")
        }
        # 在覆写入口处分派，避免对端又执行一遍专项的准备、校验和文件操作。
        if (override := cls.__dict__.get("update")) is not None:

            @wraps(override)
            async def update(self, other, *, check_visibility=True):
                if self._remote is not None:
                    return await self._remote.update(
                        self, other, check_visibility=check_visibility
                    )
                return await override(self, other, check_visibility=check_visibility)

            setattr(cls, "update", update)

        if (validate := cls.__dict__.get("validate_update")) is not None:

            @wraps(validate)
            def validate_update(self, data):
                if self._remote is not None:
                    return self._remote.validate(self, data)
                return validate(self, data)

            setattr(cls, "validate_update", validate_update)

        group_fields: list[str] = []
        collection_fields: list[str] = []
        ref_specs: dict[tuple[str, str], RefField] = {}
        tables_by_cls: dict[type, list[str]] = {}
        ui_hints: UiHintsMap = {}
        ui_visibility: dict[tuple[str, str | None], UiVisibilitySpec] = {}
        ui_show_when: dict[str, dict[str, tuple[OptionValue, ...]]] = {}

        for fname, finfo in cls.model_fields.items():
            ann = finfo.annotation
            origin = get_origin(ann) or ann
            if isinstance(ann, type) and issubclass(ann, ConfigGroup):
                group_fields.append(fname)
                if fname == "ui":
                    continue
                group_visibility = visibility_spec_for_field(finfo)
                if group_visibility is not None:
                    ui_visibility[(fname, None)] = group_visibility
                group_show_when = show_when_spec_for_field(finfo)
                if group_show_when is not None:
                    ui_show_when[fname] = group_show_when
                # 同一 ConfigTableColumn 子类的多个字段 = 一表多列
                if issubclass(ann, ConfigTableColumn) and ann is not ConfigTableColumn:
                    tables_by_cls.setdefault(ann, []).append(fname)
                group_hints: list[ComponentHint] = []
                for sub_name, sub_info in ann.model_fields.items():
                    key = (fname, sub_name)
                    refs = [
                        m
                        for m in getattr(sub_info, "metadata", ())
                        if isinstance(m, RefField)
                    ]
                    if len(refs) > 1:
                        raise TypeError(
                            f"{cls.__name__}.{fname}.{sub_name}: "
                            f"同一字段只能声明一个 ref()，收到 {len(refs)} 个"
                        )
                    if refs:
                        ref_specs[key] = refs[0]
                    if (
                        is_trigger_model_field(sub_info)
                        and sub_info.annotation != UUID | None
                    ):
                        raise TypeError(
                            f"{cls.__name__}.{fname}.{sub_name} 须声明为 Trigger"
                        )
                    vis = visibility_spec_for_field(sub_info)
                    if vis is not None:
                        if key in ui_visibility:
                            raise TypeError(
                                f"{cls.__name__}.{fname}.{sub_name}: UI 显隐重复声明"
                            )
                        ui_visibility[key] = vis
                    group_hints.append(
                        hint_for_field(
                            sub_name,
                            sub_info,
                            is_trigger=is_trigger_model_field(sub_info),
                        )
                    )
                if group_hints:
                    ui_hints[fname] = group_hints
            elif isinstance(origin, type) and issubclass(origin, ConfigCollection):
                if not any(
                    isinstance(m, NestedCollectionMarker) for m in finfo.metadata
                ):
                    raise TypeError(
                        f"{cls.__name__}.{fname}: 嵌套 Collection 必须用 collection() 声明"
                    )
                collection_fields.append(fname)

        virtual_specs: dict[tuple[str, str], str] = {}
        trigger_specs: dict[tuple[str, str], str] = {}
        for attr_name in dir(cls):
            try:
                member = getattr(cls, attr_name)
            except AttributeError:
                continue
            vb = getattr(member, "__virtual_field_binding__", None)
            if vb is not None:
                key = (vb.group, vb.field_name)
                if key in virtual_specs:
                    raise TypeError(
                        f"{cls.__name__}: 虚拟字段 {vb.group}.{vb.field_name} "
                        f"重复绑定（{virtual_specs[key]!r} 与 {vb.getter!r}）"
                    )
                virtual_specs[key] = vb.getter
            tb = getattr(member, "__trigger_field_binding__", None)
            if tb is not None:
                key = (tb.group, tb.field_name)
                if key in trigger_specs:
                    raise TypeError(
                        f"{cls.__name__}: 触发器 {tb.group}.{tb.field_name} "
                        f"重复绑定（{trigger_specs[key]!r} 与 {tb.handler!r}）"
                    )
                trigger_specs[key] = tb.handler
            ub = getattr(member, "__ui_visibility_binding__", None)
            if ub is not None:
                key = (ub.group, ub.field_name)
                if key in ui_visibility:
                    raise TypeError(
                        f"{cls.__name__}.{ub.group}.{ub.field_name}: "
                        f"UI 显隐重复绑定（已有 {ui_visibility[key]!r}，又见 {ub.getter!r}）"
                    )
                ui_visibility[key] = ub.getter

        cls._cfg_group_fields = tuple(group_fields)
        cls._cfg_collection_fields = tuple(collection_fields)
        cls._cfg_ref_specs = ref_specs
        cls._cfg_virtual_specs = virtual_specs
        cls._cfg_trigger_specs = trigger_specs
        cls._cfg_ui_hints = ui_hints
        cls._cfg_ui_visibility = ui_visibility
        cls._cfg_ui_show_when = ui_show_when
        cls._cfg_ui_tables = [
            {
                "key": col_cls._table_key,
                "columns": columns,
                "rows": list(col_cls.model_fields.keys()),
                "transpose": bool(col_cls._table_transpose),
            }
            for col_cls, columns in tables_by_cls.items()
        ]
        cls._validate_ui_flow()

    @classmethod
    def _validate_ui_flow(cls) -> None:
        block_by_group = cls._validate_ui_blocks()
        steps = {step.key for step in cls.ui_steps}
        if len(steps) != len(cls.ui_steps):
            raise ValueError(f"{cls.__name__}: ui_steps 的 key 重复")
        for key, section in cls.ui_sections.items():
            prefix, _, name = key.partition(":")
            if prefix not in ("group", "table") or not name.strip() or ":" in name:
                raise ValueError(
                    f"{cls.__name__}: 分区须为 group:<Name> 或 table:<Name>，收到 {key!r}"
                )
            if section.step is not None and section.step not in steps:
                raise ValueError(
                    f"{cls.__name__}: 分区 {key!r} 引用了未知步骤 {section.step!r}"
                )

        def declared_field(path: str) -> FieldInfo:
            group, name = parse_field_path(path)
            if group in cls._cfg_ui_hints:
                fields = cast(
                    type[ConfigGroup], cls.model_fields[group].annotation
                ).model_fields
                if name in fields:
                    return fields[name]
            raise ValueError(f"{cls.__name__}: 未声明的字段路径 {path!r}")

        for group, hints in cls._cfg_ui_hints.items():
            for hint in hints:
                for path in hint.get("depends_on", {}).values():
                    if path != "$uid":
                        declared_field(path)
                for path in hint.get("show_when", {}):
                    declared_field(path)
                action = hint.get("action_ref")
                if action is None:
                    continue
                if action in ("@header", "@config_source"):
                    if not is_trigger_model_field(
                        declared_field(f"{group}.{hint['field']}")
                    ):
                        raise ValueError(
                            f"{cls.__name__}: action_ref {action!r} 只能声明在 Trigger 字段上"
                        )
                    continue
                if not is_trigger_model_field(declared_field(action)):
                    raise ValueError(
                        f"{cls.__name__}: action_ref {action!r} 须指向 Trigger 字段"
                    )
                if block_by_group and block_by_group.get(group) != block_by_group.get(
                    parse_field_path(action)[0]
                ):
                    raise ValueError(
                        f"{cls.__name__}: action_ref {action!r} 须与 {group} 位于同一区块"
                    )

        for rule in cls._cfg_ui_show_when.values():
            for path in rule:
                declared_field(path)

    @classmethod
    def _validate_ui_blocks(cls) -> dict[str, int]:
        blocks = cls.ui_blocks
        block_by_group: dict[str, int] = {}
        if blocks is None:
            return block_by_group
        if not isinstance(blocks, Sequence) or not blocks:
            raise ValueError(f"{cls.__name__}: ui_blocks 须为非空序列")
        if cls.ui_steps or any(
            section.step is not None for section in cls.ui_sections.values()
        ):
            raise ValueError(
                f"{cls.__name__}: ui_blocks 不能与 ui_steps 或分区步骤共用"
            )

        host_names = get_args(HostBlockName.__value__)
        hosts: set[HostBlockName] = set()
        pages: set[str] = set()
        for index, block in enumerate(blocks):
            if isinstance(block, HostBlock):
                if block.name not in host_names or block.name in hosts:
                    raise ValueError(
                        f"{cls.__name__}: 未知或重复的 HostBlock {block.name!r}"
                    )
                hosts.add(block.name)
                continue
            if isinstance(block, DeclarativeBlock):
                groups = block.groups
                if not groups:
                    raise ValueError(f"{cls.__name__}: DeclarativeBlock 须声明分组")
            elif isinstance(block, PluginBlock):
                if not block.page_id.strip() or block.page_id in pages:
                    raise ValueError(
                        f"{cls.__name__}: 空白或重复的 PluginBlock.page_id {block.page_id!r}"
                    )
                pages.add(block.page_id)
                groups = block.fallback_groups
            else:
                raise ValueError(f"{cls.__name__}: 未知的 ui_blocks 区块 {block!r}")

            for group in groups:
                if group not in cls._cfg_group_fields or group in block_by_group:
                    raise ValueError(f"{cls.__name__}: 未知或重复的区块分组 {group!r}")
                block_by_group[group] = index
        return block_by_group

    @virtual_field("ui.steps")
    def _get_ui_steps(self) -> list[UiStep]:
        return list(self.ui_steps)

    @virtual_field("ui.sections")
    def _get_ui_sections(self) -> dict[str, UiSection]:
        return dict(self.ui_sections)

    def _ui_visibility(self, group: str, field: str | None = None) -> UiVisibility:
        """同步求显隐；组级隐藏、禁用作用于子项，掩码仅用于具体字段。"""
        group_visibility = (
            self._ui_visibility(group) if field is not None else UiVisibility.SHOW
        )
        if group_visibility == UiVisibility.HIDE:
            return UiVisibility.HIDE
        spec = type(self)._cfg_ui_visibility.get((group, field))
        if spec is None:
            return group_visibility
        if isinstance(spec, UiVisibility):
            result = spec
        else:
            result = spec(self)
            if inspect.isawaitable(result):
                raise TypeError("UI 显隐仅支持同步函数")
            if not isinstance(result, UiVisibility):
                raise TypeError(
                    f"UI 显隐方法 {spec!r} 须返回 UiVisibility，收到 {type(result).__name__}"
                )
        if field is None and result == UiVisibility.MASKED:
            raise TypeError("MASKED 须声明在具体配置字段上")
        if result == UiVisibility.SHOW and group_visibility == UiVisibility.DISABLE:
            return UiVisibility.DISABLE
        return result

    @virtual_field("ui.hints")
    def _get_ui_hints(self) -> UiHintsMap:
        """类级底板 + 显隐、editable、ref 动态选项；上锁时全部 editable=false。"""
        out: UiHintsMap = {}
        locked = self.is_locked
        virtuals = type(self)._cfg_virtual_specs
        show_when_by_group = type(self)._cfg_ui_show_when
        for gname, hints in type(self)._cfg_ui_hints.items():
            group_show_when = show_when_by_group.get(gname, {})
            filtered: list[ComponentHint] = []
            for hint in hints:
                fname = str(hint.get("field", ""))
                vis = self._ui_visibility(gname, fname)
                handler = type(self)._cfg_trigger_specs.get((gname, fname))
                uid = self._resolve_field(gname, fname) if handler else None
                busy = isinstance(uid, UUID)
                # 状态变化可能隐藏启动等入口，已受理的操作仍要展示到结束。
                if vis == UiVisibility.HIDE and not busy:
                    continue
                item = dict(hint)
                if group_show_when:
                    show_when: dict[str, list[OptionValue]] = {
                        path: list(values) for path, values in group_show_when.items()
                    }
                    # 字段级声明优先于分组级默认
                    show_when.update(hint.get("show_when") or {})
                    item["show_when"] = show_when
                # DISABLE / 虚拟 → 不可改；SHOW 默认可改；上锁再全量只读
                item["editable"] = not (
                    locked
                    or busy
                    or vis in (UiVisibility.HIDE, UiVisibility.DISABLE)
                    or self._ui_visibility(gname) == UiVisibility.DISABLE
                    or (gname, fname) in virtuals
                )
                if handler:
                    item["cancellable"] = not getattr(
                        getattr(self, handler), "__trigger_finish_on_cancel__", False
                    )
                    item["state"] = TriggerUiState.BUSY if busy else TriggerUiState.IDLE
                    if isinstance(uid, UUID) and config_manager.trigger_cancelling(uid):
                        item["state"] = TriggerUiState.CANCELLING
                item["masked"] = vis == UiVisibility.MASKED
                spec = type(self)._cfg_ref_specs.get((gname, fname))
                if spec is not None:
                    options: list[OptionHint] = [
                        {"value": value}
                        for value in dict.fromkeys((spec.default, *spec.allow_values))
                    ]
                    seen = {option["value"] for option in options}
                    target = config_manager.get_collection(spec.target)
                    for uid, target_entry in target.items():
                        value = str(uid)
                        if value in seen or not spec.accepts(target_entry):
                            continue
                        option: OptionHint = {"value": value}
                        if spec.display_field is not None:
                            display: object = target_entry
                            for part in spec.display_field.split("."):
                                if (
                                    not isinstance(display, BaseModel)
                                    or part not in type(display).model_fields
                                ):
                                    raise ValueError(
                                        f"ref {gname}.{fname}: 目标 "
                                        f"{type(target_entry).__name__} 不存在展示字段 "
                                        f"{spec.display_field!r}"
                                    )
                                display = getattr(display, part)
                                if display is None:
                                    break
                            label = "" if display is None else str(display)
                            option["label"] = label or value
                        options.append(option)
                        seen.add(value)
                    item["options"] = options
                filtered.append(item)  # type: ignore[arg-type]
            if filtered:
                out[gname] = filtered
        return out

    @virtual_field("ui.tables")
    def _get_ui_tables(self) -> UiTablesList:
        """按当前显隐过滤表格列与行；不修改类级布局声明。"""
        out: UiTablesList = []
        for table in type(self)._cfg_ui_tables:
            columns = [
                group
                for group in table["columns"]
                if any(
                    self._ui_visibility(group, row) != UiVisibility.HIDE
                    for row in table["rows"]
                )
            ]
            if not columns:
                continue
            rows = [
                row
                for row in table["rows"]
                if any(
                    self._ui_visibility(group, row) != UiVisibility.HIDE
                    for group in columns
                )
            ]
            out.append({**table, "columns": columns, "rows": rows})
        return out

    # ──────────────── 构造后挂载 ────────────────

    def model_post_init(self, __context: object) -> None:
        for gname in self._cfg_group_fields:
            group = cast(ConfigGroup, self.__dict__[gname])
            object.__setattr__(group, "_entry", self)
            object.__setattr__(group, "_group", gname)
        # 嵌套 Collection：default_factory 无 parent；此处绑 parent（避免重建）
        for cname in self._cfg_collection_fields:
            col = cast(ConfigCollection[ConfigNode], self.__dict__[cname])
            if col.parent is None:
                col._parent_ref = weakref.ref(self)

    async def _commit_op(self, op: StagedOp) -> None:
        if op.kind == StageKind.FIELD_SET:
            assert op.group is not None and op.field is not None
            patch = {op.group: {op.field: op.value}}
        elif op.kind == StageKind.FIELD_PATCH:
            assert op.payload is not None
            patch = op.payload
        else:
            raise TypeError(f"Entry 不支持: {op.kind.value}")
        use_init = self.activation_state == NodeState.INITIALIZING
        task_write = not use_init and _under_task_writes(self)
        if task_write:
            _check_task_access(self)
        # 捕获拒绝后，父事务也不能意外发布已经修改的工作副本。
        async with config_manager.transaction(_local=True, new_boundary=task_write):
            self._build_workspace()
            before = _capture_task_values(self) if task_write else None
            changes = []
            # 编辑器补丁已冷校验。先在私有工作区铺齐候选值，避免热校验和
            # 信号读到新开始时间与旧结束时间的组合。普通单字段赋值仍直接校验。
            for group_name, fields in patch.items():
                group = self.effective.__dict__[group_name]
                for field_name, value in fields.items():
                    changes.append(
                        (group_name, field_name, group.__dict__.get(field_name), value)
                    )
                    if op.kind == StageKind.FIELD_PATCH:
                        object.__setattr__(group, field_name, value)
            errors: list[Exception] = []
            for group_name, field_name, _, value in changes:
                group = self.effective.__dict__[group_name]
                try:
                    group.__pydantic_validator__.validate_assignment(
                        group, field_name, value, context={"entry": self}
                    )
                except ValidationError as exc:
                    errors.append(
                        ConfigAggregateError([exc], field_path=(group_name, field_name))
                    )
            if errors:
                raise ConfigAggregateError(errors)
            if op.kind == StageKind.FIELD_PATCH and not use_init:
                # 实际写入范围已按权限过滤，异步准备期间关联值也可能已变化。
                # 在当前事务的工作副本上校验最终组合，校验失败不得发出联动信号。
                self.validate_update({name: {} for name in patch})
            if before is None:
                signals = [(group, name, old) for group, name, old, _ in changes]
            else:
                actual = _checked_task_changes(self, before)
                if _in_temporary_binding():
                    # 设备仅装配本次内存视图。保留校验但不触发可写结果的业务信号。
                    return
                # 先保持显式操作的顺序，再报告热校验推导出的其它结果。
                order = dict.fromkeys((group, name) for group, name, _, _ in changes)
                order.update(dict.fromkeys(actual))
                signals = [(g, n, actual[g, n]) for g, n in order if (g, n) in actual]
            for group_name, field_name, old in signals:
                new = self.effective.__dict__[group_name].__dict__.get(field_name)
                changed = not _same_task_value(old, new) if task_write else old != new
                if changed:
                    config_manager.mark_ui_changed(self)
                if use_init or changed:
                    await type(self).send(
                        sender=self,
                        event=FieldChangeEvent(
                            kind="init_set" if use_init else "set",
                            node=self,
                            group=group_name,
                            field=field_name,
                            value=(
                                new.plaintext()
                                if isinstance(new, EncryptedValue)
                                else new
                            ),
                            old_value=(
                                old.plaintext(fallback="")
                                if isinstance(old, EncryptedValue)
                                else old
                            ),
                        ),
                    )
                if self._current_staged():
                    raise RuntimeError(
                        "信号回调须在返回前 commit 当次 stage，"
                        f"残留 {len(self._current_staged())} 条"
                    )

    # ──────────────── 读路径 ────────────────

    def _resolve_field(self, group: str, field: str) -> object:
        if self.deleted:
            raise DeletedNodeError(self.uid)
        if self._remote is not None and not _in_temporary_binding():
            return self._remote.read(self, group, field)
        if (group, field) in type(self)._cfg_virtual_specs:
            return getattr(self, type(self)._cfg_virtual_specs[(group, field)])()
        if (group, field) in type(self)._cfg_trigger_specs:
            return self.__dict__[group]._trigger_uids.get(field)
        stored = getattr(self.effective, group).__dict__.get(field)
        if isinstance(stored, EncryptedValue):
            return stored.plaintext()
        return stored

    def write_trigger(
        self,
        group: str,
        field: str,
        value: bool | None,
    ) -> UUID | None:
        """写入配置触发器命令，返回受影响的任务 UUID。"""
        _check_task_access(self)
        if self._remote is not None:
            return self._remote.trigger(self, group, field, value, direct=True)
        return config_manager.submit_trigger(
            self, group=group, field=field, value=value
        )

    def _apply_trigger_field(self, group: str, field: str, value: bool | None) -> None:
        if self._remote is not None:
            self._remote.trigger(self, group, field, value, direct=False)
            return
        config_manager.apply_trigger_field(self, group, field, value)

    # ──────────────── 更新 ────────────────

    def validate_update(self, data: dict[str, Any]) -> Self:
        """按当前生效配置校验差量，补齐的值不计入专项收到的 fields_set。"""
        if self._remote is not None:
            return self._remote.validate(self, data)
        # 必须先迁移旧键并剔除掩码，否则补齐的现值会遮住旧键，或把掩码计入修改。
        data = type(self)._prepare_input(data)
        values = dict(data)
        supplied = {}
        for name in self._cfg_group_fields:
            group = self.effective.__dict__[name]
            if name not in data:
                # 未改的分组也参与跨组校验，但不把已加载的旧配置当成新输入再做字段校验。
                # 冷态 Entry 会重新绑定分组，不能直接传入热态实例。
                values[name] = group.model_copy()
                values[name].model_fields_set.clear()
                continue
            fields = data[name]
            if not isinstance(fields, dict):
                continue
            # 字段校验器也可能读取同组其它值（ValidationInfo.data）。
            supplied[name] = fields
            values[name] = {
                key: group.__dict__[key]
                for key, field in type(group).model_fields.items()
                if not is_reactive_model_field(field)
            } | fields
        updated = type(self).model_validate(values)
        for name, fields in supplied.items():
            updated.__dict__[name].model_fields_set.intersection_update(fields)
        updated.model_fields_set.intersection_update(data)
        return updated

    def _ui_writable(self, group: str, field: str) -> bool:
        visibility = self._ui_visibility(group, field)
        if visibility in (UiVisibility.HIDE, UiVisibility.DISABLE):
            return False
        return self._ui_visibility(group) != UiVisibility.DISABLE

    async def update(self, other: Self, *, check_visibility: bool = True) -> None:
        """用同类冷态 Entry 的 Group 字段更新本实例，自动 ``commit``。

        - 仅同步 ``_cfg_group_fields``（含触发器；跳过虚拟字段与 **未赋值** 字段），**不**改嵌套 Collection / 子 Node。
        - 未赋值判定：``other`` / 各 Group 的 ``model_fields_set``（FastAPI Body 部分字段可直接 ``await cfg.update(body)``）。
        - ``check_visibility``：默认 ``True``，允许同批开启开关并修改依赖项。
          仍隐藏或禁用的字段若有实际变更，拒绝整笔更新。前端传参必须走这条。
          程序内部调用传 ``False`` 可全量写入传入字段（如订阅期回写、迁移、
          插件自身的批量落配置）；此时**仅**跳过虚拟字段与未赋值字段，
          这两类与显隐无关：前者无存储、后者调用方压根没打算改。
        """
        if self._remote is not None:
            await self._remote.update(self, other, check_visibility=check_visibility)
            return
        if type(other) is not type(self):
            raise TypeError(
                f"update 须为同类 Entry，收到 {type(other).__name__}，"
                f"期望 {type(self).__name__}"
            )
        if self.activation_state != NodeState.ACTIVE:
            raise ValueError("须先 activate")

        errors: list[Exception] = []
        triggers: list[tuple[str, str, bool | None]] = []
        patch: dict[str, dict[str, Any]] = {}
        deferred: list[tuple[str, str, Any]] = []
        starts_trigger = False
        other_set = other.model_fields_set
        for gname in self._cfg_group_fields:
            if gname not in other_set:
                continue
            src = other.__dict__.get(gname)
            dst = self.__dict__.get(gname)
            if not isinstance(src, ConfigGroup) or not isinstance(dst, ConfigGroup):
                continue
            src_set = src.model_fields_set
            for fname, finfo in type(dst).model_fields.items():
                if is_virtual_model_field(finfo) or fname not in src_set:
                    continue
                value = src.__dict__.get(fname)
                if is_trigger_model_field(finfo):
                    command = validate_trigger_command(value)
                    if command is True:
                        config_manager.check_trigger_start(self, gname, fname)
                        starts_trigger = True
                    triggers.append((gname, fname, command))
                    continue
                if check_visibility and not self._ui_writable(gname, fname):
                    if value != self.effective.__dict__[gname].__dict__.get(fname):
                        deferred.append((gname, fname, value))
                    continue
                patch.setdefault(gname, {})[fname] = value
        if deferred:
            # 只叠加已获准的修改。分组读取绑定到此副本，不污染事务，也不允许
            # 待复核字段用自己或彼此的未授权值解除限制。
            preview = self._make_workspace_shell(self.effective)
            for name in self._cfg_group_fields:
                group = preview.__dict__[name]
                object.__setattr__(group, "_entry", preview)
                group.__dict__.update(patch.get(name, {}))
            for gname, fname, value in deferred:
                if preview._ui_writable(gname, fname):
                    patch.setdefault(gname, {})[fname] = value
                else:
                    errors.append(
                        ConfigAggregateError(
                            [ValueError("当前配置下此项不可修改")],
                            field_path=(gname, fname),
                        )
                    )
            if errors:
                raise ConfigAggregateError(errors)
        # 字段与启动命令共用提交边界，发布前可因封口一起回退。
        async with (
            config_manager.transaction(_local=True) if starts_trigger else nullcontext()
        ):
            try:
                if config_manager.in_transaction and patch:
                    self._stage(StagedOp(kind=StageKind.FIELD_PATCH, payload=patch))
                else:
                    for group, fields in patch.items():
                        for name, value in fields.items():
                            setattr(self.__dict__[group], name, value)
                await self.commit()
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
            if errors:
                raise ConfigAggregateError(errors)
            # 信号可能改动补丁以外的组。发布前复核工作副本中实际变化的所有组，
            # 包括自身未赋值、但校验依赖其它字段的项。
            if patch and config_manager.in_transaction:
                workspace = self.effective.__dict__
                self.validate_update(
                    {
                        name: {}
                        for name in self._cfg_group_fields
                        if workspace[name].__dict__ != self.__dict__[name].__dict__
                    }
                )
            for group, name, command in triggers:
                try:
                    self._apply_trigger_field(group, name, command)
                except Exception as exc:
                    errors.append(exc)
            if errors:
                raise ConfigAggregateError(errors)

    # ──────────────── 激活 ────────────────

    async def _activate_from_payload(
        self, payload: dict[str, Any], *, regenerate_uuids: bool = False
    ) -> None:
        payload = omit_masked_placeholders(
            type(self), migrate_legacy_fields(type(self), payload or {})
        )
        activation = self._activation
        errors = (
            await self._try_fast_fields(payload)
            if activation is not None and activation.fast_init
            else await self._activate_fields(payload)
        )

        if not errors:
            try:
                self.validate_update({})
            except ValidationError as exc:
                errors.append(exc)

        # 嵌套 Collection：标准 activate（pending_payload）
        for cname in self._cfg_collection_fields:
            col = cast(ConfigCollection[ConfigNode], self.__dict__[cname])
            if col.activation_state != NodeState.INACTIVE:
                continue
            nested = payload.get(cname)
            if nested is not None and not isinstance(nested, dict):
                errors.append(
                    TypeError(f"{cname} 须为 dict，收到 {type(nested).__name__}")
                )
                continue
            if nested is not None:
                col._pending_payload = nested
            try:
                await col.activate(regenerate_uuids=regenerate_uuids)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        # ref 外键：每字段订一次；只钉 receiver（wrapped 挂在 receiver.__signal_wrappers__）
        self._ref_receivers.clear()
        for (group_name, field_name), spec in type(self)._cfg_ref_specs.items():
            try:
                if spec.on_delete == RefDeleteAction.CASCADE:
                    parent = self.parent
                    if not isinstance(parent, ConfigCollection):
                        raise TypeError(
                            f"ref {group_name}.{field_name}: "
                            f"on_delete=CASCADE 仅适用于 Collection 成员 Entry"
                        )
                # 目标集合必须已登记（未登记 → LookupError）
                target = config_manager.get_collection(spec.target)
                receiver = _RefReceiver(self, group_name, field_name, spec)
                for kind in ("remove", "reload_type", "replace_type"):
                    type(target)._connect_impl(
                        receiver,
                        phase="runtime",
                        kind=kind,
                        group=None,
                        field=None,
                        sender=target,
                    )
                self._ref_receivers.append(receiver)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        if errors:
            raise ConfigAggregateError(errors)

    async def _try_fast_fields(self, payload: dict[str, Any]) -> list[Exception]:
        """字段共用局部事务；失败后在边界外恢复逐字段流程。"""
        failed: Exception | None = None
        try:
            async with config_manager.transaction(_local=True, new_boundary=True):
                try:
                    await self._activate_fields(payload, fail_fast=True)
                except Exception as exc:
                    failed = exc
                    raise
        except Exception as exc:
            # 提交和清理错误不属于可重试的字段错误。
            if exc is not failed:
                raise
            logger.debug(f"快速赋值退出，回退逐字段初始化：{type(exc).__name__}")
        else:
            return []
        # 共享边界已完整撤销；从首字段重试，每字段重新建立独立回退边界。
        return await self._activate_fields(payload)

    async def _activate_fields(
        self, payload: dict[str, Any], *, fail_fast: bool = False
    ) -> list[Exception]:
        errors: list[Exception] = []
        # 保持逐字段校验与即时 Init 信号，仅共享快速赋值的工作区。
        for gname in self._cfg_group_fields:
            group = cast(ConfigGroup, self.__dict__[gname])
            group_values = payload.get(gname)
            if group_values is not None and not isinstance(group_values, dict):
                error = TypeError(
                    f"{gname} 须为 dict，收到 {type(group_values).__name__}"
                )
                if fail_fast:
                    raise error
                errors.append(error)
                continue
            group_values = group_values or {}
            # 有组级约束的配置必须按保存时的完整组合恢复，不能与默认值交叉校验。
            if group_values and type(group).__pydantic_decorators__.model_validators:
                try:
                    async with config_manager.transaction(
                        _local=True, new_boundary=not fail_fast
                    ):
                        candidate = type(group).model_validate(group_values)
                        values = {
                            name: candidate.__dict__[name]
                            for name, field in type(group).model_fields.items()
                            if not is_reactive_model_field(field)
                        }
                        self._stage(
                            StagedOp(
                                kind=StageKind.FIELD_PATCH, payload={gname: values}
                            )
                        )
                        await self.commit()
                except Exception as exc:  # noqa: BLE001
                    if fail_fast:
                        raise
                    errors.append(exc)
                continue
            for field_name, fld in type(group).model_fields.items():
                if is_reactive_model_field(fld):
                    continue
                if field_name in group_values:
                    value = group_values[field_name]
                else:
                    value = group.__dict__.get(field_name)
                    # 复用冷态默认值；加密值仍经密文重走校验链。
                    if isinstance(value, EncryptedValue):
                        value = value.ciphertext()
                try:
                    async with config_manager.transaction(
                        _local=True, new_boundary=not fail_fast
                    ):
                        setattr(group, field_name, value)
                        await self.commit()
                        if fail_fast:
                            ctx = config_manager.current
                            assert ctx is not None
                            config_manager._check_staged(ctx)
                except Exception as exc:  # noqa: BLE001
                    if fail_fast:
                        raise
                    errors.append(exc)
        return errors

    # ──────────────── 工作区 ────────────────

    def _make_workspace_shell(self, source: ConfigNode) -> ConfigEntry:
        src = cast(ConfigEntry, source)
        ws = src.model_copy()
        ws._staged_by_owner = weakref.WeakKeyDictionary()
        ws._workspace = {}
        ws._is_workspace = True
        src_data = src.__dict__
        live_data = self.__dict__
        for gname in self._cfg_group_fields:
            src_g = cast(ConfigGroup, src_data[gname])
            # TODO(R11): 可变字段仍只支持整字段赋值；浅复制不保护原地修改。
            dup = src_g.model_copy()
            object.__setattr__(dup, "_entry", self)
            object.__setattr__(dup, "_group", gname)
            object.__setattr__(ws, gname, dup)
        for cname in self._cfg_collection_fields:
            object.__setattr__(ws, cname, live_data[cname])
        return ws

    def _COMMIT(self, ctx: TransactionContext) -> None:
        source = self._workspace.pop(ctx.scope_id, None)
        if source is None:
            return
        target = self
        if ctx.parent is not None:
            parent = self._workspace.get(ctx.parent.scope_id)
            if parent is None:
                self._workspace[ctx.parent.scope_id] = self._make_workspace_shell(
                    source
                )
                return
            target = cast(ConfigEntry, parent)
        # 逐字段回填，保留 live 及父工作区的分组身份。
        for gname in self._cfg_group_fields:
            group = cast(ConfigGroup, target.__dict__[gname])
            values = source.__dict__[gname].__dict__
            for fname in type(group).model_fields:
                if not fname.startswith("_"):
                    object.__setattr__(group, fname, values.get(fname))
        target._deleted = source._deleted
        target._activation_state = source._activation_state
        target._activation = source._activation
        target._pending_payload = source._pending_payload

    # ──────────────── 迭代与导出 ────────────────

    def iter_children(self) -> Iterator[ConfigNode]:
        for cname in self._cfg_collection_fields:
            yield cast(ConfigCollection[ConfigNode], self.__dict__[cname])

    # ──────────────── 导出（官方 model_serializer）────────────────

    @model_serializer(mode="wrap")
    def _serialize(
        self,
        handler: SerializerFunctionWrapHandler,
        info: SerializationInfo,
    ) -> dict[str, Any]:
        """Entry 文档：各 Group + 嵌套 Collection；persist 跳过 ``ui``。

        不调用 ``handler(self)``：避免把运行时 PrivateAttr / 非文档字段带出；
        嵌套导出统一 ``model_dump(mode=…, context=ctx)``。
        ``mode=python`` 与 audience 正交：仍导出各组，不做 UI 裁剪（由 Group 侧处理）。
        """
        _ = handler
        groups = self._cfg_group_fields
        collections = self._cfg_collection_fields
        # 自行构建文档的序列化器先应用整组及组内字段排除项，再交给包装方。
        excluded = info.exclude
        nested = excluded if isinstance(excluded, dict) else {}
        whole = (
            {key for key, value in nested.items() if value is True or value is ...}
            if isinstance(excluded, dict)
            else excluded
        )
        if whole:
            groups = tuple(name for name in groups if name not in whole)
            collections = tuple(name for name in collections if name not in whole)
        dump_mode = info.mode if info.mode in ("json", "python") else "json"
        if dump_mode == "python":
            # 内部代理：各组 / 嵌套 Collection 原样 python dump，不套 audience
            out_py: dict[str, Any] = {}
            for gname in groups:
                out_py[gname] = cast(ConfigGroup, self.__dict__[gname]).model_dump(
                    mode="python", exclude=nested.get(gname)
                )
            for cname in collections:
                out_py[cname] = cast(
                    ConfigCollection[ConfigNode], self.__dict__[cname]
                ).model_dump(mode="python")
            return out_py
        ctx = ExportContext.from_dump(info.context)
        out: dict[str, Any] = {}
        for gname in groups:
            if gname == "ui" and ctx.audience != "api":
                continue
            if (
                ctx.audience == "api"
                and self._ui_visibility(gname) == UiVisibility.HIDE
            ):
                continue
            values = cast(ConfigGroup, self.__dict__[gname]).model_dump(
                mode=dump_mode, context=ctx, exclude=nested.get(gname)
            )
            if ctx.audience != "api" or values:
                out[gname] = values
        for cname in collections:
            out[cname] = cast(
                ConfigCollection[ConfigNode], self.__dict__[cname]
            ).model_dump(mode=dump_mode, context=ctx)
        return out
