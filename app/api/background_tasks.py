"""只读查询显式公开的后台任务。"""

from typing import Any
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.core.background_tasks import BackgroundTaskManager, BackgroundTaskState
from app.models.schema import OutBase


class BackgroundTaskIn(BaseModel):
    taskId: UUID


class BackgroundTaskResult(BaseModel):
    state: BackgroundTaskState
    errorCode: str | None = None
    message: str | None = Field(
        default=None,
        description="失败原因（仅可展示的异常，如插件错误）或运行中的当前步骤说明",
    )
    detail: dict[str, Any] | None = Field(
        default=None, description="失败原因的结构化附加信息"
    )


class BackgroundTaskOut(OutBase):
    data: BackgroundTaskResult | None = None


router = APIRouter(prefix="/api/background_tasks", tags=["后台任务"])


@router.post("/get", tags=["Get"], response_model=BackgroundTaskOut)
async def get_background_task(body: BackgroundTaskIn) -> BackgroundTaskOut:
    """读取任务执行状态和近期终态。"""
    result = BackgroundTaskManager.public_result(body.taskId)
    if result is None:
        return BackgroundTaskOut(
            code=404, status="error", message="background_task_not_found"
        )
    return BackgroundTaskOut(
        data=BackgroundTaskResult(
            state=result.state,
            errorCode=result.error_code,
            message=result.message,
            detail=result.detail,
        )
    )
