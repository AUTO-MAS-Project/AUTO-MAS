"""UI / Select / Legacy 字段注解与 hint 推导。"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from enum import Enum
from functools import lru_cache
from pathlib import Path
from types import UnionType
from typing import (
    TYPE_CHECKING,
    Any,
    Literal,
    NotRequired,
    TypedDict,
    Union,
    get_args,
    get_origin,
)

from annotated_types import Ge, Gt, Le, Lt
from pydantic import BaseModel
from pydantic.fields import FieldInfo

from ..types import PathKind, PathPolicy
from .ann import strip_optional, unwrap_ann
from .encrypted import EncryptedMarker
from .ref import RefField, is_reactive_model_field

if TYPE_CHECKING:
    from ..core.entry import ConfigEntry


class UiVisibility(str, Enum):
    """字段 UI 显隐与读写方式。"""

    SHOW = "show"
    HIDE = "hide"
    DISABLE = "disable"
    MASKED = "masked"


UI_MASKED_VALUE = "__AUTO_MAS_CONFIG_MASKED__"
"""API 掩码字段的保留占位符；原样提交表示不修改现值。"""


type OptionValue = str | int | float | bool


class OptionHint(TypedDict):
    """select 选项；ref 可携带展示字段的 label，其余文案由前端 i18n。"""

    value: OptionValue
    label: NotRequired[str]


@dataclass(frozen=True)
class UiStep:
    key: str
    title: str | None = None


@dataclass(frozen=True)
class UiSection:
    step: str | None = None
    collapsible: bool = False
    default_collapsed: bool = False


type HostBlockName = Literal[
    "game_binding", "config_restore", "native_session", "webhooks", "maintenance"
]


@dataclass(frozen=True)
class HostBlock:
    name: HostBlockName


@dataclass(frozen=True)
class DeclarativeBlock:
    groups: tuple[str, ...]


@dataclass(frozen=True)
class PluginBlock:
    page_id: str
    fallback_groups: tuple[str, ...] = ()


type UiBlock = HostBlock | DeclarativeBlock | PluginBlock


class TriggerUiState(str, Enum):
    IDLE = "idle"
    BUSY = "busy"
    CANCELLING = "cancelling"


class ComponentHint(TypedDict, total=False):
    """单字段 UI 组件提示，可附带字段说明。"""

    field: str
    description: str | None
    component: str
    secret: bool
    editable: bool
    state: TriggerUiState
    cancellable: bool
    masked: bool
    format: str | None
    path_kind: PathKind | None
    path_extensions: list[str]
    path_must_exist: bool
    min: float | None
    max: float | None
    precision: int
    span: int
    step: float
    options: list[OptionHint] | None
    multiple: bool
    ordered: bool
    endpoint: str | None
    option_source: str
    depends_on: dict[str, str]
    action_ref: str
    plan_type: str
    deps: list[str] | None
    widget: str | None
    show_when: dict[str, list[OptionValue]]


class TableHint(TypedDict):
    """表格布局提示（标题文案由前端按 ``key`` 取 i18n）。"""

    key: str | None
    columns: list[str]
    rows: list[str]
    transpose: bool


type UiHintsMap = dict[str, list[ComponentHint]]
"""``{group_name: [ComponentHint, ...]}``。"""

type UiTablesList = list[TableHint]
"""Entry 上由同列 Group 类聚合得到的表格声明列表。"""

# 类级显隐规格：常量 Enum，或同步可调用
type UiVisibilitySpec = UiVisibility | Callable[..., UiVisibility]


@dataclass(frozen=True)
class UiVisibilityBinding:
    """``@ui_visibility("group.field")`` 绑定到 Entry 同步方法。"""

    group: str
    field_name: str
    getter: Callable[..., UiVisibility]


@dataclass(frozen=True)
class UiHintMarker:
    """覆盖 UI 推导的注解标记。"""

    widget: str | None = None
    span: int | None = None
    format: str | None = None
    deps: tuple[str, ...] = ()
    secret: bool = False
    visibility: UiVisibility | Callable[..., UiVisibility] | None = None
    options: tuple[OptionValue, ...] | None = None
    action_ref: str | None = None
    show_when: tuple[tuple[str, tuple[OptionValue, ...]], ...] = ()

    def __post_init__(self) -> None:
        if self.span is not None and (
            type(self.span) is not int or not 1 <= self.span <= 24
        ):
            raise ValueError("ui(span=) 必须是 1 到 24 的整数")


@dataclass(frozen=True)
class Select:
    """select 注解：与 ``encrypted()`` 同级。"""

    endpoint: str | None = None
    ordered: bool = False
    plan_type: str | None = None
    option_source: str | None = None
    depends_on: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        source = self.option_source
        if source is not None and (
            source in ("", ".") or ".." in source or any(c in source for c in "/\\?#")
        ):
            raise ValueError(f"option_source 必须是单个路径段: {source!r}")


@dataclass(frozen=True)
class LegacyMarker:
    """旧字段位置迁移标记。"""

    group: str
    name: str
    convert: Callable[[Any], Any] | None = None


def ui(
    *,
    widget: str | None = None,
    span: int | None = None,
    format: str | None = None,
    deps: list[str] | None = None,
    secret: bool = False,
    options: list[OptionValue] | None = None,
    visibility: UiVisibility | Callable[..., UiVisibility] | None = None,
    action_ref: str | None = None,
    show_when: Mapping[str, Sequence[OptionValue]] | None = None,
) -> UiHintMarker:
    """生成 UI 覆盖标记，置于 ``Annotated`` 内。

    ``span`` 指定字段在 24 格布局中占用的列数；省略时沿用前端控件宽度预设。
    ``visibility`` 可为 ``UiVisibility`` 常量，或返回该枚举的**同步**方法引用。
    ``show_when`` 声明 ``{字段路径: 允许值}``，由前端按编辑中的草稿值实时显隐，
    不需要保存后回读；标在分组字段上时作用于该组全部字段。
    ``action_ref="@header"`` 将触发器放到所属配置页的页头操作区；
    ``action_ref="@config_source"`` 将触发器放到账号配置文件来源分组标题右侧。
    其他取值仍表示配置项关联的触发器字段路径。
    """
    return UiHintMarker(
        widget=widget,
        span=span,
        format=format,
        deps=tuple(deps or ()),
        secret=secret,
        options=tuple(options) if options is not None else None,
        visibility=visibility,
        action_ref=action_ref,
        show_when=(
            tuple((path, tuple(values)) for path, values in show_when.items())
            if show_when is not None
            else ()
        ),
    )


def select(
    *,
    endpoint: str | None = None,
    ordered: bool = False,
    plan_type: str | None = None,
    option_source: str | None = None,
    depends_on: Mapping[str, str] | None = None,
) -> Select:
    """生成 select 标记（等价于 ``Select(...)``）。"""
    return Select(
        endpoint=endpoint,
        ordered=ordered,
        plan_type=plan_type,
        option_source=option_source,
        depends_on=tuple(depends_on.items()) if depends_on else (),
    )


def legacy(
    *, group: str, name: str, convert: Callable[[Any], Any] | None = None
) -> LegacyMarker:
    """标记旧文档位置。直属集合用 group="" 指定旧集合名，普通字段指定旧分组。"""
    return LegacyMarker(group=group, name=name, convert=convert)


@lru_cache(maxsize=512)
def legacy_aliases(
    cls: type[ConfigEntry],
) -> dict[tuple[str, str], tuple[tuple[str, str], ...]]:
    """从显式 legacy 声明索引旧字段路径，供任务投影和旧客户端读回共用。"""
    aliases: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for group in cls._cfg_group_fields:
        model, _ = unwrap_ann(cls.model_fields[group].annotation)
        if isinstance(model, type) and issubclass(model, BaseModel):
            for name, field in model.model_fields.items():
                for marker in field.metadata:
                    if isinstance(marker, LegacyMarker):
                        key = marker.group, marker.name
                        if key != (group, name):
                            aliases.setdefault(key, []).append((group, name))
    return {key: tuple(targets) for key, targets in aliases.items()}


def migrate_legacy_collections(
    entry_type: type, payload: dict[str, Any]
) -> dict[str, Any]:
    """集合整体改名，已提供的新集合优先，保留成员身份与顺序。"""
    result = dict(payload)
    for name in entry_type._cfg_collection_fields:
        for marker in entry_type.model_fields[name].metadata:
            if (
                not isinstance(marker, LegacyMarker)
                or marker.group
                or marker.name not in payload
            ):
                continue
            if name not in result:
                value = payload[marker.name]
                result[name] = marker.convert(value) if marker.convert else value
            if marker.name not in entry_type.model_fields:
                result.pop(marker.name, None)
    return result


def migrate_legacy_fields(entry_type: type, payload: Any) -> Any:
    """按 legacy 声明搬移旧字段和集合，显式提供的新值优先。"""
    if not isinstance(payload, dict):
        return payload
    result = migrate_legacy_collections(entry_type, payload)
    for group_name in entry_type._cfg_group_fields:
        group_type = entry_type.model_fields[group_name].annotation
        values = result.get(group_name, {})
        if not isinstance(values, dict):
            continue
        migrated = dict(values)
        for name, field in group_type.model_fields.items():
            for marker in field.metadata:
                if not isinstance(marker, LegacyMarker):
                    continue
                old_group = payload.get(marker.group)
                if not isinstance(old_group, dict) or marker.name not in old_group:
                    continue
                if name not in migrated:
                    value = old_group[marker.name]
                    migrated[name] = marker.convert(value) if marker.convert else value
                if (marker.group, marker.name) != (group_name, name):
                    old_group_field = entry_type.model_fields.get(marker.group)
                    old_field = (
                        old_group_field.annotation.model_fields.get(marker.name)
                        if old_group_field is not None
                        else None
                    )
                    if old_field is not None and not is_reactive_model_field(old_field):
                        # 仍正式声明的旧字段保留其值；只有兼容入口才被消费。
                        continue
                    # 只删除兼容入口；不原地改动调用方传入的数据。
                    current = result.get(marker.group)
                    if isinstance(current, dict):
                        current = dict(current)
                        current.pop(marker.name, None)
                        if current or marker.group in entry_type._cfg_group_fields:
                            result[marker.group] = current
                        else:
                            result.pop(marker.group, None)
                    if marker.group == group_name:
                        migrated.pop(marker.name, None)
        if migrated or group_name in payload:
            result[group_name] = migrated
    return result


def omit_masked_placeholders(entry_type: type, payload: Any) -> Any:
    """移除 UI 掩码回传值，避免其进入加密、类型校验或持久化。"""
    if not isinstance(payload, dict):
        return payload
    result = dict(payload)
    for (group, name), visibility in entry_type._cfg_ui_visibility.items():
        if name is None or not (
            visibility == UiVisibility.MASKED or callable(visibility)
        ):
            continue
        values = result.get(group)
        if isinstance(values, dict) and values.get(name) == UI_MASKED_VALUE:
            values = dict(values)
            values.pop(name)
            result[group] = values
    return result


def visibility_spec_for_field(field_info: object) -> UiVisibilitySpec | None:
    """从 Group 子字段 ``ui(visibility=…)`` 提取显隐规格；无则 ``None``。"""
    ann = getattr(field_info, "annotation", None)
    _, meta = unwrap_ann(ann)
    meta = list(meta) + list(getattr(field_info, "metadata", ()) or ())
    for m in meta:
        if not isinstance(m, UiHintMarker) or m.visibility is None:
            continue
        vis = m.visibility
        if isinstance(vis, UiVisibility) or callable(vis):
            return vis
        raise TypeError(
            f"ui(visibility=) 仅接受 UiVisibility 或同步可调用，收到 {type(vis).__name__}"
        )
    return None


def show_when_spec_for_field(
    field_info: object,
) -> dict[str, tuple[OptionValue, ...]] | None:
    """从 Group 字段 ``ui(show_when=…)`` 提取实时显隐规格；无则 ``None``。"""
    ann = getattr(field_info, "annotation", None)
    _, meta = unwrap_ann(ann)
    meta = list(meta) + list(getattr(field_info, "metadata", ()) or ())
    for m in meta:
        if isinstance(m, UiHintMarker) and m.show_when:
            return dict(m.show_when)
    return None


def _static_option_values(annotation: object) -> list[OptionValue] | None:
    base, _ = unwrap_ann(annotation)
    if get_origin(base) is list and (items := get_args(base)):
        base, _ = unwrap_ann(items[0])
    if get_origin(base) is Literal:
        return list(get_args(base))
    candidates = get_args(base) if get_origin(base) in (Union, UnionType) else (base,)
    for candidate in candidates:
        candidate, _ = unwrap_ann(candidate)
        if isinstance(candidate, type) and issubclass(candidate, Enum):
            return [member.value for member in candidate]
    return None


def hint_for_field(
    fname: str,
    field_info: FieldInfo,
    *,
    is_trigger: bool = False,
) -> ComponentHint:
    """单字段 ``ComponentHint``（无 ``editable``；显隐在实例 ``_get_ui_hints`` 叠加）。"""
    hint: ComponentHint = {"field": fname, "component": "input"}
    if field_info.description:
        hint["description"] = field_info.description
    ann = getattr(field_info, "annotation", None)
    base, meta = unwrap_ann(ann)
    meta = list(meta) + list(getattr(field_info, "metadata", ()) or ())
    base = strip_optional(base)

    if is_trigger:
        hint["component"] = "button"

    # ── Annotated / 框架标记优先 ──
    for m in meta:
        if isinstance(m, RefField):
            hint["component"] = "ref-select"
        elif isinstance(m, EncryptedMarker):
            hint["secret"] = True
            hint["format"] = "password"
        elif isinstance(m, Select):
            hint["component"] = "select"
            if m.endpoint:
                hint["endpoint"] = m.endpoint
            if m.option_source is not None:
                hint["option_source"] = m.option_source
            if m.depends_on:
                hint["depends_on"] = dict(m.depends_on)
            if m.plan_type is not None:
                hint["plan_type"] = m.plan_type
            if m.ordered:
                hint["ordered"] = True
        elif isinstance(m, UiHintMarker):
            if m.widget and not is_trigger:
                hint["widget"] = m.widget
                hint["component"] = m.widget
            if m.span is not None:
                hint["span"] = m.span
            if m.options is not None and not is_trigger:
                hint["options"] = [{"value": value} for value in m.options]
            if m.format:
                hint["format"] = m.format
            if m.deps:
                hint["deps"] = list(m.deps)
            if m.action_ref is not None:
                hint["action_ref"] = m.action_ref
            if m.secret:
                hint["secret"] = True
            if m.show_when:
                hint["show_when"] = {path: list(values) for path, values in m.show_when}
        elif isinstance(m, (Ge, Gt)):
            hint["min"] = getattr(m, "ge", getattr(m, "gt", None))
        elif isinstance(m, (Le, Lt)):
            hint["max"] = getattr(m, "le", getattr(m, "lt", None))

    if hint.get("endpoint") == "/api/plugin/options/plans" and "plan_type" not in hint:
        ref = next((m for m in meta if isinstance(m, RefField)), None)
        if ref and ref.target == "PlanConfig" and len(ref.entry_types) == 1:
            hint["plan_type"] = ref.entry_types[0].__name__

    # ── Python / Literal / Enum 类型推导 ──
    # 有动态来源的 select 由接口供值；其余 Literal / Enum 仍推导静态选项。
    infer_static_options = "option_source" not in hint and (
        hint.get("component") == "input"
        or (hint.get("component") == "select" and not hint.get("endpoint"))
    )
    if infer_static_options:
        if base is bool:
            hint["component"] = "switch"
        elif base in (int, float):
            hint["component"] = "number"
            hint["step"] = 1 if base is int else 0.1
            if base is int:
                hint["precision"] = 0
        elif base is time or (isinstance(base, type) and issubclass(base, time)):
            hint["component"] = "time"
            hint["format"] = hint.get("format") or "hm"
        elif base is datetime or (
            isinstance(base, type) and issubclass(base, datetime)
        ):
            fmt = hint.get("format") or "hms"
            if fmt == "hm":
                hint["component"] = "time"
                hint["format"] = "hm"
            elif fmt == "date":
                hint["component"] = "date"
                hint["format"] = "date"
            else:
                hint["component"] = "datetime"
                hint["format"] = fmt
        elif base is date or (
            isinstance(base, type)
            and issubclass(base, date)
            and not issubclass(base, datetime)
        ):
            hint["component"] = "date"
            hint["format"] = hint.get("format") or "date"
        elif (options := _static_option_values(base)) is not None:
            hint["component"] = "select"
            if "options" not in hint:
                hint["options"] = [{"value": value} for value in options]

    # ── 路径声明直接提供选择提示，不向 UI 暴露阻止目录；URL 沿用预设识别 ──
    type_name = getattr(base, "__name__", "") or str(base)
    probe = f"{type_name} {repr(base)} {' '.join(repr(m) for m in meta)}"
    path_spec = next((m for m in meta if isinstance(m, PathPolicy)), None)
    if path_spec is not None:
        hint["component"] = "path"
        hint["path_kind"] = path_spec.kind
        hint["path_must_exist"] = path_spec.must_exist
        if path_spec.kind != "folder":
            hint["path_extensions"] = list(path_spec.extensions)
    elif base is Path or (isinstance(base, type) and issubclass(base, Path)):
        if hint.get("component") == "input":
            hint["component"] = "path"
    elif "UrlString" in probe or "_validate_url_string" in probe:
        if hint.get("component") == "input":
            hint["format"] = hint.get("format") or "url"

    if get_origin(base) is list and "multiple" not in hint:
        hint["multiple"] = True
    if hint.get("component") == "select" and "multiple" not in hint:
        hint["multiple"] = get_origin(base) is list

    return hint
