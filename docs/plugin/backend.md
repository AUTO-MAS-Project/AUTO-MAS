# 插件后端与 SDK 契约

本篇说明外置专项适配器插件的包元数据、生命周期、类型注册、配置与计划模型、任务执行及私有 HTTP 契约。

## 1. 包发现与元数据

宿主 `app/plugin/runtime/discover.py` 扫描 `Config.plugins_path`、`Config.source_path / "plugins"` 以及已安装发行包；同 ID 的本地源码包优先覆盖发行包。

`app/plugin/runtime/markers.py::detect_plugin_marker` 与 `app/plugin/runtime/metadata.py::parse_plugin_keywords` 校验插件标记，并由 `app/plugin/runtime/discover.py` 要求：

- `keywords` 必须包含 `auto-mas-plugin` 和唯一合法的 `auto-mas-id:<plugin_id>`（共用库使用 `auto-mas-library`）。
- 声明对 `auto-mas-core` 的依赖。
- 打包配置必须纳入 `i18n/*.json` 和 `ui/*`（含构建子目录，如 `ui/**/*`）。

```toml
[project]
name = "auto-mas-example-adapter"
version = "0.1.0"
requires-python = ">=3.12"
dependencies = ["auto-mas-core==5.10.0b1"]
keywords = ["auto-mas-plugin", "auto-mas-id:example_adapter"]

[tool.setuptools.package-data]
example_adapter = ["i18n/*.json", "ui/*", "ui/**/*"]
```

上面的版本仅作格式示例，发包时替换为实际验证的 SDK 版本。快速迭代期间，维护范围内的插件须为每个受支持的开发修订和发行 SDK 分别发包、验包，并检查实际 wheel 的 `Requires-Dist` 精确匹配目标 SDK；仍支持旧 SDK 时切换目标须提升插件主版本，旧线继续维护。规则和切换前置见[插件环境变更](environment-changes.md)。

## 2. 入口类与生命周期

包顶层 `__init__.py` 必须导出继承 `BasePlugin` 的 `PLUGIN` 类。专项适配器继承 `ScriptAdapterPlugin`。宿主兼容性由发行包声明的 `auto-mas-core` 依赖和实际目标 SDK 决定。历史插件仍可携带 `PLUGIN_API_VERSION`，宿主与 Check 会忽略该声明。

```python
# src/example_adapter/__init__.py
from .plugin import ExampleAdapterPlugin

PLUGIN = ExampleAdapterPlugin
```

`BasePlugin` 支持的核心声明与钩子：

- 依赖与能力：`requires`、`wants`、`provides_services`、`config_class`、`api_router`。
- 生命周期钩子：`pre_unload()`、`teardown_blockers()`、`on_enable()`、`on_reload()`、`on_disable()`、`on_unload()`、`on_teardown()`、`on_fail_cleanup(...)`。
- 宿主在途调用由 `app/plugin/calls.py::CallGate` 保护；重载与停用前会对整棵依赖树调用两轮 `teardown_blockers()`，任一返回非空即拒绝操作。
- 重载预检被拒绝时保留全部配置。重载结束时，宿主会移除本次已拆卸且未恢复的扩展所登记的托管、计划表、游戏或工具配置，包括因上游失败而跳过恢复的下游。已恢复分支保留原配置，失败分支保留下次启动的启用意图。
- **禁止**在模块导入期触发宿主初始化或持有无法在 `on_disable` / `on_unload` 释放的全局资源。

## 3. SDK 导入边界与 `ScriptTypeDecl`

插件统一从 `auto_mas_core` 导入宿主能力，不直接耦合宿主内部私有模块：

- 顶层导出（`auto_mas_core`）：`BasePlugin`、`ScriptAdapterPlugin`、`ScriptTypeDecl`、`ScriptEntry`、`UserEntry`、`PlanEntry`、`PluginConfig`、`ui`、`select`、`UiVisibility` 等（新插件配置模型不再声明 `ui_blocks` / `HostBlock` / `DeclarativeBlock` / `PluginBlock`）。
- 配置框架原语（`auto_mas_core.host.config`）：`ConfigEntry`、`ConfigGroup`、`ConfigCollection`、`ConfigTableColumn`、`ref` 等。
- 执行器基类（`auto_mas_core.adapters.script`）：`UserExpander`、`ModeWorker`、`AutoProxyWorker`、`ScriptConfigWorker`、`ScriptViewWorker`。
- 宿主单例服务（`auto_mas_core.plugin`）：`Plugin.services`、`Plugin.http`。

```python
from auto_mas_core import ScriptAdapterPlugin, ScriptTypeDecl, TaskMode


class ExampleAdapterPlugin(ScriptAdapterPlugin):
    script_type_key = "Example"
    decl = ScriptTypeDecl(
        script_type=ExampleScriptConfig,
        user_type=ExampleUserConfig,
        plan_type=ExamplePlanConfig,  # 可选：无专项计划表时省略
        expander_class=ExampleExpander,
        supported_modes=(TaskMode.SCRIPT_VIEW,),
        restore_pools=RESTORE_POOLS,  # 可选：配置恢复池
        execution_session_check=check_session,  # 可选：非主执行会话能力校验
        execution_session_used_slots=used_slots,  # 可选：主进程计算共享安装槽位
        execution_session_prepare=prepare_session,  # 可选：非主会话启动前的主进程准备
    )
```

`app/core/plugin/extensions.py::ScriptAdapterRuntime.system_enable` 按启动、运行时启用、重载分别调用 `register_initial_type`、`add_type`、`reload_type`，并在失败时回滚。

游戏相关的 `ScriptTypeDecl` 声明仅保留 `supports_mod_avd`。游戏可选范围、显隐及校验由当前配置字段定义表达；设备期望来自各级 `game.expect` 只读虚拟字段。托管不接受继承值，账号以 `"@parent"` 显式继承父设备，`"-"` 表示未选择。

原生会话收尾时可读取 `task_info.native_config_action`：`save`、`close`、`timeout` 来自首次停止请求，旧客户端省略该字段时取 `None`。

## 4. 配置模型、计划表与配置恢复

- **托管与账号**：分别继承 `ScriptEntry` 与 `UserEntry`，沿用配置框架的字段声明、事务、`lock_x` / `commit`、脱敏字段与 `legacy(...)` 迁移机制。
- **插件计划**：继承 `PlanEntry` 并挂到 `ScriptTypeDecl.plan_type`。
  - 宿主 `AppConfig.add_plan` 从 `Config.PlanConfig.entry_types` 按**插件计划类名**解析类型（因此配置类名属于持久化契约，不可随意改名）。
  - 账号侧通过 `ref(...)` 关联计划；`del_plan` 的插件分支由 `ref` 信号自动处理引用重校验与锁，`/api/plugin/options/plans` 按已登记的 `PlanEntry` 类型过滤下拉选项。
- **配置恢复**：将恢复池声明在 `ScriptTypeDecl.restore_pools`，由宿主 `Plugin.use_script_restore_pools` → `AppConfig._using_restore_service` 接管，通用端点固定为 `/api/scripts/backup/{list,ensure,restore,preview,file}`。
  - `editor_scope` 决定恢复管理分组所在页面：`user` 位于账号配置页末尾，`script` 位于托管配置页末尾；没有对应恢复池时不显示。池的 `kind` 表示恢复内容类别，不决定页面层级。三态账号池可以恢复共享来源的备份，不等于声明了独立的托管级池。

## 5. 任务执行（`UserExpander`）

宿主 `app/task/script_expander.py` 将插件托管派发到 `Plugin.resolve_script_expander`，按 `ScriptTypeDecl.expander_class` 实例化 `UserExpander`，并根据任务模式（`AutoProxy` / `ScriptConfig` / `ScriptView` 等）选择对应 `ModeWorker`。

- 涉及非主执行会话（桌面分身／本地多用户）时，必须通过 `auto_mas_core.utils.ProcessRunner.run_process()` 或 `ProcessManager.open_process()` 拉起外部进程，并在收尾时 `await manager.kill()`，不要直接用裸 `subprocess` 启动（子执行器通过 `TaskProcessScope` 统一跟踪并在停止或断连时回收）。执行会话能力、主进程准备与 `is_worker()` 边界见[插件开发、联调与维护](../plugin-development.md#执行会话)。

### 单次托管进程归属

Windows 直接托管脚本可在当前任务的进程作用域内选择 `await manager.open_process(program, *args, owned_tree=True)`。宿主在恢复启动线程之前把进程归入任务 Job 和本次启动的专用 Job；即使启动器先退出，后代仍属于本次启动。`owned_tree` 默认 `False`，原有调用及平台行为不变。该选项只支持直接拥有的普通进程，不与 `elevated=True`、`breakaway=True`、`owned=False` 或 `target_process` 混用；没有当前任务或平台不支持时明确报错，不自动提权或回退到另一种启动方式。专用 Job 禁止子进程显式脱离；应用若需要脱离该进程组（例如通过 `CREATE_BREAKAWAY_FROM_JOB`），不支持使用此选项。普通托管 Job 原有脱离策略不变。

结束一次账号运行时调用并等待 `manager.kill()`（或 `manager.clear()`）。选择本选项后，两者须确认专用 Job 内全部进程退出才释放归属；`manager.is_running()` 只反映根或目标进程，不能代替收尾确认。`manager.owned_tree_pending` 为真或收尾抛出 `auto_mas_core.utils.ProcessCleanupUnconfirmed` 时，不应恢复仍可能被该进程使用的原生配置，也不应派发下一账号或重试。保留现有任务失败和外层收尾流程，不按安装路径或进程名扫杀其他实例，不用整个任务作用域的强制关闭替代单次收尾。

迁移已有适配器时，只在确需拥有本次直接启动的整棵进程树的路径启用。调用新参数的插件应依赖首次发布此契约的 Core SDK 版本，并按相应 `sdk/v*` 标签联调；不能在旧 SDK 下捕获参数错误后继续按路径扫杀。普通 SDK 变更按 [SDK 开发修订与发行 CI](sdk-version-ci.md) 标记 `sdk-change`，不手工改版本号。

### 显式设备参数与归属

L2 锁住托管并为 L3 准备 `DeviceHandle | None`，L3 通过 `build_worker(user, config, *, device=None)` 交给 L4。句柄只转发设备操作并补入凭据，不管理配置或订阅生命周期。

脚本配置与只读查看按专项声明的模式直接调度。共享目标传托管 UUID 和 default，独立与原生目标均传实际账号 UUID。查看与编辑使用同一目标选择规则。

L2 持有托管资源至 L3 完整结束，L3 持有独立账号资源至 L4 必要收尾完成；继承传同一个句柄，不重新订阅、不增加引用计数。未选择或设备信息不齐传 `None`，接收层按业务在 `prepare()` 中处理。配置编辑和查看始终传 `None`。

独立申请使用本次 `TaskItem.uid` 作为任务根，单次票据仍由 `GameManager.subscribe()` 签发。同根互斥申请及跨根等待环由框架拒绝，错误保留真实原因。不得通过新造任务根或复用父票据规避冲突。

批量锁定、多账号合并执行和结算留在专项插件内部，基类仅提供逐账号流程。手动游戏客户端更新使用普通 `SCRIPT_CONFIG` 和专项自己的参数及执行器，不使用框架维护协议。

## 6. 私有 HTTP 与安全边界

插件提供 HTTP 接口有两种方式，均**不通过主仓 `yarn openapi` 生成静态客户端**：

| 机制 | 注册方式 | 路由与 OpenAPI | 典型用途 |
| --- | --- | --- | --- |
| **插件网关** | 在插件类方法上使用 `@plugin_route("/path", methods=["GET"])` | 由 `app/api/plugin.py::dispatch_plugin_http` 挂在 `/api/plugin/<plugin_id>/path`（`include_in_schema=False`） | 声明式 `select(option_source=...)` 所需的 `GET /options/<name>`；`panelApi: 2` 原生页面通过 `panel.request(...)` 调用的私有接口 |
| **动态路由器** | 在 `BasePlugin.api_router` 返回 FastAPI `APIRouter` | 由 `HttpRegistry.mount/unmount` 随插件启停动态增删并失效 OpenAPI 缓存 | 复杂多路由面板接口或旧路径兼容挂载（实现见 `app/plugin/http.py`） |

> **安全红线**：`usePluginUiRuntime.ts` 转发 `panel.request` 时携带 `X-Plugin-Ui-Provider`、`X-Plugin-Ui-Activation`、`X-Plugin-Ui-Page`，且在锁定态仍允许转发 `GET` 和 `POST`。因此**插件自有写端点必须自行校验授权、目标资源归属与配置锁**，不得假设宿主运行时已经拦住所有写请求。

**本机工具端点**：工具页面板通过 `panel.requestLocal(method, path, body?)` 调用声明为 `@plugin_route(..., local_tool=True)` 的接口。宿主只接受本机来源、当前工具页绑定激活的调用，并校验 Electron 签发的短期签名证明（`X-MAS-Local-Tool`，绑定插件名、激活 ID、页面 ID，10 秒内有效），响应带 `Cache-Control: no-store`；远程网页与普通面板都拿不到证明。该证明只说明请求来自本机工具面板，**不代表配置处于可写状态**：锁定态下宿主仍会转发这类请求，因此写端点必须自行校验配置锁与业务状态，按 409（配置锁定或状态冲突）或 403（无权限）语义拒绝。

## 7. 包内国际化（i18n）

插件文案统一放在包内 `i18n/{zh-CN,en-US,ja-JP}.json`；有译文时同目录可加 `zh-TW.json`、`de-DE.json`、`sv-SE.json`（宿主 `I18nManager` 即 `app/core/i18n.py::PluginResourceManager` 在发现阶段自动登记包根，并暴露 `/api/i18n/{locales,messages}`）：

- `available` 代表该语言可请求，不保证宿主或插件拥有对应译文。繁中未译词条先回退简中；德语、瑞典语未译词条回退英文。
- 声明式配置与块标题读取 `plugins.<plugin_id>.config.*` 命名空间。
- `panelApi: 2` 原生页面通过宿主 `vue-i18n`（`useI18n()` / `panel.t()` / `panel.translate(keys)`）按同一命名空间拉取翻译，避免把插件词条塞进宿主 `res/i18n/`。

## 8. 静态问题包规则

专项插件可在 Python 包根目录附带 `issue-report.json`。将文件加入 wheel 的包数据，宿主从插件发现确认的目录读取文件。插件禁用或导入失败时，宿主仍能读取该文件。

顶层为 `version: 1` 和 `reports`。规则的 `configType` 对应盘上的托管配置类型，`installationPathField` 指定 `Info` 下的安装目录字段，`archivePrefix` 由宿主为这个专项登记。

- `installationFiles` 列出按顺序收集的安装日志。MAA 还通过 `installationImageDirectories` 指定安装内的截图目录，通过 `diagnosticImageDirectory` 指定最新失败截图的来源。
- `recentInstallationFiles` 指定每个安装的滚动日志。每条规则包含源目录 `directory`，包内目录 `archiveDirectory`，文件名前缀 `prefix`，排序 `order`（`modified` 或 `name`）和保留份数 `limit`。可用 `extension` 限定扩展名，也可用 `dateSuffix: yyyy-mm-dd` 限定紧跟前缀的日期。宿主统一脱敏滚动日志，包含无扩展名文件和 `.log.zip` 中的日志。
- `diagnosticDirectories` 列出专项诊断目录。宿主为每个专项限定目录前缀。旧采集器支持备份或配置时，可用 `installationConfigurationFiles` 列出安装内的配置，或用 `latestConfigurationSnapshot` 指定宿主已登记的备份目录和快照文件。

HSR 的 M7A 和 SRA 分别在 `engineSources` 内声明目录、日期文件名格式 `dateName` 和份数 `limit`。SRA 在已配置 SRA 的情况下从宿主允许的 AppData 目录收一份共享日志。

安装文件与截图目录使用以斜杠分隔的相对路径。宿主将诊断目录限制在专项命名空间内，核对实际文件路径，并统一执行脱敏、容量限制和 ZIP 打包。

## 托管与账号配置变更

账号基类用 `info.mode` 表示脚本配置来源。专项只声明实际支持的选项。读取旧配置时，基类会将旧值转换为当前值，保存时写入当前值。

| 配置来源 | `UserConfigMode` 成员 | 当前值 | 兼容读取的旧值 |
| --- | --- | --- | --- |
| 托管共享配置 | `SCRIPT` | `shared` | `脚本`、`简洁` |
| 账号独立配置 | `USER` | `independent` | `用户`、`详细`、`自定义` |
| 脚本原生配置 | `DIRECT` | `native` | `直控` |

订阅托管集合的运行时 `add` 和 `remove` 处理外部资源。`CollectionChangeEvent.add_arguments` 保留暂存时的输入快照和 `regenerate_uuids`。`source_uid` 有值时表示整套托管复制，嵌套账号用新 UID。宿主会在同一配置事务中复制通用数据并改名账号目录。只复用 MaaFW 项目的入口只复制项目，不触发整套托管复制。

运行时新增账号后，在账号集合的 `add` 信号里登记成功回调。已有账号可从托管集合的 `init_add` 恢复或由配置升级整理。外部文件导入成功后显式调用补齐方法。保存账号时，异步准备在配置提交前完成，写入前重新确认准备期间引用的项目及配置状态。字段信号只在值真正改变后发送。

配置使用原有 `model_validate()` 和 `update()`。`update()` 只提交更新对象中明确提供的字段，保留省略字段与显式空值的区别。字段提交校验的 `ValidationInfo.context["entry"]` 提供所属配置，可通过其激活状态区分初始化和运行期赋值。

宿主为普通编辑请求建立事务。专项覆写账号的 `update()` 时，可在事务外准备明确提交的业务字段，再在短事务内复核状态、将结果写回传入对象并调用基类提交。直接调用继承的 `update()` 沿用逐操作提交语义。

托管数据目录在配置事务内移到同一磁盘的暂存目录。移动失败会拒绝删除，事务撤回会恢复目录。配置落盘后再清理暂存目录，清理未完成时会在下次启动核对磁盘配置后重试。

宿主托管集合 `ScriptConfigCollection` 在模型定义处通过信号装饰器声明复制和删除约束，副作用沿用 `on_commit()`、`on_rollback()`。集合激活时恢复未完成的数据删除，`AppConfig` 只构造和激活集合，直接操作集合与 HTTP 操作遵循相同约束。

所属账号集合的 `remove` 同样由托管集合模型旁的信号处理：事务撤回时保留账号目录，成功提交并确认配置落盘后才删除。直接操作账号集合也遵守该规则；整托管删除仍由托管集合一次处理全部目录。

启动升级在激活业务配置前准备专项依赖，再转换和激活配置。依赖安装或配置迁移失败时启动中止，保留失败前的配置源和升级检查点以便重试。先发布配套适配器 wheel，再发布移除旧协议的宿主。

大型数据升级统一维护在 `app/core/config/upgrade.py`，`AppConfig.check_data()` 只调用 `upgrade_data()`。该文件集中历史版本段、JSON→YAML 转换、专项和游戏插件接手、旧 M9A 修复及迁移通知；按版本标明准备和提交边界，v2 文档在当前配置激活、保存成功后才推进检查点。游戏绑定改用 `@parent` 的转换沿用独立的一次性迁移记录。

从 `v2.3` 升级到 `v2.4` 时，宿主在托管激活前检查 MAA 和 SRC 的旧账号。如果 `Notify_CustomWebhooks` 有成员，而同一账号的 `custom_webhooks` 为空，宿主先备份 `scripts.yaml`，再移除遮蔽旧数据的空集合。新集合已有成员时保留新集合。

MAA 和 SRC 专项在各自的账号模型中为 `custom_webhooks` 声明 `legacy(group="", name="Notify_CustomWebhooks")`。配置框架在新集合缺失时按该声明迁移旧集合，保留成员标识和顺序。配置激活并保存成功后，宿主才将数据版本更新到 `v2.4`。

### 原生配置导入

专项按需在配置模型中声明导入触发器，并绑定处理器。可见性、按钮位置与文案沿用通用 UI 声明和专项 i18n。

专项自行确认导入目标、锁定资源、校验目录边界并在覆盖前归档。可报告失败用 ReportableError 反馈给发起人。

### 删除专项资源

在拥有资源的托管或账号集合使用 `register_remove_guard()`。守卫运行时配置对象仍可读取。用 `remove` 信号登记 `config_manager.on_commit()`，在成功提交后按捕获的信息回收。在提交前移动或复制的文件应登记 `on_rollback()`。成功回调失败时报告清理失败，保留可恢复文件。

整托管删除和禁用或卸载时移除配置类型，均由托管集合一次捕获全部账号资源。ZzzOd 把恢复历史复制到宿主托管目录以外，再独立归档，已被其他账号或原生实例使用的槽继续保留。插件在系统移除类型后才解除守卫与订阅。

托管与游戏适配插件统一先执行 `system_disable()`，完成配置删除及信号的提交回调，再关闭后台工作、执行 `on_disable()`、释放配置并注销服务。删除回调执行期间仍保留所需订阅和上游资源服务；两类适配插件不使用不同的停用顺序。

### 迁移期检查

旧配置钩子切换为模型方法、集合信号和 action 期间，宿主暂时保留两类检查：旧钩子检测，以及专项迁入配置信号所需的额外版本下限。它们防止旧插件仍能启用、实际却缺失配置初始化或资源清理，仅服务于本轮变更过渡，不是长期插件契约。

配套插件完成新契约迁移、宿主支持的发布基线已排除旧实现后，整组移除以下代码：

- `app/core/plugin/manager.py` 的 `_RETIRED_SCRIPT_CONFIG_HOOKS`、`_has_retired_config_hook()`、启用时的旧钩子拒绝分支，以及 `_check_config_signal_adapter_version()` 和它在启动、加载、启用、指定版本安装中的调用。
- `pyproject.toml` 中的 `[tool.auto-mas.config-signal-minimums]`，`app/plugin/runtime/version_plugins.py` 中读取与展开下限的函数，以及求解、加载、配置升级和市场提示中使用这份下限的逻辑。升级预检和热更读取目标提交的声明，宿主加载插件时读取自身声明。整包接管尚未取得目标源码时，使用目标发行预置内的下限。

通用插件依赖、SDK 兼容和发行清单的版本约束继续保留，不属于上述临时代码的移除范围。

### 任务停止

把仅在成功运行后执行的更新及环境确认放在可取消的主流程。外部作业的停止、等待实际结束及句柄关闭由操作本身负责。必须完成的保存、恢复和资源释放放在受取消保护的收尾。宿主只执行一次收尾，重复停止等待同一次收尾完成。
