"""托管与账号镜像仅同步执行中产生的状态，不上送锁、通知渠道、路径或动作。"""

from typing import Any

from pydantic import NonNegativeInt, TypeAdapter, ValidationError

from app.config import config_manager
from app.config.signals import FieldChangeEvent
from app.models.config import ScriptEntry, UserEntry

from .errors import SessionUnavailable
from .rpc_bridge import Bridge

_DATA_GROUPS = ("Data", "data")
# 写回的是已分配槽位，不能用配置里表示「未分配」的 -1；剩余天数允许 -1。
_USER_INFO_FIELDS: dict[str, TypeAdapter[Any]] = {
    "remained_day": TypeAdapter(int),
    "slot_idx": TypeAdapter(NonNegativeInt),
    "proxy_status": TypeAdapter(str),
}


def writable(entry: ScriptEntry | UserEntry, group: str, field: str) -> bool:
    # 旧存档由配置加载层迁移；运行时的变更采集和宿主授权使用同一套字段名。
    return group in _DATA_GROUPS or (
        isinstance(entry, UserEntry) and group == "info" and field in _USER_INFO_FIELDS
    )


class RuntimeChanges:
    def __init__(self, entry: ScriptEntry | UserEntry, uid: str, bridge: Bridge):
        self.entry = entry
        self.uid = uid
        self.bridge = bridge
        self.failure: Exception | None = None
        self.saved = self.snapshot()

        @entry.connect(phase="runtime", kind="set")
        async def changed(sender: object, event: FieldChangeEvent) -> None:
            if writable(self.entry, event.group, event.field):
                # 根事务成功且释放 execution gate 后再等 ACK。回滚时框架丢弃回调。
                config_manager.on_commit(self.sync)

        self.changed = changed

    def snapshot(self) -> dict[str, dict[str, Any]]:
        return {
            name: {
                field: value
                for field, value in getattr(self.entry, name)
                .model_dump(mode="json", context={"audience": "export"})
                .items()
                if writable(self.entry, name, field)
            }
            for name in (*_DATA_GROUPS, "info")
            if name in self.entry._cfg_group_fields
        }

    async def sync(self) -> None:
        if self.failure:
            return
        current = self.snapshot()
        patch = {
            group: {
                key: value
                for key, value in fields.items()
                if self.saved[group].get(key) != value
            }
            for group, fields in current.items()
            if fields != self.saved[group]
        }
        if patch:
            try:
                method = (
                    "patch_user"
                    if isinstance(self.entry, UserEntry)
                    else "patch_script"
                )
                await self.bridge.call(method, uid=self.uid, patch=patch)
                self.saved = current
            except Exception as exc:
                # 配置框架记录回调失败后会继续收尾，必须在释放账号前向 L3 报告。
                self.failure = exc


async def apply_patch[T: (ScriptEntry, UserEntry)](entry: T, patch: dict) -> None:
    if (
        not isinstance(patch, dict)
        or not patch
        or any(
            group not in entry._cfg_group_fields
            or not isinstance(fields, dict)
            or not fields
            or any(
                not writable(entry, group, field)
                or field not in type(getattr(entry, group)).model_fields
                for field in fields
            )
            for group, fields in patch.items()
        )
    ):
        raise SessionUnavailable("运行状态写回超出授权范围")
    try:
        for field, value in patch.get("info", {}).items():
            _USER_INFO_FIELDS[field].validate_python(value, strict=True)
        validated = type(entry).model_validate(patch)
    except ValidationError as exc:
        raise SessionUnavailable("运行状态写回字段值非法") from exc
    async with config_manager.transaction():
        await entry.update(validated, check_visibility=False)
