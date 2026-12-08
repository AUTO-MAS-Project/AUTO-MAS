# 插件后端与 SDK 契约

本篇说明外置专项适配器插件的包元数据、生命周期、类型注册、配置与计划模型、任务执行及私有 HTTP 契约。

## 1. 包发现与元数据

宿主 `app/plugin/runtime/discover.py` 扫描 `Config.plugins_path`、`Config.source_path / "plugins"` 以及已安装发行包；同 ID 的本地源码包优先覆盖发行包。

`app/plugin/runtime/metadata.py::parse_to_plugin_record` 强制校验 `pyproject.toml`：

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

包顶层 `__init__.py` 必须同时导出 `PLUGIN` 类与模块级 `PLUGIN_API_VERSION = "6"`（与宿主 `app/plugin/types.py::PLUGIN_API_VERSION` 匹配），宿主 `app/plugin/runtime/loader.py::load` 校验 `PLUGIN` 继承 `BasePlugin`（专项适配器继承 `ScriptAdapterPlugin`）并校验协议主版本：

```python
# src/example_adapter/__init__.py
from .plugin import ExampleAdapterPlugin

PLUGIN_API_VERSION = "6"
PLUGIN = ExampleAdapterPlugin
```

`BasePlugin` 支持的核心声明与钩子：

- 依赖与能力：`requires`、`wants`、`provides_services`、`config_class`、`api_router`。
- 生命周期钩子：`pre_unload()`、`teardown_blockers()`、`on_enable()`、`on_reload()`、`on_disable()`、`on_unload()`、`on_teardown()`、`on_fail_cleanup(...)`。
- 宿主在途调用由 `app/plugin/calls.py::CallGate` 保护；重载与停用前会对整棵依赖树调用两轮 `teardown_blockers()`，任一返回非空即拒绝操作。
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
    )
```

`app/core/plugin/adapters.py::ScriptAdapterRuntime.system_enable` 按启动、运行时启用、重载分别调用 `register_initial_type`、`add_type`、`reload_type`，并在失败时回滚。

桌面分身资格由宿主根据当前账号绑定的游戏实例判断，`info.concurrent_execution` 为 `False` 时允许进入。旧 `desktop_session_check` 和 `desktop_session` 字段继续兼容已发布插件的声明。分身子执行器沿用宿主权限。

托管可在 `ScriptTypeDecl.game_binding_enabled(config, patch)` 中按当前配置及待保存补丁判断是否启用游戏绑定。宿主将结果用于选项、保存校验和任务的游戏订阅。

原生会话收尾时可读取 `task_info.native_config_action`：`save`、`close`、`timeout` 来自首次停止请求，旧客户端省略该字段时取 `None`。

## 4. 配置模型、计划表与配置恢复

- **托管与账号**：分别继承 `ScriptEntry` 与 `UserEntry`，沿用配置框架的字段声明、事务、`lock_x` / `commit`、脱敏字段与 `legacy(...)` 迁移机制。
- **插件计划**：继承 `PlanEntry` 并挂到 `ScriptTypeDecl.plan_type`。
  - 宿主 `AppConfig.add_plan` 从 `Config.PlanConfig.entry_types` 按**插件计划类名**解析类型（因此配置类名属于持久化契约，不可随意改名）。
  - 账号侧通过 `ref(...)` 关联计划；`del_plan` 的插件分支由 `ref` 信号自动处理引用重校验与锁，`/api/plugin/options/plans` 按已登记的 `PlanEntry` 类型过滤下拉选项。
- **配置恢复**：将恢复池声明在 `ScriptTypeDecl.restore_pools`，由宿主 `Plugin.use_script_restore_pools` → `AppConfig._using_restore_service` 接管，通用端点固定为 `/api/scripts/backup/{list,ensure,restore,preview,file}`。

## 5. 任务执行（`UserExpander`）

宿主 `app/task/script_expander.py` 将插件托管派发到 `Plugin.resolve_script_expander`，按 `ScriptTypeDecl.expander_class` 实例化 `UserExpander`，并根据任务模式（`AutoProxy` / `ScriptConfig` / `ScriptView` 等）选择对应 `ModeWorker`。

- 涉及 Windows 桌面分身时，必须通过 `auto_mas_core.utils.ProcessRunner.run_process()` 或 `ProcessManager.open_process()` 拉起外部进程，并在收尾时 `await manager.kill()`，不要直接用裸 `subprocess` 启动。

## 6. 私有 HTTP 与安全边界

插件提供 HTTP 接口有两种方式，均**不通过主仓 `yarn openapi` 生成静态客户端**：

| 机制 | 注册方式 | 路由与 OpenAPI | 典型用途 |
| --- | --- | --- | --- |
| **插件网关** | 在插件类方法上使用 `@plugin_route("/path", methods=["GET"])` | 由 `app/api/plugin.py::dispatch_plugin_http` 挂在 `/api/plugin/<plugin_id>/path`（`include_in_schema=False`） | 声明式 `select(option_source=...)` 所需的 `GET /options/<name>`；`panelApi: 2` 原生页面通过 `panel.request(...)` 调用的私有接口 |
| **动态路由器** | 在 `BasePlugin.api_router` 返回 FastAPI `APIRouter` | 由 `HttpRegistry.mount/unmount` 随插件启停动态增删并失效 OpenAPI 缓存 | 复杂多路由面板接口或旧路径兼容挂载（参考 `plugins/zzzod_adapter/src/zzzod_adapter/api.py`） |

> **安全红线**：`usePluginUiRuntime.ts` 转发 `panel.request` 时携带 `X-Plugin-Ui-Provider`、`X-Plugin-Ui-Activation`、`X-Plugin-Ui-Page`，且在锁定态仍允许转发 `GET` 和 `POST`。因此**插件自有写端点必须自行校验授权、目标资源归属与配置锁**，不得假设宿主运行时已经拦住所有写请求。

## 7. 包内国际化（i18n）

插件文案统一放在包内 `i18n/{zh-CN,en-US,ja-JP}.json`（宿主 `I18nManager` 即 `app/core/i18n.py::PluginResourceManager` 在发现阶段自动登记包根，并暴露 `/api/i18n/{locales,messages}`）：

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
