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


from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    Field,
    SerializationInfo,
    StringConstraints,
    field_serializer,
    field_validator,
)

from app.config import (
    ConfigCollection,
    ConfigGroup,
    ExportContext,
    UiVisibility,
    collection,
    encrypted,
    legacy,
    tz,
    ui,
)
from app.config.task_roles import TaskField
from app.config.types import (
    JsonDictString,
    UrlString,
)
from app.config.wire import reject_bool_as_int

from .base import DomainEntry
from .queue import Webhook
from .shared import local_timezone

QQGroupCommandWhitelist = Annotated[
    list[
        Annotated[
            str,
            StringConstraints(
                strip_whitespace=True, min_length=1, max_length=128, pattern=r"^\S+$"
            ),
        ]
    ],
    Field(max_length=100),
]

DESKTOP_SESSION_TARGET_LIMIT = 100

DesktopSessionTargetId = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        to_lower=True,
        pattern=r"^[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$",
    ),
]


class FluxdownRecord(BaseModel):
    """FluxDown 下载历史中的一条记录。"""

    url: str | None = Field(default=None, description="下载地址")
    destination: str | None = Field(default=None, description="落盘路径")
    size: int | None = Field(default=None, description="文件字节数")
    duration_ms: int | None = Field(default=None, description="下载耗时（毫秒）")
    segments: int | None = Field(default=None, description="分段数")
    proxy: str | None = Field(default=None, description="使用的代理")
    checksum: str | None = Field(default=None, description="校验信息")
    diagnostic: dict[str, object] | None = Field(
        default=None, description="统一下载诊断摘要（不包含凭据和原始压缩包）"
    )
    status: str | None = Field(
        default=None,
        description="状态：success、failed、checksum_fail、fluxdown_fallback",
    )
    error: str | None = Field(default=None, description="失败原因")
    timestamp: str | None = Field(default=None, description="发生时间")


class GlobalConfig(DomainEntry):
    "全局配置"

    class PluginHostFields(ConfigGroup):
        max_operations: int = Field(default=32, ge=1, description="插件命令并发上限")

    class DownloadFields(ConfigGroup):
        max_running: int = Field(default=4, ge=1, description="统一下载并发上限")
        cache_mb: int = Field(
            default=1024,
            ge=256,
            le=9999,
            description="下载缓存容量上限（MB），超限时仅回收零引用文件",
        )
        baseline_cache_mb: int = Field(
            default=2048,
            ge=256,
            le=16384,
            description="共享增量基线缓存容量上限（MB），支持 stable 基线保护",
        )
        attempts: int = Field(default=3, ge=1, description="网络失败最大尝试次数")
        retry_delay: float = Field(default=1, ge=0, description="下载重试退避初始秒数")
        prefetch_max_running: int = Field(
            default=2,
            ge=1,
            le=8,
            description="后台预下载最大并发槽位",
        )
        prefetch_rate_limit_enabled: bool = Field(
            default=True,
            description="是否启用后台预下载限速，避免游戏期间抢占带宽",
        )
        prefetch_rate_limit_kbps: int = Field(
            default=1024,
            ge=0,
            le=1048576,
            description="后台预下载限速（KB/s，默认 1024 即 1 MB/s，0 表示不限速）",
        )

    class UvFields(ConfigGroup):
        resolution_cache: Annotated[bool, ui(visibility=UiVisibility.HIDE)] = Field(
            default=True,
            description="缓存插件依赖解析结果，关闭后每次安装都会重新解析",
        )

    plugin: PluginHostFields = Field(
        default_factory=PluginHostFields, description="插件宿主"
    )
    download: DownloadFields = Field(
        default_factory=DownloadFields, description="下载管理"
    )
    uv: UvFields = Field(default_factory=UvFields, description="插件安装环境")

    class DataFields(ConfigGroup):
        IfShowNotice: bool = Field(
            default_factory=lambda: True, description="是否显示公告"
        )

        LastMaintenanceUpdated: Annotated[
            datetime, tz(local_timezone), ui(format="hms")
        ] = Field(
            default_factory=lambda: datetime.fromisoformat(
                "2000-01-01 00:00:00"
            ).replace(tzinfo=local_timezone()),
            description="上次维护信息检查时间",
        )

        LastNoticeUpdated: Annotated[datetime, tz(local_timezone), ui(format="hms")] = (
            Field(
                default_factory=lambda: datetime.fromisoformat(
                    "2000-01-01 00:00:00"
                ).replace(tzinfo=local_timezone()),
                description="上次公告更新时间",
            )
        )

        LastTelemetryActive: Annotated[
            datetime, tz(timezone.utc), ui(format="date")
        ] = Field(
            default_factory=lambda: datetime(2000, 1, 1, tzinfo=timezone.utc),
            description="上次记录遥测日活的 UTC 日期",
        )

        Maintenance: JsonDictString = Field(
            default_factory=lambda: '{"schema_version": 1, "games": {}}',
            description="维护信息内容",
        )

        MaintenanceETag: str = Field(
            default_factory=lambda: "", description="维护信息的版本标识符"
        )

        Notice: JsonDictString = Field(
            default_factory=lambda: "{ }", description="公告内容"
        )

        NoticeETag: str = Field(
            default_factory=lambda: "", description="公告的版本标识符"
        )

        ShareAppearanceUploads: Annotated[JsonDictString, TaskField.HOST] = Field(
            default_factory=lambda: "{}",
            description="AUTO-MAS 数据中心外观上传记录：{用户名: {外观 ID: {fileId, fileKey, displayName, updatedAt}}}",
        )

    Data: Annotated[DataFields, ui(visibility=UiVisibility.HIDE)] = Field(
        default_factory=DataFields
    )

    @classmethod
    def normalize_payload(cls, data: dict[str, Any]) -> dict[str, Any]:
        data = super().normalize_payload(data)
        # 旧私有区显式为空时标记为不可读。缺少整个分组才表示从未保存过。
        saved = data.get("WindowsCredentials", {})
        if saved is None or saved == []:
            data["WindowsCredentials"] = {"DesktopSession": None, "LocalRdp": None}
        return data

    class WindowsCredentialFields(ConfigGroup):
        # 整个通道为 None 表示旧存储损坏，桌面分身单个账户为 None 表示已验证免密。
        # 字符串已经由 Windows LOCAL=user 保护，不能再按普通可导出密码处理。
        DesktopSession: Annotated[
            dict[str, str | dict[str, Literal["credssp"]] | None] | None,
            legacy(group="WindowsCredentials", name="desktop-session"),
        ] = Field(
            default_factory=dict, repr=False, description="当前用户的桌面分身登录方式"
        )
        LocalRdp: Annotated[
            dict[str, str] | None,
            legacy(group="WindowsCredentials", name="local-rdp"),
        ] = Field(
            default_factory=dict, repr=False, description="本地通道的 Windows 登录密文"
        )

        @field_serializer("DesktopSession", "LocalRdp", when_used="json")
        def _persist_only(
            self, value: dict | None, info: SerializationInfo
        ) -> dict | None:
            return (
                value
                if ExportContext.from_dump(info.context).audience == "persist"
                else {}
            )

    WindowsCredentials: Annotated[
        WindowsCredentialFields, ui(visibility=UiVisibility.HIDE), TaskField.HOST
    ] = Field(default_factory=WindowsCredentialFields, repr=False)

    class DesktopSessionFields(ConfigGroup):
        SuppressStartupApps: bool = Field(
            default=False, description="新建桌面分身时临时抑制当前用户的部分自启应用"
        )
        Targets: Annotated[
            list[DesktopSessionTargetId], ui(visibility=UiVisibility.HIDE)
        ] = Field(
            default_factory=list,
            max_length=DESKTOP_SESSION_TARGET_LIMIT,
            description="尚待迁移的旧版桌面分身托管",
        )
        StartOnOpen: list[DesktopSessionTargetId] = Field(
            default_factory=list,
            max_length=DESKTOP_SESSION_TARGET_LIMIT,
            description="打开桌面分身并启动任务时一并派发的队列和托管，按派发顺序排列",
        )
        QueueSessionsMigrated: Annotated[bool, ui(visibility=UiVisibility.HIDE)] = (
            Field(default=False, description="存量队列项已记录原执行位置")
        )
        LegacyMigrated: Annotated[bool, ui(visibility=UiVisibility.HIDE)] = Field(
            default=False,
            description="是否已把托管旧的执行会话设置并入单独启动清单",
        )

        @field_validator("Targets", "StartOnOpen")
        @classmethod
        def _dedupe_targets(cls, value: list[str]) -> list[str]:
            return list(dict.fromkeys(value))

    DesktopSession: DesktopSessionFields = Field(
        default_factory=DesktopSessionFields, description="桌面分身"
    )

    class FunctionFields(ConfigGroup):
        AutoStartCountdown: Annotated[
            Literal[0, 5, 10, 15, 30, 60], BeforeValidator(reject_bool_as_int)
        ] = Field(default=0, description="队列自动启动前的倒计时秒数，0 表示关闭")

        HistoryRetentionTime: Annotated[
            Literal[7, 15, 30, 60, 90, 180, 365, 0], BeforeValidator(reject_bool_as_int)
        ] = Field(default_factory=lambda: 0, description="历史记录保留时间（天）")

        HistoryOrder: Literal["desc", "asc"] = Field(
            default_factory=lambda: "desc",
            description="历史记录页同一天内记录条目的顺序：desc 最新在前，asc 最早在前",
        )

        IfAgreeBilibili: bool = Field(
            default_factory=lambda: False, description="是否同意 Bilibili 协议"
        )

        IfAllowSleep: bool = Field(
            default_factory=lambda: False, description="是否允许睡眠"
        )

        IfBlockAd: bool = Field(
            default_factory=lambda: False, description="是否屏蔽模拟器广告"
        )

        IfEnableTelemetry: bool = Field(
            default_factory=lambda: True, description="是否启用匿名遥测"
        )

        IfSilence: bool = Field(
            default_factory=lambda: False, description="是否启用静默模式"
        )

    Function: FunctionFields = Field(default_factory=FunctionFields)

    class NotifyFields(ConfigGroup):
        AuthorizationCode: Annotated[str, encrypted(), TaskField.HOST] = Field(
            default_factory=lambda: "", description="邮箱授权码"
        )
        CMCCNewMsgApiKey: Annotated[str, encrypted(), TaskField.HOST] = Field(
            default_factory=lambda: "", description="中国移动新消息 Channel API Key"
        )
        FromAddress: Annotated[str, TaskField.HOST] = Field(
            default_factory=lambda: "", description="发件地址"
        )

        IfCMCCNewMsg: Annotated[bool, TaskField.HOST] = Field(
            default_factory=lambda: False, description="是否启用中国移动新消息通知"
        )

        IfKoishiSupport: Annotated[bool, TaskField.HOST] = Field(
            default_factory=lambda: False, description="是否发送Koishi通知"
        )

        IfOpenClawQQ: Annotated[bool, TaskField.HOST] = Field(
            default_factory=lambda: False,
            description="是否启用 QQ 官方机器人通知（凭据由扫码登录流程管理）",
        )

        IfPushPlyer: bool = Field(
            default_factory=lambda: False, description="是否推送系统通知"
        )

        IfSendMail: Annotated[bool, TaskField.HOST] = Field(
            default_factory=lambda: False, description="是否发送邮件"
        )

        IfSendSixStar: bool = Field(
            default_factory=lambda: False, description="是否发送六星通知"
        )

        IfSendStatistic: bool = Field(
            default_factory=lambda: False, description="是否发送统计信息"
        )

        IfServerChan: Annotated[bool, TaskField.HOST] = Field(
            default_factory=lambda: False, description="是否启用 Server 酱"
        )

        KoishiServerAddress: Annotated[UrlString, TaskField.HOST] = Field(
            default_factory=lambda: "ws://localhost:5140/AUTO_MAS",
            description="Koishi WebSocket 服务器地址",
        )

        KoishiToken: Annotated[str, TaskField.HOST] = Field(
            default_factory=lambda: "", description="Koishi Token"
        )

        OpenClawQQAppId: Annotated[
            str, ui(visibility=UiVisibility.HIDE), TaskField.HOST
        ] = Field(
            default_factory=lambda: "",
            description="QQ 官方机器人应用 ID（由扫码登录响应返回）",
        )

        OpenClawQQClientSecret: Annotated[
            Annotated[str, encrypted()],
            ui(visibility=UiVisibility.HIDE),
            TaskField.HOST,
        ] = Field(
            default_factory=lambda: "",
            description="QQ 官方机器人客户端密钥（由扫码登录响应返回）",
        )
        OpenClawQQTargetOpenId: Annotated[
            str, ui(visibility=UiVisibility.HIDE), TaskField.HOST
        ] = Field(
            default_factory=lambda: "",
            description="QQ 官方机器人目标用户 OpenID（由扫码登录响应返回）",
        )

        SMTPServerAddress: Annotated[str, TaskField.HOST] = Field(
            default_factory=lambda: "", description="SMTP 服务器地址"
        )

        OpenClawQQTargetType: Annotated[
            Literal["c2c", "group", "all"],
            ui(visibility=UiVisibility.HIDE),
            TaskField.HOST,
        ] = Field(default="c2c", description="QQ 官方机器人通知接收位置")
        OpenClawQQGroupOpenIds: Annotated[
            list[str],
            ui(visibility=UiVisibility.HIDE),
            legacy(
                group="Notify",
                name="OpenClawQQGroupOpenId",
                convert=lambda value: [value] if value else [],
            ),
            TaskField.HOST,
        ] = Field(default_factory=list, description="QQ 官方机器人自动发现的群 OpenID")
        OpenClawQQGroupCommandWhitelist: Annotated[
            QQGroupCommandWhitelist, ui(visibility=UiVisibility.HIDE), TaskField.HOST
        ] = Field(
            default_factory=list,
            description="QQ 群控制成员 OpenID 白名单，留空允许所有群成员",
        )
        OpenClawQQRejectedGroupOpenIds: Annotated[
            list[str], ui(visibility=UiVisibility.HIDE), TaskField.HOST
        ] = Field(
            default_factory=list, description="QQ 官方机器人已明确拒收的群 OpenID"
        )

        SendTaskResultTime: Literal["不推送", "任何时刻", "仅失败时"] = Field(
            default_factory=lambda: "不推送", description="任务结果推送时间"
        )

        ServerChanKey: Annotated[str, TaskField.HOST] = Field(
            default_factory=lambda: "", description="Server 酱密钥"
        )

        ToAddress: Annotated[str, TaskField.HOST] = Field(
            default_factory=lambda: "", description="收件地址"
        )

    Notify: NotifyFields = Field(default_factory=NotifyFields)

    class HistoryFields(ConfigGroup):
        VideoStorageLimitMiB: Annotated[
            int,
            Field(ge=1, le=1048576),
            legacy(group="Replay", name="VideoStorageLimitMiB"),
        ] = Field(
            default_factory=lambda: 1024,
            description="历史视频容量上限（MiB），仅回收已归档的历史视频。",
        )

    History: HistoryFields = Field(default_factory=HistoryFields)

    class StartFields(ConfigGroup):
        IfScheduledWakeUp: bool = Field(
            default_factory=lambda: False, description="是否在定时队列前五分钟唤醒电脑"
        )

        # 沿用旧字段名，保留已保存的自启后台运行偏好。
        IfMinimizeDirectly: bool = Field(
            default_factory=lambda: False,
            description="是否在开机自启或定时唤醒启动时静默进入托盘",
        )

        IfMuteOnStart: bool = Field(
            default_factory=lambda: False,
            description="是否在软件启动时将系统默认输出静音，任务结束后恢复原状态",
        )

        IfSelfStart: bool = Field(
            default_factory=lambda: False, description="是否自动启动"
        )

        SelfStartDelayMinutes: int = Field(
            default=0, ge=0, le=120, strict=True, description="登录后延迟自启的分钟数"
        )

    Start: StartFields = Field(default_factory=StartFields)

    class UIFields(ConfigGroup):
        IfHideCloseButton: bool = Field(
            default_factory=lambda: False, description="是否隐藏主窗口关闭按钮"
        )

        IfShowTray: bool = Field(
            default_factory=lambda: False, description="是否显示托盘图标"
        )

        IfToTray: bool = Field(
            default_factory=lambda: False, description="是否关闭到托盘"
        )

    UI: UIFields = Field(default_factory=UIFields)

    class UpdateFields(ConfigGroup):
        Channel: Literal["stable", "beta"] = Field(
            default_factory=lambda: "stable", description="更新频道"
        )

        Downloader: Literal["builtin", "fluxdown"] = Field(
            default_factory=lambda: "builtin",
            description="下载器: builtin 用内置 httpx, fluxdown 调 FluxDown CLI 多线程",
        )

        FluxdownPath: str = Field(
            default_factory=lambda: "",
            description="FluxDown CLI 所在目录（包含 portable 标记文件）；空则自动查找",
        )

        FluxdownSegments: Annotated[int, Field(ge=1, le=32)] = Field(
            default_factory=lambda: 8, description="FluxDown 多线程分段数 (1-32)"
        )

        FluxdownServerMode: bool = Field(
            default_factory=lambda: True,
            description="FluxDown 断点续传服务（server 模式）：常驻 agent+daemon，跨进程续传",
        )

        FluxdownTakeoverAll: bool = Field(
            default_factory=lambda: False,
            description="已接入脚本的 GitHub 更新使用 FluxDown 下载；关闭使用内置下载器，不控制专项更新接管",
        )

        GitHubMirror: Literal["Auto", "Off"] = Field(
            default_factory=lambda: "Auto",
            description="GitHub 加速镜像 **只影响 MFW 项目包从 GitHub Release 下载这一条路**（脚本的 `Update.Source` 选 GitHub 时）：国内直连 GitHub 常年 100 多 KB/s， 359MB 的全量包要四十分钟。`Auto` 依次试镜像、全部失败再回直连； `Off` 只直连。MAS 自身的更新与初始化 clone 走前端 mirrorService， 不读这一项；Mirror 酱是另一个源，也不受它影响。",
        )

        IfAutoUpdate: bool = Field(
            default_factory=lambda: False, description="是否自动更新"
        )

        LastUpdateHistory: Annotated[list[FluxdownRecord], TaskField.HOST] = Field(
            default_factory=list, description="最近的下载历史记录（最多保留 50 条）"
        )

        MirrorChyanCDK: Annotated[str, encrypted(), TaskField.HOST] = Field(
            default_factory=lambda: "", description="镜像站 CDK"
        )
        PauseUntil: Annotated[
            datetime | None, tz(local_timezone), ui(widget="date", format="date")
        ] = Field(
            default=None,
            description="暂停更新截止时间，截止日期当天恢复；空值表示未暂停",
        )

        ProxyAddress: Annotated[str, TaskField.HOST] = Field(
            default_factory=lambda: "", description="代理地址"
        )

        Source: Literal["GitHub", "MirrorChyan", "AutoSite", "CNB"] = Field(
            default_factory=lambda: "GitHub", description="更新源"
        )

    Update: UpdateFields = Field(default_factory=UpdateFields)

    class VoiceFields(ConfigGroup):
        Enabled: bool = Field(default_factory=lambda: False, description="是否启用语音")

        Type: Literal["simple", "noisy"] = Field(
            default_factory=lambda: "simple", description="语音类型"
        )

    Voice: VoiceFields = Field(default_factory=VoiceFields)
    Notify_CustomWebhooks: Annotated[ConfigCollection[Webhook], TaskField.HOST] = (
        collection(Webhook)
    )
    startup_notices: list = Field(default_factory=list, exclude=True)


__all__ = ["GlobalConfig"]
