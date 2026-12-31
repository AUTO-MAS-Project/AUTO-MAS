# 插件宿主维护指南

本篇面向主程序维护者，说明宿主后端与宿主前端承接外置插件的关键模块、契约边界和存量内置专项兼容点。

插件前端唯一规范见 [frontend-architecture.md](frontend-architecture.md)；与本文冲突时以架构文为准。宿主从注册表读取插件 manifest 的 `bindings` 和包图标，局部面板专项仍可使用 Python 注册的托管和计划类型；宿主通过 `host` 键为 `@auto-mas/host` 注入 `usePanel`。

跨进程插件批次、源码热更、整包升级与失败回滚的操作记录、原生锁及交接契约见 [runtime-operation-handoff.md](../runtime-operation-handoff.md)。

## 1. 宿主后端关键链路

| 职责 | 关键文件与符号 |
| --- | --- |
| 启动接入 | `main.py` 调用 `Plugin.initialize()`，绑定 `TaskManager.plugin_expander = Plugin.resolve_script_expander`，并调用 `Plugin.http.bind_app(app)`、`bind_openapi(app)` |
| 生命周期管理 | `app/core/plugin/manager.py::_PluginManager`（加载、启停、依赖树、配置根、HTTP/UI 挂载、`resolve_extra_frontend_pages`、能力变更广播）；`app/plugin/calls.py::CallGate`（在途调用准入与拆卸预检） |
| 实际 SDK 版本 | `app/plugin/runtime/core_version.py`：源码宿主读取 Core `[project].version`，发行安装读取 METADATA；插件登记、合规与环境记录共用实际身份。目标提交按其实际声明核对，见[插件环境变更](environment-changes.md)。合并修订分配与发行同步分别由 T20 #2520、T21 #2521 跟进。 |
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

主桌面与子会话都在取得配置及相应权限后使用原生 API。候选会话探测 `execution_session_check` 只读。任务受理后，构造、检查、准备、执行、重试、停止检查和收尾都可以提交。字段的输入、结果等标注不决定写权限。

- 普通热态字段赋值只暂存。由产生修改的 Task 调用 `await entry.commit()`。普通提交逐项处理，汇总错误时合法项可能已经生效。收尾 Task 不会替主流程提交，也不自动提交自身的暂存。
- `await entry.update(other)` 按冷态对象及各分组的 `model_fields_set` 确定写入范围。可传自行构造的同类对象，也可用 `entry.validate_update(data)` 补齐校验所需的值。补齐的字段只有在显式赋值后才参与写入。
- 成组派发时，`account_group_scope` 已在宿主取得账号排他锁。将返回的账号映射设为 `group_entries` 后复用 `lock_user_group()`，退出时清空映射。对已持锁账号再次调用 `try_lock_x()` 会失败。
- 跨账号修改需要一起成功时，在同一 `account_group_scope` 中用 `async with config_manager.transaction()` 包住各次提交。每次提交当场运行校验和信号，最外层正常退出才发布。事务须在归还账号前结束。归还账号时仍持有该账号的事务会被中止，子会话中的该 Task 也无法继续提交。事务持有宿主配置执行入口，避免在其中等待游戏操作或其他写入任务。
- 本次托管的状态、当前账号、进度和日志同样在宿主运行树上修改。事务或观察回调失败时，这些修改随对应边界回滚。运行清单和账号身份仍由调度器确定。
- 配置联动在宿主登记。`entry.connect()` 绑定的实例回调在原生信号点执行，提交会等待异步回调完成。回调读到本次修改的工作区，抛错由宿主按原有事务规则处理。需要等根事务成功后再做的事，使用 `config_manager.on_commit()`。
- 专项中依赖宿主资源的异步配置方法可以从 `auto_mas_core` 导入 `host_operation` 标记。方法应声明具体的参数和返回类型。子会话只传实参，宿主在对应配置实例上调用该方法。传入受管配置分组时，宿主按当前租约解析原分组。如果只能访问部分字段，请单独传入所需的可见值。
- `await config_manager.flush()` 由宿主检查事务状态，事务内拒绝，事务外返回实际保存结果。传入 `written` 时，只回填本次实际写入且在租约内的持久化根路径，部分失败也保留已写入项。子执行器退出时只清理自身的运行数据，不会替专项调用宿主的全量保存。
- `iter_persist_roots()` 和 `persist_path` 由宿主返回本次授权的持久化根及其路径。`config_manager.export(target)` 是整库明文备份，任务租约没有整库权限，宿主拒绝并返回 `PermissionError`，不会创建空备份。受管根的文件与引用池登记也由宿主维护，任务租约不能更改。导出受管对象的可见数据使用 `model_dump()`。
- 执行协议 v3 通过连接、租约、节点和执行者标识定位宿主对象。子会话的配置接口只转发请求和返回结果。宿主读取字段、计算虚拟值（含设备期望）、校验、提交、回滚、保存并决定集合成员和顺序。取消提交后，尚未应用的暂存仍归原执行者。断连时如果无法确认操作结果，不要自动重发。
- 显式使用 `execution_gate()` 时，宿主在同一执行者上取得入口。门内可独立提交，已发布事务的 `on_commit` 等到最外层释放入口后执行。
- 实例订阅、类订阅和事务回调都在宿主登记，宿主按原生顺序派发、等待和处理异常。专项运行时传入的函数以引用登记，宿主通过反向调用访问原函数捕获的变量。函数内的配置操作仍逐次转发给宿主。同一专项为同一配置类或实例登记过的命名函数按宿主原声明处理，重复订阅和解订均作用于宿主原接收者。
- 按类订阅只传类型，宿主按实际发送者的租约投递事件。`send(sender=..., event=...)` 在宿主派发，事件须来自同一配置节点。只能手动派发可见的普通字段或自有集合的事件。宿主根集合、账号名单和运行树集合的结构事件随真实操作产生，避免单独通知触发资源复制或清理。
- 通过条目或 `config_manager.write_trigger()` 发出的触发器命令在宿主受理。`collect_trigger_tasks()` 在实际受理时收到编号，事务回滚不产生回执。任务计数和取消状态只覆盖可见配置。
- 宿主区分事务的发布结果和后续动作的错误。例如，触发器在发布后因账号锁拒绝启动，配置和运行状态仍然提交，执行提交回调后再向调用者报告错误。此时重试整笔事务可能重复执行已生效的操作。
- 连续遍历一次从宿主取得可见成员和顺序。跨异步等待或写入后，剩余位置按原编号向宿主解析，跳过已删除项。普通线程可以在两次取值之间阻塞，首项后的成员逐个向宿主确认。事务内可分别读取集合的 `data` 和 `effective.data` 来比较已发布成员与当前工作区。工作区引用只在相应事务内使用。
- 专项在子进程自行构造并激活的临时对象没有宿主租约。宿主事务只回退受管对象，无法撤销这些临时对象已经执行的本地提交。
- 集合观察者按实例句柄区分同一 UID 的多次重建。观察回调中读取的成员和顺序对应当次事件，回调结束后以当前配置为准。不要把回调中的成员引用当成长期有效的句柄。
- 账号按租约挂载，计划按可见引用装配。禁止把 `script.users` 的局部视图当作全部账号覆盖。通知地址、密钥及宿主私有依赖留在宿主。临时补齐的设备绑定只在当前执行现场使用。
- 窗口与设备操作在选定会话执行。配置校验、持久化及配置联动在宿主执行。依赖现场的业务值应作为明确的输入提交。可变字段仍需复制、修改并整字段赋值。

## 2. 宿主前端关键触点

| 职责 | 关键文件与符号 |
| --- | --- |
| 原生挂载运行时（`src/host/`） | `frontend/src/host/installHostRuntime.ts`（注入 `globalThis.__AUTO_MAS_HOST__`，含 `host` 键）、`hostRuntime.ts`（DOM 脚本加载与样式引用计数）、`usePluginUiRuntime.ts`（`PluginPanelContext` 与 `saveConfig` 排队入口）、`panelRuntime.ts`（导出 `usePanel`）、`PluginUiMount.vue`（异常捕获与自动降级） |
| 宿主共享原语（`@auto-mas/ui`） | `frontend/src/components/ui/index.ts`（`SectionCard`、`PipelineRow`、`AppModal`、`PathPickerField`、`FieldLabelWithHint`、`ScriptHardTimeoutField`、`ScriptRunLimitField`、`ProgramUpdateSettings`、`UpdatePackageMode`、`MirrorCdkStatusHint` 等） |
| 宿主标准业务块（`@auto-mas/blocks`） | `frontend/src/components/blocks/`（`BasicInfoBlock`、`ConfigSourceBlock`、`GameBindingBlock`、`ScriptHooksBlock`、`NotifyBlock`、`WebhooksBlock`、`DeclarativeGroup`） |
| 通用编辑器外壳 | `frontend/src/views/configEditor/{ConfigEditor.vue,useDeclarativeConfigEditor.ts,PluginUserAdd.vue}`（`ConfigBlockList.vue` 为未迁整页的存量面板兼容入口） |
| 插件中心 | `frontend/src/views/pluginCenter/{PluginsView.vue,PluginSettingsPage.vue,installed/,market/,updates/,settings/,components/}` |
| 声明式引擎 | `frontend/src/components/declarative/{DeclarativeForm,DeclarativeField,DeclarativeControl,DeclarativeOrderedSelect,DeclarativeTable}.vue`、`declarativeI18n.ts`、`useDeclarativeOptions.ts`、`useDeclarativeActions.ts` |
| 路由解析与独立子页 | `frontend/src/modules/scripts/scriptEditorRoutes.ts::{genericEditorRoutes,pluginEditorRedirects}`（含 `GenericScriptSubPage` 与 `GenericUserSubPage`） |
| 外置专项元数据 | `frontend/src/core/plugins/usePluginScriptTypes.ts` 读取注册表，`frontend/src/core/plugins/pluginScriptTypes.ts` 使用 `frontend.bindings[].scriptType` / `planType`、`providedScript` 和 `iconPng`（包内 `auto_mas_icon.png`）。Web 面板要求 `panelApi === 2`。 |
| 计划类型接入 | `frontend/src/modules/plan/planTypeRegistry.ts::{getPlanTypeOption,getAvailablePlanTypes}`、`frontend/src/modules/plan/components/PlanEditorBody.vue` |

## 3. 通用脚本兼容边界

`general_adapter` 注册 `GeneralConfig` 和 `UniversalPlanConfig`，提供脚本、账号和计划面板。新安装按需启用。升级时按发行清单与活动配置检查插件，保留用户的停用选择。`backup/migrations/legacy-general-plugin/` 只保留首次转换前的托管、计划和队列单文件原件（JSON 或 YAML），重试不会覆盖首次副本。更早的分目录存档由升级前的通用备份流程 `preserve_pre_upgrade` 按白名单留存。

宿主保留旧编辑地址和 OpenAPI 模型。托管、账号、计划的查询和创建响应从同一份已过滤的 API 数据生成新旧两种字段。旧客户端仍能读取 `Info` 等分组、固定计划值 `Fixed` 和 JSON 字符串形式的标签。大写字段只在响应时生成，写入和存档沿用插件模型。新面板与列表优先读取小写字段。

`UniversalPlan` 仍是创建通用计划的别名。创建 `UniversalPlanConfig` 时，宿主始终核对所属托管、运行锁和适配器，再写入归属。移除旧存档的字段映射不影响这些检查。其他计划保留自己的配置值，忽略旧请求附带的 `scriptId`。

新建向导通过 `general.template.v1.import` 导入模板。下表列出旧客户端仍可使用的转发入口。停止支持旧客户端后，清理相应端点、`_GENERAL_READ_MODELS` 兼容投影和仅为旧接口保留的四个 `general.*` 服务。通用脚本插件仍直接使用 MaaFW 的探测与导入服务，退场时只删除这两个宿主转发入口。

| 旧功能 | 兼容服务 |
| --- | --- |
| 分享检查与上传 | `general.template.v1.inspect`、`general.template.v1.upload` |
| 计划配置状态 | `general.plan.v1.days` |
| 本机日志预览 | `general.logs.v1.preview` |
| `/api/scripts/project-hint/detect` | `maafw.project.v1.detect_path` |
| `/api/scripts/project-hint/import` | `maafw.project.v1.reimport` |

旧日志预览仍需原有本机鉴权。新面板由用户在浏览器选择日志，只有点击调试才把输入交给插件处理。

仅在开发环境直接运行当前源码、没有外部发行清单时，求解器可以读取带 `pending` 的内置清单，且只计算已发布的迁移节点。固定提交、暂存目录和生产环境仍要求完整的发行清单。发行查询用 `catalog --fallback` 回退到本地时，仍与预置包构建一样要求本地清单已封版。

- 问题包诊断目录白名单：`frontend/electron/services/issueReportCore.ts::ADAPTER_DEBUG_SUBDIRS`（目前仍由宿主侧统一维护）。
