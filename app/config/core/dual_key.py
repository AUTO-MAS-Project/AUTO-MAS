"""双主键配置：集合存续期间保留 UUID 与只读字符串编号的对应关系。"""

from __future__ import annotations

from collections.abc import Sequence
from copy import deepcopy
from typing import Annotated, Any, Iterator, TypeVar, cast
from uuid import UUID

from pydantic import Field, SerializationInfo, StrictStr, TypeAdapter
from pydantic_core.core_schema import SerializerFunctionWrapHandler

from ..errors import DeletedNodeError
from ..fields import UiVisibility, ui
from ..fields.hints import migrate_legacy_fields, omit_masked_placeholders
from ..signals import CollectionAddArguments, CollectionChangeEvent
from .collection import CollectionOrderItem, ConfigCollection
from .entry import ConfigEntry
from .group import ConfigGroup
from .manager import config_manager
from .node import ExportContext, NodeState
from .staging import StagedOp, StageKind

_index_adapter = TypeAdapter(StrictStr)


class DualKeyEntry(ConfigEntry):
    """含不可变编号和墓碑标记的配置条目。"""

    class Info(ConfigGroup):
        index: Annotated[StrictStr, ui(visibility=UiVisibility.DISABLE)] = Field(
            default="", description="集合生命周期内与 UUID 唯一绑定的编号"
        )
        tombstone: Annotated[bool, ui(visibility=UiVisibility.HIDE)] = Field(
            default=False, description="条目已删除，仅保留编号与 UUID 占位"
        )

    info: Info = Field(default_factory=Info)

    def _stage(self, op: StagedOp) -> None:
        if op.kind == StageKind.FIELD_SET and (op.group, op.field) == ("info", "index"):
            self._check_index(op.value)
        elif op.kind == StageKind.FIELD_PATCH and op.payload:
            info = op.payload.get("info", {})
            if "index" in info:
                self._check_index(info["index"])
        super()._stage(op)

    def _check_index(self, value: object) -> None:
        if self.activation_state != NodeState.INITIALIZING:
            raise AttributeError("info.index 仅允许在初始化时赋值")
        _index_adapter.validate_python(value)

    async def _activate_from_payload(
        self, payload: dict[str, Any], *, regenerate_uuids: bool = False
    ) -> None:
        payload = omit_masked_placeholders(
            type(self), migrate_legacy_fields(type(self), payload or {})
        )
        initial = self.model_dump(mode="json", context={"audience": "persist"})
        for group in self._cfg_group_fields:
            supplied = payload.get(group)
            if supplied is not None:
                if not isinstance(supplied, dict):
                    raise TypeError(f"{group} 须为 dict")
                initial.setdefault(group, {}).update(deepcopy(supplied))
        for name in self._cfg_collection_fields:
            if name in payload:
                initial[name] = deepcopy(payload[name])
        _index_adapter.validate_python(initial["info"]["index"])
        await super()._activate_from_payload(initial, regenerate_uuids=regenerate_uuids)

    def _serialize(
        self, handler: SerializerFunctionWrapHandler, info: SerializationInfo
    ) -> dict[str, Any]:
        if (
            self.info.tombstone
            and ExportContext.from_dump(info.context).audience != "api"
        ):
            return {"info": {"index": self.info.index, "tombstone": True}}
        return super()._serialize(handler, info)


TKeyEntry = TypeVar("TKeyEntry", bound=DualKeyEntry)


class DualKeyCollection(ConfigCollection[TKeyEntry]):
    """活动成员正常增删访问；墓碑保留于原有 order/data，不对外枚举。"""

    @staticmethod
    def _initial_index(entry_type: type[DualKeyEntry], payload: dict[str, Any]) -> str:
        supplied = payload.get("info", {})
        if supplied is None:
            supplied = {}
        if not isinstance(supplied, dict):
            raise TypeError("info 须为 dict")
        if "index" in supplied:
            value = supplied["index"]
        else:
            defaults = entry_type.model_fields["info"].get_default(
                call_default_factory=True
            )
            value = defaults.index
        return _index_adapter.validate_python(value)

    @property
    def _records(self) -> dict[UUID, tuple[str, bool, type[DualKeyEntry]]]:
        """当前执行者的有效条目与尚未提交的操作，不维护第二份身份状态。"""
        records: dict[UUID, tuple[str, bool, type[DualKeyEntry]]] = {
            uid: (entry.info.index, entry.info.tombstone, type(entry))
            for uid, entry in self.effective.data.items()
        }
        for op in self._current_staged():
            if op.kind in {StageKind.COLLECTION_ADD, StageKind.COLLECTION_REPLACE_TYPE}:
                assert op.uid is not None and op.entry_type is not None
                assert op.payload is not None
                entry_type = cast(type[DualKeyEntry], op.entry_type)
                records[op.uid] = (
                    self._initial_index(entry_type, op.payload),
                    op.payload.get("info", {}).get("tombstone", False),
                    entry_type,
                )
            elif op.kind == StageKind.COLLECTION_REMOVE:
                assert op.uid is not None
                index, _, entry_type = records[op.uid]
                records[op.uid] = (index, True, entry_type)
            elif op.kind == StageKind.COLLECTION_REMOVE_TYPE:
                assert op.entry_type is not None
                records = {
                    uid: record
                    for uid, record in records.items()
                    if record[2].__name__ != op.entry_type.__name__
                }
        return records

    def _key_uid(self, key: UUID | str) -> UUID:
        if isinstance(key, UUID):
            return key
        for uid, entry in self.effective.data.items():
            if entry.info.index == key:
                return uid
        try:
            return UUID(key)
        except ValueError:
            raise KeyError(key) from None

    def __getitem__(self, key: UUID | str) -> TKeyEntry:
        entry = super().__getitem__(self._key_uid(key))
        if entry.info.tombstone:
            raise DeletedNodeError(entry.uid)
        return entry

    def __contains__(self, key: UUID | str) -> bool:
        try:
            self[key]
        except (KeyError, DeletedNodeError):
            return False
        return True

    def keys(self) -> Iterator[UUID]:
        for uid in super().keys():
            if not self.effective.data[uid].info.tombstone:
                yield uid

    def add(
        self,
        entry_type: type[TKeyEntry] | str,
        *,
        uid: UUID | str | None = None,
        payload: dict[str, Any] | None = None,
        regenerate_uuids: bool = False,
        source_uid: UUID | None = None,
    ) -> UUID:
        arguments = CollectionAddArguments(
            entry_type, uid, deepcopy(payload), regenerate_uuids, source_uid
        )
        resolved = (
            self.effective._entry_types[entry_type]
            if isinstance(entry_type, str)
            else entry_type
        )
        self._check_entry_type(resolved)
        initial = deepcopy(payload or {})
        index = self._initial_index(resolved, initial)
        if initial.get("info") is None:
            initial["info"] = {}
        initial.setdefault("info", {})["index"] = index
        if self.activation_state != NodeState.INITIALIZING:
            initial["info"]["tombstone"] = False
        for known_uid, (known_index, _, _) in self._records.items():
            if known_index == index:
                supplied_uid = (
                    uid
                    if isinstance(uid, UUID)
                    else UUID(uid)
                    if uid is not None
                    else None
                )
                if supplied_uid is not None and supplied_uid != known_uid:
                    raise ValueError("该 index 已绑定其他 UUID")
                uid = known_uid
                break
        return self._stage_add(resolved, uid, initial, arguments)

    def remove(self, uid: UUID | str) -> None:
        super().remove(self[uid].uid)

    def set_order(self, order: Sequence[UUID | CollectionOrderItem]) -> None:
        if self._remote_writer() is not None:
            # 转发调用者给出的可见顺序，由宿主校验并补齐已删除成员。
            return super().set_order(order)
        requested = [item if isinstance(item, UUID) else item.uid for item in order]
        records = self._records
        visible = {uid for uid, (_, tombstone, _) in records.items() if not tombstone}
        if set(requested) != visible or len(requested) != len(visible):
            raise ValueError("顺序必须包含全部可见成员，且不能重复")
        tombstones = [uid for uid, (_, tombstone, _) in records.items() if tombstone]
        super().set_order(requested + tombstones)

    def replace_type(
        self, uid: UUID | str, entry_type: type[TKeyEntry], *, payload: dict[str, Any]
    ) -> None:
        if self.activation_state != NodeState.ACTIVE:
            raise ValueError("须先 activate")
        uid = self._key_uid(uid)
        old = self.effective.data[uid]
        self._require_write_access()
        old._require_write_access()
        self._check_entry_type(entry_type)
        initial = deepcopy(payload)
        initial.setdefault("info", {}).setdefault("index", old.info.index)
        initial["info"]["tombstone"] = old.info.tombstone
        if self._initial_index(entry_type, initial) != old.info.index:
            raise ValueError("类型替换不能更改 index")
        if old.info.tombstone:
            initial = {"info": {"index": old.info.index, "tombstone": True}}
        self._stage(
            StagedOp.collection_replace_type(entry_type, uid=uid, payload=initial)
        )

    def _stage(self, op: StagedOp) -> None:
        records = self._records
        if op.kind == StageKind.COLLECTION_ADD:
            assert op.uid is not None and op.entry_type is not None
            assert op.payload is not None
            index = self._initial_index(
                cast(type[DualKeyEntry], op.entry_type), op.payload
            )
            for uid, (known_index, tombstone, _) in records.items():
                if known_index == index:
                    if self.activation_state == NodeState.INITIALIZING or not tombstone:
                        raise ValueError("index 需要唯一")
                    if uid != op.uid:
                        raise ValueError("该 index 已绑定其他 UUID")
            if op.uid in records and records[op.uid][0] != index:
                raise ValueError("该 UUID 已绑定其他 index")
        elif op.kind == StageKind.COLLECTION_REMOVE:
            assert op.uid is not None
            if op.uid not in records or records[op.uid][1]:
                raise KeyError(op.uid)
        elif op.kind == StageKind.COLLECTION_REPLACE_TYPE:
            assert op.uid is not None and op.entry_type is not None
            assert op.payload is not None
            if (
                self._initial_index(cast(type[DualKeyEntry], op.entry_type), op.payload)
                != records[op.uid][0]
            ):
                raise ValueError("类型替换不能更改 index")
        super()._stage(op)

    async def _commit_op(self, op: StagedOp) -> None:
        if op.kind in {
            StageKind.COLLECTION_RELOAD_TYPE,
            StageKind.COLLECTION_REPLACE_TYPE,
        }:
            assert op.entry_type is not None
            expected = {
                uid: (entry.info.index, entry.info.tombstone)
                for uid, entry in self.effective.data.items()
                if (
                    uid == op.uid
                    if op.kind == StageKind.COLLECTION_REPLACE_TYPE
                    else type(entry).__name__ == op.entry_type.__name__
                )
            }
            async with config_manager.transaction(_local=True):
                await super()._commit_op(op)
                for uid, identity in expected.items():
                    entry = self.effective.data[uid]
                    if (entry.info.index, entry.info.tombstone) != identity:
                        raise ValueError("类型变更不能改变 index 或墓碑状态")
            return
        if op.kind not in {StageKind.COLLECTION_ADD, StageKind.COLLECTION_REMOVE}:
            await super()._commit_op(op)
            return
        assert op.uid is not None
        async with config_manager.transaction(_local=True):
            self._build_workspace()
            if op.kind == StageKind.COLLECTION_ADD:
                assert op.entry_type is not None and op.payload is not None
                index = self._initial_index(
                    cast(type[DualKeyEntry], op.entry_type), op.payload
                )
                existing = next(
                    (
                        entry
                        for entry in self.effective.data.values()
                        if entry.info.index == index
                    ),
                    None,
                )
                if existing is not None:
                    if (
                        not existing.info.tombstone
                        or self.activation_state == NodeState.INITIALIZING
                    ):
                        raise ValueError("index 需要唯一")
                    if existing.uid != op.uid:
                        raise ValueError("该 index 已绑定其他 UUID")
                    existing._require_write_access()
                    await existing._delete()
                    del self.effective.data[existing.uid]
                    self.effective.order = [
                        item
                        for item in self.effective.order
                        if item.uid != existing.uid
                    ]
                await super()._commit_op(op)
                if self.effective.data[op.uid].info.index != index:
                    raise ValueError("初始化改变了预定的 index")
                self.effective.order = [
                    item
                    for item in self.effective.order
                    if not self.effective.data[item.uid].info.tombstone
                ] + [
                    item
                    for item in self.effective.order
                    if self.effective.data[item.uid].info.tombstone
                ]
            else:
                entry = self[op.uid]
                entry._require_write_access()
                for guard in self._remove_guards:
                    await guard(self, entry.uid, entry)
                entry.info.tombstone = True
                await entry.commit()
                self.effective.order = [
                    item for item in self.effective.order if item.uid != entry.uid
                ] + [
                    next(item for item in self.effective.order if item.uid == entry.uid)
                ]
                await type(self).send(
                    sender=self,
                    event=CollectionChangeEvent(
                        kind="remove", collection=self, uid=entry.uid, entry=entry
                    ),
                )
                config_manager.mark_ui_changed(self)
                if self._current_staged():
                    raise RuntimeError("信号回调存在未提交操作")

    def _serialize(
        self, handler: SerializerFunctionWrapHandler, info: SerializationInfo
    ) -> dict[str, Any]:
        context = ExportContext.from_dump(info.context)
        order: list[dict[str, str]] = []
        data: dict[str, Any] = {}
        for item in self.order:
            entry = self.data.get(item.uid)
            if entry is None or entry.deleted:
                continue
            if context.audience == "api" and entry.info.tombstone:
                continue
            order.append({"uid": str(item.uid), "type": item.type})
            data[str(item.uid)] = entry.model_dump(mode=info.mode, context=context)
        return {"order": order, "data": data}
