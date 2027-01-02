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


"""仅供首次迁移 BAAH v1 JSON 时解析嵌套集合、日期和密文。"""

from __future__ import annotations

from pathlib import Path as NativePath
from typing import Annotated, Literal

from pydantic import Field

from app.config import (
    ConfigCollection,
    ConfigGroup,
    collection,
    encrypted,
)
from app.config.types import (
    STANDARD_BLOCKED_DIRS,
    path_policy,
)
from app.models.config.base import DomainEntry as _DomainEntry
from app.models.config.game_binding import (
    AccountGameBinding,
    GameBinding,
    GameBindingOwner,
)
from app.models.config.queue import Webhook
from app.models.config.shared import (
    AccountNameFields,
    AccountRunFields,
    none_as,
)


class DomainEntry(_DomainEntry, GameBindingOwner):
    """旧专项配置复用新游戏绑定，保留原有配置输入转换。"""


BAAHInstallPath = Annotated[
    NativePath | None,
    path_policy(kind="file", extensions=(".exe",), blocked_dirs=STANDARD_BLOCKED_DIRS),
]
"""保留目录切换中断时暂缺的主程序路径，供安装恢复定位原目录。"""


class BAAHUserConfig(DomainEntry):
    "BAAH 账号配置"

    game: AccountGameBinding = Field(
        default_factory=AccountGameBinding, description="游戏与设备"
    )

    class DataFields(AccountRunFields): ...

    Data: DataFields = Field(default_factory=DataFields)

    class InfoFields(AccountNameFields):
        ActivityLineType: Literal["JP", "Globle", "CN"] = Field(
            default="CN",
            description="仅用于 MAS 活动日历提醒的服务器，不参与 BAAH 扫荡或任务编排",
        )

        ConfigName: str = Field(
            default_factory=lambda: "",
            description="默认使用的 BAAH 配置文件名（BAAH_CONFIGS 目录下的文件名，不含 .json 后缀）",
        )

        IfQuickConfig: bool = Field(
            default_factory=lambda: True,
            description="兼容字段；BAAH 运行不消费此开关，运行期写入仅由配置托管开关决定",
        )

    Info: InfoFields = Field(default_factory=InfoFields)

    class NotifyFields(ConfigGroup):
        Enabled: bool = Field(default_factory=lambda: False, description="是否启用通知")

        IfSendMail: bool = Field(
            default_factory=lambda: False, description="是否发送邮件"
        )

        IfSendStatistic: bool = Field(
            default_factory=lambda: False, description="是否发送统计信息"
        )

        IfServerChan: bool = Field(
            default_factory=lambda: False, description="是否启用 Server 酱"
        )

        ServerChanKey: str = Field(
            default_factory=lambda: "", description="Server 酱密钥"
        )

        ToAddress: str = Field(default_factory=lambda: "", description="收件地址")

    Notify: NotifyFields = Field(default_factory=NotifyFields)
    Notify_CustomWebhooks: ConfigCollection[Webhook] = collection(Webhook)


class BAAHConfig(DomainEntry):
    game: GameBinding = Field(default_factory=GameBinding, description="游戏与设备")
    "BAAH 配置"

    class UpdateFields(ConfigGroup):
        TakeoverEnabled: bool = Field(
            default=False,
            description="运行前由 MAS 下载校验并安装 BAAH 官方更新包，普通下载失败后沿用当前安装",
        )
        Channel: Literal["stable", "beta"] = Field(
            default="stable", description="BAAH 更新通道"
        )
        MirrorChyanCDK: Annotated[str, encrypted()] = Field(
            default="",
            description="BAAH Mirror 酱 CDK，留空使用全局 CDK，无 CDK 使用 GitHub",
        )

    Update: UpdateFields = Field(default_factory=UpdateFields)

    class InfoFields(ConfigGroup):
        Name: str = Field(
            default_factory=lambda: "新 BAAH 托管", description="托管名称"
        )

    Info: InfoFields = Field(default_factory=InfoFields)

    class RunFields(ConfigGroup):
        HardTimeLimit: Annotated[int, Field(ge=1, le=9999), none_as(1)] = Field(
            default_factory=lambda: 120,
            description="单账号运行总时限（分钟），包含等待和全部重试",
        )

        RunTimeLimit: Annotated[int, Field(ge=1, le=9999), none_as(1)] = Field(
            default_factory=lambda: 60,
            description="运行时间限制（分钟）",
        )

        RunTimesLimit: Annotated[int, Field(ge=1, le=9999), none_as(1)] = Field(
            default_factory=lambda: 2, description="运行次数限制"
        )

    Run: RunFields = Field(default_factory=RunFields)

    class ScriptFields(ConfigGroup):
        BAAHPath: BAAHInstallPath = Field(
            default_factory=lambda: None,
            description="BAAH 主程序路径；程序目录、配置目录与日志目录都从它派生",
        )

        IfManageConfig: bool = Field(
            default_factory=lambda: True,
            description="是否由本软件托管运行所需的关键配置项",
        )

        PushLogEnabled: bool = Field(
            default_factory=lambda: True,
            description="是否在任务报告中展示 BAAH 的任务节点详情",
        )

    Script: ScriptFields = Field(default_factory=ScriptFields)
    UserData: ConfigCollection[BAAHUserConfig] = collection(BAAHUserConfig)
