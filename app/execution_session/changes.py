"""托管与账号镜像仅同步执行中产生的状态，不上送锁、通知渠道、路径或动作。"""

from typing import Any

from pydantic import ValidationError

from app.config import config_manager
from app.config.signals import FieldChangeEvent
from app.models.config import ScriptEntry, UserEntry

from .errors import SessionUnavailable
from .rpc_bridge import Bridge


def writable(entry: ScriptEntry | UserEntry, group: str, field: str) -> bool:
    if group in ("Data", "data"):
        return True
    return isinstance(entry, UserEntry) and (group, field) in {
        ("Info", "RemainedDay"),
        ("Info", "SlotIdx"),
        ("info", "proxy_status"),
    }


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
            for name in ("Data", "data", "Info", "info")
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
    if isinstance(entry, UserEntry) and "Info" in patch and "SlotIdx" in patch["Info"]:
        slot_idx = patch["Info"]["SlotIdx"]
        if isinstance(slot_idx, bool) or not isinstance(slot_idx, int) or slot_idx < 0:
            raise SessionUnavailable("运行状态写回字段值非法")
    try:
        validated = type(entry).model_validate(patch)
    except ValidationError as exc:
        raise SessionUnavailable("运行状态写回字段值非法") from exc
    async with config_manager.transaction():
        await entry.update(validated, check_visibility=False)
