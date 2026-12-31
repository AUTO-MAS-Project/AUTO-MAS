"""运行树只授权本次托管。配置节点通过宿主原生事务读写，非配置结果单独上报。"""

from typing import TYPE_CHECKING, Any

from app.config import ConfigCollection
from app.config.core.node import ConfigNode
from app.execution_session.errors import SessionUnavailable
from app.execution_session.protocol import Frame
from app.models.task import TaskItem, TaskScriptItem, TaskUserItem

if TYPE_CHECKING:
    from .config_client import ConfigClient
    from .config_host import ConfigSession


def snapshot(script: TaskScriptItem, session: "ConfigSession") -> Frame:
    task = script.task_info
    if task is None:
        raise ValueError("托管未挂入任务树")

    def current() -> bool:
        return task.scripts.get(script.uid) is script

    return {
        "task_view": session.attach(
            task,
            current=current,
            allowed={"info": {"name", "mode", "status", "trigger"}},
            inputs={
                "info": {"result": lambda: task.compute_result(only=script)},
                "current": {
                    "index": script.uid,
                    "log": lambda: task.compute_log(only=script),
                },
            },
            shared=True,
        ),
        "info": script.info.model_dump(mode="json", exclude={"result"}),
        "queued": script._run_days is not None,
        "view": session.attach(script, current=current, shared=True),
    }


def restore(data: Frame, client: "ConfigClient") -> tuple[TaskItem, TaskScriptItem]:
    # 父任务状态由宿主调度器维护，停止检查与收尾直接读取最新值。
    # 现场父链只包含本次托管，不挂载其余托管或调度动作。
    task = client.mount(TaskItem, view=data["task_view"])
    script = client.mount(TaskScriptItem, view=data["view"], parent=task.scripts)
    if data["queued"]:
        script._run_days = ()
    return task, script


def check_collection(node: ConfigCollection, method: str) -> None:
    """L1 固定运行名单。执行器只可向本次账号的日志集合追加记录。"""
    if not isinstance(node.parent, TaskUserItem) or method != "add":
        raise SessionUnavailable("不能改写运行清单或替换已有日志")


def check_field(node: ConfigNode, group: str, name: str, value: Any) -> None:
    """允许上报原运行树增量，不授予修改运行身份和调度参数的权限。"""
    if (
        isinstance(node, (TaskScriptItem, TaskUserItem))
        and group == "info"
        and name != "status"
    ):
        raise SessionUnavailable("不能改写运行身份或任务参数")
    if isinstance(node, TaskScriptItem) and (group, name) == ("current", "index"):
        if value is not None and node.users.get(value) is None:
            raise ValueError("运行账号不存在")


def check_update(node: ConfigNode, patch: ConfigNode) -> None:
    for group in patch.model_fields_set:
        fields = patch.__dict__[group]
        for key in fields.model_fields_set:
            check_field(node, group, key, fields.__dict__[key])


def apply(script: TaskScriptItem, event: Frame) -> None:
    match event["type"]:
        case "account_admission":
            if not isinstance(event["admitted"], bool):
                raise ValueError("无效的账号准入结果")
            script._plugin_has_admitted_user = event["admitted"]
        case "details":
            script.users[event["uid"]].set_completion_details(tuple(event["lines"]))
        case _:
            raise ValueError("未知运行树增量")
