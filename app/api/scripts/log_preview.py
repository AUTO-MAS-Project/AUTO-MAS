"""通用脚本编辑器的本机日志预览。"""

import asyncio
from typing import Literal

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.config.errors import DeletedNodeError
from app.core import Config
from app.core.local_control_auth import authenticated_local_tool
from app.models.config.script import GeneralConfig
from app.models.schema import OutBase
from app.task.general.log_preview import preview_log
from app.utils.remote_origin import is_remote_request

router = APIRouter()


class LogPreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    scriptId: str
    mode: Literal["head", "tail"]
    lines: int = Field(ge=-1)
    logPathFormat: str | None = Field(default=None, max_length=256)


class LogPreviewData(BaseModel):
    fileName: str
    lines: list[str]
    truncated: bool


class LogPreviewOut(OutBase):
    data: LogPreviewData | None = None


@router.post("/general/log-preview")
async def preview_general_log(
    request: Request,
    body: LogPreviewIn,
    proof: str | None = Header(default=None, alias="X-MAS-Local-Tool"),
) -> LogPreviewOut:
    from ..dispatch import _local_node_reader, _loopback_host

    # 打包版 loadFile 页面没有 HTTP Origin，必须额外校验主窗口签发的短期凭据。
    desktop = (
        request.headers.get("origin") in ("null", "file://")
        and request.client is not None
        and _loopback_host(request.client.host)
        and _loopback_host(request.url.hostname)
        and authenticated_local_tool(
            "general", body.scriptId, "log-preview", proof or ""
        )
    )
    if is_remote_request() or not (desktop or _local_node_reader(request)):
        raise HTTPException(403, "仅限本机操作")

    def error(reason: str) -> LogPreviewOut:
        return LogPreviewOut(code=400, status="error", message=reason)

    try:
        entry = Config.ScriptConfig[body.scriptId]
    except (KeyError, ValueError, DeletedNodeError):
        return error("missing")
    if not isinstance(entry, GeneralConfig) or entry.Script.LogPath is None:
        return error("missing")
    fmt = (
        body.logPathFormat
        if "logPathFormat" in body.model_fields_set
        else entry.Script.LogPathFormat
    )
    if fmt is None:
        return error("format")
    try:
        name, rows, truncated = await asyncio.to_thread(
            preview_log, entry.Script.LogPath, fmt, body.mode, body.lines
        )
    except FileNotFoundError:
        return error("noMatch" if fmt else "missing")
    except OverflowError:
        return error("limit")
    except (ValueError, IndexError):
        return error("format")
    except (OSError, RuntimeError):
        return error("unreadable")
    return LogPreviewOut(
        data=LogPreviewData(fileName=name, lines=rows, truncated=truncated)
    )
