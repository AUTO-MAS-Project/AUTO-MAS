"""工具箱只读目录与单个工具的动态配置。"""

from typing import TYPE_CHECKING, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, ValidationError

from app.api._config_editors import (
    FrontendWriteGuard,
    config_editor_context,
    config_update_data,
    config_update_result,
    require_frontend_activation,
)
from app.config import config_manager
from app.config.errors import ConfigAggregateError
from app.config.wire import config_group_contract
from app.core import Config, Plugin
from app.models.config import PluginRecord, ToolEntry
from app.models.config.tag import TagItem
from app.models.schema import (
    ConfigSnapshotOut,
    ConfigUpdateOut,
    DeclarativeConfigGetOut,
    FrontendSurfaceMount,
)
from app.plugin.errors import PluginBusyError

router = APIRouter(prefix="/api/tool_config", tags=["工具插件"])


class ToolItem(BaseModel):
    configUid: UUID | None = None
    pluginId: UUID
    toolType: str | None = None
    legacyPanel: FrontendSurfaceMount | None = None
    title: str
    tag: TagItem | None = None


class ToolListOut(ConfigSnapshotOut):
    data: list[ToolItem]


class ToolGetIn(BaseModel):
    configUid: UUID


class ToolUpdateIn(ToolGetIn):
    data: dict[str, Any]


if TYPE_CHECKING:
    ToolUi = ToolEntry.Ui
else:
    ToolUi = config_group_contract(ToolEntry.Ui, name="ToolEntry_ui")


class ToolDocument(BaseModel):
    """保留插件扩展字段，公共 UI 结构由 ToolEntry 派生。"""

    model_config = ConfigDict(extra="allow")
    ui: ToolUi


class ToolGetOut(DeclarativeConfigGetOut):
    data: ToolDocument


def _target(uid: UUID) -> tuple[PluginRecord, ToolEntry]:
    entry = Config.ToolConfig.get(uid)
    if entry is not None:
        owner = Plugin.trigger_owner(entry)
        record = Config.plugin_registry.get(owner) if owner else None
        if record is not None and Plugin.registered_tool(record) is not None:
            return record, entry
    raise HTTPException(404, "工具未启用或配置不存在")


@router.get("/list", response_model=ToolListOut, tags=["Get"])
async def list_tool_configs() -> ToolListOut:
    """只读取标签与身份，未选中的工具无需加载表单。"""
    items = []
    sources = [Config.ToolConfig.uid]
    for uid, entry in Config.ToolConfig.items():
        owner = Plugin.trigger_owner(entry)
        record = Config.plugin_registry.get(owner) if owner else None
        if record is None or (tool := Plugin.registered_tool(record)) is None:
            continue
        sources.append(uid)
        items.append(
            ToolItem(
                configUid=uid,
                pluginId=record.uid,
                toolType=tool.key,
                title=record.compute_display_name() or record.info.plugin_name,
                tag=entry.ui.tag,
            )
        )
    # 旧版纯面板与配置工具共用一次目录快照，避免禁用时把旧挂载误判为纯面板。
    for record in Plugin.list_plugins():
        if record.uid in Plugin.tool_types:
            continue
        frontend = Plugin.mounted_frontend(record)
        if frontend is None:
            continue
        for binding in frontend.bindings:
            if binding.surface == "tools":
                items.append(
                    ToolItem(
                        pluginId=record.uid,
                        title=record.compute_display_name() or record.info.plugin_name,
                        legacyPanel=frontend.surface_mount(
                            name=record.info.plugin_name, page=binding.page
                        ),
                    )
                )
    return ToolListOut(data=items, uiSources=sources)


@router.post("/get", response_model=ToolGetOut, tags=["Get"])
async def get_tool_config(body: ToolGetIn) -> ToolGetOut:
    record, entry = _target(body.configUid)
    try:
        with Plugin.use_tool(record):
            return ToolGetOut(
                data=ToolDocument.model_validate(
                    entry.model_dump(mode="json", context={"audience": "api"})
                ),
                editor=config_editor_context(entry),
                uiSources=[
                    entry.uid,
                    *(
                        config_manager.get_collection(ref.target).uid
                        for ref in type(entry)._cfg_ref_specs.values()
                    ),
                ],
            )
    except PluginBusyError as exc:
        raise HTTPException(409, "工具暂不可用") from exc


@router.post("/update", response_model=ConfigUpdateOut, tags=["Update"])
async def update_tool_config(
    body: ToolUpdateIn,
    guard: FrontendWriteGuard | None = Depends(
        require_frontend_activation, scope="function"
    ),
) -> ConfigUpdateOut:
    record, entry = _target(body.configUid)
    if guard is not None:
        guard(entry)
    try:
        with Plugin.use_tool(record):
            data = config_update_data(entry, body.data, extra="forbid")
            patch = type(entry).model_validate(data)

            async def update() -> None:
                async with config_manager.transaction():
                    await entry.update(patch)

            # 通用成功提示由工具页按客户端语言渲染。
            return await config_update_result(
                entry, update(), ConfigUpdateOut(message="")
            )
    except PluginBusyError as exc:
        raise HTTPException(409, "工具暂不可用") from exc
    except (ValidationError, ConfigAggregateError) as exc:
        return ConfigUpdateOut.from_validation_error(
            exc, code=422 if isinstance(exc, ValidationError) else 500
        )
