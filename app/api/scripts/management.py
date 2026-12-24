#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2024-2025 DLmaster361
#   Copyright © 2025 MoeSnowyFox
#   Copyright © 2025-2026 AUTO-MAS Team
#   This file is part of AUTO-MAS.
#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of
#   the License, or (at your option) any later version.
#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty
#   of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See
#   the GNU Affero General Public License for more details.
#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.
#   Contact: DLmaster_361@163.com

"""托管管理路由与端点专用模型。"""

import asyncio
import uuid
from pathlib import Path
from typing import (
    Dict,
    List,
    Optional,
    Union,
)

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from pydantic import (
    BaseModel,
    Field,
    SerializeAsAny,
    SkipValidation,
    ValidationError,
)

import app.models.config as _config_models
from app.api._config_editors import (
    FrontendWriteGuard,
    config_editor_context,
    config_update_data,
    config_update_result,
    require_frontend_activation,
)
from app.api._error_codes import config_error_code
from app.config.errors import ConfigAggregateError
from app.config.wire import ConfigInput, ConfigPayload
from app.core import Config
from app.core.game_calendar import calendar_script_games
from app.core.local_control_auth import CONTROL_HEADER, authenticated
from app.models.config.script import reject_invalid_log_formats
from app.models.schema import (
    ConfigSnapshotOut,
    ConfigUpdateOut,
    DeclarativeConfigGetOut,
    OutBase,
    ScriptDeleteIn,
    UserInBase,
)
from app.models.script_access import script_users
from app.plugin.base.script import ExecutionSessionReason
from app.task.general.log_path import resolve_log_preview
from app.utils import get_logger

BAAHConfig = ConfigPayload[_config_models.BAAHConfig]


BAAHConfigInput = ConfigInput[_config_models.BAAHConfig]


GeneralConfig = ConfigPayload[_config_models.GeneralConfig]


GeneralConfigInput = ConfigInput[_config_models.GeneralConfig]


MaaEndConfig = ConfigPayload[_config_models.MaaEndConfig]


MaaEndConfigInput = ConfigInput[_config_models.MaaEndConfig]


OkNteConfig = ConfigPayload[_config_models.OkNteConfig]


OkNteConfigInput = ConfigInput[_config_models.OkNteConfig]


class ScriptIndexItem(BaseModel):
    uid: str = Field(..., description="唯一标识符")
    type: str = Field(
        json_schema_extra={
            "enum": [
                "GeneralConfig",
                "OkwwConfig",
                "OkNteConfig",
                "MaaEndConfig",
                "HSRConfig",
                "BAAHConfig",
            ]
        },
        default=...,
        description="配置类型",
    )

    activityGame: str | None = Field(
        default=None, description="对应的游戏活动标识，无游戏归属时为空"
    )
    pluginAvailable: bool = Field(
        default=True,
        description="所属插件当前是否可用；插件托管的插件不在已启用状态时为 false",
    )

    desktopSessionReason: ExecutionSessionReason | None = None
    desktopSessionSupported: bool | None = Field(
        default=None, description="查询单个托管时返回当前配置是否支持桌面分身"
    )


class ScriptCreateIn(BaseModel):
    type: str = Field(
        json_schema_extra={
            "enum": [
                "General",
                "Okww",
                "OkNte",
                "MaaEnd",
                "HSR",
                "ZzzOd",
                "BAAH",
            ]
        },
        default=...,
        description="托管类型: MAA脚本, 通用脚本, OK-WW脚本, OK-NTE脚本, SRC脚本, MaaEnd脚本, M9A脚本, MaaFW脚本, HSR脚本, ZZZ-OD脚本, BAAH脚本, 奇想盒脚本, MSS脚本",
    )
    scriptId: str | None = Field(
        default=None, description="直接从该托管ID复制创建, 仅在复制创建时使用"
    )


class ScriptCreateOut(OutBase):
    scriptId: str = Field(..., description="新创建的托管ID")
    data: Union[
        SerializeAsAny[BaseModel],
        GeneralConfig,
        OkNteConfig,
        MaaEndConfig,
        BAAHConfig,
    ] = Field(..., description="托管配置数据")


class ScriptGetIn(BaseModel):
    scriptId: Optional[str] = Field(
        default=None, description="托管ID, 未携带时表示获取所有托管数据"
    )


class ScriptGetOut(DeclarativeConfigGetOut):
    index: List[ScriptIndexItem] = Field(..., description="托管索引列表")
    data: Dict[
        str,
        Union[
            SerializeAsAny[BaseModel],
            GeneralConfig,
            OkNteConfig,
            MaaEndConfig,
            BAAHConfig,
        ],
    ] = Field(..., description="托管数据字典, key来自于index列表的uid")


class GeneralLogPreviewIn(BaseModel):
    scriptId: str
    logPath: str
    logPathFormat: str


class GeneralLogPreviewOut(OutBase):
    path: str | None = None


class ScriptLockIn(UserInBase):
    userId: str | None = Field(default=None, description="省略时查询托管本体")


class ScriptLockOut(ConfigSnapshotOut):
    locked: bool = Field(default=False, description="目标配置当前是否被锁定")


class ScriptUpdateIn(BaseModel):
    scriptId: str = Field(..., description="托管ID")
    data: SkipValidation[
        Union[
            SerializeAsAny[BaseModel],
            GeneralConfigInput,
            OkNteConfigInput,
            MaaEndConfigInput,
            BAAHConfigInput,
        ]
    ] = Field(..., description="托管更新数据")


class ScriptReorderIn(BaseModel):
    indexList: List[str] = Field(..., description="托管ID列表, 按新顺序排列")


class ScriptTypesOut(OutBase):
    types: list[str] = Field(default_factory=list)


router = APIRouter()


@router.get("/types", tags=["Get"], response_model=ScriptTypesOut)
async def get_script_types() -> ScriptTypesOut:
    """返回当前已启用的内置和插件托管类型，供新建页面实时筛选能力。"""
    return ScriptTypesOut(types=list(Config.script_classes))


logger = get_logger("托管管理 API")


def _plugin_available(config: object) -> bool:
    """插件托管：有处于已启用状态、类型命中的声明才算可用（同运行时的分派判法）。"""
    from app.core.plugin import Plugin
    from app.models.config import ScriptEntry
    from app.plugin.types import PluginState

    if not isinstance(config, ScriptEntry):
        return True
    for record in Plugin.list_plugins():
        decl = Plugin.script_types.get(record.uid)
        if (
            decl is not None
            and record.info.state == PluginState.ENABLED
            and isinstance(config, decl.script_type)
        ):
            return True
    return False


@router.post(
    "/add",
    tags=["Add"],
    summary="添加托管",
    response_model=ScriptCreateOut,
    status_code=200,
)
async def add_script(script: ScriptCreateIn = Body(...)) -> ScriptCreateOut:

    try:
        uid, config = await Config.add_script(script.type, script.scriptId)
        data = ConfigPayload[type(config)](
            **config.model_dump(context={"audience": "api"})
        )
    except Exception as e:
        logger.opt(exception=True).warning(f"add_script失败: {type(e).__name__}: {e}")
        return ScriptCreateOut(
            code=500,
            status="error",
            message=f"{type(e).__name__}: {str(e)}",
            scriptId="",
            data=GeneralConfig(**{}),
        )
    # 动态 ConfigPayload 按实际配置类生成，静态类型无法把泛型联合分配到响应联合。
    return ScriptCreateOut(scriptId=str(uid), data=data)  # pyright: ignore[reportArgumentType]


@router.post(
    "/get",
    tags=["Get"],
    summary="查询托管配置信息",
    response_model=ScriptGetOut,
    status_code=200,
)
async def get_script(script: ScriptGetIn = Body(...)) -> ScriptGetOut:

    try:
        index, data = await Config.get_script(script.scriptId)
        activity_games = calendar_script_games()
        editor = None
        reason = None
        desktop_session_supported = None
        if script.scriptId and index:
            from app.execution_session.admission import query_task_reason

            entry = Config.ScriptConfig[script.scriptId]
            editor = config_editor_context(entry)
            reason = await query_task_reason(entry)
            desktop_session_supported = reason is None
        index = [
            ScriptIndexItem(
                **item,
                activityGame=activity_games.get(
                    type(Config.ScriptConfig[uuid.UUID(item["uid"])])
                ),
                desktopSessionReason=reason,
                pluginAvailable=_plugin_available(
                    Config.ScriptConfig[uuid.UUID(item["uid"])]
                ),
                desktopSessionSupported=desktop_session_supported,
            )
            for item in index
        ]
        data = {
            uid: ConfigPayload[type(Config.ScriptConfig[uuid.UUID(uid)])](**cfg)
            for uid, cfg in data.items()
        }
    except Exception as e:
        logger.opt(exception=True).warning(f"get_script失败: {type(e).__name__}: {e}")
        return ScriptGetOut(
            code=500,
            status="error",
            message=f"{type(e).__name__}: {str(e)}",
            index=[],
            data={},
        )
    # 配置框架运行时生成具体投影类，保留现有联合响应的兼容契约。
    return ScriptGetOut(
        editor=editor,
        index=index,
        data=data,  # pyright: ignore[reportArgumentType]
        uiSources=[
            uuid.UUID(script.scriptId) if script.scriptId else Config.ScriptConfig.uid
        ],
    )


@router.post("/general-log-preview", include_in_schema=False)
async def general_log_preview(
    request: Request, target: GeneralLogPreviewIn
) -> GeneralLogPreviewOut:
    # 与其他桌面文件相关操作一致：仅由拥有后端的 Electron 主进程调用。
    if (
        request.client is None
        or request.client.host not in ("127.0.0.1", "::1")
        or not authenticated(request.headers.get(CONTROL_HEADER))
    ):
        raise HTTPException(403, detail="日志预览定位仅限本机桌面宿主")
    script = Config.ScriptConfig.get(target.scriptId)
    if not isinstance(script, _config_models.GeneralConfig):
        return GeneralLogPreviewOut(code=404, status="error", message="通用托管不存在")
    sample, fmt = script.Script.LogPath, script.Script.LogPathFormat
    if sample is None:
        return GeneralLogPreviewOut(code=404, status="error", message="未配置日志路径")
    # 仅允许查找已经保存的配置，避免异步保存失败后预览了旧配置的日志。
    if sample != Path(target.logPath) or fmt != target.logPathFormat:
        return GeneralLogPreviewOut(
            code=409, status="error", message="请先保存日志路径和格式"
        )
    try:
        path = await asyncio.to_thread(resolve_log_preview, sample, fmt)
    except OSError as e:
        return GeneralLogPreviewOut(code=500, status="error", message=str(e))
    if path is None:
        return GeneralLogPreviewOut(
            code=404, status="error", message="日志目录中没有符合文件名格式的文件"
        )
    return GeneralLogPreviewOut(path=str(path))


@router.post(
    "/lock", tags=["Get"], response_model=ScriptLockOut, summary="查询配置锁状态"
)
async def get_script_lock(target: ScriptLockIn) -> ScriptLockOut:
    script = Config.ScriptConfig.get(target.scriptId)
    if script is None:
        return ScriptLockOut(code=404, status="error", message="托管配置不存在")
    config = (
        script if target.userId is None else script_users(script).get(target.userId)
    )
    if config is None:
        return ScriptLockOut(code=404, status="error", message="用户配置不存在")
    return ScriptLockOut(locked=config.is_locked, uiSources=[config.uid])


@router.post(
    "/update",
    tags=["Update"],
    summary="更新托管配置信息",
    response_model=ConfigUpdateOut,
    status_code=200,
)
async def update_script(
    script: ScriptUpdateIn = Body(...),
    guard: FrontendWriteGuard | None = Depends(
        require_frontend_activation, scope="function"
    ),
) -> ConfigUpdateOut:

    try:
        entry = Config.ScriptConfig[script.scriptId]
        if guard is not None:
            guard(entry)
        data = config_update_data(entry, script.data)
        # 日志格式写错要等到运行期准备阶段才炸，收尾也会跟着断：保存时就挡住。
        invalid_format = reject_invalid_log_formats(data)
        if invalid_format:
            return ConfigUpdateOut(code=500, status="error", message=invalid_format)
        return await config_update_result(
            entry, Config.update_script(script.scriptId, data), ConfigUpdateOut()
        )

    except HTTPException:
        raise
    except (ValidationError, ConfigAggregateError) as e:
        return ConfigUpdateOut.from_validation_error(e, code=config_error_code(e))
    except Exception as e:
        logger.opt(exception=True).warning(
            f"update_script失败: {type(e).__name__}: {e}"
        )
        return ConfigUpdateOut(
            code=config_error_code(e),
            status="error",
            message=f"{type(e).__name__}: {str(e)}",
        )


@router.post(
    "/delete",
    tags=["Delete"],
    summary="删除托管",
    response_model=OutBase,
    status_code=200,
)
async def delete_script(script: ScriptDeleteIn = Body(...)) -> OutBase:

    try:
        await Config.del_script(script.scriptId)
    except Exception as e:
        logger.opt(exception=True).warning(
            f"delete_script失败: {type(e).__name__}: {e}"
        )
        return OutBase(
            code=500, status="error", message=f"{type(e).__name__}: {str(e)}"
        )
    return OutBase()


@router.post(
    "/order",
    tags=["Update"],
    summary="重新排序托管",
    response_model=OutBase,
    status_code=200,
)
async def reorder_script(script: ScriptReorderIn = Body(...)) -> OutBase:

    try:
        await Config.reorder_script(script.indexList)
    except Exception as e:
        logger.opt(exception=True).warning(
            f"reorder_script失败: {type(e).__name__}: {e}"
        )
        return OutBase(
            code=500, status="error", message=f"{type(e).__name__}: {str(e)}"
        )
    return OutBase()
