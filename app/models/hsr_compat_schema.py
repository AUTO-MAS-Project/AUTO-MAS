"""已发布 HSR 插件 wheel 的宿主兼容模型。

这是已发布 wheel 的兼容导出。锁表随正式发版升上、新 wheel 不再导入这些符号之后才能删。
"""

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field


class HSRDynamicStageM7A(BaseModel):
    instanceType: Optional[str] = Field(default=None, description="M7A 副本类型")
    instanceName: Optional[str] = Field(default=None, description="M7A 副本名称")


class HSRDynamicStageSRA(BaseModel):
    id: Optional[str] = Field(default=None, description="SRA 体力任务 ID")
    level: Optional[int] = Field(default=None, description="SRA 体力任务层级")


class HSRDynamicStageOption(BaseModel):
    label: str = Field(..., description="副本展示名称")
    detail: Optional[str] = Field(default=None, description="副本说明")
    value: str = Field(..., description="副本选项值")
    categoryKey: str = Field(..., description="副本分类键")
    categoryLabel: str = Field(..., description="副本分类名称")
    cost: Optional[int] = Field(default=None, description="单次体力消耗")
    maxCount: Optional[int] = Field(default=None, description="最大执行次数")
    m7a: Optional[HSRDynamicStageM7A] = Field(default=None, description="M7A 原生字段")
    sra: Optional[HSRDynamicStageSRA] = Field(default=None, description="SRA 原生字段")


class HSRDynamicStageCategory(BaseModel):
    categoryKey: str = Field(..., description="副本分类键")
    categoryLabel: str = Field(..., description="副本分类名称")
    cost: Optional[int] = Field(default=None, description="单次体力消耗")
    maxCount: Optional[int] = Field(default=None, description="最大执行次数")
    options: List[HSRDynamicStageOption] = Field(
        default_factory=list, description="副本选项列表"
    )


class HSRStageOptionsData(BaseModel):
    engine: Literal["M7A", "SRA"] = Field(..., description="体力副本执行脚本")
    source: Optional[str] = Field(default=None, description="选项来源文件或目录")
    categories: List[HSRDynamicStageCategory] = Field(
        default_factory=list, description="体力副本分类列表"
    )


class HSRCapabilityTask(BaseModel):
    key: str = Field(..., description="任务键")
    name: str = Field(..., description="任务名称")
    phase: Literal["daily", "weekly"] = Field(..., description="任务阶段")
    description: str = Field(default="", description="任务说明")
    engines: List[Literal["M7A", "SRA"]] = Field(
        default_factory=list, description="支持的执行引擎"
    )
    strategies: Dict[str, List[str]] = Field(
        default_factory=dict, description="引擎策略"
    )


class HSRCapabilityAdapter(BaseModel):
    engine: Literal["M7A", "SRA"] = Field(..., description="原生脚本引擎")
    display_name: str = Field(..., description="引擎展示名称")
    version: Optional[str] = Field(default=None, description="引擎版本")
    capabilities: Dict[str, Any] = Field(
        default_factory=dict, description="引擎能力集合"
    )
    ready: bool = Field(default=False, description="引擎是否就绪")
    ready_reason: Optional[str] = Field(default=None, description="引擎状态说明")


class HSRCapabilitiesData(BaseModel):
    revision: str = Field(default="old-dev", description="契约版本")
    available: bool = Field(default=False, description="HSR 是否可用")
    unavailable_reason: Optional[str] = Field(default=None, description="不可用原因")
    candidate_engines: List[Literal["M7A", "SRA"]] = Field(
        default_factory=lambda: ["M7A", "SRA"], description="候代引擎"
    )
    configured_engines: List[Literal["M7A", "SRA"]] = Field(
        default_factory=list, description="已配置引擎"
    )
    effective_engines: List[Literal["M7A", "SRA"]] = Field(
        default_factory=list, description="有效引擎"
    )
    adapters: List[HSRCapabilityAdapter] = Field(
        default_factory=list, description="引擎适配器"
    )
    tasks: List[HSRCapabilityTask] = Field(default_factory=list, description="任务列表")
    warnings: List[str] = Field(default_factory=list, description="兼容性警告")
    browser: Optional[Dict[str, Any]] = Field(default=None, description="浏览器能力")


class HSRUpdateData(BaseModel):
    engine: Literal["M7A", "SRA"] = Field(..., description="外部脚本引擎")
    checked: bool = Field(default=False, description="是否成功查到版本信息")
    updated: bool = Field(default=False, description="本次是否真的完成了更新")
    current_version: Optional[str] = Field(default=None, description="当前已安装版本")
    latest_version: Optional[str] = Field(default=None, description="可用的最新版本")
    update_available: bool = Field(default=False, description="是否有新版本")
    installable: bool = Field(
        default=False, description="新版本能否从当前下载源安装（CDK 失效时为假）"
    )
    message: str = Field(default="", description="面向用户的结果说明")


class HSRCloudLoginData(BaseModel):
    logged_in: bool = Field(default=False, description="是否确认已登录")
    last_login: Optional[str] = Field(
        default=None, description="本次确认已登录的时间（ISO 8601）"
    )
    message: str = Field(default="", description="面向用户的结果说明")


class HSRManagedFieldVisibleWhen(BaseModel):
    key: str = Field(..., description="依赖的同模块字段键")
    values: List[Any] = Field(
        default_factory=list, description="该字段取这些值之一时才显示"
    )


class HSRManagedField(BaseModel):
    key: str = Field(..., description="字段键")
    label: str = Field(default="", description="字段名称")
    type: str = Field(default="string", description="字段类型")
    value: Any = Field(default=None, description="字段当前值")
    description: Optional[str] = Field(default=None, description="字段说明")
    options: List[Any] = Field(default_factory=list, description="字段选项")
    minimum: Optional[float] = Field(default=None, description="最小值")
    maximum: Optional[float] = Field(default=None, description="最大值")
    readonly: bool = Field(default=False, description="是否只读")
    group: Literal[
        "common", "team", "support", "activity", "replenish", "reroll", "misc"
    ] = Field(
        default="common",
        description="字段分组：common 平铺，其余各成一个默认收起的折叠面板",
    )
    overridden: bool = Field(
        default=False,
        description="当前计划（plan_owner 指向的那份）对该字段有生效中的覆盖值",
    )
    native_value: Any = Field(default=None, description="引擎原生配置里的值")
    visible_when: Optional[HSRManagedFieldVisibleWhen] = Field(
        default=None,
        description="只有同模块同引擎里字段 key 的当前值在 values 中时才显示",
    )


class HSRManagedDroppedOverride(BaseModel):
    key: str = Field(..., description="被忽略的 Managed.Options 覆盖键")
    reason: Literal["unknown", "type"] = Field(
        ...,
        description=(
            "忽略原因：unknown=当前原生配置没有该字段或该字段已不由 MAS 托管；"
            "type=保存的值类型与原生配置不一致"
        ),
    )
    value: Any = Field(default=None, description="用户保存的覆盖值")
    message: str = Field(default="", description="人类可读说明")


class HSRManagedForm(BaseModel):
    key: Optional[str] = Field(default=None, description="任务键")
    engine: Literal["M7A", "SRA"] = Field(..., description="表单引擎")
    fields: List[HSRManagedField] = Field(default_factory=list, description="表单字段")
    source: Optional[str] = Field(default=None, description="字段来源")
    warnings: List[str] = Field(
        default_factory=list,
        description="表单级人类可读提示（如缺少配置说明文件），不含失效覆盖记录",
    )
    dropped_overrides: List[HSRManagedDroppedOverride] = Field(
        default_factory=list,
        description="在当前原生配置中失效、运行时会被忽略的 Managed.Options 覆盖值",
    )


class HSRManagedTask(BaseModel):
    key: str = Field(..., description="任务键")
    name: str = Field(..., description="任务名称")
    phase: Literal["daily", "weekly"] = Field(..., description="任务阶段")
    description: str = Field(default="", description="任务说明")
    engines: List[Literal["M7A", "SRA"]] = Field(
        default_factory=list, description="支持的执行引擎"
    )
    strategies: Dict[str, List[str]] = Field(
        default_factory=dict, description="引擎策略"
    )
    forms: Dict[str, HSRManagedForm] = Field(
        default_factory=dict, description="动态字段表单"
    )


class HSRManagedConfigData(BaseModel):
    revision: str = Field(default="old-dev", description="契约版本")
    plan_owner: Literal["script", "user"] = Field(
        default="script",
        description=(
            "任务计划的归属：script=托管共享计划（保存到托管配置），"
            "user=该账号自己的独立计划（保存到账号配置）"
        ),
    )
    tasks: List[HSRManagedTask] = Field(default_factory=list, description="托管任务")
    task_mapping: Dict[str, Literal["M7A", "SRA"]] = Field(
        default_factory=dict, description="任务到引擎映射"
    )
    warnings: List[str] = Field(default_factory=list, description="兼容性警告")


class HSRSRAProfile(BaseModel):
    id: str = Field(..., description="档案 id（文件名，不含扩展名）")
    path: str = Field(..., description="档案文件路径")
    selected: bool = Field(default=False, description="是否为当前生效的档案")


class HSRSRAProfilesData(BaseModel):
    engine: Literal["SRA"] = Field(default="SRA", description="原生脚本引擎")
    root: str = Field(..., description="档案目录（%APPDATA%/SRA/configs）")
    available: bool = Field(
        default=False, description="档案目录是否可读且至少有一份档案"
    )
    unavailable_reason: Optional[str] = Field(default=None, description="不可用原因")
    configured: str = Field(default="", description="托管配置的档案 id；空串表示自动")
    auto_id: str = Field(..., description="自动模式会选中的档案 id")
    selected: str = Field(..., description="当前实际生效的档案 id")
    fallback: bool = Field(
        default=False, description="配置的档案不存在、已回退到自动选择"
    )
    fallback_reason: Optional[str] = Field(default=None, description="回退说明")
    profiles: List[HSRSRAProfile] = Field(default_factory=list, description="可选档案")


__all__ = [
    "HSRDynamicStageM7A",
    "HSRDynamicStageSRA",
    "HSRDynamicStageOption",
    "HSRDynamicStageCategory",
    "HSRStageOptionsData",
    "HSRCapabilityTask",
    "HSRCapabilityAdapter",
    "HSRCapabilitiesData",
    "HSRUpdateData",
    "HSRCloudLoginData",
    "HSRManagedFieldVisibleWhen",
    "HSRManagedField",
    "HSRManagedDroppedOverride",
    "HSRManagedForm",
    "HSRManagedTask",
    "HSRManagedConfigData",
    "HSRSRAProfile",
    "HSRSRAProfilesData",
]
