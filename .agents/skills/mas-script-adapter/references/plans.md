# 内置计划兼容

[`PLAN_BOOK`](../../../../app/models/config/__init__.py) 只登记通用脚本的 `UniversalPlanConfig`。保留的旧配置类和 API 类型不能作为内置登记依据。模型在 `app/models/config/plan.py`，API 由 `app/api/plan.py` 派生输入输出，Vue 内置注册表在 `frontend/src/modules/plan/planTypeRegistry.ts`。

消费方的 `PLAN_CONSUMER_VALUES` 只能末尾追加，与 `app/models/schema.py` 的 `PlanComboxConsumer` 顺序保持一致。未知类型返回错误，下拉与账号解引用按实际类型过滤。新增专项使用插件计划声明。
