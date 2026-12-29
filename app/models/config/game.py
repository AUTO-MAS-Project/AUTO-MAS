"""游戏与设备配置上界。具体路径、adb 等由适配插件子类添加。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Literal
from uuid import UUID

from blinker import Signal
from pydantic import Field, JsonValue, PrivateAttr

from app.config import (
    ComponentHint,
    ConfigEntry,
    ConfigGroup,
    DualKeyCollection,
    DualKeyEntry,
    LockTicket,
    Trigger,
    UiVisibility,
    Virtual,
    trigger_field,
    ui_visibility,
    virtual_field,
)
from app.config import (
    ui as ui_hint,
)
from app.config.errors import ConfigAggregateError, ReportableError
from app.config.fields.hints import TriggerUiState, UiHintsMap
from app.config.shortcuts import collection
from app.models.config.tag import TagItem
from app.models.emulator import DeviceStatus as DeviceStatus

if TYPE_CHECKING:
    import asyncio

    from app.plugin.base.game import GameControl


# 控制器挂载完成后通知插件，避免插件依赖集合 add 接收者的执行顺序。
game_control_created = Signal("game.control_created")

# 旧存档引用已删除设备时显示的不可用原因。
DEVICE_DELETED_REASON = "所绑定的设备实例已删除"


def is_deleted_device(device: GameDeviceEntry) -> bool:
    """删除实例后保留编号与 UUID 占位；删除占位不列出、不可绑定或运行。"""
    return device.info.tombstone


# 触发器专用票。用户操作权限最高：只受控制器忙标记约束，不受实例订阅登记约束。
# 任务票一律由 ``GameManager.subscribe`` 的 ``lock_s`` 签发（token 为 uuid4），
# 故全零 token 不可能与任务票撞上。校验按同一性（``is``）判定，不看字段。
# 定义在此而非 ``plugin.base.game``：那边 import 本模块，反向引用会成环。
TRIGGER_TICKET = LockTicket(
    mode="s", token=UUID(int=0), issuer=UUID(int=0), cascade=False
)


class GameDeviceEntry(DualKeyEntry):
    """设备上界。除触发器外前端不可改；操作经父游戏配置上的管理实例。"""

    # 厂商删除命令执行期间，阻止新绑定抢在设备集合提交之前写入。
    _delete_owner: asyncio.Task | None = PrivateAttr(default=None)

    class Ui(ConfigEntry.Ui):
        usage: Virtual[str | None] = Field(default=None, description="设备当前占用方")
        recovery_pending: Virtual[bool] = Field(
            default=None, description="设备设置待恢复"
        )

    class Info(DualKeyEntry.Info):
        name: Annotated[str, ui_hint(visibility=UiVisibility.DISABLE)] = Field(
            default="设备", description="实例名称"
        )
        status: Annotated[DeviceStatus, ui_hint(visibility=UiVisibility.DISABLE)] = (
            Field(default=DeviceStatus.OFFLINE, description="实例状态")
        )

    class Action(ConfigGroup):
        open: Trigger = Field(default=None, description="启动")
        close: Trigger = Field(default=None, description="关闭")
        show: Trigger = Field(default=None, description="显示")
        hide: Trigger = Field(default=None, description="隐藏")
        minimize: Trigger = Field(default=None, description="最小化")
        maximize: Trigger = Field(default=None, description="最大化")

    ui: Ui = Field(default_factory=Ui)  # pyright: ignore[reportIncompatibleVariableOverride]
    info: Info = Field(default_factory=Info, description="设备信息")  # pyright: ignore[reportIncompatibleVariableOverride]
    action: Annotated[
        Action, ui_hint(visibility=lambda entry: entry._vis_actions())
    ] = Field(default_factory=Action, description="设备操作")

    @property
    def _game(self) -> GameEntry | None:
        collection = self.parent
        game = collection.parent if collection is not None else None
        return game if isinstance(game, GameEntry) else None

    @property
    def _control(self) -> GameControl[GameEntry, GameDeviceEntry]:
        """父游戏上的管理实例；配置生命周期内必达，否则上抛。"""
        game = self._game
        if game is None:
            raise RuntimeError("设备未挂入游戏配置")
        return game._control

    @virtual_field("ui.usage")
    def _get_usage(self) -> str | None:
        game = self._game
        return (
            game._control.device_usage(self.uid)
            if game is not None and game._game_control is not None
            else None
        )

    @virtual_field("ui.recovery_pending")
    def _get_recovery_pending(self) -> bool:
        return False

    @virtual_field("ui.hints")
    def _get_ui_hints(self) -> UiHintsMap:
        hints = super()._get_ui_hints()
        hints["action"] = [
            hint
            for hint in hints.get("action", [])
            if hint.get("state") == TriggerUiState.BUSY or (not is_deleted_device(self))
        ]
        return hints

    def _vis_actions(self) -> UiVisibility:
        collection = self.parent
        game = collection.parent if collection is not None else None
        return game._vis_actions() if isinstance(game, GameEntry) else UiVisibility.SHOW

    @ui_visibility("action.open")
    def _vis_open(self) -> UiVisibility:
        """设备已在线或正在启动时隐藏启动操作，其余状态按控制器忙闲决定是否可用。"""
        if self.info.status in {DeviceStatus.ONLINE, DeviceStatus.STARTING}:
            return UiVisibility.HIDE
        return UiVisibility.SHOW

    @ui_visibility("action.close")
    def _vis_close(self) -> UiVisibility:
        """仅为在线、启动中或异常设备展示关闭操作，并遵循控制器忙闲限制。"""
        if self.info.status not in {
            DeviceStatus.ONLINE,
            DeviceStatus.STARTING,
            DeviceStatus.ERROR,
        }:
            return UiVisibility.HIDE
        return UiVisibility.SHOW

    @ui_visibility("action.show")
    def _vis_show(self) -> UiVisibility:
        """仅为在线设备展示显示窗口操作，并遵循控制器忙闲限制。"""
        if self.info.status != DeviceStatus.ONLINE:
            return UiVisibility.HIDE
        return UiVisibility.SHOW

    @ui_visibility("action.hide")
    def _vis_hide(self) -> UiVisibility:
        """仅为在线设备展示隐藏窗口操作，并遵循控制器忙闲限制。"""
        return self._vis_show()

    @ui_visibility("action.minimize")
    def _vis_minimize(self) -> UiVisibility:
        return self._vis_show()

    @ui_visibility("action.maximize")
    def _vis_maximize(self) -> UiVisibility:
        return self._vis_show()

    @trigger_field("action.open", finish_on_cancel=True)
    async def on_open(self) -> None:
        # 触发器带特殊票免订阅校验（用户权限最高）；
        # 手动操作的准入由游戏目标的 action 组统一判断。
        """以用户触发器身份请求控制器启动当前设备，具体执行限制由控制器处理。"""
        await self._control.open(self.uid, ticket=TRIGGER_TICKET)

    @trigger_field("action.close", finish_on_cancel=True)
    async def on_close(self) -> None:
        """以用户触发器身份请求控制器关闭当前设备。"""
        await self._control.close(self.uid, ticket=TRIGGER_TICKET)

    @trigger_field("action.show", finish_on_cancel=True)
    async def on_show(self) -> None:
        """以用户触发器身份请求控制器显示当前设备窗口。"""
        await self._control.show(self.uid, ticket=TRIGGER_TICKET)

    @trigger_field("action.hide", finish_on_cancel=True)
    async def on_hide(self) -> None:
        """以用户触发器身份请求控制器隐藏当前设备窗口。"""
        await self._control.hide(self.uid, ticket=TRIGGER_TICKET)

    @trigger_field("action.minimize", finish_on_cancel=True)
    async def on_minimize(self) -> None:
        await self._control.minimize(self.uid, ticket=TRIGGER_TICKET)

    @trigger_field("action.maximize", finish_on_cancel=True)
    async def on_maximize(self) -> None:
        await self._control.maximize(self.uid, ticket=TRIGGER_TICKET)


class GameEntry(ConfigEntry):
    """游戏主配置上界。插件继承后加自己的字段，并注册进 GameConfig。"""

    class Ui(ConfigEntry.Ui):
        tag: Virtual[TagItem] = None
        in_use: Virtual[bool] = Field(default=None, description="游戏是否正在使用")
        maintenance: Virtual[dict[str, JsonValue]] = Field(
            default=None, description="组件维护状态"
        )

    class Info(ConfigGroup):
        name: Annotated[str, ui_hint(span=16)] = Field(
            default="新游戏", description="实例命名"
        )
        type: Annotated[
            Literal["emulator", "client"], ui_hint(visibility=UiVisibility.HIDE)
        ] = Field(default="emulator", description="模拟器或客户端")
        concurrent_execution: Annotated[bool, ui_hint(span=8)] = Field(
            default=False, description="是否允许并发运行"
        )

    class Action(ConfigGroup):
        refresh: Trigger = Field(default=None, description="刷新设备列表")

    ui: Ui = Field(default_factory=Ui)  # pyright: ignore[reportIncompatibleVariableOverride]
    info: Info = Field(default_factory=Info, description="游戏信息")
    action: Annotated[
        Action, ui_hint(visibility=lambda entry: entry._vis_actions())
    ] = Field(default_factory=Action, description="游戏操作")
    devices: DualKeyCollection[GameDeviceEntry] = collection(
        GameDeviceEntry, collection_type=DualKeyCollection
    )

    # 框架 add 时写入；业务经 ``_control`` / subscribe 取，不要直接读存储
    _game_control: GameControl[GameEntry, GameDeviceEntry] | None = PrivateAttr(
        default=None
    )

    @property
    def _control(self) -> GameControl[GameEntry, GameDeviceEntry]:
        """配置生命周期内必挂管理实例；未挂载则上抛。"""
        ctrl = self._game_control
        if ctrl is None:
            raise RuntimeError("游戏管理实例未挂载")
        return ctrl

    @property
    def actions_busy(self) -> bool:
        """安装配置正被修改、控制器在执行，或本目标有已受理的触发器。"""
        return self._lock_x is not None or self.operations_busy

    @property
    def operations_busy(self) -> bool:
        """控制器或触发器占用，不包含当前配置事务持有的独占锁。"""
        return (
            (self._game_control is not None and self._game_control.busy)
            or bool(self.action._trigger_uids)
            or any(device.action._trigger_uids for device in self.devices.values())
        )

    def _vis_actions(self) -> UiVisibility:
        return UiVisibility.DISABLE if self.actions_busy else UiVisibility.SHOW

    @virtual_field("ui.in_use")
    def _get_in_use(self) -> bool:
        return self.is_locked or self.operations_busy

    @virtual_field("ui.tag")
    def compute_tag(self) -> TagItem | None:
        """游戏侧栏的可选状态。插件按现有快照计算，不在读取时发起检查。"""
        return None

    @virtual_field("ui.maintenance")
    def _get_maintenance(self) -> dict[str, JsonValue]:
        return (
            self._control.maintenance_snapshot if self._game_control is not None else {}
        )

    @virtual_field("ui.hints")
    def _get_ui_hints(self) -> UiHintsMap:
        hints = super()._get_ui_hints()
        editable = not (self.is_locked or self.operations_busy)
        # 保存和删除是宿主 CRUD 入口，不伪装成配置触发器。
        hints.setdefault("action", []).extend(
            ComponentHint(field=field, component="button", editable=editable)
            for field in ("save", "delete")
        )
        return hints

    @trigger_field("action.refresh")
    async def on_refresh(self) -> None:
        """走配置触发器刷新 devices，受主配置 S 锁约束。"""
        try:
            await self._control.refresh()
        except ConfigAggregateError as exc:
            # 集合提交会包装信号异常，仅向触发器转交允许公开的原因。
            for error in exc.errors:
                if isinstance(error, ReportableError):
                    raise error from exc
            raise
