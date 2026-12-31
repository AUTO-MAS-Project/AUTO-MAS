# 插件开发、联调与维护

AUTO-MAS 主程序仓库维护**宿主运行时、核心 SDK（`plugins/auto_mas_core`）及少量存量内置专项**；所有新专项与已外迁专项都在独立插件仓库中开发，通过插件中心安装并在运行期动态注册。

## 内置与外置边界

| 归属 | 专项 / 计划 | 维护方式 |
| --- | --- | --- |
| **外置插件（默认路径）** | `General`、`MAA`、`SRC`、`Whimbox`、`BetterGI`、`MaaFW`、`M9A`、`MSS`、`MaaEnd`、`ZzzOd`、`BAAH`、`Okww`、`OkNte`、`HSR`（含各插件计划表） | 独立仓库开发，通过 `ScriptAdapterPlugin` + `ScriptTypeDecl` 动态注册，通用编辑器渲染 |
| **工具插件** | [计数器示例](../examples/tool-plugin-template)及外置工具 | 通过 `ToolPlugin` 和 `ToolDecl` 声明独立工具配置，支持声明式表单或自定义面板。 |

通用脚本与通用计划表由 [general_adapter](https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-general) 提供。首次升级会保留托管、计划和队列原件，详见[宿主兼容边界](plugin/host-maintenance.md#3-通用脚本兼容边界)。

## 目录结构

```text
AUTO-MAS/
├── app/                   # 宿主后端、插件运行时与公共 API
├── frontend/src/          # 宿主前端：host/、components/{ui,blocks,declarative}/、views/{configEditor,pluginCenter}/
├── docs/plugin/           # 插件开发专题契约文档与标准类型真源（panel-sdk.d.ts）
├── examples/
│   ├── script-adapter-template/  # 可复制起步的最小专项插件模板
│   └── demo15/                   # 公共 CRUD、配置框架与整面 plan 面板回归样本（直连 panel.saveConfig）
└── plugins/
    ├── auto_mas_core/     # 主仓跟踪的核心 SDK
    ├── maa_adapter/       # 本地联调黄金样板：Vite + Vue 原生整页组合 + extra 全屏子页（.gitignore 忽略）
    ├── src_adapter/       # 本地联调基线：零构建原生面板（.gitignore 忽略）
    └── <monorepo>/packages/<pkg>/  # 多包插件仓库整仓直接放进 plugins/ 即可自动展开（.gitignore 忽略）
```

无论是开发态本地源码联调还是 Runtime 发行包运行，插件统一落在工作根目录的 `plugins/` 下（同 ID 本地源码优先覆盖 `plugins/pypi/` 发行包），SDK 随 `repo/plugins/auto_mas_core/` 更新。

## 插件界面：宿主外壳 + 原生 Vue 整页组合（`panelApi: 2`）

托管、首次设置、账号、计划、独立子页及插件设置统一由宿主外壳（`frontend/src/views/configEditor/ConfigEditor.vue`）承载（新插件统一使用整页或声明式挂载，旧面板仍有 `ConfigBlockList.vue` 兼容入口）：

1. **纯声明式（零前端代码）**：插件不提供页面脚本时，宿主自动按配置 Schema 渲染 `DeclarativeForm`，同时作为插件脚本异常时的整页兜底。
2. **原生 Vue 页面 + 宿主两层零件**：插件在 `ui/manifest.json` 注册 `panelApi: 2` 页面（`.js` + `.css`），组合 `@auto-mas/ui` 原语（`SectionCard`、`PipelineRow`、`AppModal` 等）与 `@auto-mas/blocks` 标准业务块（`BasicInfoBlock`、`ConfigSourceBlock`、`GameBindingBlock`、`ScriptHooksBlock`、`NotifyBlock`、`WebhooksBlock`、`DeclarativeGroup`），也可以写只属于自己的专项部分，并可通过 `surface: "extra"` + `panel.openPage(pageId)` 挂载独立全屏子页。插件不能自建外壳、写队列或自己请求配置。
   `@auto-mas/host` 通过宿主的 `host` 键导出 `usePanel`，带 `frontend/` 构建链的插件统一写 `const panel = usePanel(props.panel)`；零构建插件可直接通过参数使用 `panel`。

原则：
- 新增或外迁专项**不再**往主仓添加静态 `entry.ts` 或手写整页 Vue（SRC / MAA / 奇想盒 / BetterGI / MaaFW 系列 / MaaEnd / 绝区零一条龙 / BAAH 已移出）。
- 插件文案统一放在包内 `i18n/{zh-CN,en-US,ja-JP}.json`（命名空间 `plugins.<id>`），由宿主 `I18nManager` 解析。可另提供 `zh-TW.json`、`de-DE.json`、`sv-SE.json`。
- 插件私有 HTTP（`@plugin_route` / 动态 `api_router`）不运行主仓 `yarn openapi`；面板通过 `panel.request(method, path, body?)` 调用。

## 工具箱插件

[最小示例](../examples/tool-plugin-template/src/example_tool/__init__.py)提供计数、清零和标签更新。每个启用的工具插件在工具箱显示一个 Tab，名称取自插件的本地化显示名。

```python
from auto_mas_core.adapters.tool import ToolDecl, ToolEntry, ToolPlugin


class CounterTool(ToolEntry):
    ...


class Plugin(ToolPlugin):
    tool_type_key = "example_counter"
    decl = ToolDecl(tool_class=CounterTool)


PLUGIN = Plugin
```

- 工具类型键和具体配置类名须保持稳定且唯一。工具页可以直接声明 `ToolEntry` 来使用纯自定义面板。可选的 `config_class` 和 `self.config` 属于插件设置。
- 宿主在 `Config.ToolConfig` 为每个工具管理一个配置实例，持久化到 `plugin_tools.yaml`。配置激活后可用 `self.instances()` 获取本插件所属实例，或用 `Config.ToolConfig[uid]` 读取已知实例。启动时先登记类型，再恢复集合，勿在 `on_enable` 中假定集合已激活。重载成功时保留 UID 和数据。工具在重载中被拆卸且未恢复时，宿主会立即移除工具配置，再次启用时使用默认值。主动停用或卸载也会移除对应配置。启动时，仍有存量工具配置的插件按注册表中的 `info.config_types.tool` 核对。若插件缺失或加载失败，宿主在激活工具配置前报告缺少必需插件，保留原文件供修复后恢复。服务消费者的 `wants` 不会让未配置的工具成为必需插件。
- 在配置类中声明普通分组与触发器。覆盖 `compute_tag` 时保留 `@virtual_field("ui.tag")`，从已有快照返回 `TagItem` 或 `None`。标签随配置提交通知更新，读取期间避免发起外部操作。
- 默认表单与托管页共用渲染器，优先读取 `plugins.<id>.tools.config.<group>.<field>.label`。自定义页在 `ui/manifest.json` 中绑定 `{"surface":"tools","page":"overview"}`，通过面板的 `values`、`saveConfig` 和 `runAction` 操作当前工具配置。自定义页加载失败时回退到声明式表单。
- 宿主用 `GET /api/tool_config/list` 读取条目与标签，`POST /api/tool_config/get` 按 `configUid` 获取详情，`POST /api/tool_config/update` 接收 `configUid` 和局部 `data`。插件页面使用面板桥。插件负责业务流程，操作和后台工作使用宿主管理的触发器或任务组。

## 专题文档导航

- **[插件环境变更、启动与恢复](plugin/environment-changes.md)**：环境变更方案、SDK 配套版本、发行 wheel 与旧档验收，以及分阶段启用边界。
- **[后端与 SDK 契约](plugin/backend.md)**：`pyproject.toml` 元数据、`PLUGIN` 入口、`ScriptAdapterPlugin` / `ScriptTypeDecl`、`ScriptEntry`/`UserEntry`/`PlanEntry`、`UserExpander`、`@plugin_route` 与 `api_router`、包内 i18n。
- **[插件前端架构](plugin/frontend-architecture.md)**（**唯一规范**；与 `ui.md` 冲突时以本文为准）：核心原则「宿主产生页面，专项写出页面」、两层零件、`usePanel` / `useSaveQueue` 纪律、命名与目录、词表与工程红线。
- **[界面与前端面板契约](plugin/ui.md)**：`panelApi: 2` 原生 Vue 整页挂载、`ui/manifest.json`、`extraPages` 独立子页路由、`PluginPanelContext`、`@auto-mas/host` 的 `usePanel`、标准 `build.mjs` 与工程红线。
- **[宿主组件契约](plugin/component-contracts.md)**：`@auto-mas/ui` / `@auto-mas/blocks` 每个公开导出的 props、事件与双向绑定签名；`createCustomControl` 作为可选接口的接管边界与错误码。
- **[宿主维护指南](plugin/host-maintenance.md)**：宿主插件生命周期、动态 CRUD 与实时 OpenAPI、宿主前端路由与注册表中的 manifest 入口和插件图标、通用编辑器与存量内置兼容。
- **[本地联调、验证与发布](plugin/testing-and-release.md)**：本地源码覆盖、宿主回归与合并后配套 wheel 验收、`maa_adapter`（Vite+Vue 黄金样板）与 `src_adapter`（零构建）双下游基线联调、隔离 E2E 与 PyPI 发布。
- **[LogFlow 接入与迁移](../.agents/skills/mas-script-adapter/references/logflow-api.md)**：在 L4 接入日志节点分析，并验证账号运行树和通知。


## 执行会话

宿主支持三类执行位置引用：`main`（主桌面）、`child_session`（桌面分身）和 `local_user:<channel_id>`（Windows 本地多用户会话）。托管的 `execution_session.target`（`ExecutionSessionRef`）默认为 `main`；队列项的 `Info.ExecutionSession`（`QueueSessionRef`）默认为 `inherit`（跟随托管设置），也可显式指定上述任意位置。非临时派发时，若已保存的目标与当前本机模式不符（`mode_stale`），宿主回退到 `main` 并记录 `execution_session_fallback`（`reason="mode_changed"`）。设置页的「打开桌面分身」只建立会话，旧配置中的 `DesktopSession.StartOnOpen` 和 `DesktopSession.Targets` 不会触发任务。原生配置编辑与查看模式（`SCRIPT_CONFIG` / `SCRIPT_VIEW`）始终仅在主桌面打开。

手动通过临时派发入口（`app/execution_session/temporary.py`）启动时，宿主逐项检查能力且不写回常规配置：

- 任一项返回 `"plugin_unavailable"` 时，本次派发直接取消（`launch()` 返回 `None`），不会向主桌面派发任何项目。
- 目标为 `child_session` 时，用户可以跳过不支持的托管，或明确确认在主桌面执行它们。
- 目标为 `local_user` 时，仅接受整队在指定通道运行，不支持跳过不支持项或确认回退主桌面。

专项通过 `ScriptTypeDecl.execution_session_check` 声明能力，同时须在 `supported_modes` 中包含 `TaskMode.AUTO_PROXY`；未声明检查或不支持 `AUTO_PROXY` 时仅在主桌面运行。`context` 仅包含目标执行会话 `session: ExecutionSessionSpec`；检查通过返回 `None`，不支持时仅返回 `"unsupported_config"`。若检查抛错、返回非法值，或插件不可用／忙（`PluginBusyError` / `PluginPrecheckError`），宿主记为 `"plugin_unavailable"`。宿主在等待会话登录前检查一次，取得托管 X 锁后复查。检查在只读配置作用域内运行；涉及磁盘访问时返回一个无参数同步探测函数，由宿主移到工作线程执行，并在等待方取消时等待探测退出。

```python
def execution_session_check(script, context):
    if script.game.game_id != "-" and not _is_client_game(script):
        return "unsupported_config"
    return None
```

依赖当前配置但不适合在目标会话运行时，返回 `"unsupported_config"`。若共享安装目录需要在主进程按完整配置计算槽位占用，可声明 `execution_session_used_slots(script, selected: frozenset[str]) -> set[int]`，宿主在校验账号租约后调用并仅下发占用编号。

### 子执行器边界与 `is_worker()` 契约

脚本和账号执行器已在选定会话内运行，插件业务编排只写一套逻辑，直接调用本地进程、窗口与设备接口，并保持模块导入无副作用（执行器导入插件时不会启动主程序的定时器或读取完整宿主配置）。外部子进程须通过 `auto_mas_core.utils.ProcessRunner` / `ProcessManager` 启动，以便纳入子执行器内的 `TaskProcessScope` 并在停止或断连时回收。升级旧插件时删除旧的分身动作转发、进程目标判断和托管运行组中的会话字段。

宿主在子执行器中自动代理或屏蔽框架层差异：

- **已由宿主代理**：`History.record`（仅本租约账号、忽略附件）、允许范围内的 `Notify` 调用、`Downloads`（经 `prefetch_paths` 与远端下载协调）、`GameMaintenance.get_active`、任务树状态镜像、账号租约与引用计划（`account_scope` / `account_group_scope` / `account_game_scope` / `used_slots`）、客户端游戏互斥票与本地控制器挂载、受管配置读写与显式事务、`TASK_NOTICE` 及安装恢复事件上报。
- **子执行器限制**：仅支持客户端游戏（`game.info.type == "client"`），不支持模拟器游戏；`Config` 为受限视图（仅内存挂载当前托管与租约账号／引用计划，`managed_configs_loaded()` 与 `script_config_loaded_intact()` 恒为 `False`）；`Plugin` 为只读视图（仅开放 `services.get` / `require` / `list_services` / `accepting`，拒绝生命周期和管理操作）；宿主会按 `requires` / `wants` 装配依赖的非游戏服务插件（跳过 `GameAdapterPlugin`），但不挂载工具页。

任务取得配置后可在任意阶段修改并显式提交。字段赋值按当前 Task 暂存，`commit()` 和 `update()` 在调用处返回或抛错。跨账号回滚、文件保存和子会话视图范围见[自动任务配置](plugin/host-maintenance.md#自动任务配置运行树之外的数据)。

`auto_mas_core.execution_session.is_worker()` **严格限定**用于两类场景：

1. 工具插件或可选服务提供者在访问 `instances()` 或仅主桌面可用的本机资源前判断是否跳过；
2. 专项插件配合 `execution_session_prepare` 跳过已在主进程完成的本机安装更新或恢复。

不鼓励专项插件在执行路径中使用 `is_worker()` 对上游程序做会话差异预检或分叉常规业务语义。

### 主进程准备钩子与预览工具

需要在主桌面完成安装等准备时，声明可选的异步 `execution_session_prepare(script: TaskScriptItem, config: ScriptEntry) -> None`。宿主仅在非主会话路径调用：先取得会话租约，再取得托管 X 锁、复核能力并完成预下载，随后在插件进程作用域内调用该钩子（期间可通过 `prefetch_paths` 读取本轮预下载副本），准备成功且未取消才启动子执行器；主会话沿用插件原准备流程。钩子与子执行器调用共用进程监管及停止确认，失败或取消不会启动子执行器。预下载仍只负责下载。插件须在钩子内持有原安装目录占用并在完成后释放，子执行器重新取得占用并核对当前安装；未确认停写时仍使用原延迟释放机制。回调只在主进程运行，不序列化或下发凭据。

本机预览工具从 `auto_mas_core.execution_session` 导入 `connected_session_id`、`desktop_frames` 和 `SessionUnavailable`。这两个预览接口目前仅读取桌面分身（`child_session`）连接，不含本地多用户（`local_user`）。先读取当前连接，按需拉取帧，面板关闭时关闭异步生成器。预览不会主动发起登录。远程 Web 的交互留待后续设计。

### 主桌面与非主执行会话的通知契约

主桌面与非主执行会话（`child_session`、`local_user`）均可通过 `auto_mas_core.notify.Notify` 调用 `send_global`、
`send_user`、`send_statistics`、`push_proxy_result` 与 `send_notice`。
用户通知与统计通知在子执行器内只能传入当前执行租约内的账号；全局通知和统计策略由宿主解析。
`system_timeout_seconds`、`attempts`、`retry_delay` 和 `compact_summary`
按各方法的签名透传。子执行器的代理结果报告使用宿主任务与默认模板；自定义结果模板、
自定义签名分隔和 `send_test_notification`、`test_webhook` 仅主桌面支持。

## 专项历史与可选录制

历史 API 接受专项手写的 `HistoryWrite`。日志、统计、截图和视频的归属由专项确定，宿主负责持久化、检索、附件访问、容量管理与备份。LogFlow 不触发图像或视频采集。无账号归属的异常不请求回放。

1. 专项在 `wants` 中声明 `"obs.save_replay"`。每次最终失败时查询 `Plugin.services.get("obs.save_replay")`，避免缓存停用或重载前的方法。没有服务时继续原有流程。成功、重试中、主动停止或资源准备失败时跳过。
2. 日志可能在准备模拟器时就已创建。用脚本进程是否实际启动、还有无重试和用户是否中止来判断能否请求回放。确认最终失败后，在停止进程前用受管任务请求服务，在历史归档前等待。调用可能抛异常，即使声明了 `wants` 也要隔离服务失败，并向上传播任务取消。返回值为 `None` 或提供 `path: Path`、`archive_mode: Literal["copy", "move"]` 的对象。按结构消费，不导入 OBS 包。
3. 每次尝试的失败截图按日志节点 UID 关联到对应失败记录，重试成功或取消时不沿用前次截图。专项将回放服务的成功结果作为 `HistoryAttachmentInput(path=replay.path, kind="video", role="failure_replay", display_name="失败回放", archive_mode=replay.archive_mode)` 追加到本次最终错误记录。`copy` 保留原视频，`move` 在归档并提交后尝试移除未被替换的原件。配额拒收、取消或清理失败时不要自行删除源文件。
4. 按原顺序逐条 `await History.record(record)`，由 `auto_mas_core` 导入 `History`。`auto_mas_core.host.core_history.HistorySaveError` 的 `record_saved=True` 表示记录已入库，仅部分内容失败。逐条报告错误并继续，避免重发整批。

非主执行会话内由 SDK 自动切到 `HistorySession.record`。在 L4 账号执行范围内调用，宿主按租约核对运行标识、重建账号和脚本名，忽略本地附件路径。子执行器写入失败时保留记录 ID、入库状态和错误阶段，宿主本机路径不随异常返回。子执行器不挂载工具页；宿主会按 `requires` / `wants` 导入依赖的非游戏服务插件（跳过 `GameAdapterPlugin`），请避免在模块导入时读取仅主桌面可用的服务（如翻译管理器）。工具与服务插件应在访问 `instances()` 或仅主桌面本机资源前检查 `auto_mas_core.execution_session.is_worker()`；`is_worker()` 的完整边界见上文「[子执行器边界与 `is_worker()` 契约](#子执行器边界与-is_worker-契约)」。

旧专项暂可调用 `begin_user_history_capture()`（已弃用的空实现）和 `save_user_history()`（仅保存传入的记录）。移除两处调用并按上述流程替换即可。待受支持专项全部迁移后再删除兼容入口。

工具标签只读当前缓存。运行态变化可调用 `config_manager.runtime_committed(entry)` 通知页面刷新，字段修改照常 `commit()`。与宿主前端通信沿用插件中继。访问本机外部应用的 WebSocket 可用 `await auto_mas_core.local_socket.connect_local(port)`，只允许回环地址根路径，不跟随重定向，调用方须在 `finally` 关闭连接。
