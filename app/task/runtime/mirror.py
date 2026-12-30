"""子执行器只镜像本次下发的一棵托管树。主进程按运行 UUID 回放，不允许改写配置身份。"""

from collections.abc import Callable

from app.config import config_manager
from app.config.signals import ConfigEvent, FieldChangeEvent
from app.execution_session.protocol import Frame
from app.models.task import LogRecord, TaskItem, TaskScriptItem, TaskUserItem


def snapshot(script: TaskScriptItem) -> Frame:
    task = script.task_info
    if task is None:
        raise ValueError("托管未挂入任务树")
    return {
        "task": str(task.uid),
        "task_info": task.info.model_dump(mode="json", exclude={"result"}),
        "script": str(script.uid),
        "info": script.info.model_dump(mode="json", exclude={"result"}),
        "queued": script._run_days is not None,
        "users": {
            str(uid): user.info.model_dump(mode="json", exclude={"result"})
            for uid, user in script.users.items()
        },
    }


async def restore(data: Frame) -> tuple[TaskItem, TaskScriptItem]:
    task = TaskItem.build(uid=data["task"], payload={"info": data["task_info"]})
    await task.activate()
    sid = task.scripts.add(
        TaskScriptItem, uid=data["script"], payload={"info": data["info"]}
    )
    await task.scripts.commit()
    script = task.scripts[sid]
    if data["queued"]:
        script._run_days = ()
    for uid, info in data["users"].items():
        script.users.add(TaskUserItem, uid=uid, payload={"info": info})
    await script.users.commit()
    task.current.index = sid
    await task.commit()
    return task, script


def observe(
    script: TaskScriptItem, send: Callable[[Frame], None]
) -> Callable[..., object]:
    def publish(frame: Frame) -> None:
        if config_manager.in_transaction:
            config_manager.on_commit(lambda: send(frame))
        else:
            send(frame)

    # 运行时信号仅在单次使用的子进程中安装。提交期间只排队，不等待主进程事务。
    @TaskScriptItem.connect(phase="runtime")
    @TaskUserItem.connect(phase="runtime")
    @LogRecord.connect(phase="runtime")
    async def changed(sender: object, event: ConfigEvent) -> None:
        if event.kind not in ("set", "add") and not (
            isinstance(event, FieldChangeEvent) and isinstance(event.node, LogRecord)
        ):
            return
        if isinstance(event, FieldChangeEvent):
            node = event.node.effective
            if node.root.uid != script.root.uid or event.value == event.old_value:
                return
            if isinstance(node, LogRecord):
                assert node.parent is not None
                user = node.parent.parent
                assert isinstance(user, TaskUserItem)
                publish(
                    {
                        "type": "log",
                        "user": str(user.uid),
                        "uid": str(node.uid),
                        "info": node.info.model_dump(mode="json"),
                    }
                )
            elif isinstance(node, (TaskUserItem, TaskScriptItem)):
                if event.group == "info" and event.field == "status":
                    publish(
                        {"type": "status", "uid": str(node.uid), "status": event.value}
                    )
                elif isinstance(node, TaskScriptItem) and event.group == "current":
                    publish(
                        {
                            "type": "current",
                            "data": node.current.model_dump(mode="json"),
                        }
                    )
                elif isinstance(node, TaskUserItem) and event.group == "log_analysis":
                    publish(
                        {
                            "type": "analysis",
                            "uid": str(node.uid),
                            "data": {
                                "nodes": [
                                    n.model_dump(mode="json")
                                    for n in node.log_analysis.nodes
                                ],
                                "close_reason": node.log_analysis.close_reason,
                            },
                        }
                    )
        elif (
            isinstance(event.entry, LogRecord)
            and event.collection.root is script.root
            and isinstance(event.collection.parent, TaskUserItem)
        ):
            publish(
                {
                    "type": "log",
                    "user": str(event.collection.parent.uid),
                    "uid": str(event.uid),
                    "info": event.entry.effective.info.model_dump(mode="json"),
                }
            )

    # 仅监听本次运行树中的日志集合，不订阅同类的受管配置集合。
    for user in script.users.values():
        user.logs.connect(changed, phase="runtime")
    return changed


async def apply(script: TaskScriptItem, event: Frame) -> None:
    match event["type"]:
        case "account_admission":
            if not isinstance(event["admitted"], bool):
                raise ValueError("无效的账号准入结果")
            script._plugin_has_admitted_user = event["admitted"]
        case "status":
            node = (
                script
                if event["uid"] == str(script.uid)
                else script.users[event["uid"]]
            )
            await node.set_state(status=event["status"])
        case "current":
            current = TaskScriptItem.Current.model_validate(event["data"])
            if current.index is not None and current.index not in script.users:
                raise ValueError("运行账号不存在")
            script.current.index = current.index
            script.current.log = current.log
            await script.commit()
        case "log":
            logs = script.users[event["user"]].logs
            uid = event["uid"]
            if uid not in logs:
                logs.add(LogRecord, uid=uid, payload={"info": event["info"]})
                await logs.commit()
            else:
                await logs[uid].update(
                    LogRecord.model_validate({"info": event["info"]})
                )
        case "analysis":
            user = script.users[event["uid"]]
            values = type(user.log_analysis).model_validate(event["data"])
            user.log_analysis.nodes = values.nodes
            user.log_analysis.close_reason = values.close_reason
            await user.commit()
        case "details":
            script.users[event["uid"]].set_completion_details(tuple(event["lines"]))
        case _:
            raise ValueError("未知运行树增量")
