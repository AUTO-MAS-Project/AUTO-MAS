#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team

#   This file is part of AUTO-MAS.

#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of the
#   License, or (at your option) any later version.

#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty of
#   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
#   GNU Affero General Public License for more details.

#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.

#   Contact: DLmaster_361@163.com


from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from pydantic import Field, PrivateAttr, model_validator

from app.config import (
    ConfigCollection,
    ConfigGroup,
    UiVisibility,
    encrypted,
    legacy,
    tz,
    ui,
)
from app.utils import UTC8

from .base import DomainEntry


def _legacy_game_sign_present(_value: Any) -> bool:
    return True


class GameSignAccountGroup(DomainEntry):
    "游戏社区账号组配置（仅保留给 SignFlow 首次迁移）"

    class GameSignAccountFields(ConfigGroup):
        CloudGenshinToken: Annotated[str, encrypted()] = Field(
            default_factory=lambda: "",
            description="GameSignAccount - 云原神 combo token (DPAPI 加密)",
        )
        Enabled: bool = Field(
            default_factory=lambda: True,
            description="GameSignAccount - 是否启用（该账号是否参与签到）",
        )

        KuroToken: Annotated[str, encrypted()] = Field(
            default_factory=lambda: "",
            description="GameSignAccount - 库街区登录凭证 (DPAPI 加密)",
        )
        LastSignDate: Annotated[datetime, tz(UTC8), ui(format="date")] = Field(
            default_factory=lambda: datetime(2000, 1, 1, tzinfo=UTC8),
            description="GameSignAccount - 上次签到日期 (按账号隔离，防止重复触发)",
        )

        MiyousheDeviceFp: Annotated[str, encrypted()] = Field(
            default_factory=lambda: "",
            description="GameSignAccount - 米游社安卓设备指纹 (DPAPI 加密，仅用于绝区零便笺)",
        )
        MiyousheDeviceId: Annotated[str, encrypted()] = Field(
            default_factory=lambda: "",
            description="GameSignAccount - 米游社安卓设备 ID (DPAPI 加密，仅用于绝区零便笺)",
        )
        MiyousheToken: Annotated[str, encrypted()] = Field(
            default_factory=lambda: "",
            description="GameSignAccount - 米游社登录凭证 (DPAPI 加密)",
        )
        Name: str = Field(
            default_factory=lambda: "账号 1", description="GameSignAccount - 账号组名称"
        )

        SklandToken: Annotated[str, encrypted()] = Field(
            default_factory=lambda: "",
            description="GameSignAccount - 森空岛登录凭证 (DPAPI 加密)",
        )
        TaygedoToken: Annotated[str, encrypted()] = Field(
            default_factory=lambda: "",
            description="GameSignAccount - 塔吉多及云异环登录凭证 (DPAPI 加密) 支持 refreshToken 纯文本或包含 cloudToken/cloudUserId 的 JSON。",
        )

    GameSignAccount: GameSignAccountFields = Field(
        default_factory=GameSignAccountFields
    )


class ToolsConfig(DomainEntry):
    "工具配置"

    class GameSignFields(ConfigGroup):
        LegacyPresent: Annotated[
            bool,
            legacy(
                group="GameSign",
                name="ActivityEnabled",
                convert=_legacy_game_sign_present,
            ),
            legacy(
                group="GameSign", name="AutoStart", convert=_legacy_game_sign_present
            ),
            legacy(group="GameSign", name="Enabled", convert=_legacy_game_sign_present),
            legacy(
                group="GameSign", name="LastSignDate", convert=_legacy_game_sign_present
            ),
            legacy(
                group="GameSign",
                name="NotifyEnabled",
                convert=_legacy_game_sign_present,
            ),
            legacy(
                group="GameSign", name="RunOnStartup", convert=_legacy_game_sign_present
            ),
        ] = Field(default=False, description="旧版工具配置曾保存过 GameSign 分组")
        ActivityEnabled: Annotated[
            bool, legacy(group="GameSign", name="ActivityEnabled")
        ] = Field(default_factory=lambda: True, description="GameSign - 启用日常便笺")

        AutoStart: Annotated[bool, legacy(group="GameSign", name="AutoStart")] = Field(
            default_factory=lambda: False, description="GameSign - 是否立即开始"
        )

        Enabled: Annotated[bool, legacy(group="GameSign", name="Enabled")] = Field(
            default_factory=lambda: False, description="GameSign - 启用签到"
        )

        LastSignDate: Annotated[
            datetime,
            tz(UTC8),
            ui(format="date"),
            legacy(group="GameSign", name="LastSignDate"),
        ] = Field(
            default_factory=lambda: datetime(2000, 1, 1, tzinfo=UTC8),
            description="GameSign - 上次签到日期 (防止重复触发)",
        )

        NotifyEnabled: Annotated[
            bool, legacy(group="GameSign", name="NotifyEnabled")
        ] = Field(
            default_factory=lambda: False, description="GameSign - 签到后发送通知"
        )

        RunOnStartup: Annotated[bool, legacy(group="GameSign", name="RunOnStartup")] = (
            Field(default_factory=lambda: False, description="GameSign - 启动时运行")
        )

    # 宿主不再调度旧签到；保留发布版旧配置的原始开关供 SignFlow 首次启用继承。
    LegacyGameSign: Annotated[GameSignFields, ui(visibility=UiVisibility.HIDE)] = Field(
        default_factory=GameSignFields
    )

    @model_validator(mode="before")
    @classmethod
    def _preserve_legacy_game_sign(cls, value: Any) -> Any:
        if not isinstance(value, dict) or "GameSign" not in value:
            return value
        data = dict(value)
        legacy = data.pop("GameSign")
        if isinstance(legacy, dict):
            legacy = {**legacy, "LegacyPresent": True}
        data["LegacyGameSign"] = legacy
        return data

    _game_sign_accounts: ConfigCollection[GameSignAccountGroup] = PrivateAttr(
        default_factory=lambda: ConfigCollection[GameSignAccountGroup].build(
            [GameSignAccountGroup]
        )
    )

    @property
    def GameSign(self) -> GameSignFields | None:
        return self.LegacyGameSign if self.LegacyGameSign.LegacyPresent else None

    @property
    def GameSign_Accounts(self) -> ConfigCollection[GameSignAccountGroup]:
        return self._game_sign_accounts


__all__ = ["GameSignAccountGroup", "ToolsConfig"]
