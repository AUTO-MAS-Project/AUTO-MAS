"""宿主只读的托管会话能力查询；它不预占资源，也不代替插件的最终账号筛选。"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from app.core.background_tasks import wait_until_settled
from app.execution_session.types import ExecutionSessionSpec
from app.models.config import ScriptEntry
from app.models.task import TaskMode
from app.plugin.base.script import ExecutionSessionCheckContext, ExecutionSessionReason
from app.plugin.errors import PluginBusyError, PluginPrecheckError
from app.task.user_expander import _automatic_task_config
from app.utils import get_logger

if TYPE_CHECKING:
    from app.plugin.base.script import ScriptTypeDecl

logger = get_logger("任务调度")
CHILD = ExecutionSessionSpec(kind="child_session")


async def check_declared_reason(
    entry: ScriptEntry, session: ExecutionSessionSpec, decl: ScriptTypeDecl
) -> ExecutionSessionReason | None:
    """调用方持有适配器调用门；只在回调期间覆盖配置写入策略，不包裹准备或执行。"""
    with _automatic_task_config(entry, TaskMode.AUTO_PROXY, read_only=True):
        try:
            # SDK 可能在线程中读取项目文件。等待者取消后仍须守住调用门和
            # 只读作用域，直到底层探测实际退出，再向上层传播取消。
            return await wait_until_settled(
                asyncio.create_task(
                    decl.execution_session_reason(
                        entry, ExecutionSessionCheckContext(session)
                    )
                )
            )
        except Exception as error:
            # SDK 校验不合法的返回值、执行延迟探测；异常不等于主动声明不兼容。
            # 异常原文可能含配置路径、用户名等，不回显。CancelledError 不在此捕获。
            logger.warning(
                f"插件执行会话检查失败：{session.kind} / {type(error).__name__}"
            )
            return "plugin_unavailable"


async def query_task_reason(
    entry: object, session: ExecutionSessionSpec = CHILD
) -> ExecutionSessionReason | None:
    """短调用门只覆盖此次查询；实际派发在自己持锁、持门期间重新检查。"""
    from app.core import Plugin

    if session.kind == "main":
        return None
    if not isinstance(entry, ScriptEntry):
        return "unsupported_config"
    try:
        with Plugin.execution_adapter(entry) as (decl, _):
            return await check_declared_reason(entry, session, decl)
    except (PluginBusyError, PluginPrecheckError):
        return "plugin_unavailable"


def reason_message(reason: ExecutionSessionReason) -> str:
    if reason == "unsupported_config":
        return f"当前配置不支持目标执行会话（{reason}）"
    return f"无法确认插件是否支持目标执行会话，请检查插件状态和日志后重试（{reason}）"
