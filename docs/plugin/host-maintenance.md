# 插件宿主维护指南

本篇面向主程序维护者，说明宿主后端与宿主前端承接外置插件的关键模块、契约边界和旧配置兼容点。

插件前端唯一规范见 [frontend-architecture.md](frontend-architecture.md)；与本文冲突时以架构文为准。宿主从注册表读取插件 manifest 的 `bindings` 和包图标，局部面板专项仍可使用 Python 注册的托管和计划类型；宿主通过 `host` 键为 `@auto-mas/host` 注入 `usePanel`。

跨进程插件批次、源码热更、整包升级与失败回滚的操作记录、原生锁及交接契约见 [runtime-operation-handoff.md](../runtime-operation-handoff.md)。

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

## 3. 通用脚本与存量配置

通用脚本由 `general_adapter` 注册。托管、账号、计划面板分别绑定到 `General` 的托管与账号入口和 `UniversalPlanConfig` 计划入口。宿主通过插件注册表发现这些入口。插件停用时保留原始配置，旧编辑地址仍转到通用编辑器。

- `res/version-plugins.json` 登记包名 `auto-mas-general-adapter`、配置类型 `GeneralConfig` 和 `UniversalPlanConfig` 及版本补装项。`tests/plugin_acceptance/packages.toml` 同步登记真实包。
- `app/core/config/upgrade.py` 在迁移旧格式前备份原始文档。配置字段转换、运行和计划轮换由插件负责。
- 需要绑定托管的计划继承 SDK 的 `ScriptPlanEntry`。宿主通过 `providedScript.planRequiresScript` 提示前端选择同类型托管，后端校验所属托管并保护正在使用的计划。
- 计划面板需要编辑某一天的原生配置时，在 `info.supported_modes` 提供 `ScriptConfig`，调用 `panel.startNativeSession('config', day)`。宿主取回读的所属托管，按 `default` 用户派发，把 `plan_id` 和 `plan_day` 写入该用户的 `params`。插件在下发前校验归属、日期和锁，只在明确保存时更新对应模板。
- 本机日志预览仍由宿主校验来源和短期凭据，读取与格式判定交给插件。插件通过包根目录的 `issue-report.json` 声明问题包诊断目录，由 `app/plugin/runtime/issue_report.py` 校验。通用脚本没有固定诊断目录，无需声明。
- 通用脚本与其他脚本专项一样按需安装，不列入新装预置项 `presets`。升级时按托管或计划表类型补装，尊重用户的停用选择。
- 新建面板的分组由 `ScriptTypeDecl.creation_group` 声明，宿主透传 `providedScript.creationGroup`。未声明的旧插件沿用 MFW 家族判断，其余放入专项分组。
- `UniversalPlanConfig` 是存档类型名，继续保留。`UniversalPlan` 和 `consumer=universal` 仅兼容旧客户端。待支持范围内的客户端全部改用注册表中的计划类型和所属托管、旧请求回归用例可退役时，移除管理器中的兼容分支。
- 创建向导导入配置中心模板、校验本机日志预览凭据仍由宿主发起。模板检查与上传、目录探测与项目转换、日志规则调试、计划日期状态只走插件面板接口，校验面板挂载和目标。仅通用脚本托管面板获得 `panel.shareAuthorization`。授权操作与主题商店共用宿主队列，轮到请求执行时再次校验挂载和写入权限。离开页面时由宿主排队撤销本次挂载发起的待确认授权。后端按面板标识隔离待确认的设备码，授权成功后的登录状态仍然共享。
- 日志规则调试通过 `auto_mas_core.utils.debug_pattern_isolated` 在独立进程执行，超时即终止。帮助文档由插件在构建时渲染，面板按需读取对应主题。
