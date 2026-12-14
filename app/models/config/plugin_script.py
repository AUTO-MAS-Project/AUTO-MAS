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

"""脚本与用户配置上界；脚本适配插件继承后扩展专项字段。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from enum import StrEnum
from pathlib import Path
from typing import Annotated
from uuid import UUID

from pydantic import Field

from app.config import (
    ConfigCollection,
    ConfigGroup,
    Trigger,
    UiVisibility,
    Virtual,
    trigger,
    trigger_field,
    ui_visibility,
    virtual_field,
)
from app.config.errors import ReportableError
from app.config.shortcuts import collection, ref, select, ui

from .execution_session import ExecutionSessionOwner
from .game_binding import AccountGameBinding, GameBinding, GameBindingOwner
from .plan import PlanEntry
from .queue import Webhook
from .tag import TagItem


class UserConfigMode(StrEnum):
    """原生配置的来源；枚举值沿用已持久化的配置格式。"""

    SCRIPT = "脚本"
    USER = "用户"
    DIRECT = "直控"


class _NativeConfigOwner(GameBindingOwner):
    class Action(ConfigGroup):
        edit_native: Annotated[Trigger, ui(format="native-config-edit")] = trigger(
            timeout=60, description="编辑原生配置"
        )
        view_native: Annotated[Trigger, ui(format="native-config-view")] = trigger(
            timeout=60, description="只读查看原生配置"
        )
        import_native: Trigger = trigger(timeout=120, description="导入原生配置")

    action: Action = Field(default_factory=Action, description="原生配置操作")

    @ui_visibility("action.edit_native")
    def _edit_native_visibility(self) -> UiVisibility:
        return UiVisibility.HIDE

    @ui_visibility("action.view_native")
    def _view_native_visibility(self) -> UiVisibility:
        return UiVisibility.HIDE

    @ui_visibility("action.import_native")
    def _import_native_visibility(self) -> UiVisibility:
        return UiVisibility.HIDE

    def _native_script(self) -> ScriptEntry | None:
        if isinstance(self, ScriptEntry):
            return self
        collection = self.parent
        owner = collection.parent if collection is not None else None
        return owner if isinstance(owner, ScriptEntry) else None

    @asynccontextmanager
    async def lock_native_import(self) -> AsyncIterator[ScriptEntry]:
        """锁住托管及账号，避免和运行、修改来源、其他导入或删除并行。"""
        from app.core import Config

        script = self._native_script()
        if (
            script is None
            or script.deleted
            or Config.ScriptConfig.get(script.uid) is not script
        ):
            raise ReportableError("托管配置已不存在，请刷新后重试")
        ticket = await script.try_lock_x(cascade=True)
        if ticket is None:
            raise ReportableError("托管或账号正在使用，无法导入配置")
        try:
            if self.deleted or (
                self is not script and script.users.get(self.uid) is not self
            ):
                raise ReportableError("账号配置已不存在，请刷新后重试")
            yield script
        finally:
            await script.unlock(ticket)

    def native_import_directory(self, *, shared: bool) -> Path:
        """从配置身份取得 MAS 导入目录，拒绝重定向到其他目录的路径。"""
        from app.core import Config

        script = self._native_script()
        if script is None or (not shared and self is script):
            raise ReportableError("导入目标无效")
        owner = "Default" if shared else str(self.uid)
        try:
            data = Config.data_path.resolve()
            target = data / str(script.uid) / owner / "ConfigFile"
            resolved = target.resolve()
        except (OSError, RuntimeError) as error:
            raise ReportableError("无法确认配置导入目录，请检查目录权限") from error
        if resolved != target:
            raise ReportableError("配置导入目录不能指向其他位置")
        return target

    def native_config_visibility(self, *, view_only: bool = False) -> UiVisibility:
        """专项启用原生操作时，同时校验当前适配器声明的执行模式。"""
        from app.core import Plugin
        from app.models.task import TaskMode

        script = self._native_script()
        decl = Plugin.script_decl(script) if script is not None else None
        mode = TaskMode.SCRIPT_VIEW if view_only else TaskMode.SCRIPT_CONFIG
        return (
            UiVisibility.SHOW
            if decl is not None and mode in decl.supported_modes
            else UiVisibility.HIDE
        )

    @trigger_field("action.edit_native")
    async def edit_native(self) -> None:
        await self._start_native_session(view_only=False)

    @trigger_field("action.view_native")
    async def view_native(self) -> None:
        await self._start_native_session(view_only=True)

    async def _start_native_session(self, *, view_only: bool) -> None:
        from app.config.errors import ReportableError
        from app.core import Plugin, TaskManager
        from app.models.task import TaskMode

        script = self._native_script()
        if script is None:
            raise ReportableError("找不到账号所属托管")
        mode = TaskMode.SCRIPT_VIEW if view_only else TaskMode.SCRIPT_CONFIG
        decl = Plugin.script_decl(script)
        if decl is None or mode not in decl.supported_modes:
            raise ReportableError("该插件不支持此原生配置操作")
        user = "default" if self is script else str(self.uid)
        background_task_id = (
            self.action.view_native if view_only else self.action.edit_native
        )
        try:
            await TaskManager.start(
                mode,
                {0: {"uid": str(script.uid), "children": {0: {"uid": user}}}},
                background_task_id=background_task_id,
            )
        except RuntimeError as exc:
            raise ReportableError(str(exc)) from exc


class UserEntry(_NativeConfigOwner):
    """用户配置上界：插件子类扩展；删用户时由宿主订阅清本地 data/。"""

    game: AccountGameBinding = Field(
        default_factory=AccountGameBinding, description="游戏与设备"
    )

    @ui_visibility("game.device_id")
    def _inherited_device_visibility(self) -> UiVisibility:
        return (
            UiVisibility.HIDE if self.game.game_id == "@parent" else UiVisibility.SHOW
        )

    class Info(ConfigGroup):
        name: str = Field(default="新用户", description="用户名")
        enabled: bool = Field(default=True, description="是否启用")
        config_path: str = Field(default="", description="配置文件来源路径")
        mode: Annotated[UserConfigMode, select()] = Field(
            default=UserConfigMode.SCRIPT, description="配置来源"
        )
        if_quick_config: bool = Field(default=True, description="覆写常规配置")
        # 代理情况（专项可扩展字段；基类仅保留日代理摘要）
        proxy_status: str = Field(default="", description="代理情况摘要")
        last_result: str = Field(default="", description="上次任务结果记录")
        # 计划表选择：存 PlanEntry.uid；选项走 /api/plugin/options/plans（禁 ref name=）
        plan_id: Annotated[
            UUID | str,
            select(endpoint="/api/plugin/options/plans"),
            ref("PlanConfig", default="-", entry_types=(PlanEntry,)),
        ] = Field(default="-", description="关联计划表 uid；- 表示未选")
        tags: Virtual[list[TagItem]] = None

    class Notify(ConfigGroup):
        """用户独立通知策略；专项继承后可补充自身报告选项。"""

        enabled: bool = Field(default=False, description="是否启用用户通知")
        if_send_statistic: bool = Field(default=False, description="是否发送统计信息")
        if_send_six_star: bool = Field(default=False, description="是否发送六星通知")
        if_send_mail: bool = Field(default=False, description="是否发送邮件通知")
        to_address: str = Field(default="", description="邮件接收地址")
        if_server_chan: bool = Field(default=False, description="是否启用 Server 酱")
        server_chan_key: Annotated[str, ui(secret=True)] = Field(
            default="", description="Server 酱推送密钥"
        )

    info: Info = Field(default_factory=Info, description="用户信息")
    notify: Notify = Field(default_factory=Notify, description="用户通知")
    custom_webhooks: ConfigCollection[Webhook] = collection(Webhook)

    @virtual_field("info.tags")
    def compute_tags(self) -> list[TagItem]:
        """代理摘要标签；专项可扩展自己的结果展示。"""
        tags: list[TagItem] = []
        proxy = (self.info.proxy_status or "").strip()
        if proxy:
            tags.append(TagItem(text=f"代理：{proxy}", color="blue"))
        else:
            tags.append(TagItem(text="代理：未记录", color="orange"))
        return tags


class ScriptEntry(_NativeConfigOwner, ExecutionSessionOwner):
    """脚本配置上界：至少脚本名 + 游戏选择；users 由适配器挂具体 user_type。"""

    game: GameBinding = Field(default_factory=GameBinding, description="游戏与设备")

    class Info(ConfigGroup):
        name: str = Field(default="新脚本", description="脚本名称")

    info: Info = Field(default_factory=Info, description="脚本信息")
    users: ConfigCollection[UserEntry] = collection(UserEntry)

    @classmethod
    def bind_runtime_signals(cls) -> None:
        """设备绑定由公共游戏目标模型校验，不再保留 info 下的旧游戏字段。"""
