"""脚本创建与通用编辑器的项目操作。"""

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.core import Plugin
from app.models.schema import OutBase
from app.utils import get_logger

router = APIRouter()
logger = get_logger("脚本项目")

_INSTALL_PROJECT_PLUGIN = "请安装并启用支持此操作的 MFW 项目更新插件"
_PROJECT_ICON_SUFFIXES = {
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".ico",
    ".bmp",
    ".svg",
    ".avif",
}


class ProjectSourcesIn(BaseModel):
    scriptId: str | None = None


class ProjectSourceItem(BaseModel):
    scriptId: str
    name: str = ""
    type: str
    projectName: str = ""
    version: str = ""
    busy: bool = False


class ProjectSourcesOut(OutBase):
    data: list[ProjectSourceItem] = Field(default_factory=list)


class ReuseProjectIn(BaseModel):
    scriptId: str = Field(min_length=1)
    sourceScriptId: str = Field(min_length=1)


class ImportProjectIn(BaseModel):
    scriptId: str = Field(min_length=1)
    sourcePath: str = Field(min_length=1)


class DetectProjectIn(BaseModel):
    path: str = Field(min_length=1)


class DetectedProject(BaseModel):
    loadable: bool
    name: str | None = None
    version: str | None = None
    error: str | None = None


class DetectProjectOut(OutBase):
    data: DetectedProject | None = None


@router.get("/project-icon", summary="读取脚本的项目图标", response_class=FileResponse)
async def get_project_icon(scriptId: str) -> FileResponse:
    service = Plugin.services.get("maafw.project.v1.get_icon")
    try:
        result = await service({"script_id": scriptId}) if service is not None else None
        match result:
            case {"ok": True, "path": str(path)}:
                icon = Path(path)
                if (
                    icon.is_absolute()
                    and icon.suffix.lower() in _PROJECT_ICON_SUFFIXES
                    and icon.is_file()
                ):
                    return FileResponse(icon, headers={"Cache-Control": "no-cache"})
    except Exception as error:
        logger.warning(f"读取项目图标失败（{type(error).__name__}）")
    raise HTTPException(status_code=404, detail="项目图标不存在")


@router.post("/creation/project-sources", summary="列出创建脚本时可复用的项目")
async def list_project_sources(
    payload: ProjectSourcesIn = Body(default_factory=ProjectSourcesIn),
) -> ProjectSourcesOut:
    service = Plugin.services.get("maafw.project.v1.list_embedded_sources")
    if service is None:
        return ProjectSourcesOut()
    try:
        request = {} if payload.scriptId is None else {"script_id": payload.scriptId}
        result = await service(request)
        if result["ok"] is True:
            return ProjectSourcesOut(data=result["data"])
    except Exception as error:
        logger.warning(f"读取可复用的项目失败（{type(error).__name__}）")
    return ProjectSourcesOut(code=500, status="error", message="读取可复用的脚本失败")


async def _change_project(
    service: Callable[[dict[str, str]], Awaitable[dict[str, Any]]] | None,
    request: dict[str, str],
    failure_code: str,
    failure_message: str,
) -> OutBase:
    if service is None:
        return OutBase(code=503, status="error", message=_INSTALL_PROJECT_PLUGIN)
    try:
        result = await service(request)
        if result["ok"] is True:
            return OutBase(message=result["message"])
        if result["ok"] is False and result["code"] == failure_code:
            code = result["detail"]["http_code"]
            if type(code) is int and 400 <= code < 600:
                return OutBase(code=code, status="error", message=result["message"])
    except Exception as error:
        logger.warning(f"{failure_message}（{type(error).__name__}）")
    return OutBase(code=500, status="error", message=failure_message)


@router.post("/creation/reuse-project", summary="创建脚本时复用已有项目")
async def reuse_project(payload: ReuseProjectIn) -> OutBase:
    return await _change_project(
        Plugin.services.get("maafw.project.v1.clone_embedded"),
        {"script_id": payload.scriptId, "source_script_id": payload.sourceScriptId},
        "clone_failed",
        "复用项目失败",
    )


@router.post("/project-hint/import", summary="从通用脚本的项目提示导入项目")
async def import_hinted_project(payload: ImportProjectIn) -> OutBase:
    return await _change_project(
        Plugin.services.get("maafw.project.v1.reimport"),
        {"script_id": payload.scriptId, "source_path": payload.sourcePath},
        "import_failed",
        "导入失败",
    )


@router.post("/project-hint/detect", summary="检查通用脚本目录是否能导入为项目")
async def detect_hinted_project(payload: DetectProjectIn) -> DetectProjectOut:
    service = Plugin.services.get("maafw.project.v1.detect_path")
    if service is None:
        return DetectProjectOut()
    try:
        result = await service({"path": payload.path})
        if result["ok"] is True:
            return DetectProjectOut(data=DetectedProject.model_validate(result))
        if result["ok"] is False and result["code"] == "invalid_request":
            return DetectProjectOut(
                code=400, status="error", message="项目探测请求无效"
            )
    except Exception as error:
        logger.warning(f"检查项目目录失败（{type(error).__name__}）")
    return DetectProjectOut(code=500, status="error", message="检查项目目录失败")
