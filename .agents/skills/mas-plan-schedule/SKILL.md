---
name: mas-plan-schedule
description: >-
  Add, refactor, or review AUTO-MAS plan schedule types, covering both the
  default pluginized PlanEntry + ScriptTypeDecl.plan_type path and legacy
  built-in PLAN_BOOK / PLAN_TYPE_REGISTRY maintenance.
---

# MAS Plan Schedule

每种计划表类型独立持有自己的配置类与账号消费路径；宿主公共层负责类型注册、CRUD、下拉筛选与引用校验。`UniversalPlanConfig` 仅限通用脚本，专项计划留在对应适配器。

## 默认路径：外置插件计划（`PlanEntry`）

新增或外迁专项计划一律走插件声明，不再修改宿主 `PLAN_BOOK` 或新增静态前端表格（联动 `mas-plugin-adapter` + `mas-plugin-ui`）：

1. **声明计划模型**：在插件内继承 `auto_mas_core` 的 `PlanEntry`，使用 `ConfigGroup`、`ui()` / `select()` 与 `ConfigTableColumn`（`_table_key`、`_table_transpose`）声明声明式表格，或在确有高交互需求时通过 `PluginBlock` / 整面 `plan` binding 挂载面板。
2. **随专项注册**：将计划类挂到 `ScriptTypeDecl.plan_type`；宿主 `AppConfig.add_plan` 按插件计划**类名**解析 `Config.PlanConfig.entry_types`。
3. **接入账号引用**：在 `UserEntry` 字段使用 `ref(...)` 绑定该计划类型；`del_plan` 的插件分支由 `ref` 信号自动处理引用重校验与锁，`/api/plugin/options/plans` 按已登记的 `PlanEntry` 类型自动过滤下拉选项。
4. **通用编辑器渲染**：宿主 `planTypeRegistry.ts` 与 `PlanEditorBody.vue` 自动发现并挂接通用编辑器，无需在 `frontend/src/views/plan/tables/` 新建静态 Vue 表格，也无需运行 `yarn openapi`。

## 维护存量内置计划（Universal / Okww / OkNte）

宿主 `PLAN_BOOK` 仅保留 `UniversalPlanConfig`、`OkwwPlanConfig`、`OkNtePlanConfig`。维护这三类存量内置计划时仍遵循以下契约：

1. **后端配置类**：`app/models/config/plan.py` 声明 `DomainEntry`/`ConfigEntry` + `ConfigGroup`（遵循 `../mas-data-model/references/config-framework.md`）。
2. **派生 API 契约**：`app/api/plan.py` 用 `ConfigPayload` / `StrictConfigInput` 派生 `PlanConfigType`、`PlanCreateType`、`PlanConfigData`、`PlanConfigDataInput`。
3. **消费方常量（高危陷阱）**：`app/utils/common/constants.py` 的 `PLAN_CONSUMER_VALUES` 只能**末尾追加**，并按完全相同顺序同步 `app/models/schema.py` 的 `PlanComboxConsumer` Literal（严禁中间插入，防止位置索引错指）。
4. **注册 `PLAN_BOOK`**：`app/models/config/__init__.py` 维护 `create_type`、`config_class`、`consumer`、`script_class`、`field_group`、`field_name`。
5. **前端注册表与表格**：`frontend/src/utils/planTypeRegistry.ts` 与 `frontend/src/views/plan/tables/` 仅服务存量内置计划；schema 变更后在 `frontend/` 运行 `yarn openapi`（禁手改 `frontend/src/api/`）。

## 审查红线

- 未知计划类型必须明确报错，**禁止默认回退为 `MaaPlan`**。
- 下拉接口只返回匹配 `config_class` 的计划；不加无完整闭环的占位类型（如空 `GeneralPlan`/`CustomPlan`）。
- 账号解引用计划前必须做类型校验。
