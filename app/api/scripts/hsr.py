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
"""托管管理：HSR 路由与端点专用模型。"""

from typing import (
    Literal,
    Optional,
)

from fastapi import APIRouter
from pydantic import (
    BaseModel,
    Field,
)

from app.core.plugin import Plugin
from app.models.schema import (
    HSRCapabilitiesData,
    HSRCloudLoginData,
    HSRManagedConfigData,
    HSRSRAProfilesData,
    HSRStageOptionsData,
    HSRUpdateData,
    OutBase,
)
from app.plugin.errors import PluginBusyError


class HSRStageOptionsOut(OutBase):
    data: Optional[HSRStageOptionsData] = Field(
        default=None, description="HSR 体力副本动态选项"
    )


class HSRCapabilitiesOut(OutBase):
    data: Optional[HSRCapabilitiesData] = Field(default=None, description="HSR 能力")


class HSRUpdateIn(BaseModel):
    scriptId: str = Field(..., description="HSR 托管配置 ID")
    engine: Literal["M7A", "SRA"] = Field(..., description="要操作的外部脚本引擎")
    action: Literal["check", "apply"] = Field(
        default="check", description="check 只查版本；apply 查完就装"
    )


class HSRUpdateOut(OutBase):
    data: Optional[HSRUpdateData] = Field(default=None, description="更新结果")


class HSRCloudLoginIn(BaseModel):
    scriptId: str = Field(..., description="HSR 托管配置 ID")
    userId: str = Field(..., description="要登录云·星穹铁道的账号 ID")


class HSRCloudLoginOut(OutBase):
    data: Optional[HSRCloudLoginData] = Field(default=None, description="登录结果")


class HSRManagedConfigOut(OutBase):
    data: Optional[HSRManagedConfigData] = Field(default=None, description="托管配置")


class HSRSRAProfilesOut(OutBase):
    data: Optional[HSRSRAProfilesData] = Field(
        default=None, description="SRA 配置档案列表"
    )


router = APIRouter()


async def _call(operation: str, *args) -> dict:
    """保留已有 HTTP 与 MCP 契约，实际查询与执行由 HSR 插件负责。"""
    method = Plugin.services.get(f"hsr.adapter.v1.{operation}")
    if method is None:
        return {"code": 503, "status": "error", "message": "请安装并启用 HSR 托管插件"}
    try:
        result = await method(*args)
    except PluginBusyError as error:
        return {"code": 503, "status": "error", "message": str(error)}
    return result.out_fields()


@router.get(
    "/hsr/stage-options",
    tags=["HSR"],
    summary="获取 HSR 体力副本动态选项",
    response_model=HSRStageOptionsOut,
    status_code=200,
)
async def get_hsr_stage_options_api(
    scriptId: str | None = None,
    engine: Literal["M7A", "SRA"] = "M7A",
    userId: str | None = None,
    slot: Literal["main", "eow"] = "main",
) -> HSRStageOptionsOut:
    """返回 M7A/SRA 原生副本字段。

    ``userId`` 仅用于校验账号归属；``slot`` 是兼容参数，动态选项当前
    按引擎统一返回，不按 slot 生成不同结果。
    """

    reply = await _call("stage_options", scriptId, engine, userId)
    return HSRStageOptionsOut(**reply)


@router.get(
    "/hsr/capabilities",
    tags=["HSR"],
    summary="获取内置 HSR 能力快照",
    response_model=HSRCapabilitiesOut,
    status_code=200,
)
async def get_hsr_capabilities_api(scriptId: str | None = None) -> HSRCapabilitiesOut:
    """返回内置 HSR 的能力快照，不暴露原生编辑器会话。"""

    reply = await _call("capabilities", scriptId)
    return HSRCapabilitiesOut(**reply)


@router.post(
    "/hsr/update",
    tags=["HSR"],
    summary="检查或执行 HSR 外部脚本更新",
    response_model=HSRUpdateOut,
    status_code=200,
)
async def post_hsr_update_api(data: HSRUpdateIn) -> HSRUpdateOut:
    """手动检查或安装 M7A / SRA 的更新。

    自动更新只在任务正常跑完后触发（``Update.AutoUpdateMode = AfterRun``），
    这个接口是唯一不必等一轮任务就能更新的入口。
    """

    reply = await _call("update", data.scriptId, data.engine, data.action)
    return HSRUpdateOut(**reply)


@router.post(
    "/hsr/cloud-login",
    tags=["HSR"],
    summary="为 HSR 账号登录云·星穹铁道",
    response_model=HSRCloudLoginOut,
    status_code=200,
)
async def post_hsr_cloud_login_api(data: HSRCloudLoginIn) -> HSRCloudLoginOut:
    """起该账号的云浏览器并用三月七的 ``game`` 任务等用户在窗口里登录。

    阻塞到三月七退出为止（最长为登录等待 + 最长排队 + 余量），与正在运行的
    任务互斥：脚本运行中或三月七目录被占用时返回 409。成功后写
    ``Cloud.LastLogin``。
    """

    reply = await _call("cloud_login", data.scriptId, data.userId)
    return HSRCloudLoginOut(**reply)


@router.get(
    "/hsr/managed-config",
    tags=["HSR"],
    summary="获取 HSR 托管配置字段",
    response_model=HSRManagedConfigOut,
    status_code=200,
)
async def get_hsr_managed_config_api(
    scriptId: str | None = None, userId: str | None = None
) -> HSRManagedConfigOut:
    """返回原生动态托管字段。

    传了账号 ID 时先做归属校验，再按该账号的配置来源决定表单读哪份计划：
    「脚本」读托管共享计划，「用户」读该用户自己的计划；不传账号 ID 时读
    托管共享计划。响应的 ``plan_owner`` 指明保存目标。
    """

    reply = await _call("managed_config", scriptId, userId)
    return HSRManagedConfigOut(**reply)


@router.get(
    "/hsr/sra-profiles",
    tags=["HSR"],
    summary="获取 HSR 可选的 SRA 配置档案",
    response_model=HSRSRAProfilesOut,
    status_code=200,
)
async def get_hsr_sra_profiles_api(scriptId: str | None = None) -> HSRSRAProfilesOut:
    """列出 ``%APPDATA%/SRA/configs`` 下的配置档案，并标出脚本当前生效的那份。"""

    reply = await _call("sra_profiles", scriptId)
    return HSRSRAProfilesOut(**reply)
