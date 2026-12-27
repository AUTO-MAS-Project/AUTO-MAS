"""给任务生成报告用的只读策略。选择渠道、地址和发信只发生在宿主。

插件仍从自己的配置模型读取报告选项；这些值是通知域的视图，不属于可写配置差量。
"""

from typing import TYPE_CHECKING, Any, get_type_hints

from pydantic import TypeAdapter, ValidationError

from app.config.fields.exposure import can_project_field
from app.config.fields.hints import UiVisibility
from app.models.notification.report import TaskReportPolicy
from app.utils.common.log_flow.report import ReportMode

if TYPE_CHECKING:
    from app.config import ConfigEntry
    from app.models.config import GlobalConfig

# 这些组可能存有未标记为凭据的地址或历史 webhook；不能按普通配置序列化，
# 包括没有选中任何报告的情形。旧版专项常同时声明大小写两组。
SOURCE_GROUPS = frozenset(
    {"notify", "Notify", "custom_webhooks", "Notify_CustomWebhooks"}
)

_TOGGLE = TypeAdapter(bool)


def _task_schema(owner: type["ConfigEntry"]) -> dict[str, TypeAdapter[Any]]:
    """通知目标留在宿主，插件新增的布尔报告选项不要求会话层登记。"""
    from app.models.config.plugin_script import UserEntry

    group = owner.model_fields.get("notify")
    fields = getattr(group.annotation, "model_fields", {}) if group else {}
    delivery = UserEntry.Notify.model_fields.keys() - {"enabled"}
    schema = {
        name: _TOGGLE
        for name, field in fields.items()
        if name not in delivery
        and field.annotation is bool
        and can_project_field(field)
    }
    if "push_log_mode" in fields and can_project_field(fields["push_log_mode"]):
        schema["push_log_mode"] = TypeAdapter(ReportMode)
    return schema


_GLOBAL: dict[str, TypeAdapter[Any]] = {
    "IfSendStatistic": _TOGGLE,
    "IfSendSixStar": _TOGGLE,
    "IfPushPlyer": _TOGGLE,
    "SendTaskResultTime": TypeAdapter(get_type_hints(TaskReportPolicy)["result_time"]),
}


def _bounded(options: object, schema: dict[str, TypeAdapter[Any]]) -> dict[str, Any]:
    safe = {}
    if isinstance(options, dict):
        for name, adapter in schema.items():
            if name not in options:
                continue
            try:
                safe[name] = adapter.validate_python(options[name], strict=True)
            except ValidationError:
                # 不把任意地址当作日志模式、也不把字符串当作开关。
                continue
    return safe


def _read(
    entry: "ConfigEntry", group: str, schema: dict[str, TypeAdapter[Any]]
) -> dict[str, Any] | None:
    if group not in type(entry)._cfg_group_fields:
        return None
    if not can_project_field(type(entry).model_fields[group]):
        return None
    model = object.__getattribute__(entry, "__dict__")[group]
    storage = object.__getattribute__(model, "__dict__")
    fields = type(model).model_fields
    return _bounded(
        {
            key: storage[key]
            for key in schema.keys() & fields.keys() & storage.keys()
            if can_project_field(fields[key])
            and entry._ui_visibility(group, key) != UiVisibility.MASKED
        },
        schema,
    )


def task_policy(entry: "ConfigEntry") -> dict[str, Any] | None:
    """只取专项实际声明且可见明文的报告选项；不运行自定义序列化。"""
    return _read(entry, "notify", _task_schema(type(entry)))


def mount_task_policy(
    owner: type["ConfigEntry"], snapshot: dict, policy: object
) -> dict:
    """挂成插件原来读取的配置形状；范围外的值不能借报告视图写进模型。"""
    mounted = without_sources(snapshot)
    if policy is None:
        # 原有内部帧可能直接携带只读选项；仍按通知类型收窄。
        policy = snapshot.get("notify")
    if isinstance(policy, dict):
        mounted["notify"] = _bounded(policy, _task_schema(owner))
    return mounted


def without_sources(snapshot: dict) -> dict:
    return {key: value for key, value in snapshot.items() if key not in SOURCE_GROUPS}


def global_view(setting: "GlobalConfig") -> dict:
    return {"Notify": _read(setting, "Notify", _GLOBAL) or {}}


def global_statistics_enabled(setting: "GlobalConfig") -> bool:
    return setting.Notify.IfSendStatistic is True
