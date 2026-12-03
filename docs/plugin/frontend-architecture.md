# 插件前端架构（`panelApi: 2`）

> 状态：**定稿候选 v1**（2026-12-03）· 维护者：前端负责人
> 本文是插件前端唯一规范。与 `ui.md` 冲突时以本文为准。
> 配套契约：[component-contracts.md](component-contracts.md) · 漂移实测：[component-drift-comparison.md](component-drift-comparison.md)

---

## 0. 一句话

**宿主不认识下游，所以下游必须能被宿主认出来——认出来的方式不是名字，是字面量。**

宿主的状态是「我按指令组装页面，组件来自谁我不关心」；插件的状态是「我伪装成宿主的组件」。
把这两句话钉死，整个前端就只剩一个问题：**字面量表够不够用**。

---

## 1. 三个边界（只有三个）

| 方向 | 载体 | 定义处 | 谁写 |
| :--- | :--- | :--- | :--- |
| 宿主 → 全局 | `globalThis.__AUTO_MAS_HOST__` | `frontend/src/host/installHostRuntime.ts`（40 行） | 宿主 |
| 宿主 → 页面 | `props.panel` | `docs/plugin/panel-sdk.d.ts` 的 `PluginPanelContext` | 宿主 |
| 插件 → 宿主 | `globalThis.__AUTO_MAS_PLUGIN_MODULE__` | `src/<pkg>/ui/<page>.js` | 插件 |

`installHostRuntime.ts` 现在注入九个键：`vue / vueI18n / antd / icons / ui / blocks / controls / vuedraggable / dayjs`。
插件 `build.mjs` 的 `globals` 把这些映射成 external，所以插件不打包 Vue / AntD。

**越界的定义**：任何一侧绕过这三个面去读对方内部，即为越界。不受理「只是读一下类型」的例外。

---

## 2. 责任划分

### 2.1 宿主负责

1. **解释指令**：读 `manifest.json` 的 `bindings` + `pages`，加载 `pages.<id>.web.entry`，挂载，注入 `panel`。
2. **唯一的写队列**：`frontend/src/composables/useSaveQueue.ts`（84 行）是全前端共享的模块级 FIFO 单例。所有配置写操作都从它走。
3. **声明式渲染器**：`components/declarative/` 下的 `DeclarativeForm`(257L) / `DeclarativeField`(191L) / `DeclarativeControl`(324L) / `declarativeLayout.ts`(187L)。
4. **组件字面量**：`@auto-mas/ui` 与 `@auto-mas/blocks` 导出的每一个名字，都必须有明确契约（见配套契约文档）。

### 2.2 宿主不负责（也不许知道）

| 禁止项 | 现状违规 | 违反的形态 |
| :--- | :--- | :--- |
| 认识 `pluginId` / `scriptType` | `frontend/src/plugins/scriptAdapters.ts:17-46` — 13 条硬编码（pluginId → scriptType → logo → planConfigType） | 宿主知道下游名字 |
| 认识 `planType` | `frontend/src/utils/planTypeRegistry.ts:16-20` — `OKNTE / MAA / MAA_END / MSS` 四个类型 + `() => import('@/views/plan/tables/UniversalPlanTable.vue')` | 宿主知道下游名字 |
| 按 `script_type` 分支 | `frontend/src/host/usePluginUiRuntime.ts:398-447` — `HSR` / `Okww` / `BAAH` 三段遥测 | 宿主知道下游名字 |
| 专项 HTTP 路由 | `app/api/scripts/hsr.py`（160 行） | 宿主知道下游名字 |
| 专项词条 | `res/i18n/zh_CN.json` 3,127 行里 88 行专项前缀键 | 宿主知道下游名字 |
| 专项词条映射 | `components/declarative/declarativeI18n.ts:35,63` — `maafwUpdateChannel*` / `baahUserTag` | 宿主知道下游名字 |

**这六项是同一个病**：边界没被类型钉住，所以两边都在往对方那边长。

### 2.3 插件负责

1. 产出 entry 组件，导出到 `__AUTO_MAS_PLUGIN_MODULE__`。
2. **在宿主的字面量表内**组装页面。
3. 用 `panel` 读写配置。

插件**不负责**：自己实现写队列、自己实现配置读回、假设宿主认识自己。

### 2.4 `@auto-mas/controls` 是逃生舱，不是常规通道

`createCustomControl(spec)`（`frontend/src/host/pluginControls.ts:98`，358 行）把插件自写的组件包装成宿主可识别的 `DeclarativeHint.component` 值。

它是**声明式表达力不足时的例外通道**。常规通道永远是 `ui` + `blocks` 的字面量。

⚠️ 现状：这条通道**尚未接到 renderer 上**。`components/declarative/` 里 grep `customControls|registry|resolveControl` → 0 处；`DeclarativeControl.vue:86-102` 的 `kind` 只认 `input / switch / path / number / select / date / button / dropdown-button / textarea / segmented / time / datetime`。目前只能在插件手写页面里手动 `h(StageCountControl, { panel, group, field })`。

---

## 3. 字面量表（框架的地基）

宿主既然"不关心组件来自谁"，就必须先把**它认识的字面量**定义死。现在有两套，都没成型。

### 3.1 声明式字面量：`DeclarativeHint`

字段涉及：`component / editable / masked / secret / min / max / precision / step / multiple / ordered / path_kind / path_must_exist / path_extensions / widget / format / state / description / options`

⚠️ 现状：**只存在于 `frontend/src/composables/useDeclarativeOptions.ts`，没有进 `docs/plugin/`**。插件要写自定义控件必须读 hint，但读不到契约。**必须补进 `panel-sdk.d.ts`。**

### 3.2 组件字面量：`@auto-mas/ui` / `@auto-mas/blocks`

⚠️ 现状：`panel-sdk.d.ts` 第 117 / 142 行各一处 `type AnyComponent = any`，**29 个导出**（ui 21 + blocks 8）全部落在这个 `any` 之下。插件写错事件名，TypeScript 不报错。**「伪装成宿主组件」目前在类型层面完全无约束。必须替换为真实签名（见配套契约文档）。**

---

## 4. 写时序：只有一个队列

### 4.1 唯一的队列是 `useSaveQueue`

`frontend/src/composables/useSaveQueue.ts:59` 导出 `useSaveQueue()`，模块级单例：

- `const globalQueue: QueuedSave[] = []`（:14）—— 全前端共享同一条 FIFO
- `enqueue(run, key)`：同 `owner` 同 `key` 的未开始任务合并为最后一次；`key === undefined` 作为**顺序屏障**，阻断跨屏障合并（`findCoalesceTargetIndex` :18-26）
- `waitForIdle()`（:84-89）

宿主自己全都在用它：`useDeclarativeConfigEditor.ts:98`、`useGameBinding.ts:96`、`useSettingPersistence.ts:42`、`QueueCycleSettings.vue:16`、`GeneralUserEdit.vue:195`、`UniversalPlanSelector.vue:101`。

### 4.2 现状：三条互不知情的队列并存

| # | 位置 | 行数 | 说明 |
| :- | :--- | --: | :--- |
| 1 | `composables/useSaveQueue.ts` | 84 | 宿主正式队列 |
| 2 | `host/pluginControls.ts:132,347-349` | — | 自定义控件私有 `submitChain` |
| 3 | 8 个插件仓的 `shared/bridge.ts:23,82-89` | 108–187 | 每个仓自建 `submitted` 链 |

**结论**：串行化是宿主能力，不是插件义务。「谁写谁负责串行」是描述现状，**不是设计规则**。

### 4.3 `panel` 的三条时序纪律

1. `panel.values.value` 是**原地变更**，浅层 `watch(config)` 不触发。必须同时监听 `() => panel.configRevision.value` 与显式字段 getter。
2. 写操作走队列，**禁止** `if (working) return` 布尔锁（会吞并发保存与 `onConfigReloaded`）。重载独立于写锁并带版本号防乱序。
3. 后端面板鉴权必须用 `Plugin.resolve_frontend_surfaces(entry).get(page)`；`frontend_block_pages()` 在 `ui_blocks` 删除后返回 `{}`，会 409「插件界面已失效」。

---

## 5. 组件库分层与准入

### 5.1 三层

| 层 | 认不认 `panel` | 谁产出 | 谁消费 |
| :--- | :--- | :--- | :--- |
| `@auto-mas/ui` | **不认**。纯控件 | 宿主 | 插件 + 宿主自己 |
| `@auto-mas/blocks` | 认（吃 `panel`） | 宿主 | 插件 |
| `@auto-mas/controls` | 认（`panel` + `group` + `field`） | **插件** | 宿主 renderer + 插件 |

### 5.2 准入判据（可机器判，不靠感觉）

实测所有副本**没有一对字节相同**，所以统一靠**收敛语义**，不靠删重复文件。

| 判据 | 归位 |
| :--- | :--- |
| 字段集合构成子集链（能参数化成并集） | **进库** |
| 副本行数跨 2× 或词条交集 ≤1 | **各仓自持**，只改名消歧 |
| 差异只在数据、骨架相同 | 进家族层（如 `@auto-mas/maafw`） |

### 5.3 逐组件的裁定结果

| 组件 | 实测 | 裁定 |
| :--- | :--- | :--- |
| `BasicInfoSection` ×5（用户页） | 骨架**零漂移**（`UserAccountHeading` + `section-header` + `UserBasicInfoFields` 5/5 一致），差异全在扩展字段区 | **进 `BasicInfoBlock`**，补 4 项：heading、`a-tag` 只读类型、`a-tooltip` 富标签、逐字段栅格 |
| `BasicInfoSection` ×1（脚本页，581 行） | 字段是 `Name/Path`，与用户页无重叠 | **不入同一块**，改名消歧 |
| `StageConfigSection` ×3 | 310 / 374 / 799 行；词条交集 HSR∩MAA=0、HSR∩SRC=1、MAA∩SRC=0；`t()` 调用 9 / 30 / 170 | **不统一**，改名 `HSRStageConfig` / `MaaStageConfig` / `SrcAscensionMaterials` |
| `MaaFW*` ×13 ×3 仓 | 三仓等距（517 / 574 / 549，medoid M9A 1066 vs MaaFW 1091，差 2.3%）；差异主要是桥接签名 | **基准 = MaaFW-Adapter**（语义之家）；5 近档直搬，4 中档改签名，4 远档逐个裁决 |
| `shared/bridge.ts` ×8 | 108–187 行，hash 全不同，4 种签名流派 | **全部删除**，改 `usePanel(props.panel)` |

### 5.4 复刻基线的定位

**v5.9.0 不是还原目标，是漂移参照物。** 用途只有一个：判断某处差异是「迁移引入的」还是「历史上本来就有的」。

推论：收敛后**必然有可见的界面变化**。这是接受的代价，不是要避免的事故。

---

## 6. 红线（全部可机器检查）

1. **配置只从 `props.panel` 读**。禁止 `fetch` 配置、禁止前端写死默认值兜底。
2. **不复制 `usePanel`**。`shared/` 里出现 `saveConfig` / `update` 的本地实现即违规。
3. **不新建写队列**。除 `useSaveQueue` 外任何模块出现 promise 链串行，即违规。
4. **宿主不出现下游名字**。`frontend/src/{host,components,utils,plugins}/` 下出现任何 `pluginId` / `scriptType` / `planType` / 游戏名即违规（`components/satellite/` 彩蛋与 `views/` 内插件中心除外，需白名单）。
5. **词表三份键集完全相等**：`i18n/{zh-CN,en-US,ja-JP}.json`，文件名用这九个字符。
6. **样式不出作用域**：非 SFC scoped 的 CSS 必须包在 `@scope (.mas-plugin-root[data-plugin-id='<id>'])` 内。
7. **不新增 `ui_blocks`**。该机制在删除通道上，新页面一律走 `pages` + `bindings`。
8. **`entries/` 与 `pages/` 必须和 `manifest.json` 的 `pages` 一一对应**（数量相同、文件名相同）。

---

## 7. 现状台账（开发者从这里领取任务）

### 7.1 P0 — 地基

| # | 事项 | 文件 | 验收 |
| :- | :--- | :--- | :--- |
| 1 | `@auto-mas/host` 变成真模块 | `host/installHostRuntime.ts` 加 `host` 键；新建 `host/panelRuntime.ts` | 8 仓 `bridge.ts` 可删 |
| 2 | `panel-sdk.d.ts:117,142` 的 `type AnyComponent = any` 换成 29 个真实签名 | `docs/plugin/panel-sdk.d.ts:116-151` | 插件写错事件名能报错 |
| 3 | `PluginPanelContext` 补 `groups` | 运行时已有（`usePluginUiRuntime.ts:94`），类型缺 | `BasicInfoBlock.vue:31` / `pluginControls.ts:191,214` 不再报错 |
| 4 | `DeclarativeHint` 进 SDK | 从 `composables/useDeclarativeOptions.ts` 抽取 | 插件能读 hint 契约 |
| 5 | `createCustomControl` 接进 renderer | `DeclarativeControl.vue:86-102` 的 `kind` | 声明 `component: 'x'` 能渲染 |

### 7.2 P1 — 边界收口

| # | 事项 | 文件 |
| :- | :--- | :--- |
| 6 | `scriptAdapters.ts` 13 条硬编码 → manifest `bindings`（含 icon 字段） | `frontend/src/plugins/scriptAdapters.ts` |
| 7 | `planTypeRegistry.ts` 4 个计划类型 → `bindings[].planType` | `frontend/src/utils/planTypeRegistry.ts:16-20` |
| 8 | `usePluginUiRuntime.ts` 3 段专项遥测分支 → 通用事件 | `frontend/src/host/usePluginUiRuntime.ts:398-447` |
| 9 | 886 / 1575 个专项 API 模型 + 9 个专项 Service 迁出主仓 | `frontend/src/api/models`、`services` |
| 10 | 88 行专项词条迁出 | `res/i18n/zh_CN.json` |

### 7.3 P2 — 结构收敛

| # | 事项 |
| :- | :--- |
| 11 | `BasicInfoBlock` 补 4 项能力，5 份 `BasicInfoSection` 删除 |
| 12 | `StageConfigSection` ×3 改名消歧 |
| 13 | MaaFW 家族以 MaaFW-Adapter 为基准收敛 13 件 |
| 14 | `components/ui/index.ts:19-22` 反向导入 `views/EditView/Script/components/` 的 4 个控件搬进 `ui/`（消除环形依赖） |
| 15 | 8 仓接入 `createCustomControl`（现在是 0 使用） |

### 7.4 P3 — 删双模式

| # | 事项 |
| :- | :--- |
| 16 | `ConfigEditor.vue` 5 处 + `useDeclarativeConfigEditor.ts` 1 处 `context?.blocks != null` 分支删除 |
| 17 | `ConfigBlockList.vue` 删除 |

⚠️ **P3 必须最后做**。单独先做会同时打断新旧两条线。

---

## 8. 迁移不可逆顺序

**Phase A**（P0 地基：宿主立 `host` 键）→ **Phase B**（P1 + P2：边界收口与结构收敛）→ **Phase C**（P3：删双模式）。

**顺序不能换。** 若 P1 未完成就做 P2，收敛出来的库会继续被三条私有队列与九处硬编码污染。

---

## 附：本文规定 / 不规定

| 规定 | 不规定 |
| :--- | :--- |
| 三个边界与名称 | 页面内部组件树 |
| 宿主不得知道下游 | 插件 `features/` 怎么划分 |
| 唯一写队列 = `useSaveQueue` | 队列内部的合并策略 |
| `usePanel` 的返回形态 | 插件代码风格 |
| 两个字面量表必须进 SDK | 词条 key 命名风格 |
| 组件准入的两条判据 | 用 CSS 还是 AntD token |
| 红线 8 条（机器可查） | 声明式页面的字段顺序 |
| `entries`/`pages` 与 `pages` 一一对应 | `shared/` 里放几个文件 |
