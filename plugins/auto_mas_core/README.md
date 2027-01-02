<!-- auto-mas:i18n
{
  "display_name_i18n": {
    "de_DE": "AUTO-MAS-Kern",
    "sv_SE": "AUTO-MAS-kärna",
    "zh_TW": "AUTO-MAS 核心",
    "zh_CN": "AUTO-MAS 核心",
    "en": "AUTO-MAS Core"
  },
  "description_i18n": {
    "de_DE": "Kern-Plugin von AUTO-MAS und SDK für die Plugin-Entwicklung.",
    "sv_SE": "AUTO-MAS kärnplugin och SDK för pluginutveckling.",
    "zh_TW": "AUTO-MAS 核心系統外掛與開發者 SDK",
    "zh_CN": "AUTO-MAS 核心系统插件与开发者 SDK",
    "en": "AUTO-MAS core system plugin and developer SDK"
  },
  "tags_i18n": {
    "de_DE": ["Kern","SDK"],
    "sv_SE": ["Kärna","SDK"],
    "zh_TW": ["核心","SDK"],
    "zh_CN": [
      "核心",
      "SDK"
    ],
    "en": [
      "core",
      "SDK"
    ]
  }
}
-->

# auto_mas_core

AUTO-MAS 插件基类、配置骨架与开发 SDK。运行时由宿主提供真实实现，SDK 本身不包含独立宿主。

## 版本与构建

- **SDK 版本**：以 `pyproject.toml` 的 `[project].version` 为唯一声明，开发契约修订采用 `.devN`。源码宿主读取该字段，wheel 读取发行元数据，不从主程序版本推算。日常 `scripts/changelog.py sync` 保留 SDK 开发版本并同步 `host-dependencies.txt`。合并修订分配与发行同步分别由 T20 #2520、T21 #2521 跟进。
- **宿主兼容性**：插件在 `pyproject.toml` 中声明实际支持的 `auto-mas-core` 依赖。快速迭代期的配套发包规则见[插件环境变更](../../docs/plugin/environment-changes.md)。
- **本地加载与打包**：本地宿主直接加载 `src/` 并在插件共享环境登记元数据；打包发行使用 `uv build plugins/auto_mas_core`（含 `py.typed`）。

## 执行会话迁移（5.10.0b2.dev3）

从 `auto_mas_core.execution_session` 导入 `is_worker()` 可判断是否正在子执行器内运行；复用宿主统一判断，不依赖私有模块或环境变量自行推断。`is_worker()` 严格限定于两类场景：工具／服务插件跳过仅主桌面资源（如 `instances()`），以及专项插件配合 `execution_session_prepare` 跳过已在主进程完成的本机安装更新或恢复。不鼓励专项插件在执行路径中用 `is_worker()` 对上游程序做会话差异预检或分叉常规业务语义。

`ScriptTypeDecl`（由 `auto_mas_core` 和 `auto_mas_core.adapters.script` 导出）支持可选异步 `execution_session_prepare(TaskScriptItem, ScriptEntry) -> None`：非主会话启动前，宿主在取得会话租约、托管 X 锁、复核能力并完成预下载后，于主进程插件进程作用域内调用（期间可通过 `prefetch_paths` 读取本轮预下载副本）；失败或取消阻止子执行器启动。主会话沿用原准备流程。安装占用须在准备完成后释放，由子执行器重新取得并复核；预下载不承担安装。

`auto_mas_core.desktop_session`、旧声明 `desktop_session` / `desktop_session_check`、`DesktopSessionRunFields`、`DesktopSessionCheckReason` 与跨会话 `desktop_actions` 透传模块已移除。插件统一使用 `auto_mas_core.execution_session`，通过 `ScriptTypeDecl.execution_session_check(script, context)` 声明执行会话检查（须同步返回 `None`、`unsupported_config` 或无参同步探测函数；异常、非法值或插件不可用记为 `plugin_unavailable`），需要由主进程按所选账号集合计算共享安装槽位时可选用 `execution_session_used_slots(script, selected)`。L3/L4 在目标会话内调用本地进程接口。

## 最小插件入口

插件使用普通 Python 包 + `src/` 布局，在 `pyproject.toml` 中声明元数据、SDK 依赖与插件 keywords，并在包入口导出 `PLUGIN`：

```python
from auto_mas_core import BasePlugin
from auto_mas_core.utils import get_logger


class PLUGIN(BasePlugin):
    async def on_enable(self) -> None:
        get_logger("demo").info("插件已启用")
```

插件通过 SDK 导入公开能力，避免直接依赖宿主内部 `app.*` 模块。自有配置继承 `PluginConfig`，沿用 `ConfigEntry`、`ConfigGroup`、`collection` 与现有的 stage/commit、锁与信号机制。卸载插件会清除该插件所属的全部配置。

## 生命周期、服务与路由

- **资源绑定与停用**：宿主在 `pre_enable()` 前绑定 `self.services` 与 `self.background_tasks`。停用、卸载或重载时，宿主先关闭新调用准入并等待在途调用与后台任务结束；外部进程、订阅与私有资源由插件自行释放。
- **服务与 HTTP**：跨插件服务通过 `provides_services` 声明，使用 `self.services.get(name)` / `require(name)` 消费（提供者先于依赖者启用）。HTTP 路由使用 `plugin_route` 声明。
- **服务类型约定**：提供方在发布包内附带由 `scripts/plugin_contracts.py generate` 生成的 `api.pyi` 和 `services.json`；消费方只在 `TYPE_CHECKING` 下导入提供方的服务协议，并用 `cast("协议名", self.services)` 把注册表收窄，运行期仍走 `get` / `require`，不要在运行期 import 其他插件。生成器只解析 AST，不执行插件代码。
- **插件依赖插件**：在 `requires` 写对方提供的服务名，并在 `pyproject.toml` 的 `dependencies` 写对方的发行包。从插件中心安装时，宿主先加载（只加载、不启用）按 `Requires-Dist` 一起装上的新插件，再加载或重载目标；启用目标时沿 `requires` 先启用上游，装完不用重启。插件注册表（`/api/plugin_registry/get`）每条记录给出 `dependsOn`（直接上游）、`missingServices`（找不到提供者的服务）、`disableCascade`（停用或重载会一并拆掉的插件）和 `uninstallCascade`（卸载会一并卸掉的插件）；`disableImpact` 列出会被删除的配置领域，声明了 `plan_type` 的专项含 `plans`。
- **失败原因**：插件命令（启用、停用、重载、卸载、安装）失败时，界面显示 `PluginError`（及其子类）的消息，`payload` 一并返回。宿主自己的拒绝原因、钩子里抛出的 `PluginError`，以及生命周期执行阶段被宿主包成 `PluginOperationError` 的原异常文本都会原样显示，因此钩子里的异常消息要写给用户看，不要带密钥或隐私；不是 `PluginError` 的异常直接冒出命令时只报类名。依赖无法共同满足时，消息会列出 uv 诊断里涉及的包。
- **拆卸前的拒绝出口**：停用、重载、卸载、卸包和安装升级会连带拆掉依赖本插件的全部下游。宿主在动任何实例之前先对整棵要拆的树一起预检：适配器的托管被任务锁住，或任一插件的 `teardown_blockers()` 返回非空，整个操作被拒绝，界面显示每条原因，树上的插件和托管保持原样。有在途工作而又不对应托管锁的插件（运行、手动更新、准备环境等）覆写这个方法：

```python
async def teardown_blockers(self) -> list[str]:
    n = len(self._running)
    return [f"有 {n} 个运行未结束"] if n else []
```

  每次操作调用两遍：第一遍在暂停之前，调用准入还开着、可能有调用在途，这时拒绝就一个调用门都不关，在跑的工作不受打扰；第二遍在整棵树的调用准入已关闭、在途调用已结束之后。暂停时等在途调用收尾最多 15 秒，到时还有调用没结束就以 `PluginBusyError`（「插件系统忙，请稍后重试」）拒绝本次操作、恢复调用准入，在途调用照常完成。方法只读、要快，不得发起生命周期操作；抛出异常也按拒绝处理；默认返回空列表。`pre_disable()` 等钩子的调用时机不变：它们在级联途中才被调用，拒绝会落进上游的失败分支，需要整体拒绝时用本方法。
- **退出与重载**：`on_teardown()` 用于应用退出清理（保留启用状态）。退出时宿主先只封外部入口（插件 HTTP 与新的生命周期操作），停完任务之后才封服务注册表和调用门，再按下游优先调 `on_teardown()`，任务收尾期间插件之间的服务调用照常可用；服务调用被拒时抛 `PluginBusyError`（`PluginError` 的子类，SDK 顶层导出）。普通禁用会移除类型及关联配置；适配器重载通过 `reload_type` 保留配置身份与引用。

## 工具插件

`auto_mas_core.adapters.tool` 导出 `ToolPlugin`、`ToolDecl`、`ToolEntry` 和 `TagItem`。以 `tool_type_key` 与 `decl = ToolDecl(tool_class=...)` 登记独立工具配置，`ui.tag` 可返回标签。工具箱默认生成声明式表单，也可绑定 `tools` 自定义面板。[工具插件示例与生命周期](../../docs/plugin-development.md#工具箱插件)。

## 游戏、专项与工具扩展

- **类型声明**：通过 `GameTypeDecl`、`ScriptTypeDecl` 或 `ToolDecl` 声明扩展。宿主注入 `ExtensionRuntime`，统一管理配置登记与清理。具体模拟器运行策略由品牌通过既有运行策略参数提供。
- **重载失败**：预检拒绝时配置保持原样。重载结束时，宿主会清理本次已拆卸且未恢复的扩展配置，包括因上游失败而未恢复的下游。
- **任务展开**：继承 `UserExpander[MyScriptEntry]` 与具体模式 Worker（`AutoProxyWorker`、`ScriptConfigWorker`、`ScriptViewWorker`）。在 L4 内手写 `HistoryWrite` 并逐条 `await History.record(record)`，旧 `TaskHistorySession` 仅用于过渡。
- **预下载与缓存键**：`ScriptTypeDecl.prefetch_check` 异步返回 `list[DownloadRequest]`（初查不取锁，L3 持锁后复查）。资源键默认是 URL，可用 `DownloadRequest.key` 指定插件命名空间内的稳定键；文件身份按 `rid` → `content_hash` → 空身份确定。消费时通过 `auto_mas_core.host.core_downloads.download_file()` 传入相同的 `key` 与身份信息，复制缓存后使用自身副本，L2 收尾释放引用。
- **自动代理进度上报**：`auto_mas_core.adapters.script` 提供运行期进度接口（`observe_run(callback)` 接收 `(执行器, RunPoint)`，不改公共任务树或 WS 协议）：

```python
from auto_mas_core.adapters.script import begin_attempt, operation, point

begin_attempt(self, attempt_number)  # 从 1 起，真正开始重试时触发 retry
with operation(self, "start_script"):  # 包裹失败时抛异常的调用
    await launcher.start()
point(self, "special", state="matched", key="daily")  # 在现有检测命中处上报
```

脚本更新与游戏更新分别使用 `script_update` / `game_update`，仅在受管更新真正进入时报告。

- **游戏绑定与期望**：由托管和账号配置的 `GameBinding`、`AccountGameBinding` 字段定义、校验器及 UI 显隐表达。游戏相关 decl 仅保留 `supports_mod_avd`。托管可选游戏 UUID 或 `"-"`，账号另可选 `"@parent"`。未选择不隐式继承，设备选择不完整传 `None`；`game.expect` 是各级配置的只读虚拟字段。
- **显式设备传参**：L2 构造 L3 时传 `device=`，L3 通过 `build_worker(user, config, *, device=None)` 构造 L4。任务直接使用 `self.device.open()` 等薄转发；借用者不释放父句柄。独立订阅沿用 `self.task_info.uid`，在哪层取得就在哪层必要收尾中释放，不使用全局当前游戏或票据。
- **执行会话** 使用 `execution_session_check(script, context)` 判断当前托管是否允许在目标会话运行（须同时在 `supported_modes` 中包含 `TaskMode.AUTO_PROXY`，且非主会话仅支持客户端游戏）。通过时返回 `None`，否则返回 `unsupported_config`；异常、非法值或插件不可用记为 `plugin_unavailable`。需要读取资源时可返回无参同步探测函数，由宿主在工作线程执行。未声明检查的插件仅在主桌面运行。需要主进程计算共享槽位时声明 `execution_session_used_slots(script, selected)`；需要主进程完成安装准备时声明 `execution_session_prepare(task, script)`。L3 和 L4 在目标会话内使用 `ProcessRunner` / `ProcessManager` 等本地进程接口，业务编排只写一套逻辑。完整契约与 `is_worker()` 边界见[执行会话](../../docs/plugin-development.md#执行会话)。
- **单次进程归属**：支持此契约的 Windows 宿主中，`ProcessManager.open_process(..., owned_tree=True)` 为直接托管的普通启动保留专用进程组，根进程先退出仍需等待 `kill()` / `clear()` 确认收尾。`owned_tree_pending` 表示不能确认本次归属已结束；此时不恢复正在使用的原生配置或继续派发。默认行为不变，新调用必须依赖已发布的兼容 SDK。见[单次托管进程归属](../../docs/plugin/backend.md#单次托管进程归属)。专用 Job 不允许成员脱离；需要显式脱离的应用不支持此选项。
- **托管级检查与良性跳过**：`UserExpander.check()` 返回字符串时整个托管记「异常」；返回 `ScriptSkip(reason)`（从 `auto_mas_core` 或 `auto_mas_core.adapters.script` 导入）表示这次不是故障、只是暂时不能跑（例如项目正在更新或被占用）：托管和尚未开始的账号记「跳过」，任务收到一条 warning 提示，不派发任何账号。返回 `None` 照常运行。
- **手动游戏更新**：使用普通 `SCRIPT_CONFIG`，由专项参数选择其自身执行器。框架不保留维护专用声明、隐藏 Update 派发或维护路由；配置和查看模式始终传入 `None`。
- **控制器归属**：`EmulatorControl` 仅提供普通模拟器操作，`ManagedEmulatorControl` 承担设置与基准；品牌查询、预览和 ADB 扩展归品牌插件。资源通过 `game_control_created`、配置删除信号与插件生命周期配对释放，运行通知用 `config_manager.runtime_committed()`。
- **任务停止**：运行后更新和环境确认等可选操作放在可取消的主流程。操作自行发送外部停止、等待结束并关闭句柄。`finish()` 负责必须完成的保存、恢复和释放资源。宿主保证收尾只执行一次，重复停止等待同一次收尾。

- **账号配置来源**由 `info.mode` 指定，类型为 `UserConfigMode`。`SCRIPT`、`USER`、`DIRECT` 分别序列化为 `shared`、`independent`、`native`。读取旧配置时，基类将 `脚本`、`用户`、`直控` 转换为对应的新值。
- **配置动作** 由专项声明支持的任务模式，托管与账号通过只读虚拟字段 info.supported_modes 提供给前端。脚本编辑和查看直接调度，导入或打开文件夹由专项自行声明触发器。
- **集合与提交**：初始化与运行时新增都要处理时，订阅 `kind="add", phase="both"`。运行时复制的 `event.add_arguments` 提供 `source_uid`、原始 `payload` 和 `regenerate_uuids`。用所属集合的 `register_remove_guard()` 拒绝不安全的删除、捕获后续所需资源，用 `remove` 信号登记 `on_commit()`。整托管删除由托管集合捕获其全部账号资源。提交前改动的文件应登记 `on_rollback()`。成功回调失败时配置已经生效。
- **账号更新**：单字段规则放在配置校验或字段信号中。需要多个字段联动或异步准备时覆写配置类的 `update()`，在短事务里复核准备所依据的状态并调用基类提交。任务快照在账号新增、项目导入和相关设置变化后补齐，读取账号没有写入副作用。
- **局部更新**：复用 `model_validate()` 与 `update()`，按 `model_fields_set` 处理明确提交的字段。专项准备业务字段后写回传入对象，再调用基类提交。
- **MFW 专项用到的宿主出口**：下列 `auto_mas_core.host` 模块只开放 `__all__` 里列出的名字，其余名字取不到；Windows 专属模块在取属性时才导入宿主模块，非 Windows 上导入 SDK 不出错。

| SDK 模块 | 宿主模块 | 开放的名字 |
| --- | --- | --- |
| `tools_common_ocr` | `app.tools.common.ocr` | `ocr_image`、`Box`、`OCRItem` |
| `tools_common_game_calendar` | `app.tools.common.game_calendar` | 子模块 `stella` |
| `task_run_flow` | `app.task.run_flow` | `point`、`begin_attempt`、`game_update_result`、`operation`、`observe_run`、`RunPoint`、`PointState`、`RunStage` |
| `task_game` | `app.task.game` | 即将移除的显式兼容入口：`BoundEmulator(device)`、`game_device_id`、`game_is_emulator`、`game_target_id` |
| `task_client` | `app.task.client` | `client_executable_path`、`client_launcher_path`、`ClientProcess` |
| `utils_common_process_operations` | `app.utils.common.process.operations` | `iter_processes`、`managed_process`、`terminate_process` |
| `utils_common_zip_range` | `app.utils.common.zip_range` | `HealSkip`、`RangeHTTPReader`、`RangeReadCancelled`、`RangeSpeedGuard`、`format_size` |
| `models_notification_channel` | `app.models.notification.channel` | `DispatchResult`、`NotifyTarget` |
| `core_config_manager` | `app.core.config.manager` | `normalize_proxy_address` |
| `core_notify_formats_maafw` | `app.core.notify.formats.maafw` | `build_statistics_payload` |
| `core_notify_lifecycle` | `app.core.notify.lifecycle` | `NotificationTaskBase`（宿主自己的类，可直接继承） |
| `utils_common_game_resolution` | `app.utils.common.game_resolution` | `UnityGameResolutionOverride`、`parse_resolution_option` |

  整包再导出的 `utils`、`services`、`services_common_update` 同样给出宿主按需加载的子模块，例如 `process_platform`、`telemetry`、`transport`，取到的就是宿主那一份模块对象，不用再直接导入 `app.*`。

兼容的 `BoundEmulator`、`ClientProcess` 和旧配置读取方法标注“即将移除”，只消费显式配置或设备句柄，不自动取得任务上下文里的凭据。新代码使用标准句柄与当前配置。

## 托管配置的加载状态

- **完整加载**：插件化迁移在配置版本升级中一次性执行。宿主先安装并启用必需插件，再实例化配置；安装、迁移、实例化或落盘失败时中止启动，不推进对应版本检查点。正常启动同样要求所有配置能够完整加载。
- **清理前先判加载完整**：凡是按「托管集合里有没有」来判断某样东西已经没人用、可以清理的（项目副本、环境、缓存目录等），必须先看 `Config.managed_configs_loaded()`：

```python
from auto_mas_core import Config

if not Config.managed_configs_loaded():
    return  # 托管没有完整加载，这一轮整轮跳过，不删任何东西
```

  只有它为真时，按托管集合回答「不在了」才算数。插件可能早于托管集合完成激活便启动维护任务，因此每轮清理前仍须确认加载状态；尚未完成时跳过清理，不根据未就绪的集合删除外部资源。

## 在 AUTO-MAS 数据中心共享

- 插件面板从 `@auto-mas/blocks` 引入 `DataCenterAccount`。它与设置、资源商店共用登录会话，`change` 事件只返回当前用户名，未登录时为空。切换账号后清空原账号的资源选择。页面卸载时由宿主继续等待浏览器确认。
- Python 使用 `from auto_mas_core import data_center`。按 `category_key` 调用 `list_public_files` 和 `download_public_json` 匿名浏览、下载指定版本，调用 `list_my_files` 分页获取本人资源。公开 JSON 默认上限为 2 MiB。
- 公开前由插件生成可共享的内容，检查隐私风险并让用户确认。调用 `publish_file` 时传入确认时的 `username`、分类、名称、简介、更新说明和文件内容。新资源省略 `file_id`，追加版本时传入本人的同项目、同分类资源 ID。异常通过 `data_center.DataCenterError` 返回，宿主负责校验账号和发送凭据。
- 此入口替代 `auto_mas_core.host.services` 过去导出的 `ConfigCenter`、`ConfigCenterError` 和 `config_center`。使用旧入口的插件需要随宿主更新，插件无需自行申请、轮询或取消授权。

## 宿主服务与通知

- `auto_mas_core.services` 导出宿主的 `BackgroundTaskManager`、`Downloads`、`Notify` 与 `run_in_worker`。
- `auto_mas_core.notify` 直接复用宿主通知渠道、模板、统计与签到摘要：

```python
from auto_mas_core.notify import Notify, NotifyPayload

result = await Notify.send_global(
    NotifyPayload(title="通知标题", text="通知正文"),
    include_system=True,
)
```

主桌面和非主执行会话（桌面分身／本地多用户）均支持 `send_global()`、`send_user()`、`send_statistics()`、`push_proxy_result()` 和 `send_notice()`。前四项返回 `DispatchResult`，`attempted == 0` 不代表已投递；`send_notice()` 无返回值。子执行器通知只能引用本轮持有租约的账号，不能传入自定义通知配置；代理结果使用宿主任务与默认模板，`on_accepted` 在 RPC 返回后通知调用方。测试通知、测试 Webhook、自定义结果模板和签名分隔符仅主桌面支持。

## LogFlow 日志节点

L4 账号执行器传入本轮日志监视器、当前账号运行节点与规则，使用 `await self.spawn(LogFlow(monitor, self.user_info, rules))` 运行。LogFlow 负责实时更新运行树、排空尾部和提交采集终态。专项按原业务结果决策，并在托管层按需汇总通知。

完整 L4 范例、来源组合和查询方法见 [LogFlow 接入与迁移](https://github.com/AUTO-MAS-Project/AUTO-MAS/blob/dev/.agents/skills/mas-script-adapter/references/logflow-api.md)。

## 静态类型与开发环境

- SDK 顶层及 `host.*`、`utils`、`services`、`plugin` 均静态引用宿主真实类型；wheel 含 `py.typed`，但不打包 `app.*` 类型桩。
- 独立插件工程开发时需配合同版本宿主源码，并将宿主根目录（源码版 SDK 另加 `plugins/auto_mas_core/src`）加入 Pyright / Pylance 的 `extraPaths`。
- 在主仓库中可通过 `pyright tests/core/plugin_sdk_typing.py plugins/auto_mas_core/src/auto_mas_core` 校验 SDK 静态类型契约。

## 市场元数据与界面多语言

- **市场展示信息**：在插件 README 顶部使用 `<!-- auto-mas:i18n ... -->` 声明 `display_name_i18n`、`description_i18n`、`tags_i18n`（随 `project.readme` 进入发行包 METADATA，本地源码与市场共用解析）。
- **界面词表**：放在包内 `i18n/` 目录，键名以 `plugins.<plugin_id>.*` 为前缀，与 core 词表由同一后端快照下发。
- **动态文案**：从 `auto_mas_core.host.core` 导入 `I18n`，虚拟字段与命令可用 `I18n.plugin_text(plugin_id, "panel.status.ready")` 同步读取当前请求语言的文案。仅使用已加载快照，缺词时返回完整键。运行态缓存消息键和参数，读取时翻译，切换语言无需重新检测。

## 插件配置触发器（Trigger）

- 在 `PluginConfig` 分组中声明 `field: Trigger = None`（或 `trigger(timeout=120, description="...")`，默认超时 15 分钟），并用 `@trigger_field("group.field")` 绑定无参同步或异步方法。
- 后端可用 `entry.write_trigger(group, field, value)`。前端向所属配置的更新接口写触发器字段，`true` 启动或复用，`false` 请求取消，`null` 跳过。处理器无参数，配置字段只读出运行中的后台任务 UUID 或 `null`。
- 界面从 `ui.hints` 读取 `state`（`idle`、`busy`、`cancelling`）、`editable` 和 `cancellable`。声明 `finish_on_cancel=True` 时隐藏取消入口。配置快照按 `config.ui.changed` 通知回读。
- 更新响应的 `triggerTasks` 按 `group.field` 返回本次受理的任务 UUID。提交方需要确认结果时，将 `taskId` 发给 `POST /api/background_tasks/get`。触发器组按完成顺序保留最近 200 个公开摘要，可重复查询，读不到时结果未知。配置任务与后台任务的关联仍由业务任务通过 WS 创建通知和运行快照上报。
- 同步处理器在独立线程池运行，异步处理器中的阻塞调用应使用 `run_in_worker`；需确保副作用完整收尾时可声明 `finish_on_cancel=True`。

## 临时桥接说明

`auto_mas_core.host.core_script_update`、`core_script_update_recovery` 与 `core_script_update_queue` 仅用于旧 manager 过渡期复用，不作为新插件的更新协议；后续将统一迁入 L2 后移除。

## 可选录制与历史附件

专项通过 `wants = ("obs.save_replay",)` 请求可选服务。每次最终失败时从 `Plugin.services.get` 查询，成功时把结果的 `path` 和 `archive_mode` 填入 `HistoryAttachmentInput`。服务缺失、返回 `None` 或失败时仍应正常写入日志与统计，取消保持传播。`HistorySaveError.record_saved` 为真时不要重写。旧专项的自动回放已停止。

非主执行会话只代理当前账号的历史数据，忽略附件路径。工具与服务插件访问仅主桌面资源前应检查 `auto_mas_core.execution_session.is_worker()`，专项插件仅在配合 `execution_session_prepare` 跳过本机安装更新或恢复时使用它；不鼓励在执行路径里用它对上游程序做会话差异预检。本机外部程序的 WebSocket 可通过 `auto_mas_core.local_socket.connect_local(port)` 连接，限本机根路径，调用结束必须关闭。宿主页面消息仍走 `ws_relay`。
