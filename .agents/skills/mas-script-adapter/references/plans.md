# 计划表注册与旧版兼容

[`PLAN_BOOK`](../../../../app/models/config/__init__.py) 当前为空。`UniversalPlanConfig` 由 `general_adapter` 注册。新计划继承 `PlanEntry`，通过 `ScriptTypeDecl.plan_type` 声明。前端 [planTypeRegistry.ts](../../../../frontend/src/modules/plan/planTypeRegistry.ts) 从已启用插件读取创建入口。

宿主保留旧配置类和 API 类型，用于读回旧字段及兼容历史客户端。不要据此恢复内置登记。旧创建别名和下拉消费方映射集中在 [constants.py](../../../../app/utils/common/constants.py)。`PLAN_CONSUMER_VALUES` 从 `PlanComboxConsumer` 派生，新增消费方只在末尾追加。未知类型返回错误，下拉与账号解引用按实际类型过滤。
