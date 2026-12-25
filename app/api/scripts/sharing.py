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

"""配置中心导入与分享路由与端点专用模型。"""

from typing import (
    Optional,
)

from fastapi import APIRouter, Body
from pydantic import (
    BaseModel,
    Field,
)

from app.core import Plugin
from app.models.schema import (
    OutBase,
)
from app.services import ConfigCenterError
from app.utils import get_logger


class ScriptTemplateImportIn(BaseModel):
    scriptId: str = Field(..., description="托管ID")
    configKey: str = Field(..., description="配置中心配置标识")
    versionNo: Optional[int] = Field(
        default=None, ge=1, description="版本号, 为空表示已发布的最新版本"
    )


router = APIRouter()
logger = get_logger("托管管理 API")


@router.post(
    "/import/web",
    tags=["Update"],
    summary="从配置中心导入托管配置",
    response_model=OutBase,
    status_code=200,
)
async def import_script_from_web(script: ScriptTemplateImportIn = Body(...)) -> OutBase:

    try:
        await Plugin.services.require("general.template.v1.import")(
            script.scriptId, config_key=script.configKey, version_no=script.versionNo
        )
    except ConfigCenterError as e:
        return OutBase(code=500, status="error", message=str(e))
    except Exception as e:
        logger.opt(exception=True).warning(
            f"import_script_from_web失败: {type(e).__name__}: {e}"
        )
        return OutBase(
            code=500, status="error", message=f"{type(e).__name__}: {str(e)}"
        )
    return OutBase()
