# 插件前端架构（`panelApi: 2`）

> 状态：**现行规范**（本文是插件前端**唯一规范**；与 `ui.md` 冲突时以本文为准）
> 配套：[宿主前端地图](../../frontend/ARCHITECTURE.md) · [类型真源](panel-sdk.d.ts) · [组件语义契约](component-contracts.md) · [接入示例](ui.md)

---

## 一、核心理念

**宿主提供页面骨架、通用组件与保存秩序；插件只声明差异，并按需提供特殊组件或自定义子页。**

这么设计只为解决两件事：

1. **一份真源，不造两遍轮子**
   - 宿主自带通用组件（`@auto-mas/ui`、`@auto-mas/blocks`）和全自动表单（`DeclarativeForm`）。
   - 插件优先复用宿主组件组装页面；只有宿主覆盖不到的专项交互，才由插件编写带 `<plugin_name>:` 前缀的组件，或编写完整的自定义 Vue 子页。
   - 简单插件甚至可以一行前端代码都不写。
2. **故障隔离按真实边界收窄**
   - **声明式布局（`layout`）**：由宿主直接渲染。宿主区块、`webhooks`、`config-restore` 永远稳住不动；只有插件自写的 `<plugin_name>:xxx` 组件单独套错误边界，**挂了只降级它自己那一格**，不连累整页。
   - **自定义 Vue 页面（`entry` / `extra`）**：整个页面由插件提供，加载失败或渲染报错时才由 `PluginUiMount.vue` 整页降级回 `DeclarativeForm`（同时保留宿主页脚的 `webhooks` 与 `config-restore`）。

**宿主与插件之间只有三个边界**（绕过即越界，包括只读内部类型）：

| 方向 | 载体 | 定义处 | 谁写 |
| :--- | :--- | :--- | :--- |
| 宿主 → 全局 | `globalThis.__AUTO_MAS_HOST__` | `frontend/src/plugin-panel/installHostRuntime.ts` | 宿主 |
| 宿主 → 页面 | `props.panel` | `docs/plugin/panel-sdk.d.ts` 的 `PluginPanelContext` | 宿主 |
| 插件 → 宿主 | `globalThis.__AUTO_MAS_PLUGIN_MODULE__` | `src/<pkg>/ui/<page>.js` | 插件 |

宿主注入的 10 个键：`vue / vueI18n / antd / icons / ui / blocks / controls / host / vuedraggable / dayjs`（`host` 供 `@auto-mas/host` 导出 `usePanel`；`controls` 承载可选控件包装与组件注册表接口）。

---

## 二、技术实现

### 2.1 三种页面形态（按复杂度递增）

| 形态 | 适用场景 | 谁渲染页面 | 组件来源 | 降级粒度 |
| :--- | :--- | :--- | :--- | :--- |
| **纯配置（无 binding）** | 常规参数、开关、路径、选项 | 宿主 `DeclarativeForm` | 宿主自动生成 | 无需降级 |
| **声明式布局（`layout` + `components`）** | 需要编排区块顺序、插入少数专项组件 | 宿主 `LayoutRenderer.vue` 直接渲染 | 宿主公开块 + 插件 `<plugin_name>:` 组件（经 `PanelRegistry` 调度） | **单组件槽位**（插件组件失败不影响宿主组件与页脚） |
| **自定义 Vue 页面（`entry` / `extra`）** | 复杂可视化、多步向导、独立子页 | `PluginUiMount.vue` 整页挂载 | 插件页面（可自由复用 `@auto-mas/ui`、`@auto-mas/blocks`） | **整页**（退回 `DeclarativeForm`，保留宿主页脚入口） |

> 同一个插件可以混用三种形态；声明式 `layout` 只是纯数据列表（只描述摆什么、顺序、绑哪组/哪字段、静态 `showWhen` 与 24 列 `span`），不含表达式、循环或事件逻辑。

### 2.2 零件分层与目录

- **小控件（`@auto-mas/ui`）**：通用原语，**不认 `panel`**（位于 `frontend/src/shared/ui/`，如步进器、胶囊选项、设置行、卡片容器）。
- **整块（`@auto-mas/blocks`）**：跨页面相同的业务区块，**只认 `panel`**（位于 `frontend/src/plugin-panel/blocks/`，对外契约薄壳；内部重实现放在 `plugin-panel/widgets/`）。
- **组件注册表（`PanelRegistry`）**：`plugin-panel/composition/registry.ts` 提供注册表，`hostBlocks.ts` 预置宿主 9 个公开 Block 的 `defaultHostRegistry`。每次挂载派生 `defaultHostRegistry.extend()` 子注册表，按名平等调度宿主与插件 `<plugin_name>:` 组件。`DeclarativeField` 也在 `hint.widget` 命中注册表时直接调度自定义控件。
- **可选包装器（`createCustomControl`）**：`frontend/src/plugin-panel/pluginControls.ts`，用于把插件自写组件包成受控控件接入注册表或声明式表单，按需选用。

宿主自身 5 层目录与边界检查见 [frontend/ARCHITECTURE.md](../../frontend/ARCHITECTURE.md)；`plugin-panel/` 是唯一对外插件契约层（`contract.ts` / `runtime/` / `composition/` / `blocks/` / `declarative/` / `widgets/`），不得反向依赖 `modules/` 或 `app/`。

### 2.3 唯一读写链路与宿主能力

- **读配置**：带构建链插件写 `const panel = usePanel(props.panel, { checkpoint?: boolean })`（零构建插件直连 `props.panel`）。`panel.values` 是原地变更，必须兼听 `() => panel.configRevision.value` 与显式字段 getter。
- **写配置**：全前端共享唯一 FIFO 写队列 `frontend/src/core/config/useSaveQueue.ts`：
  - `enqueue(run, key)`：同 owner 同 `key` 合并为最后一次；`key === undefined` 作为顺序屏障；
  - 启用 `{ checkpoint: true }` 时，普通输入只更新内存草稿，提交/切页/关窗时冻结并入队一次（超过 200 ms 才显示保存提示）；
  - 离页/关窗前顺序执行 `panel.registerBeforeLeave` 守卫，所有插件守卫共用 10 秒预算，注入独立 `{ signal, confirm }`，抛错或超时中止离开并保留草稿。
- **鉴权**：后端按 `Plugin.resolve_frontend_surfaces(entry)`（以 `binding.surface` 为键）与 `Plugin.resolve_extra_frontend_pages(entry)`（`surface: "extra"`，以 `binding.page` 为键）校验请求 `pageId` 是否绑定到当前配置。
- **业务事件**：插件后端通过 `await self.ws_relay.emit("event.name", payload, target=entry)` 推送展示数据（无回执/重放，禁止传凭据/原始日志/完整配置）；前端 `panel.onEvent(name, handler)` 精确匹配订阅，先订阅再读快照、重连靠回读恢复。
- **特殊挂载面**：`game` 挂载位仅限已登记游戏类型的插件（读写 `panel.values.value.ui.maintenance` 只读快照，操作走 `panel.runAction('action', field)`，标签走 `GameEntry.ui.tag` 虚拟字段）；`requestLocal` / `showDesktopSession` / `onDesktopSessionChange` 仅在 `tools` 面提供；其余宿主入口（`pickPath`、`confirm`、`notify`、`openExternal`、`openPage`、`back`、`openScriptSettings`、`startNativeSession`、`openRestoreModal`、`hasBackupTargets`）见 [panel-sdk.d.ts](panel-sdk.d.ts)。

---

## 三、细节声明（反模式、红线与特殊规范）

### 3.1 常见反模式（禁止）

| 反模式 | 为什么禁止 | 正确做法 |
| :--- | :--- | :--- |
| 在插件内直接 `fetch` 配置，或写死前端默认值兜底 | 绕过宿主锁、鉴权与草稿基线 | 只从 `props.panel` 读；私有业务接口走 `panel.request` |
| 自建 `shared/bridge.ts` 实现 `usePanel` 或 Promise 串行链 | 与宿主队列竞争，制造双写顺序 bug | 统一从 `@auto-mas/host` 调用 `usePanel(props.panel)` |
| 用 `if (working) return` 布尔锁防并发保存 | 会吞掉并发提交与 `onConfigReloaded` 回读 | 交由 `useSaveQueue` 排队；重载独立于写锁并带版本号防乱序 |
| 只对 `panel.values` 做浅层 `watch` | 原地变更不触发，界面停留在旧值 | 兼听 `() => panel.configRevision.value` 与具体字段 getter |
| 在自定义 `entry` 页面自行挂载 `WebhooksBlock` 或恢复区 | 宿主看不见 `entry` 内部，会导致重复渲染 | `webhooks` 与 `config-restore` 默认由宿主页脚统一渲染，仅 `layout` 可显式接管位置 |
| 守卫内直接调用面板级 `panel.confirm` | 迟到回调可能跨页面误弹确认框 | 使用守卫回调注入的 `context.confirm` 与 `context.signal` |

### 3.2 规范与红线

- **入口与注册一致**（校验检查）：`entries/` 与 `pages/` 必须与 `manifest.json` 的 `pages` 1:1 对应；`components` 键名必须带 `<plugin_name>:` 前缀；`ui_blocks`、`frontend_block_pages` 与 `ConfigBlockList.vue` 已移除。
- **样式作用域**：非 SFC `scoped` 的 CSS 必须包在 `@scope (.mas-plugin-root[data-plugin-id='<id>'])` 内。
- **词表与翻译**：基础词表 `i18n/{zh-CN,en-US,ja-JP}.json`，可选 `i18n/{zh-TW,de-DE,sv-SE}.json` 可只含已译键（兼容旧名 `zh_TW.json`、`de.json`）；宿主跑 `yarn audit:i18n --check`，合并后跑 `yarn audit:i18n:plugins --check`，不得用宿主 `res/i18n` 副本补齐插件缺译。
- **宿主不新增下游名字（设计约定，由 Code Review 把关，不在宿主维护下游词表做静态拦截）**：`frontend/src/{plugin-panel,core,shared}/` 不得新增 `pluginId` / `scriptType` / `planType` / 游戏名硬编码（`modules/home/satellite*` 彩蛋与 `modules/plugin-center/` 除外）。存量历史债白名单仅用于区分旧债与新增耦合，迁完一项删一项：`plugin-panel/runtime/panelRequests.ts`（`hsr_adapter` 历史授权与遥测分支）、`core/services/useMaaEndIssueReport.ts`、`core/runtime/openExternal.ts`、`core/scripts/{scriptMetadata,useScriptApi,maafwFamily,script}.ts`、`core/plans/usePlanApi.ts`、`core/telemetry/analytics*` 与 `core/i18n/` 预置文案。
- **查库与迁移原则**：新增/重构控件前先查 `frontend/src/shared/ui/index.ts`、`frontend/src/plugin-panel/blocks/index.ts` 与 `docs/plugin/panel-sdk.d.ts`（同时核对插件 `env.d.ts` 是否滞后）；通用能力优先按边界上浮，迁移时以用户已有操作习惯为基准，不借收敛顺便视觉改版。

### 3.3 存量组件裁定与兼容备忘

- **命名**：`@auto-mas/ui` 用 PascalCase（`Field` / `Row` / `SectionCard` 等，不用 `Block`/`Section` 后缀）；`@auto-mas/blocks` 以 `Block` 结尾且只收 `panel`；专项组件用域名前缀消歧（如 `HSRStageConfig`、`MaaStageConfig`、`SrcAscensionMaterials`）；双向绑定优先 `defineModel`，落盘用 `save`，值变用 `change`，透传 `disabled`。
- **组件归属裁定**：用户页 `BasicInfoSection` 收进宿主 `BasicInfoBlock`；脚本页 `BasicInfoSection` 字段不重叠，改名消歧；三个 `StageConfigSection` 词条交集 ≤ 1，各仓自持；`MaaFW*` 组件以 `MaaFW-Adapter` 为基准在插件仓内收敛，**不立项 `@auto-mas/maafw`** 宿主公开包。
- **宿主存量兼容**：创建、编辑与插件调用已迁至通用门面，少量 MaaFW 接口类型与 HSR 旧 wheel 兼容模型（#2377）随对应发行线淘汰后清理。
