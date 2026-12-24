"""时间轴一次改动牵涉的几条队列，一起写进配置；任何一条不合格，整批都不落。"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from app.config import config_manager
from app.core import Config
from app.core.config.manager import QueueNotFoundError
from app.core.timeline.run_wait import RunWait
from app.models.config import QueueItem, TimeSet
from app.models.script_access import script_users

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from app.config import ConfigCollection
    from app.models.config import QueueConfig


def _check_script(info: dict[str, Any]) -> None:
    """托管已经不在的，模型会静默清空，不能当作写好了。"""
    script_id = str(info.get("ScriptId") or "-")
    if script_id != "-" and Config.ScriptConfig.get(script_id) is None:
        raise ValueError("托管不存在或已删除，请重新选择")


def _new_queue_item(data: dict[str, Any]) -> dict[str, Any]:
    """新建队列项的内容；选过的账号里已经删掉的不带，全都没了才报错。"""
    info = dict(data.get("Info") or {})
    _check_script(info)
    script = Config.ScriptConfig.get(info.get("ScriptId") or "-")
    # 没选托管的是旧页面里加了还没填的空行，照旧能存
    if script is not None and info.get("UserIds"):
        users = script_users(script)
        info["UserIds"] = [
            uid for uid in dict.fromkeys(info["UserIds"]) if uid in users
        ]
        if not info["UserIds"]:
            raise ValueError("指定账号必须属于当前托管，请刷新后重新选择账号")
    return {**data, "Info": info}


def _queue_entry(queue_id: str) -> QueueConfig:
    queue = Config.QueueConfig.get(UUID(queue_id))
    if queue is None:
        raise QueueNotFoundError("队列不存在或已删除，请重新选择")
    return queue


async def create_queue(
    data: dict[str, Any], *, from_timeline: bool = True
) -> tuple[UUID, QueueConfig]:
    """在时间轴上一次建好整条队列；``TimeSet``、``QueueItem`` 是按顺序排好的内容列表。

    没有项的队列也能建，用来定时关机，或者只跑一个运行前脚本。
    """

    def members(kind: type, payloads: list[dict[str, Any]]) -> dict[str, Any]:
        uids = [str(uuid4()) for _ in payloads]
        return {
            "order": [{"uid": uid, "type": kind.__name__} for uid in uids],
            "data": dict(zip(uids, payloads, strict=True)),
        }

    info = data.get("Info") or {}
    time_sets = data.get("TimeSet") or []
    items = [_new_queue_item(item) for item in data.get("QueueItem") or []]
    cycle = dict(data.get("Cycle") or {})
    if info.get("CycleEnabled"):
        # 没有计时基准时 NextRunAt 为空，定时器会当成已到点马上跑。
        cycle["LastRunAt"] = datetime.now().astimezone()
    return await Config.add_queue(
        payload={
            "Data": {"FromTimeline": from_timeline},
            "Info": info,
            "Cycle": cycle,
            "TimeSet": members(TimeSet, time_sets),
            "QueueItem": members(QueueItem, items),
        }
    )


async def _replace_queue_members(
    queue_id: str,
    members: ConfigCollection[Any],
    entries: list[dict[str, Any]],
    *,
    add: Callable[..., Awaitable[tuple[UUID, Any]]],
    update: Callable[..., Awaitable[None]],
) -> None:
    """按 ``entries`` 的内容和顺序换掉整组：没列出来的删，没有 uid 的新建。

    其余只改给出的字段。
    """
    kept = [entry["uid"] for entry in entries if entry.get("uid") is not None]
    if len(set(kept)) != len(kept) or any(uid not in members for uid in kept):
        raise ValueError("队列已在别处改过，请刷新后重试")
    for uid in [uid for uid in members.keys() if uid not in kept]:
        members.remove(uid)
        await members.commit()
    order: list[UUID] = []
    for entry in entries:
        uid = entry.get("uid")
        fields = {key: value for key, value in entry.items() if key != "uid"}
        if uid is None:
            uid, _ = await add(queue_id, payload=fields)
        elif fields:
            await update(queue_id, str(uid), fields)
        order.append(uid)
    # 顺序没变就不写：定时关着时连排序也会被拒
    if order != list(members.keys()):
        members.set_order(order)
        await members.commit()


async def _replace_queue(queue_id: str, data: dict[str, Any]) -> None:
    """改一条队列；给出 ``TimeSet`` 或 ``QueueItem`` 时整组替换。"""
    queue = _queue_entry(queue_id)
    time_sets = data.get("TimeSet")

    async def replace_time_sets() -> None:
        await _replace_queue_members(
            queue_id,
            queue.TimeSet,
            time_sets or [],
            add=Config.add_time_set,
            update=Config.update_time_set,
        )

    # 定时关着就写不进去：同一次里要关掉的，趁关之前写；要打开的，打开以后写
    before = queue.time_editable
    if time_sets is not None and before:
        await replace_time_sets()
    fields = {key: data[key] for key in ("Info", "Cycle") if data.get(key)}
    if "FollowQueueId" in fields.get("Info", {}):
        fields["Info"] = _unfollow(queue, fields["Info"])
    if fields:
        looping = queue.Info.CycleEnabled
        await Config.update_queue(queue_id, fields)
        if not looping:
            await _skip_missed(queue)
    if time_sets is not None and not before:
        await replace_time_sets()
    items = data.get("QueueItem")
    if items is not None:

        async def add_item(
            queue_id: str, *, payload: dict[str, Any]
        ) -> tuple[UUID, QueueItem]:
            return await Config.add_queue_item(
                queue_id, payload=_new_queue_item(payload)
            )

        async def update_item(
            queue_id: str, item_id: str, data: dict[str, Any]
        ) -> None:
            _check_script(data.get("Info") or {})
            await Config.update_queue_item(queue_id, item_id, data)

        await _replace_queue_members(
            queue_id,
            queue.QueueItem,
            items,
            add=add_item,
            update=update_item,
        )


async def _skip_missed(queue: QueueConfig) -> None:
    """停用时记着的下次可能早过了，再启用时照写会马上跑一轮；改从现在数。

    接在别的后面的本来就只等这一次，过了也要跑。
    """
    planned = queue.Cycle.NextRunAtOverride
    if (
        queue.Info.CycleEnabled
        and queue.Info.FollowQueueId is None
        and planned is not None
        and planned <= datetime.now().astimezone()
    ):
        queue.advance_cycle_timer()
        await queue.commit()


def _unfollow(queue: QueueConfig, info: dict[str, Any]) -> dict[str, Any]:
    """不再接在原来那条后面：替它临时打开、等着到点的循环也要关上。"""
    before = queue.Info.FollowQueueId
    if before is None or str(info["FollowQueueId"]) == str(before):
        return info
    return {"CycleEnabled": False, **info}


def _check_script_file(queue: QueueConfig, data: dict[str, Any]) -> None:
    """无效路径会被模型静默清空，不能当作写好了。"""
    wanted = (data.get("Info") or {}).get("ScriptBeforeTask")
    if wanted and queue.Info.ScriptBeforeTask is None:
        raise ValueError("脚本文件不可用，请重新选择")


async def _move_queue_before(uid: UUID, before: UUID) -> None:
    order = [key for key in Config.QueueConfig.keys() if key != uid]
    order.insert(order.index(before), uid)
    Config.QueueConfig.set_order(order)
    await Config.QueueConfig.commit()


async def apply_queue_writes(writes: list[dict[str, Any]]) -> dict[str, str]:
    """时间轴一次改动牵涉的几条队列一起写；任何一条不合格，整批都不落。

    Returns:
        新建的队列：写入里给的 ref → 队列 ID。
    """
    created: dict[str, str] = {}
    async with config_manager.transaction():
        for write in writes:
            match write["op"]:
                case "create":
                    uid, queue = await create_queue(
                        write["queue"],
                        from_timeline=write.get("fromTimeline", True),
                    )
                    _check_script_file(queue, write["queue"])
                    if (before := write.get("before")) in Config.QueueConfig:
                        await _move_queue_before(uid, before)
                    created[write["ref"]] = str(uid)
                case "update":
                    queue_id = str(write["queueId"])
                    await _replace_queue(queue_id, write["queue"])
                    _check_script_file(_queue_entry(queue_id), write["queue"])
                case "delete":
                    _queue_entry(str(write["queueId"]))
                    await Config.del_queue(str(write["queueId"]))
        for write in writes:
            if ref := write.get("followRef"):
                queue = _queue_entry(str(write.get("queueId") or created[write["ref"]]))
                follow = {"FollowQueueId": created[ref]}
                info = write["queue"].get("Info") or {}
                if "CycleEnabled" in info:
                    follow["CycleEnabled"] = info["CycleEnabled"]
                await Config.update_queue(
                    str(queue.uid), {"Info": _unfollow(queue, follow)}
                )
        await RunWait.look()
    return created
