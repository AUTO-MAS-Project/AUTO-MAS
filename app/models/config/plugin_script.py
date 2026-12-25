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

from enum import StrEnum
from typing import Annotated, ClassVar
from uuid import UUID

from pydantic import BeforeValidator, Field

from app.config import (
    ConfigCollection,
    ConfigEntry,
    ConfigGroup,
    UiVisibility,
    Virtual,
    ui_visibility,
    virtual_field,
)
from app.config.shortcuts import collection, legacy, ref, select, ui
from app.config.task_fields import _TaskField
from app.models.notification.report_view import SOURCE_GROUPS
from app.utils import normalize_base_source

from .execution_session import ExecutionSessionOwner
from .game_binding import AccountGameBinding, GameBinding, GameBindingOwner
from .plan import PlanEntry
from .queue import Webhook
from .shared import AccountDataFields
from .tag import TagItem


class UserConfigMode(StrEnum):
    """原生配置来源，旧中文取值在读入时转换。"""

    SCRIPT = "shared"
    USER = "independent"
    DIRECT = "native"


class UserEntry(GameBindingOwner):
    """用户配置上界：插件子类扩展；删用户时由宿主订阅清本地 data/。"""

    _task_host_private_groups: ClassVar[frozenset[str]] = SOURCE_GROUPS

    game: AccountGameBinding = Field(
        default_factory=AccountGameBinding, description="游戏与设备"
    )

    @ui_visibility("game.device_id")
    def _inherited_device_visibility(self) -> UiVisibility:
        return (
            UiVisibility.HIDE if self.game.game_id == "@parent" else UiVisibility.SHOW
        )

    class Info(ConfigGroup):
        supported_modes: Virtual[list[str]] = None
        name: Annotated[str, _TaskField.INPUT] = Field(
            default="新用户", description="用户名"
        )
        enabled: Annotated[bool, _TaskField.INPUT] = Field(
            default=True, description="是否启用"
        )
        config_path: Annotated[str, _TaskField.INPUT] = Field(
            default="", description="配置文件来源路径"
        )
        mode: Annotated[
            UserConfigMode,
            BeforeValidator(normalize_base_source),
            select(),
            _TaskField.INPUT,
        ] = Field(default=UserConfigMode.SCRIPT, description="配置来源")
        if_quick_config: Annotated[bool, _TaskField.INPUT] = Field(
            default=True, description="覆写常规配置"
        )
        # 代理情况（专项可扩展字段；基类仅保留日代理摘要）
        proxy_status: Annotated[str, _TaskField.RESULT] = Field(
            default="", description="代理情况摘要"
        )
        last_result: Annotated[str, _TaskField.RESULT] = Field(
            default="", description="上次任务结果记录"
        )
        # 计划表选择：存 PlanEntry.uid；选项走 /api/plugin/options/plans（禁 ref name=）
        plan_id: Annotated[
            UUID | str,
            select(endpoint="/api/plugin/options/plans"),
            ref("PlanConfig", default="-", entry_types=(PlanEntry,)),
        ] = Field(default="-", description="关联计划表 uid；- 表示未选")
        tags: Virtual[list[TagItem]] = None

    class Notify(ConfigGroup):
        """通用账号通知渠道；报告类别由专项自行声明。"""

        enabled: Annotated[bool, legacy(group="Notify", name="Enabled")] = Field(
            default=False, description="是否启用用户通知"
        )
        if_send_mail: Annotated[
            bool,
            legacy(group="Notify", name="IfSendMail"),
            ui(span=6, visibility=lambda entry: entry._notify_visibility()),
        ] = Field(default=False, description="是否发送邮件通知")
        to_address: Annotated[
            str,
            legacy(group="Notify", name="ToAddress"),
            ui(span=18, visibility=lambda entry: entry._notify_visibility()),
        ] = Field(default="", description="邮件接收地址")
        if_server_chan: Annotated[
            bool,
            legacy(group="Notify", name="IfServerChan"),
            ui(span=6, visibility=lambda entry: entry._notify_visibility()),
        ] = Field(default=False, description="是否启用 Server 酱")
        server_chan_key: Annotated[
            str,
            legacy(group="Notify", name="ServerChanKey"),
            ui(
                span=18,
                secret=True,
                visibility=lambda entry: entry._notify_visibility(),
            ),
        ] = Field(default="", description="Server 酱推送密钥")

    def _notify_visibility(self) -> UiVisibility:
        """通过 UI 声明禁用渠道和专项报告选项，不隐式改动其配置值。"""
        return UiVisibility.SHOW if self.notify.enabled else UiVisibility.DISABLE

    info: Info = Field(default_factory=Info, description="用户信息")
    notify: Notify = Field(default_factory=Notify, description="用户通知")
    custom_webhooks: ConfigCollection[Webhook] = collection(Webhook)

    def _legacy_task_json_result(self, model: type[ConfigGroup]) -> bool:
        return _unmigrated_task_json_result(self, UserEntry, model)

    def can_auto_proxy(self) -> bool:
        """自动代理准入。尚未取得设备时的队列收尾与实际执行共用此判断。"""
        return self.info.enabled

    @virtual_field("info.supported_modes")
    def _supported_modes(self) -> list[str]:
        """账号沿用所属托管的专项能力。"""
        collection = self.parent
        script = collection.parent if collection is not None else None
        return script.info.supported_modes if isinstance(script, ScriptEntry) else []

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


class ScriptEntry(GameBindingOwner, ExecutionSessionOwner):
    """脚本配置上界：至少脚本名 + 游戏选择；users 由适配器挂具体 user_type。"""

    _task_host_private_groups: ClassVar[frozenset[str]] = SOURCE_GROUPS

    game: GameBinding = Field(default_factory=GameBinding, description="游戏与设备")

    class Info(ConfigGroup):
        supported_modes: Virtual[list[str]] = None
        name: Annotated[str, _TaskField.INPUT] = Field(
            default="新脚本", description="脚本名称"
        )

    info: Info = Field(default_factory=Info, description="脚本信息")
    users: ConfigCollection[UserEntry] = collection(UserEntry)

    def _legacy_task_json_result(self, model: type[ConfigGroup]) -> bool:
        return _unmigrated_task_json_result(self, ScriptEntry, model)

    @virtual_field("info.supported_modes")
    def _supported_modes(self) -> list[str]:
        """只读投影当前专项声明，停用或未注册时没有可用操作。"""
        from app.core import Plugin

        decl = Plugin.script_decl(self)
        return [mode.value for mode in decl.supported_modes] if decl else []

    @classmethod
    def bind_runtime_signals(cls) -> None:
        """设备绑定由公共游戏目标模型校验，不再保留 info 下的旧游戏字段。"""


def _unmigrated_task_json_result(
    entry: ConfigEntry,
    owner: type[UserEntry] | type[ScriptEntry],
    model: type[ConfigGroup],
) -> bool:
    """只保持 dev5 尚未标注的旧 JSON 字符串行为，配套迁移后删除。

    周期记录仍需写入；带专用保存流程的旧文档仍不能通用回写。
    普通类型、已声明字段和执行传输均不经过这条兼容路径。
    """
    return type(entry).update is owner.update or issubclass(model, AccountDataFields)
