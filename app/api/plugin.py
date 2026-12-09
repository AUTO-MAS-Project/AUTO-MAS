#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team

#   This file is part of AUTO-MAS.

#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of
#   the License, or (at your option) any later version.

#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty of
#   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See
#   the GNU Affero General Public License for more details.

#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.

#   Contact: DLmaster_361@163.com

"""新插件系统 HTTP API（单文件）。

面：
- ``/api/plugin_registry`` — 注册表查询；插件命令统一由配置触发器提交
- ``/api/plugin_catalog`` — 目录（市场）查询 / 透传 update / 全量刷新
- ``/api/plugin_config`` — 插件自有配置查改（凭证 = ``PluginRecord.uid``，与注册表相同）
- ``/api/plugin/list`` — 已加载插件运行时列表
- ``/api/plugin/<名>/…`` — 插件声明式 HTTP 网关（须最后挂载，避免抢路径）
"""

from __future__ import annotations

import asyncio
import inspect
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Optional
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response
from packaging.utils import canonicalize_name
from packaging.version import Version
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api._config_editors import (
    FrontendWriteGuard,
    config_update_data,
    require_frontend_activation,
)
from app.config import CollectionOrderItem, ConfigEntry, config_manager
from app.config.core.manager import TriggerChangePending
from app.config.errors import ConfigAggregateError
from app.config.wire import ConfigInput, ConfigPayload, config_group_contract
from app.core import Config
from app.core.desktop_session.lifecycle import CONTROL_HEADER, authenticated
from app.core.i18n import AppLocale, PluginResources
from app.core.plugin import Plugin
from app.models.config import PluginMeta, PluginRecord
from app.models.schema import (
    ComboBoxItem,
    ComboBoxOut,
    ConfigSnapshotOut,
    ConfigUpdateOut,
    OutBase,
    PanelArtifactInfo,
    PanelBinding,
    PluginInstallation,
)
from app.models.task import TaskMode
from app.mystery.gate import is_unlocked
from app.plugin.base.script import FirstAccountMode
from app.plugin.errors import PluginBusyError, PluginPrecheckError
from app.plugin.http import PLUGIN_GATEWAY_PATH, PLUGIN_UI_PATH
from app.plugin.runtime.issue_report import installed_issue_report_rules
from app.plugin.types import (
    RESTRICTED_PLUGIN_NAMES,
    PluginState,
    plugin_locale,
)
from app.services.maaend_issue_report import (
    parse_segmented_issue_report_rule,
    resolve_package_log_bundles,
)
from app.utils import get_logger


class PluginPlanOptionsIn(BaseModel):
    type: str | None = Field(
        default=None, description="计划配置类型名；缺省返回全部插件计划"
    )


class SegmentedIssueReportIn(BaseModel):
    scriptId: UUID
    outputDirectory: Path | None = None


class SegmentedIssueReportOut(OutBase):
    directories: list[str]
    needsDirectory: bool
    incompleteCount: int


class PluginInstallationGetIn(BaseModel):
    metaId: UUID


class PluginInstallationRestartIn(BaseModel):
    installationId: UUID


class PluginInstallationOut(OutBase):
    data: PluginInstallation | None = None
    ready: bool = False


class PluginGameDevicesIn(BaseModel):
    gameId: UUID


class PluginRegistryGetIn(BaseModel):
    recordId: Optional[str] = Field(
        default=None, description="PluginRecord.uid；缺省全部"
    )


class PluginProvidedScriptType(BaseModel):
    """已启用专项在宿主登记的配置类型及能力。"""

    scriptKey: str = Field(description="创建托管时使用的脚本类型标识")
    scriptConfigType: str
    userConfigType: str
    planConfigType: str | None = None
    supportsGameBinding: bool
    supportsDesktopSession: bool = Field(
        description="是否支持自动代理桌面分身，单个托管的可用性由运行时检查决定"
    )
    hasAccountField: bool = Field(description="用户配置是否声明 Info.Id")
    hasPasswordField: bool = Field(description="用户配置是否声明 Info.Password")
    firstAccountMode: FirstAccountMode = "direct"
    blockSurfaces: list[Literal["script", "setup", "user", "plan"]] = Field(
        default_factory=list
    )


class PluginFrontendInfo(BaseModel):
    manifestVersion: Literal[1] = 1
    revision: str
    activationId: str
    pages: dict[str, dict[str, PanelArtifactInfo]]
    bindings: list[PanelBinding]
    diagnostics: list[str]


class PluginRegistryDocument(ConfigPayload[PluginRecord]):
    """沿用配置字段投影，并显式保留命令目标身份及运行时 UI 属性。"""

    uid: UUID
    iconPng: str | None = Field(default=None, description="已安装插件的 PNG 头像")
    providedScript: PluginProvidedScriptType | None = None
    frontend: PluginFrontendInfo | None = None
    disableImpact: list[Literal["scripts", "games", "plans"]] = Field(
        default_factory=list,
        description="停用本插件及其级联下游时会删除的配置领域",
    )
    dependsOn: list[str] = Field(
        default_factory=list, description="直接上游插件名（requires 的提供者）"
    )
    missingServices: list[str] = Field(
        default_factory=list, description="requires 中当前找不到提供者的服务名"
    )
    disableCascade: list[str] = Field(
        default_factory=list, description="停用或重载时会一并拆掉的下游插件名"
    )
    uninstallCascade: list[str] = Field(
        default_factory=list, description="卸载时会一并卸掉的下游插件名"
    )


class PluginCatalogDocument(ConfigPayload[PluginMeta]):
    """市场条目的配置投影，包含安装操作的显隐和可编辑属性。"""

    uid: UUID


class PluginRegistryGetOut(ConfigSnapshotOut):
    order: list[CollectionOrderItem] = Field(default_factory=list)
    # 插件注册表条目包含运行时子类和后端 UI 声明，响应按 wire 数据透传。
    data: dict[str, PluginRegistryDocument] = Field(default_factory=dict)


class PluginCatalogGetIn(BaseModel):
    metaId: Optional[str] = Field(default=None, description="PluginMeta.uid；缺省全部")


class PluginCatalogGetOut(ConfigSnapshotOut):
    order: list[CollectionOrderItem] = Field(default_factory=list)
    data: dict[str, PluginCatalogDocument] = Field(default_factory=dict)


class PluginCatalogUpdateIn(BaseModel):
    metaId: str = Field(..., description="PluginMeta.uid")
    data: ConfigInput[PluginMeta] = Field(
        ..., description="目录字段只读，仅允许提交安装触发器"
    )


class PluginCatalogRefreshIn(BaseModel):
    """全量刷新；无 TAG 筛选（前端本地过滤）。"""


class PluginConfigGetIn(BaseModel):
    recordId: str = Field(
        ..., description="PluginRecord.uid（与 /api/plugin_registry 相同；靠端点区分）"
    )


if TYPE_CHECKING:
    ConfigUi = ConfigEntry.Ui
else:
    ConfigUi = config_group_contract(ConfigEntry.Ui, name="ConfigEntry_ui")


class PluginConfigDocument(BaseModel):
    """动态配置组透传，公共 UI 声明保持可生成的契约。"""

    model_config = ConfigDict(extra="allow")
    uid: UUID
    ui: ConfigUi


class PluginConfigGetOut(ConfigSnapshotOut):
    data: PluginConfigDocument | None = None


class PluginConfigUpdateIn(BaseModel):
    recordId: str = Field(..., description="PluginRecord.uid")
    data: dict[str, Any] = Field(
        default_factory=dict, description="热补丁；走 entry.update"
    )


class PluginConfigUpdateOut(ConfigUpdateOut):
    """保留已发布的插件设置响应模型名。"""


class PluginListItem(BaseModel):
    name: str
    state: str
    enabled: bool
    is_core: bool = False
    is_local: bool = False
    version: Optional[str] = None
    distribution: Optional[str] = None
    source: Optional[str] = None
    description: str = ""
    requires: list[str] = Field(default_factory=list)
    wants: list[str] = Field(default_factory=list)
    last_error: Optional[str] = None


class PluginRuntimeListOut(OutBase):
    data: list[PluginListItem] = Field(default_factory=list)


# ── 子路由（按挂载顺序：具体配置面 → list → 通配网关）──
_registry = APIRouter(prefix="/api/plugin_registry", tags=["插件注册表配置"])
_catalog = APIRouter(prefix="/api/plugin_catalog", tags=["插件目录配置"])
_config = APIRouter(prefix="/api/plugin_config", tags=["插件自有配置"])
_runtime = APIRouter(prefix="/api/plugin", tags=["插件系统"])
_gateway = APIRouter(tags=["插件声明式服务"])

logger = get_logger("插件 API")

# ==================== 注册表 plugin_registry ====================


def _provided_script(record: PluginRecord) -> PluginProvidedScriptType | None:
    registration = Plugin.registered_script(record)
    if registration is None:
        return None
    script_key, decl = registration
    info = decl.user_type.model_fields.get("Info")
    info_fields = getattr(info.annotation, "model_fields", {}) if info else {}
    block_surfaces: list[Literal["script", "setup", "user", "plan"]] = []
    if decl.script_type.ui_blocks:
        block_surfaces.extend(("script", "setup"))
    if decl.user_type.ui_blocks:
        block_surfaces.append("user")
    if decl.plan_type and decl.plan_type.ui_blocks:
        block_surfaces.append("plan")
    return PluginProvidedScriptType(
        scriptKey=script_key,
        firstAccountMode=decl.first_account_mode,
        scriptConfigType=decl.script_type.__name__,
        userConfigType=decl.user_type.__name__,
        planConfigType=decl.plan_type.__name__ if decl.plan_type else None,
        supportsGameBinding=decl.supports_game_binding is not False,
        supportsDesktopSession=TaskMode.AUTO_PROXY in decl.supported_modes
        and (
            decl.desktop_session_check is not None or decl.desktop_session is not None
        ),
        hasAccountField="Id" in info_fields,
        hasPasswordField="Password" in info_fields,
        blockSurfaces=block_surfaces,
    )


def _plugin_frontend(record: PluginRecord) -> PluginFrontendInfo | None:
    frontend = Plugin.mounted_frontend(record)
    if frontend is None:
        return None
    return PluginFrontendInfo(
        revision=frontend.revision,
        activationId=frontend.activation_id,
        pages=frontend.pages,
        bindings=frontend.bindings,
        diagnostics=frontend.diagnostics,
    )


# 前端客户端由 /api/plugin_registry/get 生成，两个入口共用一个 OpenAPI 操作。
@_runtime.post(
    "/registry/get", response_model=PluginRegistryGetOut, include_in_schema=False
)
@_registry.post(
    "/get",
    tags=["Get"],
    summary="查询插件注册表配置",
    response_model=PluginRegistryGetOut,
)
async def get_plugin_registry(
    body: PluginRegistryGetIn = Body(...),
) -> PluginRegistryGetOut:
    """读取单个或全部已安装插件记录，按配置 API 格式返回条目顺序与展示数据。"""
    try:
        col = Config.plugin_registry
        uids = [UUID(body.recordId)] if body.recordId else list(col.keys())
        order = [
            CollectionOrderItem(uid=uid, type=type(col[uid]).__name__) for uid in uids
        ]
        documents = [
            {
                "uid": uid,
                "providedScript": _provided_script(col[uid]),
                "frontend": _plugin_frontend(col[uid]),
                "disableImpact": Plugin.disable_impact(col[uid]),
                **Plugin.dependency_view(col[uid]),
                **col[uid].model_dump(mode="json", context={"audience": "api"}),
            }
            for uid in uids
        ]
        icons = await asyncio.gather(
            *(
                PluginResources.get_plugin_icon(doc["info"]["plugin_name"])
                for doc in documents
            )
        )
        return PluginRegistryGetOut(
            uiSources=[UUID(body.recordId) if body.recordId else col.uid],
            order=order,
            data={
                str(uid): PluginRegistryDocument.model_validate(
                    {**doc, "iconPng": icon}
                )
                for uid, doc, icon in zip(uids, documents, icons, strict=True)
            },
        )
    except Exception as e:
        return PluginRegistryGetOut(
            code=500,
            status="error",
            message=f"{type(e).__name__}: {e}",
            order=[],
            data={},
        )


# ==================== 目录 plugin_catalog ====================


def _market_visible(meta: PluginMeta) -> bool:
    """受控插件仅在神秘入口当日已解锁时进入市场，其余插件始终可见。"""
    info = meta.effective.info
    if info.plugin_name not in RESTRICTED_PLUGIN_NAMES:
        return True
    return is_unlocked()


@_catalog.post(
    "/get", tags=["Get"], summary="查询插件目录配置", response_model=PluginCatalogGetOut
)
async def get_plugin_catalog(
    body: PluginCatalogGetIn = Body(...),
) -> PluginCatalogGetOut:
    """读取单个或全部市场插件条目，返回展示顺序、版本及安装操作所需的配置数据。"""
    try:
        col = Config.plugin_catalog
        uids = [UUID(body.metaId)] if body.metaId else list(col.keys())
        # 受控插件未解锁时按不存在处理，市场与安装入口同时关闭。
        uids = [uid for uid in uids if _market_visible(col[uid])]
        return PluginCatalogGetOut(
            uiSources=[UUID(body.metaId) if body.metaId else col.uid],
            order=[
                CollectionOrderItem(uid=uid, type=type(col[uid]).__name__)
                for uid in uids
            ],
            data={
                str(uid): PluginCatalogDocument.model_validate(
                    {
                        "uid": uid,
                        **col[uid].model_dump(mode="json", context={"audience": "api"}),
                    }
                )
                for uid in uids
            },
        )
    except Exception as e:
        return PluginCatalogGetOut(
            code=500,
            status="error",
            message=f"{type(e).__name__}: {e}",
            order=[],
            data={},
        )


@_catalog.post(
    "/update",
    tags=["Update"],
    summary="提交目录项的安装触发器",
    response_model=OutBase,
)
async def update_plugin_catalog(
    body: PluginCatalogUpdateIn = Body(...),
) -> OutBase:
    """按目录配置类型校验并保存局部补丁，命令身份由独立操作入口提供。"""
    try:
        await Config.plugin_catalog[UUID(body.metaId)].update(
            PluginMeta.model_validate(body.data.model_dump(exclude_unset=True))
        )
    except TriggerChangePending as error:
        return OutBase(code=409, status="error", message=error.message)
    except ConfigAggregateError as e:
        return OutBase(code=500, status="error", message=str(e))
    except Exception as e:
        return OutBase(code=500, status="error", message=f"{type(e).__name__}: {e}")
    return OutBase()


@_catalog.post(
    "/refresh",
    tags=["Action"],
    summary="从索引全量刷新目录并写入配置（读列表请再调 get）",
    response_model=OutBase,
)
async def refresh_plugin_catalog(
    body: PluginCatalogRefreshIn = Body(default_factory=PluginCatalogRefreshIn),
) -> OutBase:
    """请求插件管理器重新拉取市场目录，将刷新结果转换为统一接口响应。"""
    try:
        await Plugin.refresh_market()
    except Exception as e:
        return OutBase(code=500, status="error", message=f"{type(e).__name__}: {e}")
    return OutBase()


# ==================== 自有配置 plugin_config ====================


@_config.post(
    "/get",
    tags=["Get"],
    summary="查询插件自有配置（凭注册表项定位）",
    response_model=PluginConfigGetOut,
)
async def get_plugin_config(body: PluginConfigGetIn = Body(...)) -> PluginConfigGetOut:
    """读取已安装插件的专属配置，未声明配置时返回空值，记录不存在时返回未找到错误。"""
    try:
        record = Config.plugin_registry[UUID(body.recordId)]
        cfg = record._config
        if cfg is None:
            return PluginConfigGetOut(data=None, uiSources=[record.uid])
        return PluginConfigGetOut(
            uiSources=[
                record.uid,
                cfg.uid,
                *(
                    config_manager.get_collection(ref.target).uid
                    for ref in type(cfg)._cfg_ref_specs.values()
                ),
            ],
            data=PluginConfigDocument.model_validate(
                {
                    "uid": cfg.uid,
                    "locked": cfg.is_locked,
                    **cfg.model_dump(mode="json", context={"audience": "api"}),
                }
            ),
        )
    except KeyError:
        return PluginConfigGetOut(
            code=404, status="error", message="未找到对应插件配置", data=None
        )
    except Exception as e:
        return PluginConfigGetOut(
            code=500,
            status="error",
            message=f"{type(e).__name__}: {e}",
            data=None,
        )


@_config.post(
    "/update",
    tags=["Update"],
    summary="修改插件自有配置（凭注册表项定位）",
    response_model=PluginConfigUpdateOut,
)
async def update_plugin_config(
    body: PluginConfigUpdateIn = Body(...),
    guard: FrontendWriteGuard | None = Depends(
        require_frontend_activation, scope="function"
    ),
) -> PluginConfigUpdateOut:
    """按插件实际配置类型校验并保存局部补丁，返回配置更新结果。"""
    try:
        record = Config.plugin_registry[UUID(body.recordId)]
        cfg = record._config
        if cfg is None:
            return PluginConfigUpdateOut(
                code=400, status="error", message="插件未启用或无自有配置"
            )
        if guard is not None:
            guard(cfg)
        data = config_update_data(cfg, body.data, extra="forbid")
        patch = type(cfg).model_validate(data)
        async with config_manager.transaction():
            await cfg.update(patch)
    except HTTPException:
        raise
    except TriggerChangePending as error:
        return PluginConfigUpdateOut(code=409, status="error", message=error.message)
    except KeyError:
        return PluginConfigUpdateOut(
            code=404, status="error", message="未找到对应插件配置"
        )
    except (ValidationError, ConfigAggregateError) as e:
        return PluginConfigUpdateOut.from_validation_error(
            e, code=422 if isinstance(e, ValidationError) else 500
        )
    except Exception as e:
        return PluginConfigUpdateOut(
            code=500, status="error", message=f"{type(e).__name__}: {e}"
        )
    return PluginConfigUpdateOut()


# ==================== 运行时列表 /api/plugin/list ====================


def _require_issue_report_loopback(request: Request) -> None:
    if request.client is None or request.client.host not in ("127.0.0.1", "::1"):
        raise HTTPException(status_code=403)


async def _issue_report_rules() -> dict[str, dict]:
    records = tuple(Config.plugin_registry.values())
    registered_types = {
        decl.script_type.__name__: record.info.plugin_name
        for record in records
        if (decl := Plugin.script_types.get(record.uid)) is not None
    }
    return await asyncio.to_thread(
        installed_issue_report_rules, records, registered_types=registered_types
    )


@_runtime.get("/issue-report-rules", include_in_schema=False)
async def list_issue_report_rules(request: Request) -> Response:
    """向桌面主进程公布已安装且归属明确的静态规则。"""
    _require_issue_report_loopback(request)
    return Response(
        json.dumps(await _issue_report_rules()), media_type="application/json"
    )


@_runtime.post(
    "/issue-report-bundles",
    response_model=SegmentedIssueReportOut,
    include_in_schema=False,
)
async def export_segmented_issue_report(
    request: Request, selection: SegmentedIssueReportIn
) -> SegmentedIssueReportOut:
    """按当前托管解析同一专项的分卷规则，无需启动插件。"""
    _require_issue_report_loopback(request)
    if not authenticated(request.headers.get(CONTROL_HEADER)):
        raise HTTPException(status_code=403)
    if (
        selection.outputDirectory is not None
        and not selection.outputDirectory.is_absolute()
    ):
        raise HTTPException(status_code=422, detail="保存位置必须是绝对路径")

    rules = await _issue_report_rules()
    live = Config.ScriptConfig.get(selection.scriptId)
    if live is None:
        raise HTTPException(status_code=404, detail="没有找到当前托管")
    config_type = type(live).__name__

    entry = rules.get(config_type)
    if entry is None:
        raise HTTPException(status_code=404, detail="静态问题包规则不可用")
    try:
        rule = parse_segmented_issue_report_rule(entry["rule"])
    except ValueError as error:
        logger.warning(f"分卷问题包规则无效: {error}")
        raise HTTPException(status_code=422, detail="分卷问题包规则无效") from error

    scripts = [
        script.model_dump(include={"Info", "Run"}, context={"audience": "persist"})
        for script in Config.ScriptConfig.values()
        if type(script).__name__ == config_type
    ]
    try:
        result = await asyncio.to_thread(
            resolve_package_log_bundles,
            rule,
            scripts,
            diagnostic_root=Config.debug_path,
            output_directory=selection.outputDirectory,
        )
    except (OSError, ValueError, RuntimeError) as error:
        logger.warning(f"导出分卷问题包失败: {error}")
        return SegmentedIssueReportOut(
            code=500,
            status="error",
            message=str(error),
            directories=[],
            needsDirectory=False,
            incompleteCount=0,
        )
    return SegmentedIssueReportOut(
        directories=result.directories,
        needsDirectory=result.needs_directory,
        incompleteCount=result.incomplete_count,
    )


@_runtime.post("/solver-input", include_in_schema=False)
async def build_online_solver_input(
    request: Request,
    body: dict[str, Any] = Body(default_factory=dict),
    checkYanks: bool = False,
    resolveCatalog: bool = False,
) -> JSONResponse:
    """在线构造与启动修复等价的联合求解输入及可展示插件条目（只读、仅本机客户端）。"""
    import site as std_site

    from app.api.core import _require_local_change_client
    from app.plugin.runtime.solver_input import (
        CatalogDisplayRecord,
        CatalogInput,
        InstalledPluginRecord,
        SolverInputError,
        SolverInputRequest,
        build_solver_input,
    )

    await _require_local_change_client(request)
    try:
        solver_req = SolverInputRequest.model_validate(body)
    except ValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": "INVALID_INPUT", "message": str(exc)},
        ) from exc

    # 在事件循环内原子快照内存状态，避免读取期间写锁阻塞或并发修改。
    installed_records = [
        InstalledPluginRecord(
            plugin_name=rec.info.plugin_name,
            package_name=canonicalize_name(rec.info.package_name)
            if rec.info.package_name
            else "",
            version=rec.info.version,
            source=rec.info.source,
            enabled=rec.info.enabled,
            code_drift=rec.info.code_drift.value,
            import_name=rec.info.import_name,
            requires_dist=tuple(rec.info.requires_dist),
            requires=tuple(rec.info.requires),
            display_name_i18n=dict(rec.info.display_name_i18n),
            description_i18n=dict(rec.info.description_i18n),
            tags_i18n={k: tuple(v) for k, v in rec.info.tags_i18n.items()},
            config_types=tuple(sorted(v for v in rec.info.config_types.values() if v)),
        )
        for rec in Config.plugin_registry.values()
    ]
    catalog_display = [
        CatalogDisplayRecord(
            plugin_name=meta.info.plugin_name,
            package_name=canonicalize_name(meta.info.package_name)
            if meta.info.package_name
            else "",
            version=meta.info.version,
            requires_dist=tuple(meta.info.requires_dist),
            display_name_i18n=dict(meta.info.display_name_i18n),
            description_i18n=dict(meta.info.description_i18n),
            tags_i18n={k: tuple(v) for k, v in meta.info.tags_i18n.items()},
        )
        for meta in Config.plugin_catalog.values()
    ]
    preferred_mirror = (
        None
        if solver_req.sources is not None
        else (Config.setting.uv.preferred_mirror or "")
    )
    legacy_plugins_site = Config.plugins_path / "pypi" / "site-packages"
    host_sites = tuple(Path(p) for p in std_site.getsitepackages())
    yank_exclusions = None

    try:
        if (
            resolveCatalog
            and solver_req.operationKind == "full_upgrade"
            and solver_req.catalog is None
            and solver_req.target.appVersion is not None
        ):
            import httpx

            from app.plugin.runtime.version_plugins import query_version_plugins

            try:
                async with httpx.AsyncClient(proxy=Config.proxy_url) as client:
                    catalog = await query_version_plugins(
                        client,
                        solver_req.target.appVersion,
                        solver_req.target.originAppVersion,
                    )
                solver_req = solver_req.model_copy(
                    update={"catalog": CatalogInput.model_validate(catalog)}
                )
            except ValueError as exc:
                raise SolverInputError(
                    "INVALID_CATALOG_REQUEST", "无法核对目标版本及升级起点"
                ) from exc
        if checkYanks:
            import httpx

            from app.plugin.runtime.yank_query import query_package_yanks

            try:
                versions = {
                    (record.package_name, Version(record.version))
                    for record in installed_records
                    if record.source == "installed"
                    and record.package_name
                    and record.package_name != "auto-mas-core"
                }
                versions.update(
                    (change.packageName, Version(change.version))
                    for change in solver_req.requestedInstalls
                    if change.version is not None
                )
                async with httpx.AsyncClient(proxy=Config.proxy_url) as client:
                    yanks = await query_package_yanks(
                        client, versions, solver_req.excludedVersions
                    )
                yank_exclusions = yanks["excludedVersions"]
            except (TypeError, ValueError) as exc:
                raise SolverInputError(
                    "INVALID_YANK_QUERY_INPUT", "无法核对插件发行版本"
                ) from exc
            if yanks["status"] == "incomplete":
                raise HTTPException(
                    status_code=422,
                    detail={
                        "code": "YANK_QUERY_INCOMPLETE",
                        "message": "未能查清插件撤包状态，请重试",
                        "queryIncomplete": True,
                        "retryable": True,
                        "excludedVersions": yank_exclusions,
                    },
                )
            solver_req = solver_req.model_copy(
                update={"excludedVersions": yank_exclusions}
            )
        result = await asyncio.to_thread(
            build_solver_input,
            solver_req,
            installed_records=installed_records,
            catalog_display=catalog_display,
            config_dir=Config.config_path,
            legacy_plugins_site_dir=legacy_plugins_site,
            repo_root=Config.source_path,
            host_site_dirs=host_sites,
            preferred_mirror=preferred_mirror,
        )
    except SolverInputError as exc:
        detail = exc.detail()
        if yank_exclusions is not None:
            detail["excludedVersions"] = yank_exclusions
        raise HTTPException(
            status_code=422,
            detail=detail,
        ) from exc
    return JSONResponse(content=result)


@_runtime.post(
    "/list",
    tags=["Get"],
    summary="列出已加载插件（运行时）",
    response_model=PluginRuntimeListOut,
)
async def list_plugins() -> PluginRuntimeListOut:
    """汇总已发现插件的运行状态、版本、来源和依赖，供前端插件管理页展示。"""
    try:
        items: list[PluginListItem] = []
        for slot in Plugin.list_plugins():
            info = slot.info
            items.append(
                PluginListItem(
                    name=info.plugin_name,
                    state=info.state.value,
                    enabled=info.state == PluginState.ENABLED,
                    is_core=info.is_core,
                    is_local=info.is_local,
                    version=info.version or None,
                    distribution=info.package_name or None,
                    source=info.source or None,
                    description="",
                    requires=list(info.requires),
                    wants=list(info.wants),
                    last_error=info.last_error or None,
                )
            )
        return PluginRuntimeListOut(data=items)
    except Exception as e:
        return PluginRuntimeListOut(code=1, status="error", message=str(e), data=[])


@_runtime.post("/options/games", response_model=ComboBoxOut)
async def plugin_game_options() -> ComboBoxOut:
    """将宿主已登记的游戏配置转换为插件配置控件可选择的标签与标识。"""
    return ComboBoxOut(
        data=[
            ComboBoxItem(label=entry.info.name, value=str(uid))
            for uid, entry in Config.GameConfig.items()
        ]
    )


@_runtime.post("/options/devices", response_model=ComboBoxOut)
async def plugin_device_options(body: PluginGameDevicesIn) -> ComboBoxOut:
    """按游戏标识读取设备列表并转换为选项，游戏不存在时返回空列表；已删除的设备不列出。"""
    game = Config.GameConfig.get(body.gameId)
    return ComboBoxOut(
        data=[]
        if game is None
        else [
            ComboBoxItem(label=entry.info.name, value=str(uid))
            for uid, entry in game.devices.items()
        ]
    )


@_runtime.post("/options/plans", response_model=ComboBoxOut)
async def plugin_plan_options(
    body: PluginPlanOptionsIn = Body(default_factory=PluginPlanOptionsIn),
) -> ComboBoxOut:
    """按已登记计划类型筛选选项，不另登记专项消费方标识。"""
    from app.models.config import PlanEntry

    plan_type = PlanEntry
    if body.type is not None and body.type != PlanEntry.__name__:
        declared = Config.PlanConfig.entry_types.get(body.type)
        if declared is None or not issubclass(declared, PlanEntry):
            return ComboBoxOut(
                code=400, status="error", message="计划配置类型不存在", data=[]
            )
        plan_type = declared
    return ComboBoxOut(
        data=[
            ComboBoxItem(label=entry.info.name, value=str(uid))
            for uid, entry in Config.PlanConfig.items()
            if isinstance(entry, plan_type)
        ]
    )


# ==================== 声明式 HTTP 网关 ====================

_GATEWAY_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]


@_gateway.api_route(PLUGIN_UI_PATH, methods=_GATEWAY_METHODS, include_in_schema=False)
async def dispatch_plugin_ui(plugin_name: str, path: str, request: Request) -> Response:
    """固定前缀先于插件类型化路由匹配，避免动态路由拦截静态资源。"""
    return await dispatch_plugin_http(
        plugin_name=plugin_name, path=f"ui/{path}", request=request
    )


@_gateway.api_route(
    PLUGIN_GATEWAY_PATH,
    methods=_GATEWAY_METHODS,
    include_in_schema=False,
)
async def dispatch_plugin_http(
    plugin_name: str, path: str, request: Request
) -> Response:
    """按插件名 + 相对路径匹配 ``HttpRegistry`` 中的声明路由。"""
    # 退出密封后一律 503，不再按挂载表分发
    if not Plugin.http.accepting:
        return JSONResponse(
            status_code=503,
            content=OutBase(
                code=503, status="error", message="插件系统正在退出，已拒绝请求"
            ).model_dump(mode="json"),
        )
    mount = Plugin.http.get(plugin_name)
    if mount is None:
        return JSONResponse(
            status_code=404,
            content=OutBase(
                code=404, status="error", message="插件未挂载接口"
            ).model_dump(mode="json"),
        )
    rel = "/" + path.strip("/")
    if rel != "/":
        rel = rel.rstrip("/") or "/"
    method = request.method.upper()
    try:
        if path == "ui" or path.startswith("ui/"):
            frontend = Plugin.mounted_frontend(plugin_name)
            if method != "GET" or frontend is None:
                return Response(status_code=404)
            revision, _, asset = path.removeprefix("ui/").partition("/")
            with frontend.gate.active_call():
                return frontend.asset_response(
                    revision=revision, asset=asset, prefix=mount.prefix, request=request
                )
        handler = None
        local_tool = False
        for decl in mount.routes:
            decl_path = decl.path if decl.path.startswith("/") else f"/{decl.path}"
            decl_path = decl_path.rstrip("/") or "/"
            if decl_path == rel and method in decl.methods:
                if decl.local_tool:
                    from app.core.desktop_session.lifecycle import (
                        authenticated_local_tool,
                    )

                    frontend = mount.frontend
                    page = request.headers.get("x-plugin-ui-page", "")
                    if (
                        request.client is None
                        or request.client.host not in ("127.0.0.1", "::1")
                        or frontend is None
                        or not any(
                            b.surface == "tools" and b.page == page
                            for b in frontend.bindings
                        )
                        or not authenticated_local_tool(
                            plugin_name,
                            frontend.activation_id,
                            page,
                            request.headers.get("x-mas-local-tool", ""),
                        )
                    ):
                        raise HTTPException(403, "此接口只允许本机工具面板调用")
                handler = decl.handler
                local_tool = decl.local_tool
                break
        if handler is None:
            return JSONResponse(
                status_code=404,
                content=OutBase(
                    code=404, status="error", message="插件接口不存在"
                ).model_dump(mode="json"),
            )
        # 参数约定在进入业务前绑定，异常处理不包含任何二次试调用。
        signature = inspect.signature(handler)
        args = () if not signature.parameters else (request,)
        signature.bind(*args)
        result = handler(*args)
        if inspect.isawaitable(result):
            result = await result
        response = (
            result
            if isinstance(result, Response)
            else JSONResponse(content=jsonable_encoder(result))
        )
        if local_tool:
            response.headers["Cache-Control"] = "no-store"
        return response
    except StarletteHTTPException:
        raise
    except PluginBusyError:
        return JSONResponse(
            status_code=503,
            content=OutBase(
                code=503, status="error", message="插件正在释放，请稍后重试"
            ).model_dump(mode="json"),
        )
    except Exception:
        logger.exception(f"插件 HTTP 处理失败: {plugin_name} {rel}")
        return JSONResponse(
            status_code=500,
            content=OutBase(
                code=500, status="error", message="插件请求处理失败，请查看本地日志"
            ).model_dump(mode="json"),
        )


# ── 聚合出口：main 只 include 本 router；网关放最后避免抢 /api/plugin/* ──
async def _locale_scope(locale: AppLocale = Query("zh-CN")):
    """为本次插件接口调用设置语言上下文，并在请求结束或异常时恢复原语言。"""
    token = plugin_locale.set(locale)
    try:
        yield
    finally:
        plugin_locale.reset(token)


_installation = APIRouter(prefix="/api/plugin/installation", tags=["插件安装"])


@_installation.post("/get", response_model=PluginInstallationOut, tags=["Get"])
async def get_plugin_installation(
    body: PluginInstallationGetIn,
    request: Request,
) -> PluginInstallationOut:
    """读取本次市场安装的持久结果，后端业务初始化失败时也允许查询。"""
    from app.plugin.uv.environment import read_installation

    record = read_installation()
    if (
        record is not None
        and record.progress.metaId == body.metaId
        and record.progress.state == "waiting_restart"
        and getattr(request.app.state, "background_status", None) == "ready"
    ):
        meta = Config.plugin_catalog.get(body.metaId)
        if meta is not None and (
            canonicalize_name(meta.info.package_name)
            != canonicalize_name(record.progress.packageName)
            or meta.info.plugin_name != record.progress.pluginName
            or (
                meta.info.version
                and Version(meta.info.version) != Version(record.progress.version)
            )
        ):
            return PluginInstallationOut(
                code=409,
                status="error",
                message="市场条目已变化，请先重启后端完成此前安装",
            )
    return PluginInstallationOut(
        data=record.progress
        if record is not None and record.progress.metaId == body.metaId
        else None
    )


@_installation.post("/restart", response_model=PluginInstallationOut, tags=["Action"])
async def prepare_plugin_installation_restart(
    body: PluginInstallationRestartIn,
) -> PluginInstallationOut:
    """业务忙时保持等待；空闲后取得重启资格并暂停新任务和插件命令。"""
    try:
        ready = await Plugin.prepare_installation_restart(body.installationId)
    except PluginBusyError:
        return PluginInstallationOut(ready=False)
    except PluginPrecheckError as error:
        return PluginInstallationOut(code=409, status="error", message=str(error))
    return PluginInstallationOut(ready=ready)


@_installation.post("/resume", response_model=OutBase, tags=["Action"])
async def resume_after_plugin_installation_restart(
    body: PluginInstallationRestartIn,
) -> OutBase:
    """前端未能重启后端时归还资格，候选环境继续保留。"""
    from app.core.change_drain import ChangeConflict

    try:
        Plugin.cancel_installation_restart(body.installationId)
    except ChangeConflict as error:
        return OutBase(code=409, status="error", message=str(error))
    return OutBase()


router = APIRouter(dependencies=[Depends(_locale_scope)])
router.include_router(_registry)
router.include_router(_catalog)
router.include_router(_config)
router.include_router(_runtime)
router.include_router(_installation)
router.include_router(_gateway)
