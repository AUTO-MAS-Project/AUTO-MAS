"""宿主任务服务。历史身份、通知通道与维护查询在宿主侧解析。"""

from dataclasses import asdict
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.models.config import UserEntry

from app.execution_session.errors import SessionUnavailable
from app.execution_session.protocol import Frame


async def dispatch_service(script, held, method: str, data: Frame) -> object:
    if method == "maintenance":
        from app.core import Config, GameMaintenance

        window = await GameMaintenance.get_active(data["game"], proxy=Config.proxy)
        return [window.start.isoformat(), window.end.isoformat()] if window else None
    if method in {"user_history", "record_history"}:
        from app.core import History
        from app.core.history import HistorySaveError
        from app.models.schema import HistoryWrite

        uid = data["uid"]
        if uid not in held:
            raise SessionUnavailable("账号租约已失效")
        user = script.users[uid]
        records = [data["record"]] if method == "record_history" else data["records"]
        for raw in records:
            record = HistoryWrite.model_validate(
                {
                    **raw,
                    "username": user.info.name,
                    "script_name": script.info.name,
                    # 子会话不能指示主进程移动本地文件或采集主桌面回放。
                    "attachments": [],
                }
            )
            try:
                saved = await History.record(record)
            except HistorySaveError as error:
                if method != "record_history":
                    raise
                # 文件路径和系统异常文本只留在宿主。
                return {
                    "save_error": {
                        "record_id": str(error.record_id) if error.record_id else None,
                        "record_saved": error.record_saved,
                        "errors": [
                            {
                                "stage": issue.stage,
                                "error_type": issue.error_type,
                                "recovered": issue.recovered,
                                "message": "宿主历史存储异常",
                            }
                            for issue in error.errors
                        ],
                    }
                }
            if method == "record_history":
                return saved.model_dump(mode="json")
        return None
    if method == "local_notice":
        from app.core import Notify
        from app.models.notification import LocalNotice

        await Notify.send_notice(LocalNotice(**data["notice"]))
        return None
    if method == "notify_targets":
        from app.core import Notify

        kind = data["kind"]
        if kind == "failure":
            return [{"scope": "failure"}] if Notify.failure_targets() else []
        if kind == "user_statistic":
            uid = data.get("uid")
            entry = next(
                (item for item, _ in held.values() if str(item.uid) == uid), None
            )
            if entry is None or not Notify.user_statistic_targets(entry):
                return []
            return [{"scope": "user_statistic", "uid": str(entry.uid)}]
        if kind == "statistic":
            uid = data.get("uid")
            entry = (
                next((item for item, _ in held.values() if str(item.uid) == uid), None)
                if uid is not None
                else None
            )
            empty_policy = data.get("global_empty_policy", "send")
            compact_summary = bool(data.get("compact_summary", False))
            targets: list[Frame] = []
            if Notify.statistic_targets(
                None,
                global_empty_policy=empty_policy,
                compact_summary=compact_summary,
            ):
                targets.append(
                    {
                        "scope": "global",
                        "empty_policy": empty_policy,
                        "compact_summary": compact_summary,
                    }
                )
            if entry is not None and Notify.user_statistic_targets(entry):
                targets.append(
                    {
                        "scope": "user_statistic",
                        "uid": str(entry.uid),
                        "compact_summary": compact_summary,
                    }
                )
            return targets
        raise SessionUnavailable("未授权的通知目标查询")
    if method in {"statistics", "notify", "proxy_result"}:
        from app.core import Notify
        from app.models.notification import resolve_content
        from app.models.notification.report import TaskResultReport

        from .clients import unpack_payload

        task = script.task_info
        if task is None:
            raise SessionUnavailable("托管已脱离任务树")

        def held_account(user_id: str) -> "UserEntry":
            for entry, _ in held.values():
                if str(entry.uid) == user_id:
                    return entry
            raise SessionUnavailable("账号租约已失效")

        if method == "statistics":
            result = await Notify.push_statistics_report(
                payload=unpack_payload(data["payload"]),
                user_config=held_account(data["user_id"]) if data["user_id"] else None,
                task_info=task,
                compact_summary=data["compact_summary"],
            )
        elif method == "notify":
            operation = data.get("operation")
            if operation is not None:
                payload = unpack_payload(data["payload"])
                attempts = data["attempts"]
                retry_delay = data["retry_delay"]
                if operation == "global":
                    result = await Notify.send_global(
                        payload,
                        include_system=data["include_system"],
                        empty_policy=data["empty_policy"],
                        system_timeout_seconds=data["system_timeout_seconds"],
                        attempts=attempts,
                        retry_delay=retry_delay,
                    )
                elif operation == "user":
                    result = await Notify.send_user(
                        payload,
                        held_account(data["uid"]),
                        attempts=attempts,
                        retry_delay=retry_delay,
                    )
                elif operation == "statistics":
                    result = await Notify.send_statistics(
                        payload,
                        held_account(data["uid"]) if data["uid"] is not None else None,
                        global_empty_policy=data["global_empty_policy"],
                        compact_summary=data["compact_summary"],
                        attempts=attempts,
                        retry_delay=retry_delay,
                    )
                else:
                    raise SessionUnavailable("未授权的通知操作")
                return asdict(result)
            targets = []
            for target in data["targets"]:
                if target["scope"] == "global":
                    item = Notify.global_target(
                        empty_policy=target.get("empty_policy", "send"),
                        include_system=target.get("include_system", False),
                        system_timeout_seconds=target.get("system_timeout_seconds"),
                    )
                    targets.append(
                        Notify._prefer_compact_summaries(item)
                        if target.get("compact_summary")
                        else item
                    )
                elif target["scope"] == "failure":
                    targets.extend(Notify.failure_targets())
                elif target["scope"] == "user_statistic":
                    items = Notify.user_statistic_targets(held_account(target["uid"]))
                    if target.get("compact_summary"):
                        items = [
                            Notify._prefer_compact_summaries(item) for item in items
                        ]
                    targets.extend(items)
                elif target["scope"] == "user":
                    targets.append(Notify.user_target(held_account(target["uid"])))
                else:
                    raise SessionUnavailable("未授权的通知目标")
            if not targets:
                from app.models.notification.channel import DispatchResult

                return asdict(DispatchResult())
            result = await Notify.dispatch_task_notification(
                unpack_payload(data["payload"]), targets, task_info=task
            )
        else:
            result = await Notify.push_proxy_result(
                title=data["title"],
                report=TaskResultReport.from_message(data["report"]),
                task_info=task,
                images=resolve_content(unpack_payload(data["images"]).images),
                include_system=data["include_system"],
            )
        return asdict(result)
    raise SessionUnavailable("未授权的宿主调用")
