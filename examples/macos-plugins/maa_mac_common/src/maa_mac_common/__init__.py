"""两个 PlayCover 示例共享的 SDK 操作。"""

import asyncio
import sys
from datetime import datetime
from pathlib import Path
from uuid import UUID

from auto_mas_core import Config, History, ScriptEntry, TaskScriptItem
from auto_mas_core.host.models_schema import HistoryStatus, HistoryWrite
from auto_mas_core.host.utils_common_process_runner import ProcessRunner
from fastapi import HTTPException, Request


async def account_choices(
    request: Request, script_type: type[ScriptEntry], label: str, choices
):
    try:
        uid = UUID(request.query_params.get("configUid", ""))
    except ValueError as exc:
        raise HTTPException(400, f"请选择有效的 {label} 托管账号。") from exc
    for script in Config.ScriptConfig.values():
        if isinstance(script, script_type) and script.users.get(uid) is not None:
            try:
                return await asyncio.to_thread(choices, script)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
    raise HTTPException(400, f"所选账号不属于 {label} 托管。")


async def open_directory(directory: Path, missing: str) -> None:
    if sys.platform != "darwin":
        raise ValueError("在访达中打开配置目录需要 macOS。")
    if not directory.is_dir():
        raise ValueError(missing)
    result = await ProcessRunner.run_process(
        "/usr/bin/open", "-a", "Finder", str(directory), timeout=10
    )
    if result.returncode:
        raise ValueError("访达未能打开原生配置目录。")


async def record_results(script: TaskScriptItem) -> None:
    states: dict[str, HistoryStatus] = {
        "完成": "success",
        "异常": "error",
        "已取消": "cancelled",
        "跳过": "skipped",
    }
    for user in script.users.values():
        status = states.get(user.info.status)
        if status is None:
            continue
        logs = [item.info for item in user.logs.values()]
        message = (
            logs[-1].status if logs and status != "cancelled" else user.info.status
        )
        await History.record(
            HistoryWrite(
                time=logs[-1].start_time if logs else datetime.now().astimezone(),
                username=user.info.name,
                script_name=script.info.name,
                status=status,
                message=message,
                logs="".join(line for log in logs for line in log.content) or message,
            )
        )
