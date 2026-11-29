# 插件宿主维护指南

本篇面向主程序维护者，说明宿主后端与宿主前端承接外置插件的关键模块、契约边界和存量内置专项兼容点。

## 1. 宿主后端关键链路

| 职责 | 关键文件与符号 |
| --- | --- |
| 启动接入 | `main.py` 调用 `Plugin.initialize()`，绑定 `TaskManager.plugin_expander = Plugin.resolve_script_expander`，并调用 `Plugin.http.bind_app(app)`、`bind_openapi(app)` |
| 生命周期管理 | `app/core/plugin/manager.py::_PluginManager`（加载、启停、依赖树、配置根、HTTP/UI 挂载、能力变更广播）；`app/plugin/calls.py::CallGate`（在途调用准入与拆卸预检） |
| 专项运行时注册 | `app/core/plugin/adapters.py::ScriptAdapterRuntime`（`register_initial_type` / `add_type` / `reload_type` / 停用与回滚） |
| 公共 CRUD 与 UI 投影 | `app/api/scripts/{management,users}.py`、`app/api/plan.py`、`app/api/_config_editors.py`（`config_detail_ui`、`config_update_data`、`_config_blocks`、`frontend_session`、`require_frontend_activation`） |
| 插件中心与选项 | `app/api/plugin.py`：`/api/plugin_registry/get`（兼容别名 `/api/plugin/registry/get`）、`/api/plugin_catalog/*`、`/api/plugin_config/*`、`/api/plugin/options/{games,devices,plans}` |
| 网关与静态资源 | `app/api/plugin.py::{dispatch_plugin_http,dispatch_plugin_ui}`、`app/plugin/frontend.py::MountedFrontend`、`app/plugin/ui_assets/{panel-sdk.js,panel-base.css}` |
| 实时 OpenAPI 扩展 | `app/plugin/openapi.py::{bind_openapi,extend_script_contracts,extend_game_contracts}` |
| 旧配置自动迁移 | `app/core/config/plugin_upgrade.py::_ADAPTER_PLUGINS` |

### OpenAPI 与 MCP 边界

- 宿主静态生成的 `frontend/src/api/` 仅服务主仓受跟踪契约；改动宿主公共 schema 后在 `frontend/` 运行 `yarn openapi`，严禁手改生成文件。
- 插件 `@plugin_route` 网关 `include_in_schema=False`；`BasePlugin.api_router` 仅影响运行期实时 OpenAPI，不进主仓生成客户端。
- `/mcp` 由 `app/core/mcp.py::{MCP_INCLUDED_OPERATIONS,_tool_schema_app,_build_mcp}` 白名单筛选暴露，不会把所有动态路由自动暴露成 MCP 工具。

## 2. 宿主前端关键触点

| 职责 | 关键文件与符号 |
| --- | --- |
| 已知迁移专项元数据 | `frontend/src/plugins/scriptAdapters.ts::SCRIPT_PLUGIN_BINDINGS`（插件中心归属、图标、旧路由兼容与计划关联） |
| 注册表索引 | `frontend/src/composables/usePluginScriptTypes.ts`、`frontend/src/utils/pluginScriptTypes.ts::{indexPluginScriptTypes,compatibleWheel}`（Web 面板要求 `panelApi === 1`） |
| 路由解析与重定向 | `frontend/src/router/scriptEditorRoutes.ts::{resolveScriptPanelRoute,genericEditorRoutes,pluginEditorRedirects,EDITOR_PAGES}` |
| 计划类型接入 | `frontend/src/utils/planTypeRegistry.ts::{getPlanTypeOption,getAvailablePlanTypes}`、`frontend/src/views/plan/components/PlanEditorBody.vue` |
| 通用编辑器外壳 | `frontend/src/views/plugins/{ConfigEditor.vue,ConfigBlockList.vue,useDeclarativeConfigEditor.ts}`、`settings/usePluginSettingsDraft.ts` |
| L2 声明式控件 | `frontend/src/components/declarative/{DeclarativeForm,DeclarativeField,DeclarativeControl,DeclarativeOrderedSelect,DeclarativeTable}.vue`、`declarativeI18n.ts`、`useDeclarativeOptions.ts`、`useDeclarativeActions.ts` |
| L3 iframe 挂载与桥接 | `frontend/src/components/PluginUiMount.vue`、`frontend/src/composables/usePluginUiBridge.ts`（`MessageChannel` 建联、高度同步、来源与 mount token 校验、`panel.request` 转发、能力变更/WS 重连自动刷新） |
| 主题投影 | `frontend/src/composables/useTheme.ts` → `pluginPanelTheme.ts::pluginPanelTheme`（将宿主 `html.dark` + `--ant-*` 投影为面板 `data-theme` + `--mas-*`） |

## 3. 存量内置专项兼容边界

以下内置路径仍在生产运行，维护时保持向后兼容，但**不再接受新增专项**：

- 后端配置与计划：`app/models/config/__init__.py::{CLASS_BOOK,PLAN_BOOK}`（5 个内置专项 + 3 个内置计划）。
- 后端任务：`app/task/{general,Okww,OkNte,HSR,BAAH}/`。
- 前端编辑页与表格：`frontend/src/views/EditView/{Script,User}/`、`frontend/src/views/plan/tables/`。
- 问题包诊断目录白名单：`frontend/electron/services/issueReportCore.ts::ADAPTER_DEBUG_SUBDIRS`（目前仍由宿主侧统一维护）。
