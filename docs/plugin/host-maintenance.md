# 插件宿主维护指南

本篇面向主程序维护者，说明宿主后端与宿主前端承接外置插件的关键模块、契约边界和存量内置专项兼容点。

插件前端唯一规范见 [frontend-architecture.md](frontend-architecture.md)；与本文冲突时以架构文为准。宿主从注册表读取插件 manifest 的 `bindings` 和包图标，局部面板专项仍可使用 Python 注册的托管和计划类型；宿主通过 `host` 键为 `@auto-mas/host` 注入 `usePanel`。

跨进程插件批次、源码热更、整包升级与失败回滚的操作记录、原生锁及交接契约见 [runtime-operation-handoff.md](../runtime-operation-handoff.md)。

## 插件预检不阻断宿主

改插件加载、发现、重载或合规检查之前先遵守本节。摘要在 [AGENTS.md](../../AGENTS.md)。与其他文档对插件预检、合规检查或插件版本不兼容的写法冲突时，以本节为准。

插件预检和合规检查是信号，也是合并与发版关卡。可以报错，可以在 CI 中阻断合并，可以阻断发版，可以在调试期写错误日志。

源码启动、源码热重载、打包发行版三种运行形态下，预检失败和版本不兼容都不得阻断宿主启动，也不得阻断宿主重载。版本互不兼容的源码之间联调是开发日常；版本都兼容，就不需要再用源码调试。终端用户只能通过原生界面操作，不可能排查源码。宿主起不来，插件中心也打不开。

宿主必须照常启动。MAS Core 自动取消挂载（禁用）不兼容或无法加载的插件，并记录原因。插件中心显示「因不兼容已取消挂载」及该原因，用户在界面里选择更新或移除。失败的处理单位是这一个插件，不是整个宿主。

暂时读不到或加载失败，不等于已移除。应标记为已取消挂载，并保留注册信息，不得标记为已移除。

## 1. 宿主后端关键链路

| 职责 | 关键文件与符号 |
| --- | --- |
| 启动接入 | `main.py` 调用 `Plugin.initialize()`，绑定 `TaskManager.plugin_expander = Plugin.resolve_script_expander`，并调用 `Plugin.http.bind_app(app)`、`bind_openapi(app)` |
| 生命周期管理 | `app/core/plugin/manager.py::_PluginManager`（加载、启停、依赖树、配置根、HTTP/UI 挂载、`resolve_extra_frontend_pages`、能力变更广播）；`app/plugin/calls.py::CallGate`（在途调用准入与拆卸预检） |
| 实际 SDK 版本 | `app/plugin/runtime/core_version.py`：源码宿主读取 Core `[project].version`，发行安装读取 METADATA；插件登记、合规与环境记录共用实际身份。`effective_core_version()` 是兼容入口，新代码应改用 `current_core_version()`，待 manager 与 uv 调用方迁移后移除。目标提交按其实际声明核对，见[插件环境变更](environment-changes.md)。合并修订分配与发行同步分别由 T20 #2520、T21 #2521 跟进。 |
| 专项运行时注册 | `app/core/plugin/extensions.py::ScriptAdapterRuntime`（`register_initial_type` / `add_type` / `reload_type` / 停用与回滚） |
| 公共 CRUD 与 UI 投影 | `app/api/scripts/{management,users}.py`、`app/api/plan.py`、`app/api/_config_editors.py`（`config_detail_ui`、`config_update_data`、`config_editor_context`、`frontend_session`、`require_frontend_activation`） |
| 插件中心与选项 | `app/api/plugin.py`：`/api/plugin_registry/get`（兼容别名 `/api/plugin/registry/get`）、`/api/plugin_catalog/*`、`/api/plugin_config/*`、`/api/plugin/options/{games,devices,plans}` |
| 网关与静态资源 | `app/api/plugin.py::{dispatch_plugin_http,dispatch_plugin_ui}`、`app/plugin/frontend.py::MountedFrontend`（仅接受 `web` 端 `panelApi === 2` 的 `.js`/`.css` 与 `qt-quick` 端 `.qml`） |
| 实时 OpenAPI 扩展 | `app/plugin/openapi.py::{bind_openapi,extend_script_contracts,extend_game_contracts}` |
| 大型数据升级 | `app/core/config/upgrade.py::upgrade_data`（历史版本段、配置格式转换、专项与游戏插件接手、备份和迁移通知）；`AppConfig.check_data()` 只负责调用 |

### OpenAPI 边界

- 宿主静态生成的 `frontend/src/api/` 仅服务主仓受跟踪契约；改动宿主公共 schema 后按 `bind_openapi` 隔离生成（或确认无插件污染后再更新），严禁手改生成文件。
- 插件 `@plugin_route` 网关 `include_in_schema=False`；`BasePlugin.api_router` 仅影响运行期实时 OpenAPI，不进主仓生成客户端。

### 自动任务配置：运行树之外的数据

L2 选择执行器时交接 L3/L4 运行树，负责运行状态、日志与结果展示。托管及账号配置是另一条链路：主桌面在原 X 锁内使用真实配置，分身按托管与账号租约读取投影。事实源、对象身份和锁仍归宿主；执行器不增加配置授权。

- **任务输入**供任务读取，不回写。宿主管理的基本信息、设备选择与调度设置由拥有者声明。临时补齐设备及它引发的本地信号联动只改分身当前内存，不回传、不落盘。
- **任务结果**在两个自动任务入口使用同一配置模型。普通有类型的持久字段不需要再登记；旧别名、引用、响应式字段及不可完整替换的嵌套文档不能作为结果。运行构造、准备、执行和收尾都沿该边界；候选检查只读取。设置页、原生配置编辑和升级仍走原入口。
- **专用编辑输入**可按需读取，保存须经拥有者的编辑或准备流程。**宿主私有值**不下发；通知地址、Webhooks 与密钥归宿主通知域。已有账号执行输入按原租约语义读取，嵌套配置集合按真实声明仅供读取，只有公开任务输入引用的计划才随租约下发。本标准不把同进程插件当作沙箱。
- 分身仅发送已发布根事务的字段差量，含本次热校验衍生的实际结果改动。宿主复核原对象、原锁，用真实模型提交并回执；类型有损、字段未完整下发或宿主值被更改时明确失败。不回传快照。回执确认内存提交，文件仍由配置层合并保存。

这些声明目前仅供宿主内部使用，不改变公开 SDK。未声明用途的旧 JSON 字符串先保持存量行为：已有周期记录须继续写入，旧专用编辑文档不得绕过准备流程。这段兼容只处理旧编码列，不决定普通字段；等配套插件分别声明结果、专用编辑或宿主私有后移除，不再按插件名、分组名或业务字段加特例。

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
