"""插件游戏配置与设备管理入口，操作由配置管理器托管。"""

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field, JsonValue, SerializeAsAny

from app.api._config_editors import (
    FrontendWriteGuard,
    config_update_result,
    require_frontend_activation,
)
from app.config import CollectionOrderItem, ComponentHint, ConfigError, UiVisibility
from app.config.core.manager import TriggerChangePending
from app.config.wire import config_contract
from app.core import Config, GameManager, Plugin
from app.models.emulator import SettingsConflictError
from app.models.schema import ConfigSnapshotOut, ConfigUpdateOut, OutBase
from app.plugin.base.game import GameAdapterPlugin
from app.plugin.base.managed_emulator import ManagedEmulatorControl
from app.utils import get_logger

logger = get_logger("游戏管理接口")


class GameTypeItem(BaseModel):
    type: str
    name: str
    configType: str
    kind: str
    pluginName: str
    defaults: dict[str, JsonValue | None]
    hints: list[ComponentHint]


class GameTypesOut(ConfigSnapshotOut):
    data: list[GameTypeItem] = Field(default_factory=list)


class GameGetIn(BaseModel):
    gameId: UUID | None = None


class GameGetOut(ConfigSnapshotOut):
    order: list[CollectionOrderItem] = Field(default_factory=list)
    data: dict[str, SerializeAsAny[BaseModel]] = Field(default_factory=dict)


class GameCreateIn(BaseModel):
    type: str
    data: dict[str, Any] = Field(default_factory=dict)


class GameUpdateIn(BaseModel):
    gameId: UUID
    data: dict[str, Any]


class GameIdIn(BaseModel):
    gameId: UUID


class GameSearchOut(OutBase):
    data: dict[str, dict[str, Any]] = Field(default_factory=dict)


class GamePathSearchIn(BaseModel):
    type: str = Field(pattern=r"^(mumu|ldplayer|avd)$")


class GamePathSearchOut(OutBase):
    data: list[str] = Field(default_factory=list)


class GameDeviceIn(BaseModel):
    gameId: UUID
    deviceId: UUID


class GameDeviceUpdateIn(GameDeviceIn):
    data: dict[str, Any]


class GameSettingsIn(GameDeviceIn):
    changes: dict[str, int]
    expected: dict[str, int | None] | None = None


class GameSettingsOut(OutBase):
    data: dict[str, Any] = Field(default_factory=dict)


class GameBatchIn(GameIdIn):
    devices: list[UUID] | None = None


class GameBatchSettingsIn(GameBatchIn):
    changes: dict[str, int]


class GameBindingOptionsIn(BaseModel):
    scriptId: UUID
    userId: UUID | None = None


class GameBindingOption(BaseModel):
    value: UUID | Literal["@parent"]
    label: str
    disabledReason: str | None = None
    warning: str | None = None


class GameBindingOptionsOut(ConfigSnapshotOut):
    data: list[GameBindingOption] = Field(default_factory=list)
    supported: bool = True
    accountOverrideSupported: bool = True


class GameRoute(APIRoute):
    """把设备、配置与进程边界的失败交给管理页展示，保留统一响应包络。"""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                return await handler(request)
            except (HTTPException, RequestValidationError):
                raise
            except KeyError as error:
                result = OutBase(code=404, status="error", message=str(error))
            except TriggerChangePending as error:
                result = OutBase(code=409, status="error", message=error.message)
            except (ValueError, ConfigError, SettingsConflictError) as error:
                result = OutBase(code=409, status="error", message=str(error))
            except Exception as error:
                logger.opt(exception=True).warning(f"游戏管理操作失败：{error}")
                result = OutBase(code=500, status="error", message=str(error))
            return JSONResponse(result.model_dump(mode="json"))

        return handle


router = APIRouter(prefix="/api/games", tags=["游戏与设备"], route_class=GameRoute)


@router.post("/binding/options", tags=["Get"], response_model=GameBindingOptionsOut)
async def game_binding_options(body: GameBindingOptionsIn) -> GameBindingOptionsOut:
    from app.models.script_access import script_users

    script = Config.ScriptConfig[body.scriptId]
    owner = script_users(script)[body.userId] if body.userId is not None else None
    target = owner if owner is not None else script
    hint = next(
        (
            item
            for item in target._get_ui_hints().get("game", [])
            if item["field"] == "game_id"
        ),
        None,
    )
    parent_game = None
    if (
        owner is not None
        and script._ui_visibility("game", "game_id") != UiVisibility.HIDE
        and script.game.game_id != "-"
        and script.game.device_id != "-"
    ):
        parent_game = Config.GameConfig.get(script.game.game_id)
    options = []
    if hint is not None:
        for item in hint.get("options") or []:
            value = str(item["value"])
            if value == "-":
                continue
            reason = warning = None
            if value == "@parent":
                if script.game.game_id == "-":
                    reason = "托管未选择游戏，账号不能继承"
            else:
                entry = Config.GameConfig[value]
                if GameManager.game_type_key(
                    entry
                ) == "avd" and not Config.script_supports_mod_avd(script):
                    reason = "当前专项不支持 ModAVD"
                if reason is None and parent_game is not None:
                    if entry.uid == parent_game.uid and entry.info.type == "client":
                        warning = "与托管目标相同，建议直接选择继承托管"
                    elif (
                        not parent_game.info.concurrent_execution
                        and not entry.info.concurrent_execution
                    ):
                        warning = "与托管目标均未开启并发运行，独立绑定会产生资源冲突，建议继承托管或取消托管绑定"
            options.append(
                GameBindingOption(
                    value="@parent" if value == "@parent" else UUID(value),
                    label=item.get("label", "") or value,
                    disabledReason=reason,
                    warning=warning,
                )
            )
    return GameBindingOptionsOut(
        data=options,
        supported=hint is not None,
        accountOverrideSupported=hint is not None,
        uiSources=[
            Config.GameConfig.uid,
            script.uid,
            *([owner.uid] if owner is not None else []),
            Config.plugin_registry.uid,
        ],
    )


@router.post("/types", tags=["Get"], response_model=GameTypesOut)
async def game_types() -> GameTypesOut:
    result = GameTypesOut(uiSources=[Config.plugin_registry.uid])
    for record in Plugin.list_plugins():
        declaration = Plugin.game_types.get(record.uid)
        plugin_class = record._plugin_cls
        if (
            declaration is None
            or plugin_class is None
            or not issubclass(plugin_class, GameAdapterPlugin)
        ):
            continue
        # 冷态配置只提供新建表单。沿用 API 的显隐和掩码，不注册游戏或创建控制器。
        entry = declaration.game_class()
        hints = [
            hint
            for hint in entry._get_ui_hints().get("info", [])
            if "state" not in hint
        ]
        info = entry.info.model_dump(mode="json", context={"audience": "api"})
        result.data.append(
            GameTypeItem(
                type=plugin_class.game_type_key,
                name=record.info.display_name or record.info.plugin_name,
                configType=type(entry).__name__,
                kind=entry.info.type,
                pluginName=record.info.plugin_name,
                defaults={hint["field"]: info[hint["field"]] for hint in hints},
                hints=hints,
            )
        )
    return result


@router.post("/get", tags=["Get"], response_model=GameGetOut)
async def get_games(body: GameGetIn = Body(default_factory=GameGetIn)) -> GameGetOut:
    entries = (
        list(Config.GameConfig.items())
        if body.gameId is None
        else [(body.gameId, Config.GameConfig[body.gameId])]
    )
    data = {}
    order = []
    for uid, entry in entries:
        order.append(CollectionOrderItem(uid=uid, type=type(entry).__name__))
        data[str(uid)] = config_contract(
            type(entry), include_collections=True
        ).model_validate(entry.model_dump(mode="json", context={"audience": "api"}))
    return GameGetOut(
        order=order,
        data=data,
        uiSources=[body.gameId or Config.GameConfig.uid],
    )


@router.post("/create", tags=["Action"], response_model=GameGetOut)
async def create_game(body: GameCreateIn) -> GameGetOut:
    uid = await GameManager.create(body.type, body.data)
    return await get_games(GameGetIn(gameId=uid))


GameWriteGuard = Annotated[
    FrontendWriteGuard | None, Depends(require_frontend_activation, scope="function")
]


@router.post("/update", tags=["Update"], response_model=ConfigUpdateOut)
async def update_game(
    body: GameUpdateIn, guard: GameWriteGuard = None
) -> ConfigUpdateOut:
    entry = Config.GameConfig[body.gameId]
    if guard is not None:
        guard(entry)
    return await config_update_result(
        entry, GameManager.update(body.gameId, body.data), ConfigUpdateOut()
    )


@router.post("/device/update", tags=["Update"], response_model=ConfigUpdateOut)
async def update_game_device(
    body: GameDeviceUpdateIn, guard: GameWriteGuard = None
) -> ConfigUpdateOut:
    device = Config.GameConfig[body.gameId].devices[body.deviceId]
    if guard is not None:
        guard(device)
    return await config_update_result(
        device,
        GameManager.update_device(body.gameId, body.deviceId, body.data),
        ConfigUpdateOut(),
    )


@router.post("/delete", tags=["Delete"], response_model=OutBase)
async def delete_game(body: GameIdIn) -> OutBase:
    entry = Config.GameConfig[body.gameId]
    if entry.is_locked or entry.actions_busy:
        raise ValueError("游戏目标正在使用，不能删除")
    Config.GameConfig.remove(body.gameId)
    await Config.GameConfig.commit()
    return OutBase()


@router.post("/search", tags=["Action"], response_model=GameSearchOut)
async def search_games() -> GameSearchOut:
    return GameSearchOut(data=await GameManager.search())


@router.post("/search/paths", tags=["Get"], response_model=GamePathSearchOut)
async def search_game_paths(body: GamePathSearchIn) -> GamePathSearchOut:
    return GamePathSearchOut(data=await GameManager.search_paths(body.type))


@router.post("/import", tags=["Action"], response_model=GameGetOut)
async def import_game(body: GameIdIn) -> GameGetOut:
    entry = await GameManager.add_found(body.gameId)
    return await get_games(GameGetIn(gameId=entry.uid))


@router.post("/settings/get", tags=["Get"], response_model=GameSettingsOut)
async def game_device_settings(body: GameDeviceIn) -> GameSettingsOut:
    control = Config.GameConfig[body.gameId]._control
    if not isinstance(control, ManagedEmulatorControl):
        raise ValueError("所选目标不是受控模拟器，不提供实例设置")
    return GameSettingsOut(data=(await control.read_settings(body.deviceId)).to_dict())


@router.post("/settings/update", tags=["Update"], response_model=GameSettingsOut)
async def update_game_settings(body: GameSettingsIn) -> GameSettingsOut:
    await GameManager.write_settings(
        body.gameId, body.deviceId, body.changes, body.expected
    )
    return await game_device_settings(
        GameDeviceIn(gameId=body.gameId, deviceId=body.deviceId)
    )


@router.post("/settings/batch", tags=["Update"], response_model=GameSettingsOut)
async def batch_game_settings(body: GameBatchSettingsIn) -> GameSettingsOut:
    return GameSettingsOut(
        data=await GameManager.configure_devices(
            body.gameId, "settings", devices=body.devices, changes=body.changes
        )
    )


@router.post("/stable-mode/apply", tags=["Action"], response_model=GameSettingsOut)
async def apply_stable_mode(body: GameBatchIn) -> GameSettingsOut:
    return GameSettingsOut(
        data=await GameManager.configure_devices(
            body.gameId, "stable_mode", devices=body.devices
        )
    )


@router.post("/guard/capture", tags=["Action"], response_model=GameSettingsOut)
async def capture_baselines(body: GameBatchIn) -> GameSettingsOut:
    return GameSettingsOut(
        data=await GameManager.configure_devices(
            body.gameId, "capture", devices=body.devices
        )
    )
