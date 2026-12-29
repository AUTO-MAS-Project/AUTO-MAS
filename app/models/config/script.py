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

import json
import re
import shutil
from _strptime import TimeRE
from contextlib import suppress
from copy import deepcopy
from functools import partial
from pathlib import Path as NativePath
from typing import Annotated, Any, ClassVar, Literal, Self, cast
from uuid import UUID

from pydantic import Field, PrivateAttr

from app.config import (
    CollectionChangeEvent,
    CollectionOrderItem,
    ConfigCollection,
    ConfigGroup,
    UiVisibility,
    collection,
    config_manager,
    encrypted,
    legacy,
    ref,
    ui,
    virtual_field,
)
from app.config.types import (
    STANDARD_BLOCKED_DIRS,
    CliArgumentListString,
    CliArgumentString,
    FilePath,
    FolderPath,
    JsonDictString,
    JsonListString,
    path_policy,
)
from app.utils import constants as _utils_constants
from app.utils import get_logger
from app.utils.common.io import force_rmtree, read_dict_file
from app.utils.common.update_files import remove_tree

from .base import DomainEntry as _DomainEntry
from .game_binding import AccountGameBinding, GameBinding, GameBindingOwner
from .plan import (
    MaaEndPlanConfig,
    OkNtePlanConfig,
    UniversalPlanConfig,
)
from .plugin_script import ScriptEntry, UserEntry
from .queue import Webhook
from .shared import (
    AccountCredentialFields,
    AccountNameFields,
    AccountRunFields,
    AccountRunStatusFields,
    AccountScriptHookFields,
    _migrate_oknte_launch_mode_default,
    _normalize_maaend_sanity_task_type,
    _tag_last_status,
    _tag_notes,
    _tag_proxy,
    _tag_remained_days,
    migrate_maaend_sanity_tasks,
    none_as,
    normalize_maaend_plan_key,
)


class DomainEntry(_DomainEntry, GameBindingOwner):
    """旧专项配置复用新游戏绑定，保留原有配置输入转换。"""


MaaEndInstallPath = Annotated[
    NativePath | None, path_policy(kind="folder", blocked_dirs=STANDARD_BLOCKED_DIRS)
]
"""保留更新中断时暂缺的安装路径，供恢复入口定位相邻的原安装备份。"""


BAAHInstallPath = Annotated[
    NativePath | None,
    path_policy(kind="file", extensions=(".exe",), blocked_dirs=STANDARD_BLOCKED_DIRS),
]
"""保留目录切换中断时暂缺的主程序路径，供安装恢复定位原目录。"""


class MaaEndUserConfig(DomainEntry):
    "MaaEnd账号配置"

    game: AccountGameBinding = Field(
        default_factory=AccountGameBinding, description="游戏与设备"
    )

    related_config: ClassVar = {}

    class DataFields(AccountRunFields, AccountRunStatusFields):
        PeriodTaskRecords: JsonDictString = Field(
            default_factory=lambda: "{ }",
            description="MaaEnd 每日任务完成记录，结构为 daily -> task name -> 日期",
        )

    Data: DataFields = Field(default_factory=DataFields)

    class InfoFields(
        AccountNameFields, AccountCredentialFields, AccountScriptHookFields
    ):
        Base: Annotated[
            Literal["shared", "independent", "native"],
            legacy(
                group="Info",
                name="Mode",
                convert=_utils_constants.normalize_base_source,
            ),
        ] = Field(
            default_factory=lambda: "shared",
            description="base 来源（shared=共享/independent=独立/native=原生）",
        )

        Id: Annotated[str, encrypted()] = Field(
            default_factory=lambda: "", description="账号ID"
        )

        IfQuickConfig: bool = Field(
            default_factory=lambda: True, description="是否启用覆写常规配置"
        )

        Password: Annotated[str, encrypted()] = Field(
            default_factory=lambda: "", description="密码"
        )

        Resource: str = Field(
            default_factory=lambda: "官服",
            description="MaaEnd 启动服务器选项原值，官服为旧配置兼容值",
        )

        SanityStrategy: Literal["MAS", "Native", "Inventory"] = Field(
            default="Inventory",
            description="协议空间策略：库存保持、指定任务或原生配置",
        )

        SanityMode: Annotated[
            UUID | str,
            ref(
                "PlanConfig",
                default="Fixed",
                allow_values=("Fixed",),
                entry_types=(MaaEndPlanConfig,),
                display_field="Info.Name",
            ),
        ] = Field(default_factory=lambda: "Fixed", description="理智任务配置模式")

        AutoEssenceMode: Annotated[
            UUID | str,
            ref(
                "PlanConfig",
                default="Fixed",
                allow_values=("Fixed", "Native"),
                entry_types=(MaaEndPlanConfig,),
                display_field="Info.Name",
            ),
        ] = Field(default_factory=lambda: "Fixed", description="基质刷取配置模式")

    Info: InfoFields = Field(default_factory=InfoFields)

    class NotifyFields(ConfigGroup):
        Enabled: bool = Field(default_factory=lambda: False, description="是否启用通知")

        IfSendMail: bool = Field(
            default_factory=lambda: False, description="是否发送邮件"
        )

        IfSendInventory: bool = Field(
            default=False, description="是否推送本轮养成材料状态"
        )

        IfSendStatistic: bool = Field(
            default_factory=lambda: False, description="是否发送统计信息"
        )

        IfServerChan: bool = Field(
            default_factory=lambda: False, description="是否启用 Server 酱"
        )

        PushLogMode: Literal["关闭", "逐条", "汇总"] = Field(
            default_factory=lambda: "汇总",
            description="任务报告节点详情的推送模式（log_box 采集的关键节点）： 关闭 = 不采集；逐条 = 采集并逐条带回时间戳；汇总 = 采集并按状态聚合",
        )

        ServerChanKey: str = Field(
            default_factory=lambda: "", description="Server 酱密钥"
        )

        ToAddress: str = Field(default_factory=lambda: "", description="收件地址")

    Notify: NotifyFields = Field(default_factory=NotifyFields)

    class TaskFields(ConfigGroup):
        SupplyPlanLimits: JsonDictString = Field(
            default_factory=lambda: json.dumps(
                _utils_constants.MAAEND_INVENTORY_TARGET_DEFAULTS
            ),
            description="上游库存目标输入值，原字段名与字符串值透传",
        )
        ProtocolSpaceObtainModeClaim: str = Field(
            default="ObtainScaling2", description="库存任务领取方式，由 MaaEnd 声明"
        )

        AutoCollectCommonRoutes: Any = Field(
            description="自动采集通用资源路线", default_factory=lambda: None
        )

        AutoCollectMode: Literal["Distributed", "Concentrated"] = Field(
            description="自动采集路线安排：分散或集中",
            default_factory=lambda: "Distributed",
        )

        AutoCollectRoutes: Any = Field(
            description="自动采集区域资源路线", default_factory=lambda: None
        )

        AutoEssenceMenu: Literal["Random", "Location", "Target"] = Field(
            description="基质刷取模式", default_factory=lambda: "Location"
        )

        AutoEssenceSpecifiedLocation: str = Field(
            description="基质刷取指定地点", default_factory=lambda: ""
        )

        AutoEssenceTargetWeapons: list[str] = Field(
            description="基质目标武器 ID 列表", default_factory=lambda: []
        )

        CrisisDrills: str = Field(
            description="危境预演任务，由 MaaEnd 声明",
            default="AdvancedProgression1",
            min_length=1,
        )

        DailyOnceTasks: JsonListString = Field(
            description="每日正常完成一次后当天跳过的 MaaEnd 任务名列表（JSON 字符串）",
            default_factory=lambda: "[ ]",
        )

        IfAutoCollect: bool = Field(
            description="自动采集", default_factory=lambda: True
        )

        IfAutoEcoFarm: bool = Field(
            description="生态农场", default_factory=lambda: True
        )

        IfAutoSell: bool = Field(
            description="售卖弹性物资", default_factory=lambda: True
        )

        IfAutoStockStaple: bool = Field(
            description="购买稳定物资", default_factory=lambda: True
        )

        IfAutoStockpile: bool = Field(
            description="自动囤货", default_factory=lambda: True
        )

        IfAutoUseSpMedication: bool = Field(
            description="应急理智加强剂", default_factory=lambda: True
        )

        IfCreditShoppingN2: bool = Field(
            description="信用点购物", default_factory=lambda: True
        )

        IfDailyRewards: bool = Field(
            description="日常奖励领取", default_factory=lambda: True
        )

        IfDeliveryJobs: bool = Field(
            description="转交委托", default_factory=lambda: True
        )

        IfDijiangRewards: bool = Field(
            description="基建任务", default_factory=lambda: True
        )

        IfEnvironmentMonitoring: bool = Field(
            description="环境监测", default_factory=lambda: True
        )

        IfPullCountCalculator: bool = Field(
            description="抽数计算", default_factory=lambda: False
        )

        IfResourceRecycleStation: bool = Field(
            description="资源回收站", default_factory=lambda: True
        )

        IfProtocolSpace: Annotated[bool, legacy(group="Task", name="IfSanity")] = Field(
            default=True, description="协议空间（库存保持）"
        )

        IfAutoEssence: bool = Field(default=False, description="基质刷取")

        IfSeizeDeliveryJobs: bool = Field(
            description="抢委托送货", default_factory=lambda: True
        )

        IfSellProduct: bool = Field(
            description="售卖产品", default_factory=lambda: True
        )

        IfTrialOfSwordmancy: bool = Field(
            description="选剑演武", default_factory=lambda: True
        )

        IfVisitFriends: bool = Field(
            description="拜访好友", default_factory=lambda: True
        )

        OperatorProgression: Literal[
            "OperatorEXP", "Promotions", "T-Creds", "SkillUp"
        ] = Field(description="干员养成任务", default_factory=lambda: "OperatorEXP")

        RewardsSetOption: Literal["RewardsSetA", "RewardsSetB"] = Field(
            description="奖励组选项", default_factory=lambda: "RewardsSetA"
        )

        SanityTaskType: Literal[
            "OperatorProgression", "WeaponProgression", "CrisisDrills", "Essence"
        ] = Field(
            description="理智任务类型", default_factory=lambda: "OperatorProgression"
        )

        SeizeDeliveryJobsCommissionSource: Literal[
            "Unlimited", "WulingCity", "TestArea"
        ] = Field(
            description="抢委托送货委托接收点", default_factory=lambda: "Unlimited"
        )

        SeizeDeliveryJobsReward: Annotated[float, Field(ge=0, le=9999)] = Field(
            description="抢委托送货最低接取价格（万）",
            default_factory=lambda: 15.9,
        )

        WeaponProgression: Literal["WeaponEXP", "WeaponTune"] = Field(
            description="武器养成任务", default_factory=lambda: "WeaponEXP"
        )

    Task: TaskFields = Field(default_factory=TaskFields)
    Notify_CustomWebhooks: ConfigCollection[Webhook] = collection(Webhook)
    _maaend_essence_location_labels: dict = PrivateAttr(default_factory=dict)
    _maaend_crisis_drills_labels: dict[str, str] = PrivateAttr(default_factory=dict)

    def cache_maaend_resource(self, resource: dict[str, Any]) -> None:
        """缓存 MaaEnd 动态资源的展示文本。"""
        self._maaend_essence_location_labels = {
            str(item["value"]): str(item["label"])
            for item in resource.get("essenceLocations", [])
            if isinstance(item, dict) and item.get("value") is not None
        }
        self._maaend_crisis_drills_labels = {
            str(item["value"]): str(item["label"])
            for item in resource.get("crisisDrills", [])
        }

    def _get_maaend_location_label(self, value: str) -> str:
        if not value:
            return ""
        return self._maaend_essence_location_labels.get(value, value)

    def get_effective_sanity_task_key(self) -> tuple[dict[str, Any], str]:
        """获取当前生效的完整 MaaEnd key。"""
        mode = self.Info.SanityMode
        if mode == "Fixed":
            return (
                normalize_maaend_plan_key(
                    {
                        field: getattr(self.Task, field)
                        for field in _utils_constants.MAAEND_SANITY_TASK_FIELDS
                    }
                ),
                "Fixed",
            )
        try:
            plan = self.related_config["PlanConfig"][mode]
        except (KeyError, ValueError) as e:
            raise ValueError("引用的理智任务计划表不存在") from e
        return (plan.get_current_key(), str(mode))

    def get_effective_essence_task_key(self) -> dict[str, Any] | None:
        """读取独立基质配置，计划表当天为协议空间时不执行基质。"""
        mode = self.Info.AutoEssenceMode
        if mode == "Native":
            return None
        if mode == "Fixed":
            return normalize_maaend_plan_key(
                {
                    "SanityTaskType": "Essence",
                    "AutoEssenceMenu": self.Task.AutoEssenceMenu,
                    "AutoEssenceSpecifiedLocation": self.Task.AutoEssenceSpecifiedLocation,
                    "AutoEssenceTargetWeapons": self.Task.AutoEssenceTargetWeapons,
                }
            )
        try:
            plan = self.related_config["PlanConfig"][mode]
        except (KeyError, ValueError) as error:
            raise ValueError("引用的基质刷取计划表不存在") from error
        key = plan.get_current_key()
        return key if key["SanityTaskType"] == "Essence" else None

    def getTags(self) -> str:
        """生成账号标签列表，返回JSON字符串格式的TagItem列表"""
        tags = []
        tags.append(
            {
                "text": f"上次：{_tag_last_status(self.Data.LastProxyStatus)}",
                "color": "red" if self.Data.LastProxyStatus == "失败" else "green",
            }
        )
        tags.append(_tag_proxy(self))
        tags.append(_tag_remained_days(self))
        if not self.Info.IfQuickConfig:
            tags.append(_tag_notes(self))
            return json.dumps(tags, ensure_ascii=False)

        if self.Task.IfProtocolSpace and self.Info.SanityStrategy in (
            "Native",
            "Inventory",
        ):
            label = (
                "库存目标"
                if self.Info.SanityStrategy == "Inventory"
                else "MaaEnd 原生策略"
            )
            tags.append({"text": f"协议空间：{label}", "color": "blue"})
        elif self.Task.IfProtocolSpace:
            task_key, _ = self.get_effective_sanity_task_key()
            sanity_task_type = task_key["SanityTaskType"]
            if sanity_task_type != "Essence":
                tags.append(
                    {
                        "text": f"协议空间：{_utils_constants.MAAEND_SANITY_TASK_LABELS[sanity_task_type]}",
                        "color": "blue",
                    }
                )
                detail_key = task_key[sanity_task_type]
                detail_label = self._maaend_crisis_drills_labels.get(
                    detail_key,
                    _utils_constants.MAAEND_SANITY_TASK_DETAIL_LABELS.get(
                        detail_key, detail_key
                    ),
                )
                tags.append({"text": f"详细任务：{detail_label}", "color": "blue"})
                if detail_key in _utils_constants.MAAEND_STAGE_WITH_AB:
                    label = (
                        "奖励组 A"
                        if task_key["RewardsSetOption"] == "RewardsSetA"
                        else "奖励组 B"
                    )
                    tags.append({"text": f"奖励组：{label}", "color": "blue"})
        if self.Task.IfAutoEssence:
            tags.append({"text": "基质刷取", "color": "blue"})
        tags.append(_tag_notes(self))
        return json.dumps(tags, ensure_ascii=False)

    @classmethod
    def normalize_payload(cls, data):
        data = migrate_maaend_sanity_tasks(deepcopy(data))
        info_data = data.get("Info")
        if isinstance(info_data, dict):
            legacy_base = str(info_data.get("Mode") or "")
            # 旧 Mode 同时决定来源和覆写常规配置开关；已给出的新来源始终优先。
            if "Base" not in info_data and legacy_base == "自定义":
                info_data["Base"] = "independent"
                info_data["IfQuickConfig"] = False
            elif (
                "Base" not in info_data
                and legacy_base in ("简洁", "详细")
                and "SanityMode" not in info_data
            ):
                info_data["Base"] = "shared"
                info_data.pop("IfQuickConfig", None)
        task_data = data.get("Task")
        if isinstance(task_data, dict):
            _normalize_maaend_sanity_task_type(task_data)
        return data

    @virtual_field("Info.Tag")
    def compute_Info_Tag(self):
        try:
            return self.getTags()
        except Exception as exc:
            return str(exc)


class MaaEndConfig(DomainEntry):
    game: GameBinding = Field(default_factory=GameBinding, description="游戏与设备")
    "MaaEnd配置"

    related_config: ClassVar = {}

    class GameFields(ConfigGroup):
        LaunchMode: Literal["Client", "Launcher", "MAS", "MaaEnd"] = Field(
            default="Launcher", description="游戏启动方式，Client 为历史迁移值"
        )

        Arguments: CliArgumentString = Field(
            default_factory=lambda: "", description="终末地游戏启动参数"
        )

        CloseOnFinish: bool = Field(
            default_factory=lambda: True, description="结束后是否关闭游戏"
        )

        ControllerType: str = Field(
            default_factory=lambda: "", description="控制器类型"
        )

        IfAutoUpdate: bool = Field(
            default_factory=lambda: False,
            description="是否在任务启动前检查并自动更新终末地 PC 客户端",
        )

        LauncherPath: FilePath = Field(
            default_factory=lambda: None,
            description="鹰角官方启动器路径（Launcher.exe 或 Games.exe）",
        )

        Path: FilePath = Field(
            default_factory=lambda: None, description="终末地游戏路径"
        )

        RestoreDisplayType: Literal["Window", "Fullscreen"] = Field(
            default_factory=lambda: "Window",
            description="关闭游戏时恢复的显示模式，与具体分辨率独立配置",
        )

        RestoreResolution: Literal[
            "Off", "Original", "1920x1080", "2560x1440", "3840x2160", "Custom"
        ] = Field(
            default_factory=lambda: "Off",
            description="关闭游戏时恢复分辨率；Original 复用启动前读取的注册表值",
        )

        RestoreResolutionHeight: Annotated[int, Field(ge=1, le=16384)] = Field(
            default_factory=lambda: 1080,
            description="自定义恢复分辨率高度",
        )

        RestoreResolutionWidth: Annotated[int, Field(ge=1, le=16384)] = Field(
            default_factory=lambda: 1920,
            description="自定义恢复分辨率宽度",
        )

        RestoreAutoHDR: Literal["Unchanged", "Disable", "Enable"] = Field(
            default_factory=lambda: "Unchanged",
            description="关闭游戏时的自动 HDR 设置",
        )

        AutoHDR: Literal["Unchanged", "Disable", "Enable"] = Field(
            default_factory=lambda: "Unchanged",
            description="MaaEnd 启动时的自动 HDR 设置",
        )

        SetResolution: bool = Field(
            default_factory=lambda: False,
            description="是否在启动游戏时执行 MaaEnd 分辨率设置预任务",
        )

        UpdateTimeLimit: Annotated[int, Field(ge=1, le=9999)] = Field(
            default_factory=lambda: 240,
            description="游戏客户端更新时长限制（分钟）",
        )

        WaitTime: Annotated[int, Field(ge=60, le=9999), none_as(60)] = Field(
            default_factory=lambda: 60, description="等待时间（秒）"
        )

    Game: GameFields = Field(default_factory=GameFields)

    class InfoFields(ConfigGroup):
        Name: str = Field(
            default_factory=lambda: "新 MaaEnd 托管", description="MaaEnd 托管名称"
        )

        # 目录切换中断时路径可能暂时不存在，必须保留以便运行前恢复原安装。
        Path: MaaEndInstallPath = Field(
            default_factory=lambda: None, description="MaaEnd 路径"
        )

    Info: InfoFields = Field(default_factory=InfoFields)

    class RunFields(ConfigGroup):
        AccountSwitchMethod: Literal["MAS", "MAAEND"] = Field(
            default_factory=lambda: "MAAEND",
            description="账号切换方式（默认使用 MAAEND，MAS 为兼容入口）",
        )

        HardTimeLimit: Annotated[int, Field(ge=1, le=9999), none_as(1)] = Field(
            default_factory=lambda: 120,
            description="单账号运行总时限（分钟），包含等待和全部重试",
        )

        IfSaveLogBundle: bool = Field(
            default_factory=lambda: False,
            description="任务失败时是否按 MaaEnd 的导出规则打包运行日志",
        )

        LogBundlePath: FolderPath = Field(
            default_factory=lambda: None,
            description="任务失败时保存日志包的目录，留空使用 MAS 目录下的 debug/maaend",
        )

        ProxyTimesLimit: Annotated[int, Field(ge=0, le=9999), none_as(0)] = Field(
            default_factory=lambda: 0, description="每日代理次数限制"
        )

        RunTimeLimit: Annotated[int, Field(ge=1, le=9999), none_as(1)] = Field(
            default_factory=lambda: 10, description="运行超时阈值"
        )

        RunTimesLimit: Annotated[int, Field(ge=1, le=9999), none_as(1)] = Field(
            default_factory=lambda: 3, description="运行次数限制"
        )

        TaskTransitionMethod: Literal["NoAction", "ExitGame"] = Field(
            default_factory=lambda: "NoAction", description="任务切换方式"
        )

    Run: RunFields = Field(default_factory=RunFields)
    UserData: ConfigCollection[MaaEndUserConfig] = collection(MaaEndUserConfig)

    class UpdateFields(ConfigGroup):
        TakeoverEnabled: bool = Field(
            default_factory=lambda: False,
            description="运行前由 MAS 下载、校验并安装 MaaEnd 官方完整包；不暂停 MXU 自身的更新检查",
        )
        PackageMode: Literal["full", "incremental"] = Field(
            default="full",
            description="全量或优先增量；增量有风险，无可信缓存、匹配增量包或校验失败时回退全量",
        )
        Channel: Literal["stable", "beta"] = Field(
            default_factory=lambda: "stable", description="MaaEnd 更新通道"
        )
        MirrorChyanCDK: Annotated[str, encrypted()] = Field(
            default_factory=lambda: "",
            description="MaaEnd Mirror 酱 CDK，留空使用全局 CDK，无 CDK 使用 GitHub",
        )

    Update: UpdateFields = Field(default_factory=UpdateFields)

    @classmethod
    def normalize_payload(cls, data):
        data = deepcopy(data)
        data = deepcopy(data)
        game_data = data.get("Game") if isinstance(data, dict) else None
        migrated = (
            isinstance(game_data, dict)
            and game_data.get("RestoreResolution") == "Fullscreen"
        )
        if migrated and isinstance(game_data, dict):
            game_data["RestoreDisplayType"] = "Fullscreen"
            game_data["RestoreResolution"] = "1920x1080"
        return data


class GeneralUserConfig(DomainEntry):
    "通用脚本账号配置"

    def _game_visibility(self) -> UiVisibility:
        script = self.parent.parent if self.parent is not None else None
        return (
            UiVisibility.SHOW
            if isinstance(script, GeneralConfig)
            and (script.Game.Enabled or script.Game.CloseOnFinish)
            else UiVisibility.HIDE
        )

    game: Annotated[
        AccountGameBinding, ui(visibility=lambda entry: entry._game_visibility())
    ] = Field(default_factory=AccountGameBinding, description="游戏与设备")

    class DataFields(AccountRunFields): ...

    Data: DataFields = Field(default_factory=DataFields)

    class InfoFields(AccountNameFields, AccountScriptHookFields):
        PlanMode: Annotated[
            UUID | Literal["Fixed"],
            ref(
                "PlanConfig",
                default="Fixed",
                allow_values=("Fixed",),
                entry_types=(UniversalPlanConfig,),
            ),
        ] = Field(default="Fixed", description="固定配置或通用脚本计划表")

        Base: Annotated[
            Literal["shared", "independent", "native"],
            legacy(
                group="Info",
                name="Mode",
                convert=_utils_constants.normalize_base_source,
            ),
        ] = Field(
            default_factory=lambda: "independent",
            description="配置来源：independent 使用当前账号配置；兼容值 shared 当前仍使用该账号配置；native 使用外部脚本现有配置",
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

    def getTags(self) -> str:
        """生成通用账号标签列表"""
        tags = []
        tags.append(_tag_proxy(self, "任务"))
        tags.append(_tag_remained_days(self))
        tags.append(_tag_notes(self))
        return json.dumps(tags, ensure_ascii=False)

    @virtual_field("Info.Tag")
    def compute_Info_Tag(self):
        try:
            return self.getTags()
        except Exception as exc:
            return str(exc)


class OkNteUserConfig(DomainEntry):
    "OK-NTE 账号配置（ok-script 线）"

    game: AccountGameBinding = Field(
        default_factory=AccountGameBinding, description="游戏与设备"
    )

    OKNTE_TASK_BOOK: ClassVar = {
        1: "启动游戏",
        2: "日常任务",
        3: "自动钓鱼",
        4: "异象界域",
        5: "异象追猎",
        6: "音游",
        7: "店长特供",
        8: "粉爪大劫案",
        9: "呗果智能体",
        10: "自动小旋风",
        11: "九百九十九夜",
        12: "自动战斗检测诊断",
        13: "诊断",
        14: "日常领取",
        15: "羁遇赠礼",
        16: "一咖舍",
        17: "喷泉签到",
        18: "异象家具",
        19: "影院约会",
    }

    class DataFields(AccountRunFields, AccountRunStatusFields):
        LastTaskIndex: Annotated[int, Field(ge=0, le=9999)] = Field(
            description="上次运行的 ok-nte 任务序号（-t N）",
            default_factory=lambda: 0,
        )

    Data: DataFields = Field(default_factory=DataFields)

    class InfoFields(
        AccountNameFields, AccountCredentialFields, AccountScriptHookFields
    ):
        PlanMode: Annotated[
            UUID | Literal["Fixed"],
            ref(
                "PlanConfig",
                default="Fixed",
                allow_values=("Fixed",),
                entry_types=(OkNtePlanConfig,),
            ),
        ] = Field(default="Fixed", description="固定配置或 OkNte 计划表")

        Base: Annotated[
            Literal["shared", "independent", "native"],
            legacy(
                group="Info",
                name="Mode",
                convert=_utils_constants.normalize_base_source,
            ),
        ] = Field(
            description="base 来源（shared=共享、independent=独立、native=脚本原生配置）",
            default_factory=lambda: "shared",
        )

        Id: Annotated[str, encrypted()] = Field(
            description="账号", default_factory=lambda: ""
        )

        IfQuickConfig: bool = Field(
            description="是否启用覆写常规配置（与配置来源独立）",
            default_factory=lambda: True,
        )

        Password: Annotated[str, encrypted()] = Field(
            description="密码", default_factory=lambda: ""
        )

        Resource: Literal["官服"] = Field(
            default_factory=lambda: "官服", description="游戏服务器"
        )

    Info: InfoFields = Field(default_factory=InfoFields)

    class NotifyFields(ConfigGroup):
        Enabled: bool = Field(description="是否启用通知", default_factory=lambda: False)

        IfSendMail: bool = Field(
            description="是否发送邮件通知", default_factory=lambda: False
        )

        IfSendStatistic: bool = Field(
            description="是否发送统计信息", default_factory=lambda: False
        )

        IfServerChan: bool = Field(
            description="是否使用Server酱推送", default_factory=lambda: False
        )

        PushLogMode: Annotated[
            Literal["关闭", "逐条", "汇总"],
            legacy(
                group="Notify",
                name="PushLogEnabled",
                convert=lambda value: "关闭" if value is False else "汇总",
            ),
        ] = Field(
            default_factory=lambda: "汇总",
            description="任务报告节点详情的推送模式（log_box 采集的关键节点）： 关闭 = 不采集；逐条 = 采集并逐条带回时间戳；汇总 = 采集并按状态聚合",
        )

        ServerChanKey: str = Field(
            description="ServerChanKey", default_factory=lambda: ""
        )

        ToAddress: str = Field(description="邮件接收地址", default_factory=lambda: "")

    Notify: NotifyFields = Field(default_factory=NotifyFields)

    class TaskFields(ConfigGroup):
        ExitOnFinish: bool = Field(
            description="任务结束后退出（-e）", default_factory=lambda: True
        )

        TaskIndex: Annotated[int, Field(ge=1, le=19), none_as(1)] = Field(
            default_factory=lambda: 2,
            description="ok-nte.exe -t N -e；新版上游 DailyRoutineTask 是 -t 2",
        )

    Task: TaskFields = Field(default_factory=TaskFields)
    Notify_CustomWebhooks: ConfigCollection[Webhook] = collection(Webhook)

    def getTags(self) -> str:
        tags = []
        last_status = self.Data.LastProxyStatus
        tags.append(
            {
                "text": f"上次：{_tag_last_status(last_status)}",
                "color": "red" if last_status == "失败" else "green",
            }
        )
        last_task_index = int(self.Data.LastTaskIndex or 0)
        task_label = self.OKNTE_TASK_BOOK.get(last_task_index, "未知")
        tags.append({"text": f"任务：{task_label}", "color": "orange"})
        tags.append(_tag_remained_days(self))
        tags.append(_tag_notes(self))
        return json.dumps(tags, ensure_ascii=False)

    @virtual_field("Info.Tag")
    def compute_Info_Tag(self):
        try:
            return self.getTags()
        except Exception as exc:
            return str(exc)


def _compile_strptime_format(value: str) -> str:
    """用上游脚本同一个 strptime 编译器试一遍格式。

    格式写错（不认识的指令、重复命名的捕获组）要等到运行期准备阶段才炸，
    那一炸还会把收尾一起带断，所以在写进配置时就挡住。
    """

    try:
        TimeRE().compile(value)
    except KeyError as exc:
        raise ValueError(f"日志格式含不认识的指令 {exc}: {value}") from exc
    except re.error as exc:
        raise ValueError(f"日志格式无法编译（{exc}）: {value}") from exc
    return value


def reject_invalid_log_formats(data: dict[str, Any]) -> str | None:
    """保存前检查一次日志格式；返回给用户看的原因，没问题就是 None。

    接口侧的配置更新是宽松投影（``ConfigInput``），不跑字段校验，所以要在入口
    单独调一次；模型本身也挂了同一个校验，加载旧配置时同样会被挡住。
    """

    script = data.get("Script")
    if not isinstance(script, dict):
        return None
    for field, label in (
        ("LogPathFormat", "日志路径格式"),
        ("LogTimeFormat", "日志时间格式"),
    ):
        value = script.get(field)
        if isinstance(value, str) and value:
            try:
                _compile_strptime_format(value)
            except ValueError as exc:
                return f"{label}不可用：{exc}"
    return None


class GeneralConfig(DomainEntry):
    game: Annotated[
        GameBinding, ui(visibility=lambda entry: entry._game_visibility())
    ] = Field(default_factory=GameBinding, description="游戏与设备")
    "通用配置"

    related_config: ClassVar = {}

    def _game_visibility(self) -> UiVisibility:
        return (
            UiVisibility.SHOW
            if self.Game.Enabled or self.Game.CloseOnFinish
            else UiVisibility.HIDE
        )

    async def update(self, other: Self, *, check_visibility: bool = True) -> None:
        async with config_manager.transaction():
            if "Game" in other.model_fields_set:
                settings = type(self).model_validate(
                    {"Game": other.Game.model_dump(exclude_unset=True)}
                )
                await super().update(settings, check_visibility=check_visibility)
            await super().update(other, check_visibility=check_visibility)

    class GameFields(ConfigGroup):
        Arguments: CliArgumentString = Field(
            default_factory=lambda: "", description="游戏启动参数"
        )

        CloseOnFinish: bool = Field(
            default_factory=lambda: False, description="任务结束后是否关闭游戏"
        )

        Enabled: bool = Field(default_factory=lambda: False, description="是否启用游戏")

        IfForceClose: bool = Field(
            default_factory=lambda: False, description="是否强制关闭"
        )

        Path: FilePath = Field(default_factory=lambda: None, description="游戏路径")

        ProcessName: str = Field(default_factory=lambda: "", description="游戏进程名称")

        Type: Literal["Emulator", "Client", "URL"] = Field(
            default_factory=lambda: "Emulator", description="游戏类型"
        )

        URL: str = Field(default_factory=lambda: "", description="自定义协议URL")

        WaitTime: Annotated[int, Field(ge=0, le=9999), none_as(0)] = Field(
            default_factory=lambda: 0, description="等待时间（秒）"
        )

    Game: GameFields = Field(default_factory=GameFields)

    class InfoFields(ConfigGroup):
        Name: str = Field(default_factory=lambda: "新通用托管", description="托管名称")

        RootPath: FolderPath = Field(
            default_factory=lambda: None, description="根目录路径"
        )

    Info: InfoFields = Field(default_factory=InfoFields)

    class RunFields(ConfigGroup):
        # 仅供升级旧版配置时识别需要提示的通用托管。
        ExecutionSession: Annotated[
            Literal["main", "desktop"], ui(visibility=UiVisibility.HIDE)
        ] = "main"

        HardTimeLimit: Annotated[int, Field(ge=1, le=9999), none_as(1)] = Field(
            default_factory=lambda: 120,
            description="单账号运行总时限（分钟），包含等待和全部重试",
        )

        ProxyTimesLimit: Annotated[int, Field(ge=0, le=9999), none_as(0)] = Field(
            default_factory=lambda: 0, description="代理次数限制"
        )

        RunTimeLimit: Annotated[int, Field(ge=1, le=9999), none_as(1)] = Field(
            default_factory=lambda: 10,
            description="运行时间限制（分钟）",
        )

        RunTimesLimit: Annotated[int, Field(ge=1, le=9999), none_as(1)] = Field(
            default_factory=lambda: 3, description="运行次数限制"
        )

    Run: RunFields = Field(default_factory=RunFields)

    class ScriptFields(ConfigGroup):
        Arguments: CliArgumentListString = Field(
            default_factory=lambda: "", description="脚本参数"
        )

        ConfigPath: Annotated[
            NativePath | None,
            path_policy(kind="any", blocked_dirs=STANDARD_BLOCKED_DIRS),
        ] = Field(description="配置文件路径", default_factory=lambda: None)

        ConfigPathMode: Literal["File", "Folder"] = Field(
            default_factory=lambda: "File", description="配置路径模式"
        )

        ErrorLog: str = Field(default_factory=lambda: "", description="错误日志匹配")

        ErrorLogMode: Literal["Split", "Regex"] = Field(
            default_factory=lambda: "Split",
            description="错误日志匹配模式：Split = 「|」分隔关键字子串包含；Regex = 正则表达式",
        )

        IfTrackProcess: bool = Field(
            default_factory=lambda: False, description="是否追踪进程"
        )

        LogHookEnabled: bool = Field(
            default_factory=lambda: False,
            description="日志预处理启用开关：关闭时保留规则配置，行为与未配置预处理完全一致",
        )

        LogHookRules: str = Field(
            default_factory=lambda: "",
            description='日志预处理规则（JSON 数组，每项形如 {"type":"drop|replace",...}）； 预处理先于任务日志、推送日志采集与成功/失败判定执行，丢弃的行不进入下游',
        )

        LogPath: Annotated[
            NativePath | None,
            path_policy(kind="file", blocked_dirs=STANDARD_BLOCKED_DIRS),
        ] = Field(default_factory=lambda: None, description="日志路径")

        LogPathFormat: str = Field(
            default_factory=lambda: "%Y-%m-%d", description="日志路径格式"
        )

        LogTimeEnd: Annotated[int, Field(ge=1, le=9999), none_as(1)] = Field(
            default_factory=lambda: 1, description="日志时间戳结束位置"
        )

        LogTimeFormat: str = Field(
            default_factory=lambda: "%Y-%m-%d %H:%M:%S", description="日志时间格式"
        )

        LogTimeStart: Annotated[int, Field(ge=1, le=9999), none_as(1)] = Field(
            default_factory=lambda: 1, description="日志时间戳开始位置"
        )

        PushLogEnabled: bool = Field(
            default_factory=lambda: False,
            description="推送日志启用开关：关闭后保留高级正则配置，但不会实际采集推送日志",
        )

        PushLogPatterns: str = Field(
            default_factory=lambda: "",
            description='推送日志高级模式（JSON 数组，每项形如 {"type":"regex|multiline",...}）',
        )

        ScriptPath: Annotated[
            NativePath | None,
            path_policy(
                kind="any", must_exist=True, blocked_dirs=STANDARD_BLOCKED_DIRS
            ),
        ] = Field(default_factory=lambda: None, description="脚本路径")

        SuccessLog: str = Field(default_factory=lambda: "", description="成功日志匹配")

        SuccessLogMode: Literal["Split", "Regex"] = Field(
            default_factory=lambda: "Split",
            description="成功日志匹配模式：Split = 「|」分隔关键字子串包含；Regex = 正则表达式",
        )

        TrackProcessCmdline: CliArgumentString = Field(
            default_factory=lambda: "", description="追踪进程的启动命令行参数"
        )

        TrackProcessExe: str = Field(
            default_factory=lambda: "", description="追踪进程的文件路径"
        )

        TrackProcessName: str = Field(
            default_factory=lambda: "", description="追踪进程的名称"
        )

        UpdateConfigMode: Literal["Never", "Success", "Failure", "Always"] = Field(
            default_factory=lambda: "Never", description="更新配置模式"
        )

    Script: ScriptFields = Field(default_factory=ScriptFields)
    UserData: ConfigCollection[GeneralUserConfig] = collection(GeneralUserConfig)

    @classmethod
    def normalize_payload(cls, data: dict[str, Any]) -> dict[str, Any]:
        data = super().normalize_payload(data)
        script = data.get("Script")
        if isinstance(script, dict):
            # 保留旧文件选择器文案的变体兼容，无关未知值仍交给字段校验拒绝。
            mode = script.get("ConfigPathMode")
            if isinstance(mode, str) and "所有文件" in mode:
                script["ConfigPathMode"] = "File"
            elif mode == "文件夹":
                script["ConfigPathMode"] = "Folder"
        game = data.get("Game")
        if isinstance(game, dict) and "CloseOnFinish" not in game:
            # 旧版任务结束后是否关闭游戏完全跟随托管总开关，升级时沿用原行为。
            # 原值交给同名字段解析，手写配置里的 "false" 等字符串才不会被 bool()
            # 误判为开启。
            game["CloseOnFinish"] = game.get("Enabled", False)
        return data


class OkNteConfig(DomainEntry):
    game: GameBinding = Field(default_factory=GameBinding, description="游戏与设备")
    "OK-NTE 配置（ok-script 线）"

    class GameFields(ConfigGroup):
        AccountSwitch: bool = Field(
            default_factory=lambda: False,
            description="运行前强制切换账号（依赖游戏配置启用；用户未填手机号时不切换）",
        )

        Arguments: CliArgumentString = Field(
            description="游戏启动参数", default_factory=lambda: ""
        )

        CloseOnFinish: bool = Field(
            description="任务结束后是否关闭游戏", default_factory=lambda: True
        )

        ClosePolicyMigrationVersion: Annotated[
            int, Field(ge=0, le=1), ui(visibility=UiVisibility.HIDE)
        ] = Field(default=1, description="独立关闭游戏策略迁移版本")

        Enabled: bool = Field(
            description="游戏相关功能是否启用", default_factory=lambda: False
        )

        IfForceClose: bool = Field(
            description="是否强制关闭游戏进程", default_factory=lambda: True
        )

        LaunchBeforeTask: bool = Field(
            description="任务开始前是否由 MAS 启动游戏", default_factory=lambda: False
        )

        LaunchMode: Literal["Autoplay", "LauncherUi"] = Field(
            default_factory=lambda: "Autoplay",
            description="静默启动（Autoplay）= 启动器带 /autoplay 拉起，不点按钮；启动器界面启动 （LauncherUi）= 打开启动器界面，由 OCR 点「开始游戏」及其弹窗/更新分支。 默认值双轨：新建托管取类默认 Autoplay；既有托管（配置无该键）由 load 迁移 固化升级前的 LauncherUi（见 _migrate_oknte_launch_mode_default），保持升级前行为。",
        )

        Path: FilePath = Field(
            default_factory=lambda: None,
            description="异环直启 HTGame.exe 会卡界面，此路径为启动器 exe（NTELauncher/NTEGame.exe）， 旧值为 HTGame.exe 时运行时自动反推同安装根下的启动器",
        )

        ProcessName: str = Field(description="游戏进程名称", default_factory=lambda: "")

        Type: Literal["Client", "URL"] = Field(
            description="类型: PC端, URL协议", default_factory=lambda: "Client"
        )

        URL: str = Field(description="自定义协议URL", default_factory=lambda: "")

        WaitTime: Annotated[int, Field(ge=0, le=9999), none_as(0)] = Field(
            description="游戏等待启动时间", default_factory=lambda: 60
        )

    Game: GameFields = Field(default_factory=GameFields)

    class InfoFields(ConfigGroup):
        Name: str = Field(
            description="托管名称", default_factory=lambda: "新 OK-NTE 托管"
        )

        RootPath: FolderPath = Field(
            description="脚本根目录", default_factory=lambda: None
        )

    Info: InfoFields = Field(default_factory=InfoFields)

    class RunFields(ConfigGroup):
        HardTimeLimit: Annotated[int, Field(ge=1, le=9999), none_as(1)] = Field(
            default_factory=lambda: 120,
            description="单账号运行总时限（分钟），包含等待和全部重试",
        )

        ProxyTimesLimit: Annotated[int, Field(ge=0, le=9999), none_as(0)] = Field(
            description="每日代理次数限制", default_factory=lambda: 0
        )

        RunTimeLimit: Annotated[int, Field(ge=1, le=9999), none_as(1)] = Field(
            description="日志超时限制", default_factory=lambda: 120
        )

        RunTimesLimit: Annotated[int, Field(ge=1, le=9999), none_as(1)] = Field(
            description="重试次数限制", default_factory=lambda: 1
        )

    Run: RunFields = Field(default_factory=RunFields)

    class ScriptFields(ConfigGroup):
        Arguments: CliArgumentListString = Field(
            default_factory=lambda: "",
            description="OkNte 运行参数建议由账号配置（-t / -e 由账号配置 Task 决定），但仍保留高级参数入口",
        )

        ConfigPath: Annotated[
            NativePath | None,
            path_policy(kind="any", blocked_dirs=STANDARD_BLOCKED_DIRS),
        ] = Field(description="配置文件路径", default_factory=lambda: None)

        ConfigPathMode: Literal["File", "Folder"] = Field(
            description="配置文件类型: 单个文件, 文件夹",
            default_factory=lambda: "Folder",
        )

        ErrorLog: str = Field(
            description="错误时日志",
            default_factory=lambda: (
                "connected:False|Resolution Error|Timed out waiting for game process|Timed out waiting for launcher process"
            ),
        )

        ErrorLogMode: Literal["Split", "Regex"] = Field(
            description="错误时日志匹配模式: 关键字子串包含, 正则表达式",
            default_factory=lambda: "Split",
        )

        IfTrackProcess: bool = Field(
            description="是否追踪脚本子进程", default_factory=lambda: True
        )

        LogPath: Annotated[
            NativePath | None,
            path_policy(kind="file", blocked_dirs=STANDARD_BLOCKED_DIRS),
        ] = Field(description="日志文件路径", default_factory=lambda: None)

        LogPathFormat: str = Field(
            description="日志文件名格式", default_factory=lambda: ""
        )

        LogTimeEnd: Annotated[int, Field(ge=1, le=9999), none_as(1)] = Field(
            description="日志时间戳结束位置", default_factory=lambda: 23
        )

        LogTimeFormat: str = Field(
            description="日志时间戳格式", default_factory=lambda: "%Y-%m-%d %H:%M:%S,%f"
        )

        LogTimeStart: Annotated[int, Field(ge=1, le=9999), none_as(1)] = Field(
            description="日志时间戳开始位置", default_factory=lambda: 1
        )

        ScriptPath: FilePath = Field(
            description="脚本可执行文件路径", default_factory=lambda: None
        )

        SuccessLog: str = Field(
            description="成功时日志",
            default_factory=lambda: "Successfully Executed Task|任务执行完成",
        )

        SuccessLogMode: Literal["Split", "Regex"] = Field(
            description="成功时日志匹配模式: 关键字子串包含, 正则表达式",
            default_factory=lambda: "Split",
        )

        TrackProcessCmdline: CliArgumentString = Field(
            description="追踪进程启动命令行参数", default_factory=lambda: ""
        )

        TrackProcessExe: str = Field(
            description="追踪进程文件路径", default_factory=lambda: ""
        )

        TrackProcessName: str = Field(
            description="追踪进程名称", default_factory=lambda: ""
        )

        UpdateConfigMode: Literal["Never", "Success", "Failure", "Always"] = Field(
            description="更新配置时机, 从不, 仅成功时, 仅失败时, 任务结束时",
            default_factory=lambda: "Always",
        )

    Script: ScriptFields = Field(default_factory=ScriptFields)
    UserData: ConfigCollection[OkNteUserConfig] = collection(OkNteUserConfig)

    @classmethod
    def normalize_payload(cls, data):
        data, _ = _migrate_oknte_launch_mode_default(data)
        game = data.get("Game")
        if isinstance(game, dict) and not game.get("ClosePolicyMigrationVersion"):
            # 旧版关闭受托管总开关限制；只转换一次，后续保留用户独立开启的选择。
            if not game.get("Enabled", False):
                game["CloseOnFinish"] = False
            game["ClosePolicyMigrationVersion"] = 1
        return data


# 仅供旧 JSON 转换及已发布的 CRUD 接口描述；运行时的 BAAH 类型由插件登记。
class BAAHUserConfig(DomainEntry):
    "BAAH 账号配置"

    game: AccountGameBinding = Field(
        default_factory=AccountGameBinding, description="游戏与设备"
    )

    related_config: ClassVar = {}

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

    def getTags(self) -> str:
        """生成 BAAH 账号标签列表"""
        tags = []
        tags.append(_tag_proxy(self, "任务"))
        tags.append(_tag_remained_days(self))
        tags.append(_tag_notes(self))
        return json.dumps(tags, ensure_ascii=False)

    @virtual_field("Info.Tag")
    def compute_Info_Tag(self):
        try:
            return self.getTags()
        except Exception as exc:
            return str(exc)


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

    related_config: ClassVar = {}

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


__all__ = [
    "ScriptConfigType",
    "ScriptConfigCollection",
    "UserConfigType",
    "MaaEndUserConfig",
    "MaaEndConfig",
    "GeneralUserConfig",
    "OkNteUserConfig",
    "GeneralConfig",
    "OkNteConfig",
    "BAAHUserConfig",
    "BAAHConfig",
]


type ScriptConfigType = ScriptEntry | MaaEndConfig | GeneralConfig | OkNteConfig
type UserConfigType = UserEntry | MaaEndUserConfig | GeneralUserConfig | OkNteUserConfig


logger = get_logger("托管数据")
# 配置落盘前，暂存目录可能是托管数据的唯一副本，必须随 data/ 一起备份。
_REMOVAL_STAGING = ".script-removals"


def _script_data_exists(path: NativePath) -> bool:
    return path.exists() or path.is_symlink() or path.is_junction()


def _delete_script_data(directory: NativePath) -> None:
    force_rmtree(directory)
    if _script_data_exists(directory):
        raise OSError(f"无法清理托管数据目录: {directory}")


def _script_backup_dirs(backup_path: NativePath, uid: UUID):
    parent = backup_path / str(uid)
    if parent.is_symlink() or parent.is_junction():
        return
    yield parent / "GeneralBackups"
    yield parent / "MaaFWBackups"


def _discard_staged(
    staged: NativePath,
    backup_path: NativePath,
    uid: UUID,
    *,
    once: bool = False,
) -> None:
    # 最后移除暂存项，文件占用或中断时留给下次回收重试。
    for path in _script_backup_dirs(backup_path, uid):
        remove_tree(path, missing_ok=True)
        with suppress(OSError):
            path.parent.rmdir()
    if staged.is_file() and not staged.is_symlink():
        staged.unlink()
    elif once:
        remove_tree(staged, missing_ok=True)
    else:
        _delete_script_data(staged)


def _prune_empty_staging(staging: NativePath) -> None:
    with suppress(OSError):
        staging.rmdir()


class ScriptConfigCollection(ConfigCollection[ScriptConfigType]):
    """托管集合：数据复制、删除及恢复随模型生命周期生效。"""

    async def _activate_from_payload(
        self, payload: dict[str, Any], *, regenerate_uuids: bool = False
    ) -> None:
        if self.persist_path is not None:
            from app.core import Config
            from app.core.background_tasks import run_in_worker

            await run_in_worker(
                partial(
                    self._process_staged_removals,
                    Config.data_path,
                    Config.backup_path,
                    payload,
                )
            )
        await super()._activate_from_payload(payload, regenerate_uuids=regenerate_uuids)

    async def clean_removed_data(self) -> None:
        """无暂存目录时不占用配置入口；持锁复核磁盘和内存引用后批量回收。"""
        from app.core import Config
        from app.core.background_tasks import run_in_worker

        data_path = Config.data_path
        if not (data_path / _REMOVAL_STAGING).is_dir():
            return
        async with config_manager.execution_gate():
            path = self.persist_path
            if (
                path is None
                or self.persist_blocked is not None
                or not Config.managed_configs_loaded()
            ):
                return
            live = set(self.keys())

            def clean() -> None:
                self._process_staged_removals(
                    data_path,
                    Config.backup_path,
                    read_dict_file(path),
                    live=live,
                )

            await run_in_worker(clean)

    @staticmethod
    def _process_staged_removals(
        data_path: NativePath,
        backup_path: NativePath,
        document: dict[str, Any],
        *,
        live: set[UUID] | None = None,
    ) -> None:
        """启动时恢复仍引用的目录；运行期间只清理两边都不再引用的目录。"""
        staging = data_path / _REMOVAL_STAGING
        if not staging.is_dir() or staging.is_symlink() or staging.is_junction():
            return
        try:
            order, data = document["order"], document["data"]
            if not isinstance(order, list) or not isinstance(data, dict):
                raise ValueError("托管集合缺少有效的 order 或 data")
            script_uids = {
                CollectionOrderItem.model_validate(item).uid for item in order
            }
            if (
                len(script_uids) != len(order)
                or {str(uid) for uid in script_uids} != data.keys()
            ):
                raise ValueError("托管索引与数据不一致")
        except (TypeError, ValueError, KeyError):
            logger.opt(exception=True).warning("无法核对待清理目录的配置，暂缓回收")
            return
        for staged in staging.iterdir():
            try:
                uid = UUID(staged.name)
            except ValueError:
                continue
            directory = data_path / staged.name
            try:
                if live is not None:
                    if uid in live or uid in script_uids or str(uid) != staged.name:
                        continue
                    # 持锁期间只尝试一次，被占用的文件留到下一轮。
                    _discard_staged(staged, backup_path, uid, once=True)
                elif uid in script_uids:
                    if staged.is_file() and not staged.is_symlink():
                        staged.unlink()
                        continue
                    if _script_data_exists(directory):
                        raise OSError(f"托管目录及待恢复目录都存在: {directory}")
                    staged.rename(directory)
                else:
                    _discard_staged(staged, backup_path, uid)
            except OSError:
                logger.opt(exception=True).warning(f"托管目录清理未完成: {staged}")
        _prune_empty_staging(staging)


@ScriptConfigCollection.connect(kind="add")
async def _copy_script_data(
    _sender: ScriptConfigCollection, event: CollectionChangeEvent
) -> None:
    """运行时复制才处理磁盘；失败或外层事务回退时撤销目标。"""
    from app.core import Config
    from app.core.background_tasks import run_in_worker
    from app.models.script_access import script_users

    data_path = Config.data_path
    args = event.add_arguments
    if args is None or args.source_uid is None or not args.regenerate_uuids:
        return
    assert (
        event.uid is not None and event.entry is not None and args.payload is not None
    )
    source = data_path / str(args.source_uid)
    if not source.exists():
        return

    entry = cast(ScriptConfigType, event.entry)
    # MaaEnd 等插件运行时使用 users，持久化副本仍可能沿用 UserData。
    # 按复制快照取原账号顺序，不能用另一份集合掩盖损坏或歧义。
    if "users" in args.payload and "UserData" in args.payload:
        raise ValueError("复制托管时账号集合同时包含 users 和 UserData")
    collection_key = "users" if "users" in args.payload else "UserData"
    old_users = [
        UUID(str(item["uid"])) for item in args.payload[collection_key]["order"]
    ]
    user_uids = tuple(zip(old_users, script_users(entry).keys(), strict=True))
    target = data_path / str(event.uid)
    target.mkdir()

    async def undo_copy() -> None:
        await run_in_worker(partial(_delete_script_data, target))

    config_manager.on_rollback(undo_copy)

    def copy() -> None:
        shutil.copytree(source, target, dirs_exist_ok=True)
        for old_uid, new_uid in user_uids:
            old_directory = target / str(old_uid)
            if old_directory.exists():
                old_directory.rename(target / str(new_uid))

    await run_in_worker(copy)


@ScriptConfigCollection.connect(kind="remove")
async def _remove_script_data(
    sender: ScriptConfigCollection, event: CollectionChangeEvent
) -> None:
    """提交前在同一卷移走目录，失败撤回，配置落盘后再回收。"""
    from app.core import Config
    from app.core.background_tasks import run_in_worker

    data_path = Config.data_path
    assert event.uid is not None
    uid = event.uid
    directory = data_path / str(uid)
    has_data = _script_data_exists(directory)
    if not has_data and not any(
        _script_data_exists(path)
        for path in _script_backup_dirs(Config.backup_path, uid)
    ):
        return

    staging = data_path / _REMOVAL_STAGING
    if staging.is_symlink() or staging.is_junction():
        raise OSError(f"托管删除暂存目录不能是链接: {staging}")
    staged = staging / directory.name
    if _script_data_exists(staged):
        raise OSError(f"托管数据目录已有待处理的删除记录: {directory}")

    def move() -> None:
        staging.mkdir(parents=True, exist_ok=True)
        try:
            # Windows 上仍被句柄阻止删除的目录在这一步即拒绝。
            if has_data:
                directory.rename(staged)
            else:
                # 只有历史备份时，以空文件登记待回收的托管。
                staged.touch(exist_ok=False)
        except OSError as error:
            raise OSError(f"无法清理托管数据目录: {directory}") from error

    def restore() -> None:
        if _script_data_exists(staged):
            if has_data:
                staged.rename(directory)
            else:
                staged.unlink()
        _prune_empty_staging(staging)

    def discard() -> None:
        _discard_staged(staged, Config.backup_path, uid)
        _prune_empty_staging(staging)

    async def undo_remove() -> None:
        await run_in_worker(restore)

    async def finish_remove() -> None:
        # 提交回调在事务释放执行入口后才运行，避免与每小时回收并发删除。
        async with config_manager.execution_gate():
            if config_manager.get_file(sender) is not None:
                await config_manager.flush()
            await run_in_worker(discard)

    config_manager.on_rollback(undo_remove)
    config_manager.on_commit(finish_remove)
    await run_in_worker(move)


@ConfigCollection.connect(kind="remove")
def _remove_account_data(
    sender: ConfigCollection, event: CollectionChangeEvent
) -> None:
    """托管所属账号删除成功且配置落盘后，才清理账号目录。"""
    script = sender.parent
    if script is None or not isinstance(script.parent, ScriptConfigCollection):
        return
    from app.models.script_access import script_users

    if sender is not script_users(script):
        return
    from app.core import Config
    from app.core.background_tasks import run_in_worker

    assert event.uid is not None
    directory = Config.data_path / str(script.uid) / str(event.uid)

    async def remove_data() -> None:
        if directory.exists():
            await config_manager.flush()
            await run_in_worker(partial(force_rmtree, directory))

    config_manager.on_commit(remove_data)
