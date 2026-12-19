"""托管和队列项共用同一套执行会话引用。"""

from typing import Annotated

from pydantic import Field

from app.config import ConfigEntry, ConfigGroup, select
from app.config.task_fields import _TaskField
from app.execution_session import ExecutionSessionRef


class ExecutionSessionOwner(ConfigEntry):
    class SessionFields(ConfigGroup):
        target: Annotated[
            ExecutionSessionRef,
            select(endpoint="/api/execution-session/options?scope=script"),
        ] = Field(default="main", description="默认执行会话")

    execution_session: Annotated[SessionFields, _TaskField.INPUT] = Field(
        default_factory=SessionFields, description="执行会话"
    )
