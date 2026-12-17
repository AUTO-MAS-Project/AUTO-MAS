# 内置计划兼容

`PLAN_BOOK` 只维护 Universal 和 OkNte。模型在 `app/models/config/plan.py`，API 由 `app/api/plan.py` 派生输入输出，Vue 内置注册表在 `frontend/src/utils/planTypeRegistry.ts`。

消费方的 `PLAN_CONSUMER_VALUES` 只能末尾追加，与 `app/models/schema.py` 的 `PlanComboxConsumer` 顺序保持一致。未知类型返回错误，下拉与账号解引用按实际类型过滤。新增专项使用插件计划声明。
