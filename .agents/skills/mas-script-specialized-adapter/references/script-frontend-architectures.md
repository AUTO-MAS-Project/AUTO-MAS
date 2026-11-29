# 架构线判据

专项适配按「外部脚本生态 + 配置/会话/执行边界」分线。新专项一律做成独立插件（见 `../SKILL.md`），界面统一由宿主通用编辑器按 L1 `HostBlock` → L2 `DeclarativeBlock` → L3 `PluginBlock` 承接（见 `../../mas-frontend-standards/references/plugin-panels.md`）。

具体文件名与实现现场 `rg` 确认——本文件只记上游定线判据与陷阱。

## 定线（读上游仓库时的信号）

| 上游信号 | 架构线 | 参照（外置插件 / 存量内置） |
| --- | --- | --- |
| 任何带 `interface.json` 的 MaaFramework 项目 | **先用通用 `MaaFW` 插件**，它能直接运行；需要更精细的控制时（原生编辑器会话、登录/切号、按游戏语义组织的专属界面、动态读取上游资源文件等）再按下面两线立专项，并写明比通用 MaaFW 多控制了什么 | 外置 `maafw_adapter`；已立专项示例：`maaend_adapter`（`m9a_adapter` / `mss_adapter` 为 MaaFW 家族特调插件） |
| `from ok import OK`、`ok-script`、README 含 `-t` / `-e` | **ok-script 线** | `Okww`（鸣潮）、`OkNte`（异环） |
| README/依赖写明 MXU、PI V2、`interface.json`，或 Tauri + React/TS 壳 | **MXU 线** | `MaaEnd` |
| Avalonia / MFAA，`interface.json` + C# 客户端 | **MFAA 线** | 暂无专项（原先的 `M9A` 已是 MaaFW 特调；带 `interface.json` 的先用 `MaaFW`） |
| Alas / `webapp` / `module` / `tasks` 布局，或 SRC.exe 生态 | **SRC 线** | `SRC` |
| 对外说明为 MAA 助手、关卡/理智/方舟生态 | **MAA 线** | `MAA` |
| 同一游戏有多个成熟且功能重叠的上游，用户按任务挑用不同脚本 | **多引擎编排线** | `HSR` |
| 仅脚本自动化、config 简单、无上述生态 | **General** 起步，再专项化 | `General` |

辅助信号：`package.json` 脚本名、有无 `src-tauri`、Release 资产 exe 名、管线目录语言。

**易错处**：

- MXU（Tauri）与 MFAA（Avalonia）勿混。
- README 有 `-t` / `--task` 且基于 ok-script → **ok-script 线**，别判成 MFAA。
- 无任何 CLI 且外置 GUI 是 MFAAvalonia → **MFAA 线**，改走文件契约 + 设置项，**不要臆造启动参数**。
- 多引擎线是唯一「一对多」：先确认「按模块换引擎」是真实用户需求，单一上游即使复杂也不归此线。
- 壳仓 vs 纯资源/agent 仓要分清（可能多仓协作）。

**未与用户确认架构线前不猜类型、不动手。**

## 定线后必排的两件事

回到上游仓库查 `README` / `--help`，把两件事拆开想：

| 问题 | 产物 |
| --- | --- |
| 启动后如何自动跑任务 | 拼 `argv`？还是只启 exe、靠**预写配置**触发自动执行？壳层有无 `--autostart` / `--quit-after-run`？ |
| 用户改专项配置如何持久化 | 仅 MAS 写 JSON + schema？还是 ScriptConfig 调**脚本本体**保存？还是大表单直接映射磁盘？ |

各线常态：

| 线 | 自动跑 | 用户改配置 |
| --- | --- | --- |
| ok-script | 以子项目实际 CLI 为准 | Okww / OkNte 均提供 REST 动态面板 + ScriptConfig 本体 GUI；字段元数据和账号覆写按子项目确认 |
| MFAA | **不宜依赖单条 CLI 跑完队列**；写任务/运行 JSON 再启 exe | 不用 ScriptConfig 调 Avalonia 壳；Vue 改 config、后端写盘 |
| MXU（MaaEnd） | `mxu-*.json` 可设 autoRun 类字段；必要时对照壳 CLI | 常 ScriptConfig 拉起本体会话；日常字段走 Section |
| MAA | 依 MAA 文档，常见 ScriptConfig 路径 | ScriptConfig 调本体 + 关卡/plan Section |
| SRC | 依 SRC.exe / Alas 文档 | 多为大表单 + Section 写映射配置 |
| HSR（多引擎） | 按模块先定引擎再分别调用；切号统一走 SRA | **无** ScriptConfig；托管字段后端下发前端动态渲染；三态只换计划 owner（共享来源 = `HSRConfig` 同名组共享计划），原生来源原样跑脚本当前配置 |
| General | 先最小 `open_process` + 日志，再按上游补 argv | 通用路径与简单字段 |

**实施顺序建议**：先用 `General` 验证对接可行 → 再新增专项 `ScriptType` 承载默认值与 UI → 最后删掉 General 页的临时预设入口。

## 与用户对齐时还须问清

1. `ScriptType` 字面量（与路由片段、目录名一致）。
2. 外部程序形态：单 exe / 目录多实例 / 是否需 ScriptConfig 拉起外置配置会话。
3. 是否复用计划表、队列 UI、通知 Section。
4. 自启动与配置落盘（见上表）。**MFAA 线勿臆造「启动参数传队列」。**

## 各线前端承接差异

| 维度 | MAA | SRC | MaaEnd | Okww | OkNte | HSR |
| --- | --- | --- | --- | --- | --- | --- |
| 外部程序数 | 1 | 1 | 1 | 1 | 1 | **2** |
| ScriptConfig 遮罩 | 有 | 视需求 | 有 | 有（托管级+账号级+原生来源） | **有，且另有 REST 动态表单** | **无** |
| 计划表 | 有 | 无 | 有 | 无 | 无 | 无 |
| 任务/队列 UI | 关卡理智 Section | Stage Section | TaskConfig + Skyland | 高频字段（固定 -t 1 日常） | 动态表单（后端下发字段） | 后端下发托管字段动态渲染（共享 / 独立来源各写各的 owner） |
| 后端侧重 | 进程与实例 | 任务栈、模拟器、Stage | runtime_bridge、MXU 路径、切号 | 三态来源、working 备份恢复 | 半自动 schema、双通道配置 | 模块→引擎分配、双份配置备份、路径锁 |

M9A、MSS 为外置 MaaFW 家族特调插件（`m9a_adapter`、`mss_adapter`），界面同样由插件声明与三层积木交付，不再在主仓维护静态 `entry.ts`。

## 插件界面与存量内置表面约定

- **外置插件（默认）**：不再触碰主仓 Hub、`EditView/`、`EDIT_SEGMENT_BY_TYPE` 或 `useScriptApi`。托管/账号/计划全部通过 `ui_blocks`（L1/L2/L3）和包内三语 `i18n` 交付，由宿主 `ConfigEditor` / `ConfigBlockList` / `PluginUiMount` 渲染；私有接口用 `@plugin_route` + `panel.request(...)`，不跑主仓 `yarn openapi`。
- **存量内置专项（仅维护 `General`、`Okww`、`OkNte`、`HSR`）**：延续对应 `EditView/` 表面与既有 `useScriptApi` 分支；后端下发字段定义的专项（HSR、OkNte）新增字段扩展后端定义，不在 Vue 里硬编码；宿主 schema 变更后跑 `yarn openapi`，禁止手改 `frontend/src/api/`。
- **展示文案与技术标识分离**：展示文案放词表（如 `ok-ww`），技术标识（`script_type_key` / 配置类名）保持稳定。

## 与 General 的边界

General 是通用脚本内置类型（`app/task/general/`），路径/日志模式通用。专项强绑定外部程序——**勿把专项 UI 塞进 General 编辑页**，新专项一律独立为外置插件。

专项 schema 只在 UI/运行时契约确实不同且需收窄字段时才独立定义：不为改名复制 General 模型，不让 schema 暴露运行时未消费的字段。跨类型重构仅当已有多个真实调用者时才上提共用逻辑，专项差异保留在所属模块。
