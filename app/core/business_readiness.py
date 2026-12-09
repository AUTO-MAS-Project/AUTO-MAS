#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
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

"""业务就绪结算：把后台初始化失败归到插件加载、配置迁移或业务启动阶段。

健康响应据此上报结构化阶段、错误码与有上限的缺包清单，Electron 写入受管操作的失败证据，
修复页按阶段给出处理入口。阶段只附加在异常上，不改变异常类型，旧调用方照常判断。
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Literal

from app.core.operation_restore import ULID

BusinessFailureStage = Literal["plugin_load", "config_migration", "business_start"]
MissingPluginReason = Literal[
    "not_installed", "version_mismatch", "load_failed", "not_enabled", "disabled"
]
RequiredPluginSource = Literal["core", "config", "operation"]

STAGE_CODES: dict[BusinessFailureStage, str] = {
    "plugin_load": "BUSINESS_PLUGIN_LOAD_FAILED",
    "config_migration": "BUSINESS_MIGRATION_FAILED",
    "business_start": "BUSINESS_START_FAILED",
}
REQUIRED_PLUGIN_MISSING = "BUSINESS_REQUIRED_PLUGIN_MISSING"

# Runtime 拒收超过 64 KiB 的健康响应；后台警告另占约 20 KiB，这里整体压在 16 KiB 内。
BUSINESS_FAILURE_MESSAGE_MAX = 300
MISSING_PLUGINS_MAX = 16
_NAME_MAX = 100
_VERSION_MAX = 64
_ERROR_TYPE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")

_STAGE_ATTRIBUTE = "__auto_mas_business_stage__"


def _clip(value: str | None, limit: int) -> str | None:
    if value is None or len(value) <= limit:
        return value
    return value[:limit] + "…"


@dataclass(frozen=True)
class MissingPlugin:
    """一个没能就绪的必需插件；插件 ID 或发行包名至少有一个。"""

    plugin_name: str | None
    package_name: str | None
    required_version: str | None
    installed_version: str | None
    reason: MissingPluginReason
    source: RequiredPluginSource
    error_type: str | None = None

    def to_health(self) -> dict[str, Any]:
        return {
            "pluginName": _clip(self.plugin_name, _NAME_MAX),
            "packageName": _clip(self.package_name, _NAME_MAX),
            "requiredVersion": _clip(self.required_version, _VERSION_MAX),
            "installedVersion": _clip(self.installed_version, _VERSION_MAX),
            "reason": self.reason,
            "source": self.source,
            # 只放异常类型名；不是标识符的值（如异常正文）一律不上报。
            "errorType": (
                self.error_type
                if self.error_type and _ERROR_TYPE.fullmatch(self.error_type)
                else None
            ),
        }


class BusinessStartupError(Exception):
    """已知阶段的业务启动失败，缺必需插件时带缺包清单。"""

    def __init__(
        self,
        stage: BusinessFailureStage,
        message: str,
        *,
        missing: Sequence[MissingPlugin] = (),
        code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.stage: BusinessFailureStage = stage
        self.code = code or STAGE_CODES[stage]
        self.missing = tuple(missing)


@contextmanager
def business_stage(stage: BusinessFailureStage) -> Iterator[None]:
    """在异常上记下最内层所处阶段后原样上抛；已有阶段的异常不覆盖。"""
    try:
        yield
    except BusinessStartupError:
        raise
    except Exception as error:
        if getattr(error, _STAGE_ATTRIBUTE, None) is None:
            try:
                setattr(error, _STAGE_ATTRIBUTE, stage)
            except AttributeError:
                pass
        raise


@dataclass(frozen=True)
class BusinessFailure:
    """一次后台初始化失败的结算结果，对应当前受管操作（如有）。"""

    stage: BusinessFailureStage
    code: str
    message: str
    operation_id: str | None
    missing: tuple[MissingPlugin, ...] = field(default_factory=tuple)

    def to_health(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "code": self.code,
            "message": self.message,
            "operationId": self.operation_id,
            "missingPlugins": [
                item.to_health() for item in self.missing[:MISSING_PLUGINS_MAX]
            ],
            "missingPluginsOmitted": max(0, len(self.missing) - MISSING_PLUGINS_MAX),
        }


def settle_business_failure(
    error: BaseException, *, operation_id: str | None
) -> BusinessFailure:
    """按异常上记下的阶段结算；没有阶段的失败发生在配置和插件之后，归业务启动。"""
    if isinstance(error, BusinessStartupError):
        stage, code, missing = error.stage, error.code, error.missing
        message = str(error)
    else:
        stage = getattr(error, _STAGE_ATTRIBUTE, None) or "business_start"
        code, missing = STAGE_CODES[stage], ()
        message = f"{type(error).__name__}: {error}"
    return BusinessFailure(
        stage=stage,
        code=code,
        message=_clip(message, BUSINESS_FAILURE_MESSAGE_MAX) or "",
        operation_id=(
            operation_id if operation_id and ULID.fullmatch(operation_id) else None
        ),
        missing=tuple(missing),
    )
