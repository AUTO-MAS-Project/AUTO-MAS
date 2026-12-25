# 插件前端架构（`panelApi: 2`）

> 状态：**现行规范**
> 本文是插件前端**唯一规范**；与 `ui.md` 冲突时以**本文为准**。
> 配套契约：[component-contracts.md](component-contracts.md) · 类型真源：[panel-sdk.d.ts](panel-sdk.d.ts)

---

## 0. 核心原则

**宿主产生页面，专项写出页面。** 配置只走 `panel`，保存只走一条队伍 `useSaveQueue`。宿主不认识专项名字，只按清单把页面摆出来。

页面长什么样，由插件决定：可以在 manifest 里声明，也可以写自己的页面入口，按需复用 `@auto-mas/ui` 和 `@auto-mas/blocks`，并加入专项特有的组件。宿主负责挂载页面、注入 `panel`、提供外壳和保存队列。

契约、包装器、辅助函数和兼容分支只服务已经实现或明确即将落地的设计。

---

## 1. 锁定术语与禁用说法

同一概念只准使用左栏术语。右栏若出现在注释、PR、文档或生成代码里，视为语义漂移，必须改回左栏。

| 锁定术语 | 含义（只准这一种） | 禁用 / 反义说法 |
| :--- | :--- | :--- |
| **宿主产生页面，专项写出页面** | 见 §0。宿主不认识专项名字，只按清单组装。 | 把「插件伪装成宿主组件」当作唯一原则；「必须全部在宿主字面量表内组装、禁止自有部分」 |
| **两层零件** | 宿主提供 `@auto-mas/ui`（小控件，不认 `panel`）和 `@auto-mas/blocks`（整块，认 `panel`） | 「三层」；把 `@auto-mas/controls` 当作与 ui/blocks 并列的层 |
| **专项页面** | 插件自己编写的页面入口或子页 | — |
| **`createCustomControl`** | 声明式表单嵌入专项控件时的可选包装接口 | `@auto-mas/controls` 独立分层 |
| **`usePanel`** | 签名锁定为 `export function usePanel(panel: PluginPanelContext, options?: { checkpoint?: boolean }): PluginPanelContext`，详见 §3.3 | 把某仓 `bridge` 的 `update` / `commit` / `submitted` / `report` 做成官方 API；各仓自己实现一份 `usePanel`；再包一层 |
| **`useSaveQueue`** | 全前端唯一写队列 | 「谁写谁负责串行」当作设计规则；`if (working) return` 布尔锁；插件自建 `submitted` 链 |
| **配置只走 `panel`** | 配置只从宿主注入的 `props.panel` 读（`values` + `configRevision`），带构建链插件经 `usePanel(props.panel)` 取用，零构建插件可直连 `props.panel`。禁止自己 `fetch` 配置，禁止前端写死默认值兜底。私有业务接口走 `panel.request` | 前端另拉一条 HTTP 读配置；在页面里写死默认配置兜底 |
| **`host` 键** | `globalThis.__AUTO_MAS_HOST__.host` 由宿主注入，供 `@auto-mas/host` 导出 `usePanel` | 把 `@auto-mas/host` 仅仅理解成 ui+blocks 的总称 |
| **不立项 `@auto-mas/maafw`** | MaaFW 家族组件以 `MaaFW-Adapter` 为基准在相关插件仓内收敛，不新开宿主公开包 | 在宿主新建 `@auto-mas/maafw` 公开层 |

「禁止复制 `usePanel`」是**禁止再实现**，不是禁止把 `docs/plugin/panel-sdk.d.ts` 整份复制到插件的 `env.d.ts`。

---

## 2. 三个边界（只有三个）

| 方向 | 载体 | 定义处 | 谁写 |
| :--- | :--- | :--- | :--- |
| 宿主 → 全局 | `globalThis.__AUTO_MAS_HOST__` | `frontend/src/plugin-host/installHostRuntime.ts` | 宿主 |
| 宿主 → 页面 | `props.panel` | `docs/plugin/panel-sdk.d.ts` 的 `PluginPanelContext` | 宿主 |
| 插件 → 宿主 | `globalThis.__AUTO_MAS_PLUGIN_MODULE__` | `src/<pkg>/ui/<page>.js` | 插件 |

宿主注入的十个键为：`vue / vueI18n / antd / icons / ui / blocks / controls / host / vuedraggable / dayjs`。其中 `controls` 承载可选的控件包装与组件池接口；`host` 供插件从 `@auto-mas/host` 取用 `usePanel`（标准 `build.mjs` 映射 `'@auto-mas/host': '__AUTO_MAS_HOST__.host'`）。

绕过上述三个边界直接读取对方内部实现（含只读类型），即视为越界。

---

## 3. 责任划分

### 3.0 改哪边？先查这张表

拿到需求后，先按这一张表判断改动属于宿主仓库（`AUTO-MAS`）还是插件仓库（`auto-mas-plugin-*`）；拿不准时停下来确认，不要先在宿主里写 `if (pluginName === ...)` 兜底。

| 你想做的事 | 改哪边 | 怎么落 | 不要这么做 |
| :--- | :--- | :--- | :--- |
| 给某个游戏/专项加专属字段、默认值、校验、文案 | **插件** | 插件 `config/`、`i18n/` | 往宿主 `app/`、宿主词表或声明式引擎里塞该游戏名 |
| 给某个游戏/专项加专属区块或自定义控件 | **插件** | 在插件 `ui/` 写组件，按 `<plugin_name>:<name>` 登记到 `manifest.json` 的 `components`，放进 `blueprint`（或整页 `entry`） | 往宿主 `frontend/src/plugin-host/blocks/` 或 `modules/` 加游戏专用组件 |
| 调整某个专项页面的区块顺序、显隐条件、列宽 | **插件** | 改插件 `ui/manifest.json` 的 `blueprint`（支持 `showWhen` / `span` / `props`） | 在宿主 `ConfigEditor.vue` 里按 `scriptType` 调整顺序 |
| 调用插件自己的后端动作（登录、校验路径、更新引擎） | **插件** | 插件提供 HTTP 接口，插件前端调 `panel.request(...)` | 自己 `fetch('/api/scripts/...')` 或在宿主加转发特判 |
| 读写本配置页面的字段值 | **插件调 `panel`，宿主执行** | 读 `panel.values` + `panel.configRevision`，写 `panel.saveConfig(...)` | 插件自己 `fetch` 配置、写死默认值兜底、或自建写队列 |
| 新增所有专项都能复用的通用 UI 控件或整块 | **宿主** | 加进 `shared/ui/`（`@auto-mas/ui`）或 `plugin-host/blocks/`（`@auto-mas/blocks` + `hostBlocks.ts`），同步 `panel-sdk.d.ts` | 在多个插件仓各自复制一份通用 AntD 封装 |
| 修改蓝图字段、`components` 校验规则、`panel` API 或保存队列 | **宿主** | `app/models/schema.py` + `app/plugin/frontend.py` + `plugin-host/` + `panel-sdk.d.ts` + 重生 `frontend/src/api/` | 手改 `frontend/src/api/` 或只改一端校验 |
| 修改插件样式 | **插件** | 用 SFC `scoped` 或 `@scope` 限定在插件根节点内 | 写全局裸 `.ant-*` 覆盖宿主样式 |
| 某个插件出现 bug | **插件** | 回对应插件仓复现并修复 | 在宿主里按插件名或 `scriptType` 加兼容补丁 |

提 PR 前快速核对 5 件事：
1. 宿主代码里有没有出现具体游戏名 / 插件 ID / 专属路由判断？（`General` 与 `UniversalPlanConfig` 存量兼容除外）
2. 插件 `components` 键名是不是都带 `<plugin_name>:` 前缀且后缀非空？
3. 插件读写配置是不是都走 `panel`（没有自建 `fetch` 配置、默认配置对象或保存队列）？
4. 插件样式有没有裸 `.ant-*` 泄漏到宿主？
5. 改宿主后端 schema 后有没有通过生成器更新 `frontend/src/api/`（没有手改）？

### 3.1 宿主负责

1. **解释指令**：读 `manifest.json` 的 `bindings` + `pages`，校验并加载 `pages.<id>.web.components`（键名必须带 `<plugin_name>:` 前缀）注册到 `defaultHostRegistry.extend()` 子注册表，再挂载 `web.entry` 页面或纯 `web.blueprint` 蓝图，注入 `panel` 并提供 `PANEL_CONTEXT_KEY` / `PANEL_REGISTRY_KEY`。
2. **唯一的写队列**：`frontend/src/platform/config/useSaveQueue.ts` 是全前端共享的模块级 FIFO 单例。所有正式提交都从它走。Checkpoint 编辑页的普通输入同步更新宿主内存草稿。
3. **统一拼装层（组件池 + 蓝图）**：`plugin-host/composition/` 提供 `PanelRegistry`（`createPanelRegistry` / `createHostRegistry`）与 `BlueprintRenderer.vue`；蓝图是纯数据指令，只描述摆什么、绑哪组/哪字段、静态 `showWhen` 与 `span`，不含逻辑，宿主与插件组件按名统一调度。
4. **声明式渲染器**：`plugin-host/declarative/` 下的 `DeclarativeForm` / `DeclarativeField` / `DeclarativeControl` / `declarativeLayout.ts`。`DeclarativeField` 在 `hint.widget` 命中 `PANEL_REGISTRY_KEY` 注册的自定义控件时直接渲染该控件并保留标签、报错、显隐与 24 格布局。
5. **两层零件的契约**：`@auto-mas/ui` 与 `@auto-mas/blocks` 导出的每一个名字，都必须有明确契约（见 [component-contracts.md](component-contracts.md)）。

### 3.2 宿主不负责（也不许知道）

以下内容禁止再进入宿主前端（除内置 `General` 专项与 `UniversalPlanConfig` 存量兼容外）：

- **不认识 `pluginId` / `scriptType` / `planType`**：专项与外置计划元数据统一由插件 `manifest.json` 的 `bindings` 与包图标提供。
- **不按专项分支写遥测、HTTP 路由或业务特判**：私有接口全部由插件提供并经 `panel.request` 转发。
- **不在宿主词表或声明式引擎里写死专项词条与字段映射**：插件词条放在各插件 `i18n/` 中，宿主 Block 按通用字段绑定（如 `ConfigSourceBlock` 的 `baseBinding` / `quickConfigBinding`）工作，不假定固定字段名。

### 3.3 插件负责

1. 在 `ui/manifest.json` 声明页面：纯组件编排用 `components`（键名必须带 `<plugin_name>:` 前缀）+ `blueprint`；完整自定义页用 `entry` 导出到 `__AUTO_MAS_PLUGIN_MODULE__`。
2. 写出页面：常规部分用 ui / blocks 拼；专项特有部分可以写在自己的页面里。
3. 用 `panel` 读写配置。带 `frontend/` 构建链的插件统一写：

```ts
import { usePanel } from '@auto-mas/host'
const panel = usePanel(props.panel)
```

签名锁定为：

```ts
export function usePanel(panel: PluginPanelContext, options?: { checkpoint?: boolean }): PluginPanelContext
```

约束：

1. 入参必须是宿主已经注入的 `PluginPanelContext`，禁止在 `usePanel` 内重新 `fetch` 配置。
2. 返回值就是 `PluginPanelContext`，同一写入口仍是 `saveConfig`，不新增 `update` / `commit` / `submitted` 或其他配置 API。
3. 正式提交在内部进入 `useSaveQueue`；禁止内部再做 `submitted` / Promise 链。
4. 读路径不复制一份配置，仍用 `panel.values` + `panel.configRevision`（`values` 是原地变更，浅层 `watch` 不触发，必须兼听 `configRevision`）。
5. **宿主注入的 `panel.saveConfig` 本身不能成为绕过队列的第二条路**；零构建插件可直接调用 `props.panel.saveConfig`。
6. 带构建链插件必须从 `@auto-mas/host` 调用 `usePanel`，禁止再包一层或各仓自己实现；允许把 `docs/plugin/panel-sdk.d.ts` 整份复制到 `env.d.ts`。
7. 私有业务接口走 `panel.request`，由宿主转交，不另拉一条线。

插件**不负责**：自己实现写队列、自己实现配置读回、假设宿主认识自己、自建外壳。

### 3.4 `createCustomControl`（可选接口）

`createCustomControl(spec)`（`frontend/src/plugin-host/pluginControls.ts`）把插件自写组件包装成受控控件，既可登记到 `PanelRegistry`，也可在声明式表单中按 `hint.widget` 调度。它是可选接口，不要求插件接入。

---

## 4. 写时序：只有一个队列

### 4.1 唯一的队列是 `useSaveQueue`

`frontend/src/platform/config/useSaveQueue.ts` 导出模块级单例 `useSaveQueue()`：

- 全前端共享同一条 FIFO；
- `enqueue(run, key)`：同 owner 同 `key` 的未开始任务合并为最后一次；`key === undefined` 作为顺序屏障，阻断跨屏障合并；
- `waitForIdle()` 等待队列空闲。

宿主配置正式写入、`usePanel(panel).saveConfig`、`props.panel.saveConfig` 与自定义控件均复用同一条 `useSaveQueue`，每次保存只入队一次。

专项编辑页可用 `usePanel(props.panel, { checkpoint: true })` 启用宿主草稿。普通表单把 `panel.editPhase` 传给 `saveConfig`。在返回的面板上调用 `commit` 或省略阶段，会先更新草稿，再立即触发整页 Checkpoint。只有最终写入才进入队列。未启用的面板仍按指定字段提交，插件设置页继续使用自己的保存入口。具体行为见[动态 UI](ui.md)。

Checkpoint 开始时宿主立即暂停用户交互。注册了 `{ checkpoint: true }` 的守卫可完成已经开始的编辑，随后宿主冻结草稿并提交一次。超过 200 ms 才显示保存提示。重载或卸载使正在等待的守卫失效，宿主取消这次提交并保留草稿。保存期间收到的刷新请求等待写入结算，与保存后的回读合并。

进入或离开子页、切换账号、离开编辑页或正常关闭应用前，宿主会顺序执行通过 `panel.registerBeforeLeave` 注册的插件守卫。同一配置内切页也要通过 Checkpoint。若手动保存已在进行，宿主复用提交结果，只补跑离页专属守卫。切页失败时保留原页和草稿。

守卫属于当前面板挂载，卸载、重载或降级时自动清理。每次执行会注入当次独立的 `{ signal, confirm }`，守卫内如需确认应调用 `context.confirm`（避免迟到回调借用面板级 `panel.confirm`）。单次离页或关窗中所有插件守卫共用 10 秒。守卫抛错或超时时，宿主中止本次离开，关闭守卫弹窗并保留草稿。`saveConfig` 继续沿用原有契约。

### 4.2 串行化归属

串行化是宿主能力，不是插件义务。插件仓不得在 `shared/bridge.ts` 或页面 composable 中自建 `submitted` / Promise 串行链。

### 4.3 `panel` 的三条时序纪律

1. `panel.values` 是**原地变更**，浅层 `watch` 不触发。必须同时监听 `() => panel.configRevision.value` 与显式字段 getter。
2. 写操作走队列，**禁止** `if (working) return` 布尔锁（会吞并发保存与 `onConfigReloaded`）。重载独立于写锁并带版本号防乱序。
3. 后端面板鉴权须校验请求的 `pageId` 已绑定到当前配置。编辑器内的面走 `Plugin.resolve_frontend_surfaces(entry)`（以 `binding.surface` 为键）；独立子页（`binding.surface == "extra"`）走 `Plugin.resolve_extra_frontend_pages(entry)`（以 `binding.page` 为键）。

### 4.4 面板业务事件

插件通过 `await self.ws_relay.emit("update.progress", payload, target=entry)` 向本次启用的面板发送展示数据。`payload` 是 JSON 对象，事件名由插件定义。绑定目标时，传入所属插件当前生效的配置对象，只有绑定同一配置 UID 的面板能收到。省略 `target` 时，订阅该事件的本插件面板都能收到。

```ts
const panel = usePanel(props.panel)
const off = panel.onEvent<{ percent: number }>('update.progress', data => {
  percent.value = data.percent
})
onUnmounted(off)
```

`onEvent` 精确匹配事件名，返回可重复执行的注销函数。宿主在目标切换、停用、重载和面板卸载时清理旧监听。面板不能指定其他插件。跨插件协作使用服务。

`plugin.event` 通过现有 WS 和已授权的 Web 观察流分发。只传允许向界面公开的展示数据，不传凭据、原始日志或完整配置。返回值反映主连接发送结果。事件没有回执或重放，需要恢复的业务状态请保留快照。先订阅，再读取当前快照，重连后通过回读恢复。高频进度由插件合并发送，必要时用自己的序号处理乱序。需要全局通知时继续使用 `plugin.message`。

### 4.5 游戏管理面板

只有登记游戏类型的插件能声明 `game` 挂载位。在 `ui/manifest.json` 的 `bindings` 中添加 `{"surface":"game","page":"maintenance"}`，并在 `pages` 声明对应的 `panelApi: 2` 入口。页面 ID 由插件命名。

- 游戏操作位于设备列表与游戏配置之间。按钮来自 `action` 中可见的触发器，已有固定位置或 `action_ref` 绑定的操作只展示一次。`game.config.action.label` 提供分组标题，`action.<字段>.confirm` 提供二次确认文案，`.tip` 提供补充说明。
- 面板挂载在操作按钮下方。`panel.target.configUid` 指向当前游戏。使用 `GamePanelContext<T>` 读取 `panel.values.value.ui.maintenance` 的只读快照，`T` 由插件定义。快照变化时通过 `onConfigReloaded` 回读。操作使用 `panel.runAction('action', field)`，复用按钮确认及触发器权限校验。面板失败时通用按钮仍然可用。
- `GameEntry.ui.tag` 是可选虚拟字段。覆写带 `@virtual_field("ui.tag")` 的 `compute_tag`，返回 `TagItem` 或 `None`。文本可直接显示，也可以填写插件自身的完整 i18n 词条键。操作中、异常、待恢复和使用中优先显示。
- 额外配置分组接在 `info` 后面，按声明顺序独立保存和取消。新建游戏仍使用 `info` 模板，新建模拟器实例使用 `creation`。

### 4.6 其余 `PluginPanelContext` 宿主能力

以下能力均已在 `panel-sdk.d.ts` 声明，插件按需调用（旧容器或非对应挂载面可能为 `undefined`）：

| 成员 | 用途与边界 |
| :--- | :--- |
| `requestLocal` / `showDesktopSession` / `onDesktopSessionChange` | 仅在 `tools` 挂载面提供；调用本机工具接口前宿主校验窗口可见性并申请一次性授权凭证，不透出桌面 IPC。 |
| `openScriptSettings` / `startNativeSession` / `openRestoreModal` | 托管配置编辑页提供的宿主动作（打开脚本设置、启动原生配置/只读会话、定位配置恢复入口）。 |
| `hasBackupTargets` | 当前编辑目标是否存在可恢复的配置备份，用于控制恢复入口可用性。 |
| `pickPath` / `confirm` / `notify` / `openExternal` / `openPage` / `back` | 通用宿主交互入口；`openExternal` 仅放行 `http(s)` 与 `mailto:`。 |

---

## 5. 两层零件、准入、组件裁定、命名与目录

### 5.1 两层零件

| 层 | 是什么 | 认不认 `panel` | 谁负责 | 仓库里的名字 | 例子 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| 小控件 | 通用零件，自己不管配置 | **不认** | 宿主提供 | `@auto-mas/ui` | 步进器、下拉选择、开关 |
| 整块 | 各页面都一样的区块，只写一份 | **认**（只接收 `panel`） | 宿主提供 | `@auto-mas/blocks` | 基本设置、模拟器管理 |
| 专项页面 | 专项自己写出的页面，由宿主产生 | 由宿主注入 `panel` | 插件写页面，宿主挂载 | manifest 里的 pages 与入口 | 关卡配置、插件自有子页 |

### 5.2 准入判据

| 判据 | 归位 |
| :--- | :--- |
| 字段集合构成子集链（能参数化成并集） | **进库**（进 `@auto-mas/blocks` 或 `@auto-mas/ui`，按是否认 `panel`） |
| 副本行数跨 2× 或词条交集 ≤ 1 | **各仓自持**，只改名消歧 |
| 差异只在数据、骨架相同 | 在相关插件仓收敛，**不立项 `@auto-mas/maafw`** 宿主公开包 |

### 5.3 已裁定的组件归属

| 组件 | 裁定 |
| :--- | :--- |
| 用户页 `BasicInfoSection` | 收进宿主 `BasicInfoBlock`（已支持 `heading`、`tag` 只读类型、`tooltip` 富标签、逐字段栅格），不要按具体专项硬编码字段 |
| 脚本页 `BasicInfoSection` | 字段为 `Name/Path`，与用户页无重叠，不合并，改名消歧 |
| 三个 `StageConfigSection` | 词条交集 ≤ 1，**不合并**，各自命名为 `HSRStageConfig` / `MaaStageConfig` / `SrcAscensionMaterials` |
| `MaaFW*` 三仓组件 | **基准 = `MaaFW-Adapter`**，不新开 `@auto-mas/maafw` 公开包；近档直搬（`MaaFWQueueChips`、`MaaFWQueueGlobalOptionsRow`、`MaaFWOptionCaseLabel`、`MaaFWGlobalOptionsPanel`、`MaaFWQueueCard`），中档对齐签名（`MaaFWTaskWeekdaysField`、`MaaFWQueueEmptyTemplates`、`MaaFWOptionNotes`、`MaaFWQueueTaskRow`），远档逐件对照旧版裁决（`MaaFWDescriptionView`、`MaaFWQueueContextBar`、`MaaFWQueueTemplateModal`、`MaaFWTaskConfigPanel`） |
| 插件 `shared/bridge.ts` | 带构建链插件统一删除自建 `bridge.ts`，改走 `@auto-mas/host` 的 `usePanel(props.panel)` |

### 5.4 迁移与交互原则

迁移或收敛组件时以用户已有操作习惯为基准，不借收敛之名顺便视觉改版；区分「搬家造成的偏差（改回旧习惯）」与「历史本就不同的模块（不强行合并）」。

### 5.5 命名与目录

完整宿主目录分层和依赖规则见 [frontend/ARCHITECTURE.md](../../frontend/ARCHITECTURE.md)；本文档只约束插件 UI 契约与公开包边界：

| 目录 | 放什么 | 不放什么 |
| :--- | :--- | :--- |
| `frontend/src/plugin-host/` | **唯一对外的插件契约层**：`contract.ts`（按能力组合的类型真源）、`runtime/`（挂载、守卫、请求、`usePanel`）、`composition/`（组件池与蓝图）、`blocks/`（`@auto-mas/blocks`）、`declarative/`、`widgets/`（多处共享的配置控件） | 业务页面（`modules/`）或通用基础 UI 原语（`shared/ui/`） |
| `frontend/src/platform/` | 宿主基础设施与共享数据层（`config/` 保存队列、`i18n/`、`websocket/`、`logs/`、`telemetry/`、`appearance/`、`ui/` 宿主内部共用组件） | 反向依赖 `plugin-host/`、`modules/` 或 `app/` |
| `frontend/src/shared/ui/` | `@auto-mas/ui` 的全部零件，文件名与导出同名 | 认 `panel` 的整块；宿主外壳；`modules/` 里的实现 |
| `frontend/src/app/` | 宿主壳与组合根：总布局、标题栏、关窗与初始化流程、路由实例 | 会给插件用的 `ui` 或 `blocks` |
| `frontend/src/modules/` | 20 个业务模块（如插件中心、设置、队列、通用配置编辑器 `modules/scripts/configEditor/`） | 被 `plugin-host/`、`platform/` 或 `shared/` 反向导入的实现 |
| 插件包的 `ui/` | 与 manifest 的 pages 一一对应的页面入口，以及只属于该插件的零件 | 再实现 `usePanel`、自建保存队伍，或摆进宿主目录 |

| 对象 | 怎么命名 | 不要做什么 |
| :--- | :--- | :--- |
| 小控件 `@auto-mas/ui` | PascalCase，文件名等于导出名；字段用 `Field`，行用 `Row`，容器沿用 `SectionCard`、`AppPage` 等 | 不要用 `Block` 或 `Section` 后缀 |
| 整块 `@auto-mas/blocks` | 以 `Block` 结尾，只接收 `panel` | 不要再对外导出一份同义的 `XxxSection`；内部子组件放在 `internal/`，不进公开导出表 |
| 专项页面和专项组件 | 用专项域名前缀消歧（如 `HSRStageConfig`、`MaaStageConfig`、`SrcAscensionMaterials`） | 不要用通用名 `StageConfigSection`，也不要用宿主的 `Block` 后缀 |
| 事件 | 双向绑定优先 `defineModel`；该落盘用 `save`，值变了用 `change`，控件必须透传 `disabled` | 不要同时暴露 `change` 和 `update:X` 表示同一件事 |

插件只从 `@auto-mas/ui`、`@auto-mas/blocks`、`@auto-mas/host` 取值；`plugin-host/`、`platform/` 与 `shared/` 不得反向依赖 `modules/` 或 `app/`。

---

## 6. 红线（全部可机器检查）

1. **配置只从宿主注入的 `props.panel` 读**（`values` + `configRevision`）。带构建链插件经 `usePanel(props.panel)` 取得同一份配置，零构建插件可直连 `props.panel`。禁止 `fetch` 配置、禁止前端写死默认值兜底。
2. **不自己实现 `usePanel`**。`shared/` 里出现 `saveConfig` / `update` 的本地实现即违规（把 `panel-sdk.d.ts` 复制到 `env.d.ts` 除外）。
3. **不新建写队列**。除 `useSaveQueue` 外任何模块出现 promise 链串行配置写入，即违规。
4. **宿主不新增下游名字**。`frontend/src/{plugin-host,platform,shared}/` 下不得新增 `pluginId` / `scriptType` / `planType` / 游戏名硬编码（`modules/home/satellite*` 彩蛋与 `modules/plugin-center/` 除外）。本条目前靠评审把关、尚未接入静态拦截；存量兼容白名单为：`plugin-host/runtime/panelRequests.ts`（`hsr_adapter` 历史授权与遥测分支）、`platform/services/useMaaEndIssueReport.ts`、`platform/runtime/openExternal.ts`、`platform/scripts/{scriptMetadata,useScriptApi,maafwFamily,script}.ts`、`platform/plans/usePlanApi.ts`、`platform/telemetry/analytics*` 与 `platform/i18n/` 预置文案，随对应迁移逐项清理。
5. **词表键集保持一致**：基础词表为 `i18n/{zh-CN,en-US,ja-JP}.json`，可选的 `i18n/{zh-TW,de-DE,sv-SE}.json` 可以只提供已翻译的键；已有词条应沿用基础词表键名和插值。宿主也接受下划线兼容名及旧名（如 `zh_TW.json`、`de.json`），新文件请用推荐名。
6. **词表分阶段审计**。`yarn audit:i18n --check` 只检查宿主。合并后 `yarn audit:i18n:plugins --check` 使用本批 wheel 的词表、代码与面板资源，按发行元数据声明的插件 ID 检查命名空间。不得用本地源码、额外词表或宿主 `res/i18n` 中的副本补齐插件缺译。
7. **样式不出作用域**：非 SFC scoped 的 CSS 必须包在 `@scope (.mas-plugin-root[data-plugin-id='<id>'])` 内。
8. **一律走 `pages` + `bindings`**：`ui_blocks`、`frontend_block_pages` 与 `ConfigBlockList.vue` 已移除；纯组件编排页面直接通过 `blueprint` + `components` 声明。
9. **`entries/` 与 `pages/` 必须和 `manifest.json` 的 `pages` 一一对应**（数量相同、文件名相同）。

---

## 7. 现行兼容边界与待收尾项

- **宿主侧接口兼容模型**：创建、编辑与插件调用已迁到通用门面，宿主仍暂时保留少量 MaaFW 接口类型与 HSR 旧 wheel 兼容模型（#2377），待对应发行线淘汰后清理。
- **下游插件收敛**：各带构建链插件仓仍需确保移除 `shared/bridge.ts`、改走 `usePanel(props.panel)`，并按 §5.3 收敛 `BasicInfoBlock`、`StageConfig` 命名与 MaaFW 家族组件。
