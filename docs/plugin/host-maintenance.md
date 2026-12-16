# 插件宿主维护指南

本篇面向主程序维护者，说明宿主后端与宿主前端承接外置插件的关键模块、契约边界和存量内置专项兼容点。

插件前端唯一规范见 [frontend-architecture.md](frontend-architecture.md)；与本文冲突时以架构文为准。宿主从注册表读取插件 manifest 的 `bindings` 和包图标，局部面板专项仍可使用 Python 注册的托管和计划类型；宿主通过 `host` 键为 `@auto-mas/host` 注入 `usePanel`。

跨进程插件批次、源码热更、整包升级与失败回滚的操作记录、原生锁及交接契约见 [runtime-operation-handoff.md](../runtime-operation-handoff.md)。

## 1. 宿主后端关键链路

| 职责 | 关键文件与符号 |
| --- | --- |
| 启动接入 | `main.py` 调用 `Plugin.initialize()`，绑定 `TaskManager.plugin_expander = Plugin.resolve_script_expander`，并调用 `Plugin.http.bind_app(app)`、`bind_openapi(app)` |
| 生命周期管理 | `app/core/plugin/manager.py::_PluginManager`（加载、启停、依赖树、配置根、HTTP/UI 挂载、`resolve_extra_frontend_pages`、能力变更广播）；`app/plugin/calls.py::CallGate`（在途调用准入与拆卸预检） |
| 实际 SDK 版本 | `app/plugin/runtime/core_version.py`：源码宿主读取 Core `[project].version`，发行安装读取 METADATA；插件登记、合规与环境记录共用实际身份。`effective_core_version()` 是兼容入口，新代码应改用 `current_core_version()`，待 manager 与 uv 调用方迁移后移除。目标提交按其实际声明核对，见[插件环境变更](environment-changes.md)。合并修订分配与发行同步分别由 T20 #2520、T21 #2521 跟进。 |
| 专项运行时注册 | `app/core/plugin/adapters.py::ScriptAdapterRuntime`（`register_initial_type` / `add_type` / `reload_type` / 停用与回滚） |
| 公共 CRUD 与 UI 投影 | `app/api/scripts/{management,users}.py`、`app/api/plan.py`、`app/api/_config_editors.py`（`config_detail_ui`、`config_update_data`、`config_editor_context`、`frontend_session`、`require_frontend_activation`） |
| 插件中心与选项 | `app/api/plugin.py`：`/api/plugin_registry/get`（兼容别名 `/api/plugin/registry/get`）、`/api/plugin_catalog/*`、`/api/plugin_config/*`、`/api/plugin/options/{games,devices,plans}` |
| 网关与静态资源 | `app/api/plugin.py::{dispatch_plugin_http,dispatch_plugin_ui}`、`app/plugin/frontend.py::MountedFrontend`（仅接受 `web` 端 `panelApi === 2` 的 `.js`/`.css` 与 `qt-quick` 端 `.qml`） |
| 实时 OpenAPI 扩展 | `app/plugin/openapi.py::{bind_openapi,extend_script_contracts,extend_game_contracts}` |
| 大型数据升级 | `app/core/config/upgrade.py::upgrade_data`（历史版本段、配置格式转换、专项与游戏插件接手、备份和迁移通知）；`AppConfig.check_data()` 只负责调用 |

### OpenAPI 与 MCP 边界

- 宿主静态生成的 `frontend/src/api/` 仅服务主仓受跟踪契约；改动宿主公共 schema 后按 `bind_openapi` 隔离生成（或确认无插件污染后再更新），严禁手改生成文件。
- 插件 `@plugin_route` 网关 `include_in_schema=False`；`BasePlugin.api_router` 仅影响运行期实时 OpenAPI，不进主仓生成客户端。
- `/mcp` 由 `app/core/mcp.py::{MCP_INCLUDED_OPERATIONS,_tool_schema_app,_build_mcp}` 白名单筛选暴露，不会把所有动态路由自动暴露成 MCP 工具。

## 2. 宿主前端关键触点

| 职责 | 关键文件与符号 |
| --- | --- |
| 原生挂载运行时（`src/host/`） | `frontend/src/host/installHostRuntime.ts`（注入 `globalThis.__AUTO_MAS_HOST__`，含 `host` 键）、`hostRuntime.ts`（DOM 脚本加载与样式引用计数）、`usePluginUiRuntime.ts`（`PluginPanelContext` 与 `saveConfig` 排队入口）、`panelRuntime.ts`（导出 `usePanel`）、`PluginUiMount.vue`（异常捕获与自动降级） |
| 宿主共享原语（`@auto-mas/ui`） | `frontend/src/components/ui/index.ts`（`SectionCard`、`PipelineRow`、`AppModal`、`PathPickerField`、`FieldLabelWithHint`、`ScriptHardTimeoutField`、`ScriptRunLimitField`、`ProgramUpdateSettings`、`UpdatePackageMode`、`MirrorCdkStatusHint` 等） |
| 宿主标准业务块（`@auto-mas/blocks`） | `frontend/src/components/blocks/`（`BasicInfoBlock`、`ConfigSourceBlock`、`GameBindingBlock`、`ScriptHooksBlock`、`NotifyBlock`、`WebhooksBlock`、`DeclarativeGroup`） |
| 通用编辑器外壳 | `frontend/src/views/configEditor/{ConfigEditor.vue,useDeclarativeConfigEditor.ts,PluginUserAdd.vue}`（`ConfigBlockList.vue` 为未迁整页的存量面板兼容入口） |
| 插件中心 | `frontend/src/views/pluginCenter/{PluginsView.vue,PluginSettingsPage.vue,installed/,market/,updates/,settings/,components/}` |
| 声明式引擎 | `frontend/src/components/declarative/{DeclarativeForm,DeclarativeField,DeclarativeControl,DeclarativeOrderedSelect,DeclarativeTable}.vue`、`declarativeI18n.ts`、`useDeclarativeOptions.ts`、`useDeclarativeActions.ts` |
| 路由解析与独立子页 | `frontend/src/router/scriptEditorRoutes.ts::{resolveScriptPanelRoute,genericEditorRoutes,pluginEditorRedirects}`（含 `GenericScriptSubPage` 与 `GenericUserSubPage`） |
| 外置专项元数据 | `frontend/src/composables/usePluginScriptTypes.ts` 读取注册表，`frontend/src/utils/pluginScriptTypes.ts` 使用 `frontend.bindings[].scriptType` / `planType`、`providedScript` 和 `iconPng`（包内 `auto_mas_icon.png`）。Web 面板要求 `panelApi === 2`。 |
| 计划类型接入 | `frontend/src/utils/planTypeRegistry.ts::{getPlanTypeOption,getAvailablePlanTypes}`、`frontend/src/views/plan/components/PlanEditorBody.vue` |

## 3. 存量内置专项兼容边界

以下内置路径仍在生产运行，维护时保持向后兼容，但**不再接受新增专项**：

- 后端配置与计划：`app/models/config/__init__.py::{CLASS_BOOK,PLAN_BOOK}`（内置 `General` 专项与 `UniversalPlanConfig` 计划）。
- 后端任务：`app/task/general/`。
- 前端编辑页与表格：`frontend/src/views/EditView/{Script,User}/`、`frontend/src/views/plan/tables/`。
- 问题包诊断目录白名单：`frontend/electron/services/issueReportCore.ts::ADAPTER_DEBUG_SUBDIRS`（目前仍由宿主侧统一维护）。
