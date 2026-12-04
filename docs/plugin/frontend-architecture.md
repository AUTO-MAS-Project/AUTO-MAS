# 插件前端架构（`panelApi: 2`）

> 状态：**定稿**（2026-12-03）· 维护者：前端负责人
> 本文是插件前端**唯一规范**，也是仓内按模块分组编号的演进计划。不另建第三份计划文件。
> 与 `ui.md` 冲突时以**本文为准**。
> 配套契约：[component-contracts.md](component-contracts.md) · 漂移实测与已裁定结论：[component-drift-comparison.md](component-drift-comparison.md)

---

## 0. 核心原则

**宿主产生页面，专项写出页面。** 配置只走 `panel`，保存只走一条队伍 `useSaveQueue`。宿主不认识专项名字，只按清单把页面摆出来。

这是 `panelApi: 2` 的唯一规范。

页面长什么样，由插件写：在 manifest 里声明，或写一个入口，用宿主的整块和小控件拼，也可以放只属于自己的部分。真正把页面摆上屏幕、注入 `panel`、提供外壳和保存队伍，是宿主的事。插件不自己搞外壳、写队列或请求配置。

专项页面是允许的自由度，不是逃生舱，也不是走后门。能复用 `@auto-mas/ui` / `@auto-mas/blocks` 的不要另起一套；专项特有的部分优先写在专项自己的页面里。

---

## 1. 锁定术语与禁用说法

同一概念只准使用左栏术语。右栏若出现在注释、PR、文档或 AI 生成代码里，视为语义漂移，必须改回左栏。

| 锁定术语 | 含义（只准这一种） | 禁用 / 反义说法 |
| :--- | :--- | :--- |
| **宿主产生页面，专项写出页面** | 见 §0。宿主不认识专项名字，只按清单组装。 | 把「插件伪装成宿主组件」当作唯一原则；「整个前端只剩字面量表够不够用」；「必须全部在宿主字面量表内组装、禁止自有部分」 |
| **两层零件** | 宿主只提供 `@auto-mas/ui`（小控件，不认 `panel`）和 `@auto-mas/blocks`（整块，认 `panel`） | 「三层」；把 `@auto-mas/controls` 与 ui/blocks 并列成第三层 |
| **专项页面** | 允许的自由度，不是走后门 | 「逃生舱页面」；「走后门」 |
| **`createCustomControl`** | 声明式表单要嵌专项控件时的**可选接口**。不是地基，不挡 Phase A，也不要求 8 仓接入 | 「逃生舱」；「`@auto-mas/controls` 层」；「P0 地基」；「P2 必做：8 仓接入」 |
| **`usePanel`** | 签名锁定为 `export function usePanel(panel: PluginPanelContext): PluginPanelContext`。详见 §3.3。 | 把某仓 `bridge` 的 `update` / `commit` / `submitted` / `report` 做成官方 API；各仓自己实现一份 `usePanel`；再包一层 |
| **`useSaveQueue`** | 全前端唯一写队列 | 「谁写谁负责串行」当作设计规则；`if (working) return` 布尔锁；插件自建 `submitted` 链 |
| **配置只走 `panel`** | 配置只从宿主注入的 `props.panel` 读（`values` + `configRevision`）。8 仓迁桥时经 `usePanel(props.panel)` 取得同一份配置，无桥 / 零构建仓本波仍可直连已注入的 `props.panel`。禁止自己 `fetch` 配置，禁止前端写死默认值兜底。私有业务接口走 `panel.request`，由宿主转交 | 前端另拉一条 HTTP 读配置；在页面里写死默认配置兜底 |
| **搬家不装修** | 先保证用户点同样的地方、看到同样的东西，再收拾重复代码。对照 5.9.0，尽量不改交互和视觉习惯，并**尝试复刻旧版 UI**。**不承诺每个像素都一样**，也**不是百分百像素复刻**。要砍的是重复实现和搬家造成的偏差，不是用户已经习惯的样子 | 「v5.9.0 不是还原目标」且推论「收敛后必然有可见的界面变化，这是接受的代价」；「顺便改版」；「必须像素级一致」 |
| **第一刀 / P0-1 / CUT** | 只把 `@auto-mas/host` 做成真模块，而且一次做完整。本仓验收是「8 仓 `bridge.ts` **可以删**」，不是在本仓删。第一刀**不搬文件** | 把类型补齐、拆 `submitChain`、接 `createCustomControl`、目录归位、改界面算进第一刀 |
| **`host` 键** | `globalThis.__AUTO_MAS_HOST__.host` 由宿主注入，供 `@auto-mas/host` 导出 `usePanel` | 把 `@auto-mas/host` 仅仅理解成 ui+blocks 的总称 |
| **`@auto-mas/maafw`** | **本阶段不作为公开层、不立项**。MaaFW 家族仍在 P2 以 MaaFW-Adapter 为基准收拾，不要新开宿主公开包 | 「进家族层 `@auto-mas/maafw`」作为本阶段交付 |

「禁止复制 `usePanel`」是**禁止再实现**，不是禁止把 `docs/plugin/panel-sdk.d.ts` 整份复制到插件的 `env.d.ts`。

---

## 2. 三个边界（只有三个）

| 方向 | 载体 | 定义处 | 谁写 |
| :--- | :--- | :--- | :--- |
| 宿主 → 全局 | `globalThis.__AUTO_MAS_HOST__` | `frontend/src/host/installHostRuntime.ts` | 宿主 |
| 宿主 → 页面 | `props.panel` | `docs/plugin/panel-sdk.d.ts` 的 `PluginPanelContext` | 宿主 |
| 插件 → 宿主 | `globalThis.__AUTO_MAS_PLUGIN_MODULE__` | `src/<pkg>/ui/<page>.js` | 插件 |

**当前代码**注入的键是十个：`vue / vueI18n / antd / icons / ui / blocks / controls / host / vuedraggable / dayjs`。其中 `controls` 只是现有运行时键，**不是**与 ui/blocks 并列的第三层零件。

第一刀（CUT）已注入 `host` 键，供插件从 `@auto-mas/host` 取用 `usePanel`。标准 `build.mjs` 模板已包含 `'@auto-mas/host': '__AUTO_MAS_HOST__.host'`，各插件仓的实际映射在 `MIG-*-01` 更新。

**越界的定义**：任何一侧绕过这三个面去读对方内部，即为越界。不受理「只是读一下类型」的例外。

---

## 3. 责任划分

### 3.1 宿主负责

1. **解释指令**：读 `manifest.json` 的 `bindings` + `pages`，加载 `pages.<id>.web.entry`，挂载，注入 `panel`。
2. **唯一的写队列**：`frontend/src/composables/useSaveQueue.ts` 是全前端共享的模块级 FIFO 单例。所有配置写操作都从它走。
3. **声明式渲染器**：`components/declarative/` 下的 `DeclarativeForm` / `DeclarativeField` / `DeclarativeControl` / `declarativeLayout.ts`。
4. **两层零件的契约**：`@auto-mas/ui` 与 `@auto-mas/blocks` 导出的每一个名字，都必须有明确契约（见配套契约文档）。

### 3.2 宿主不负责（也不许知道）

| 禁止项 | 违规位置与状态 | 违反的形态 |
| :--- | :--- | :--- |
| 认识 `pluginId` / `scriptType` | `frontend/src/plugins/scriptAdapters.ts:17-46` — 13 条硬编码（pluginId → scriptType → logo → planConfigType） | 宿主知道下游名字 |
| 认识 `planType` | `frontend/src/utils/planTypeRegistry.ts:16-20` — `OKNTE / MAA / MAA_END / MSS` 四个类型 + `() => import('@/views/plan/tables/UniversalPlanTable.vue')` | 宿主知道下游名字 |
| 按 `script_type` 分支 | `frontend/src/host/usePluginUiRuntime.ts:398-447` — `HSR` / `Okww` / `BAAH` 三段遥测 | 宿主知道下游名字 |
| 专项 HTTP 路由 | `app/api/scripts/hsr.py` 已迁出（[P1-06](#p1-06--专项-http-路由迁出宿主) / #2366） | 宿主知道下游名字 |
| 专项词条 | `res/i18n/zh_CN.json` 中的专项前缀键 | 宿主知道下游名字 |
| 专项词条映射 | `components/declarative/declarativeI18n.ts:35,63` — `maafwUpdateChannel*` / `baahUserTag` | 宿主知道下游名字 |
| 假定专项配置字段 | `ConfigSourceBlock.vue` 假定 `Info.Base` 与 `Info.IfQuickConfig`（见 [P1-07](#p1-07--移除-configsourceblock-对专项字段的假定)） | 宿主整块依赖专项配置结构 |

其余违规点在 **P1** 清理，必须在 P2 结构收拾之前完成。

### 3.3 插件负责

1. 产出 entry 组件，导出到 `__AUTO_MAS_PLUGIN_MODULE__`。
2. 写出页面：常规部分用 ui / blocks 拼；专项特有部分可以写在自己的页面里。
3. 用 `panel` 读写配置。本波要删桥的 8 仓在 `MIG-*-01` 中统一写：

```ts
import { usePanel } from '@auto-mas/host'
const panel = usePanel(props.panel)
```

宿主已通过 `host` 键提供 `usePanel`，SDK 已正式声明以下签名。

```ts
export function usePanel(panel: PluginPanelContext): PluginPanelContext
```

约束（必须遵守，反例见下）：

1. 入参必须是宿主已经注入的 `PluginPanelContext`，禁止在 `usePanel` 内重新 `fetch` 配置。
2. 返回值就是 `PluginPanelContext`，同一写入口仍是 `saveConfig`，不新增 `update` / `commit` / `submitted` 或其他配置 API。
3. 写操作在内部进入 `useSaveQueue`；禁止内部再做 `submitted` / Promise 链。
4. 读路径不复制一份配置，仍用 `panel.values` + `panel.configRevision`（`values` 是原地变更，浅层 `watch` 不触发，必须兼听 `configRevision`）。
5. 实现是代理还是同一对象，合同不必规定；但**宿主注入的 `panel.saveConfig` 本身不能成为绕过队列的第二条路**。
6. 必须从 `@auto-mas/host` 调用。禁止再包一层，禁止各仓自己实现一份 `usePanel`。允许把本仓库 `docs/plugin/panel-sdk.d.ts` 整份复制到 `env.d.ts` 作为类型合同。
7. 私有业务接口仍走 `panel.request`，由宿主转交，不另拉一条线。

反例（不要做）：把 MAA 或其他仓 `bridge.ts` 里的 `update(group, fields)` / `save(keys)` / `commit(group, fields)` / `submitted` / `report(...)` 做成官方 API；在页面里再包一层自己的 `usePanel`；直接使用未经过队列的注入 `saveConfig` 作为第二条写路。

插件**不负责**：自己实现写队列、自己实现配置读回、假设宿主认识自己、自建外壳。

### 3.4 `createCustomControl` 是可选接口，不是第三层，不是地基

`createCustomControl(spec)`（`frontend/src/host/pluginControls.ts`）把插件自写的组件包装成声明式表单可以嵌的控件。它只是声明式表单要嵌专项控件时的可选接口，**不和 ui、blocks 并列成第三层**，也不作为地基，不挡 Phase A，也不要求 8 仓接入。接通渲染器的工作编号是 **OPT-01**，不并入 CUT / A / MIG 的必验收。

现状（仍成立，不是「必须马上做」的理由）：这条通道尚未接到 renderer 上。`DeclarativeControl.vue` 的 `kind` 只认固定枚举；8 个插件仓与 `examples/` 当前使用数为 0。

---

## 4. 写时序：只有一个队列

### 4.1 唯一的队列是 `useSaveQueue`

`frontend/src/composables/useSaveQueue.ts` 导出 `useSaveQueue()`，模块级单例：

- 全前端共享同一条 FIFO
- `enqueue(run, key)`：同 owner 同 `key` 的未开始任务合并为最后一次；`key === undefined` 作为顺序屏障，阻断跨屏障合并
- `waitForIdle()` 等待队列空闲

宿主自己的配置写入都走它。`usePanel(panel).saveConfig` 与宿主注入的 `panel.saveConfig` 共用同一写入口，每次保存只入队一次。

### 4.2 现状：三条互不知情的队列并存（要删，但不是第一刀一次删完）

| # | 位置 | 说明 | 何时删 |
| :- | :--- | :--- | :--- |
| 1 | `composables/useSaveQueue.ts` | 宿主正式队列 | 保留 |
| 2 | `host/pluginControls.ts` 的 `submitChain` | 自定义控件私有链 | **Phase A 的 A-01**，不是第一刀 |
| 3 | 8 个插件仓的 `shared/bridge.ts` 自建 `submitted` 链 | 每个仓一条 | **MIG-*-01**（CUT 验收通过后，8 仓可并行）。CUT 的验收是这 8 份「可以删」，不是在本仓删，也不是 P1 的解锁条件 |

**结论**：串行化是宿主能力，不是插件义务。「谁写谁负责串行」是描述现状，不是设计规则。

### 4.3 `panel` 的三条时序纪律

1. `panel.values` 是**原地变更**，浅层 `watch` 不触发。必须同时监听 `() => panel.configRevision.value` 与显式字段 getter。
2. 写操作走队列，**禁止** `if (working) return` 布尔锁（会吞并发保存与 `onConfigReloaded`）。重载独立于写锁并带版本号防乱序。
3. 后端面板鉴权须校验请求的 `pageId` 已绑定到当前配置。按索引查挂载时，编辑器内的面走 `Plugin.resolve_frontend_surfaces(entry)`，以 `binding.surface` 为键，取出挂载后核对其 `pageId`。独立子页（`binding.surface == "extra"`）只在 `Plugin.resolve_extra_frontend_pages(entry)` 的索引中，以 `binding.page`（`pageId`）为键查找。`frontend_block_pages()` 只用于旧 `ui_blocks`。

---

## 5. 两层零件、准入、已裁定结果、搬家不装修、命名与目录

### 5.1 两层（不是三层）

| 层 | 是什么 | 认不认 `panel` | 谁负责 | 仓库里的名字 | 例子 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| 小控件 | 通用零件，自己不管配置 | **不认** | 宿主提供 | `@auto-mas/ui` | 步进器、下拉选择、开关 |
| 整块 | 各页面都一样的区块，只写一份 | **认**（只接收 `panel`） | 宿主提供 | `@auto-mas/blocks` | 基本设置、模拟器管理 |
| 专项页面 | 专项自己写出的页面，由宿主产生 | 由宿主注入 `panel` | 插件写页面，宿主挂载 | manifest 里的 pages 与入口 | 关卡配置、插件自有子页 |

`createCustomControl` 不在此表中作为第三层。

### 5.2 准入判据（可机器判，不靠感觉）

实测所有副本没有一对字节相同，所以统一靠收敛语义，不靠删重复文件。

| 判据 | 归位 |
| :--- | :--- |
| 字段集合构成子集链（能参数化成并集） | **进库**（进 `@auto-mas/blocks` 或 `@auto-mas/ui`，按是否认 `panel`） |
| 副本行数跨 2× 或词条交集 ≤1 | **各仓自持**，只改名消歧 |
| 差异只在数据、骨架相同 | 仍由相关插件仓收敛，**本阶段不作为公开层、不立项 `@auto-mas/maafw`**。MaaFW 家族在 P2 以 MaaFW-Adapter 为基准收拾，不要新开宿主公开包 |

### 5.3 逐组件的裁定结果（已敲定，不是待议）

| 组件 | 实测 | 裁定 |
| :--- | :--- | :--- |
| `BasicInfoSection` ×5（用户页） | 骨架零漂移，差异全在扩展字段区 | **收进现有 `BasicInfoBlock`**，补 4 项：heading、`a-tag` 只读类型、`a-tooltip` 富标签、逐字段栅格。不要为迁就某一份硬编码字段把整块写死 |
| `BasicInfoSection` ×1（脚本页，581 行） | 字段是 `Name/Path`，与用户页无重叠 | **不入同一块**，改名消歧 |
| `StageConfigSection` ×3 | 词条交集 ≤1，是三件不同的事 | **不合并**，改名 `HSRStageConfig` / `MaaStageConfig` / `SrcAscensionMaterials`（不要写成与 `SrcStageConfig` 二选一） |
| `MaaFW*` ×13 ×3 仓 | 三仓等距；差异主要是桥接签名 | **基准 = MaaFW-Adapter**；5 近档直搬，4 中档改签名，4 远档（P2-MAAFW-04～07）再逐个看。不要新开 `@auto-mas/maafw` 公开包 |
| `shared/bridge.ts` ×8 | 8 份副本，签名流派不同 | 第一刀让它们**可以删**；搬家阶段由各仓 **MIG-*-01 删除**并改走 `usePanel` |

### 5.4 搬家不装修，对照旧版

迁移时不顺便装修。先保证用户点同样的地方、看到同样的东西，再收拾重复代码。

**v5.9.0 是习惯对照**：并排看交互和外观，对得上的保留；对不上的，先分清是搬家带进来的，还是原来就不是同一块。搬家造成的，改回旧版习惯。本来就不是同一块的，不强行合成。尝试复刻旧版 UI，**不承诺每个像素都一样**，也不是百分百像素复刻验收。要砍的是重复实现和搬家造成的偏差，不是用户已经习惯的操作和样子。

现在看起来偏得很厉害，有一部分是 8 份 `bridge` 签名不同造成的假漂移。先把宿主的门立住，这类差异会消掉一大半，再对照旧版修正真正的界面差异。不要在 `bridge` 还没统一前就按文件差异做界面折中。

### 5.5 命名与目录（已锁定；第一刀不搬文件，归位放到 P2）

目录按层来分，名字让人一眼看出它属于哪一层。搬家时不顺便改名；第一刀和 Phase A、MIG 都不搬文件。

| 目录 | 放什么 | 不放什么 |
| :--- | :--- | :--- |
| `frontend/src/host/` | 产生页面的运行时：挂载、`panel`、`usePanel` | 页面和控件 |
| `frontend/src/components/ui/` | `@auto-mas/ui` 的全部零件，文件名与导出同名 | 认 `panel` 的整块；宿主外壳；`views/` 里的实现 |
| `frontend/src/components/blocks/` | `@auto-mas/blocks` 的全部整块，一律认 `panel` | 不认 `panel` 的零件；和某个 Block 并列对外的 Section |
| `frontend/src/components/declarative/` | 宿主声明式渲染器 | 导出给插件的字面量 |
| `frontend/src/components/app/` | 只属于宿主壳的东西：标题栏、总布局、关窗和更新弹层 | 会给插件用的 ui 或 blocks |
| `frontend/src/views/` | 宿主自己的页面，如插件中心、设置、队列 | 被 `ui` 或 `blocks` 反向导入的实现 |
| 插件包的 `ui/` | 与 manifest 的 pages 一一对应的页面入口，以及只属于该插件的零件 | 复制（再实现）`usePanel`、自建保存队伍，或摆进宿主目录 |

现状问题（P2 才搬，现在只记账）：一部分本该属于 `ui` 的组件还堆在 `components/` 根目录，四个控件还住在 `views/` 里，造成环形依赖；同时又有 `GameBindingBlock` 包着 `GameBindingSection` 这种双轨。以后对外只保留一层名字。

| 对象 | 怎么命名 | 不要做什么 |
| :--- | :--- | :--- |
| 小控件 `@auto-mas/ui` | PascalCase，文件名等于导出名；字段用 `Field`，行用 `Row`，容器沿用现有名如 `SectionCard`、`AppPage` | 不要用 `Block` 或 `Section` 后缀 |
| 整块 `@auto-mas/blocks` | 以 `Block` 结尾，只接收 `panel` | 不要再对外导出一份同义的 `XxxSection`；内部子组件可以有，但不进公开字面量表 |
| 专项页面和专项组件 | 用专项域名前缀消歧，例如 `HSRStageConfig`、`MaaStageConfig`、`SrcAscensionMaterials` | 不要用通用名 `StageConfigSection`，也不要用宿主的 `Block` 后缀 |
| 事件 | 双向绑定优先 `defineModel`；该落盘用 `save`，值变了用 `change`，二者不表示同一件事；控件必须能透传 `disabled` | 不要同时暴露 `change` 和 `update:X` 表示同一件事 |
| 已有导出 | 第一刀和搬家期间不改已有导出名字 | 不要为了目录整齐在搬家时改用户能看到的名字或行为 |

插件只从 `@auto-mas/ui`、`@auto-mas/blocks`、`@auto-mas/host` 取值。宿主自己的页面可以走内部路径，但 `ui` 和 `blocks` 不得反向依赖 `views/`。插件内部怎么拆 features 不规定，只要求页面文件和 manifest 的 pages 一一对应。

---

## 6. 红线（全部可机器检查）

1. **配置只从宿主注入的 `props.panel` 读**（`values` + `configRevision`）。8 仓迁桥时经 `usePanel(props.panel)` 取得同一份配置，无桥 / 零构建仓本波仍可直连已注入的 `props.panel`。禁止 `fetch` 配置、禁止前端写死默认值兜底。
2. **不自己实现 `usePanel`**。`shared/` 里出现 `saveConfig` / `update` 的本地实现即违规。把 `panel-sdk.d.ts` 复制到 `env.d.ts` 除外。
3. **不新建写队列**。除 `useSaveQueue` 外任何模块出现 promise 链串行配置写入，即违规。
4. **宿主不出现下游名字**。`frontend/src/{host,components,utils,plugins}/` 下出现任何 `pluginId` / `scriptType` / `planType` / 游戏名即违规（`components/satellite/` 彩蛋与 `views/` 内插件中心除外，需白名单）。此项的清理在 P1。
5. **词表三份键集完全相等**：推荐文件名为 `i18n/{zh-CN,en-US,ja-JP}.json`（这九个字符）。后端同时接受兼容名 `zh_CN.json` / `en.json` / `ja.json`，新文件用推荐名。
6. **词表审计三层输入，叠加层只进审计**：主仓词表审计输入分三层，后一层覆盖前一层同键：第一层：宿主 `res/i18n` 与主仓 `plugins/*/src/*/i18n`；第二层：`tests/requirements-plugins.txt` 锁定的已发布 wheel；第三层：`tests/plugin-i18n/` 增量叠加层。叠加层只进审计、不进运行时，`I18nManager` 不得读取。叠加层只放锁定 wheel 尚未提供、且当前宿主检出仍在引用的 `plugins.*` 键，包括 `scriptMetadata` 等非 `t()` 字面量，不能只看审计是否报「源码缺 key」；禁止整包拷贝，禁止把插件键加回宿主 `res/i18n`。锁表只在正式发版后更新；发版并更新锁表后必须删掉已被新 wheel 覆盖的叠加层键，该插件若已无剩余增量则删除其目录和 manifest 条目。
7. **样式不出作用域**：非 SFC scoped 的 CSS 必须包在 `@scope (.mas-plugin-root[data-plugin-id='<id>'])` 内。
8. **不新增 `ui_blocks`**。该机制在删除通道上，新页面一律走 `pages` + `bindings`。
9. **`entries/` 与 `pages/` 必须和 `manifest.json` 的 `pages` 一一对应**（数量相同、文件名相同）。

---

## 7. 演进计划：编号规则、阶段与模块

顺序不能换。门没立住就改界面或拆旧入口，新旧两套会一起乱，用户习惯也更容易被改掉。P1 没做完就做结构收拾，收出来的库还会被私有队列和硬编码污染。

宏观仍是 **Phase A（立门：第一刀 CUT + Phase A 收尾）→ Phase B（先 P1 后 P2）→ Phase C（P3）**。CUT 之后，Phase A 收尾与 MIG 可以并行。P1 只等 8 个 `MIG-*-01` 已删桥并改走 `usePanel`，P2 须等 P1 全部完成。

`createCustomControl` 仍是 OPT，不作为地基，不与 ui/blocks 并列。`@auto-mas/maafw` 本阶段不作为公开层、不立项。第一刀不搬文件。远档 MaaFW 留到 P2-MAAFW-04～07。

文档须区分已落地的宿主能力与待迁移的插件配置。主仓已注入 `host`、导出 `usePanel` 并提供标准 `build.mjs` 映射，各插件仓在 `MIG-*-01` 更新自己的映射。

一项 = 一个开发组能独立领取的单位。跨阶段抢跑（例如在第一刀里做 P2、搬文件、改界面）视为违规。

### 7.1 编号规则

格式：`<阶段前缀>-<模块或仓短码>-<两位序号>`，或对单模块阶段使用 `<阶段前缀>-<两位序号>`。编号一旦写入本文即保持稳定，不因后续微调措辞而改号。

| 前缀 | 阶段 | 谁做 | 何时解锁 |
| :--- | :--- | :--- | :--- |
| **DOC** | 文档补全（先于编码） | 主仓文档，可含技能入口 | 本轮文档更新即履行 DOC-01～DOC-04（合入后生效）。编码仍须另行授权 |
| **CUT** | 第一刀（P0-1） | 主仓 host 运行时 + SDK 目标标注落地 + 测试 | DOC 写入完成且编码授权后。必须一次做完整，不得分批「先合两个文件」 |
| **A** | Phase A 收尾 | 主仓 | CUT 全部验收通过后 |
| **MIG** | 插件仓搬家不装修 | 各插件仓（按仓拆号，可并行） | CUT 验收通过即可开始（不必等 Phase A 的类型补齐）。**不挡**的是类型，不是 `usePanel` 本身 |
| **P1** | 收宿主边界 | 主仓与相关插件仓 | **8 个 `MIG-*-01` 已删桥并改走 `usePanel`** 后解锁。Phase A 收尾和 `MIG-AUDIT-01` 可独立进行。P1 必须在 P2 之前完成 |
| **P2** | 对照旧版，再收结构，并按命名/目录归位 | 主仓 + 相关插件仓 | P1 全部完成后 |
| **P3** | 删双模式 | 主仓 | P2 全部完成后 |
| **OPT** | `createCustomControl` 可选接通 | 主仓（必要时个别插件） | 不挡以上任何必做阶段；不得并入 CUT / A / MIG 的必验收 |

仓短码（仅用于 **MIG** / 部分 **P2**，对应本地目录与 `shared/bridge.ts` 核实结果）：

| 短码 | 插件目录 | 仓库习惯名 |
| :--- | :--- | :--- |
| `MAA` | `maa_adapter` | AUTO-MAS-MAA-Adapter |
| `BETTERGI` | `bettergi_adapter` | AUTO-MAS-BetterGI-Adapter |
| `MAAFW` | `maafw_adapter` | AUTO-MAS-MaaFW-Adapter / MaaFW-Adapter |
| `M9A` | `m9a_adapter` | AUTO-MAS-M9A-Adapter |
| `MSS` | `mss_adapter` | AUTO-MAS-MSS-Adapter |
| `MAAEND` | `maaend_adapter` | AUTO-MAS-MaaEnd-Adapter |
| `OKNTE` | `oknte_adapter` | AUTO-MAS-OkNte-Adapter |
| `ZZZOD` | `zzzod_adapter` | AUTO-MAS-ZzzOd-Adapter |

这 **8 个仓**是「有 `frontend/src/shared/bridge.ts`、搬家要删桥」的全部对象。验收「8 仓 `bridge.ts` 可以删」只指这八个，不是在主仓删。

下列仓**没有**这份 `bridge.ts`，**不纳入删桥编号**（零构建或仅有包内 `ui/*.js`）：`src_adapter`、`whimbox_adapter`、`baah_adapter`、`okww_adapter`、`hsr_adapter`、`running_overview`，以及主仓 `examples/demo15`。它们**不当迁桥样本**。清点工作见 **MIG-AUDIT-01**。

一项 = 一个开发组能独立领取的单位。CUT 是例外：下面的 CUT-01～CUT-05 是同一交付包的分件清单，**必须同一批次落地**，不得单独合并其中两件就算第一刀完成。

---

## 8. 阶段总览：必须串行的卡点，与阶段内可并行的格局

```text
DOC-01
  → DOC-02 可与之部分错开，但不得先于 DOC-01 把「唯一规范」写进仓库
  → DOC-03（依赖 DOC-01 已把原则写准）
  → DOC-04（入口与技能，依赖前三份口径已稳定）
        ↓  确认已写入仓库后，且编码已授权
CUT-01～CUT-05  同一批次，一次做完整
  │  CUT 验收：8 仓 bridge「可以删」
  ├─→ A-01～A-04（本仓 Phase A 收尾）
  ├─→ MIG-AUDIT-01（无桥 / 零构建面板清点）
  └─→ 8 个 MIG-*-01（各仓可并行）
        ↓  8 仓均已删桥并改走 usePanel，解锁 P1
      P1-01～P1-07
        ↓  P1 全部完成
      P2 各模块（部分并行，见 §16）
        ↓  P2 全部完成
      P3-01～P3-02
```

### 8.1 必须串行（卡点）

宏观阶段仍是 **Phase A（立门：CUT + Phase A 收尾）→ Phase B（先 P1 后 P2）→ Phase C（P3）**。CUT 验收后，A、8 个 `MIG-*-01` 与 `MIG-AUDIT-01` 可以并行。

1. **先文档、后编码**。
2. **CUT 未验收，不得开始 A 或 MIG 的编码**（MIG 依赖的是已可调用的 `host.usePanel`，不是 29 个签名）。
3. **CUT 必须一次做完整**：只改 `installHostRuntime.ts` 而不交 `panelRuntime.ts`、SDK 导出、`build.mjs` 映射和测试，插件切不过去。
4. **P1 只等 8 个 `MIG-*-01` 已删桥并改走 `usePanel`**。A 收尾与 `MIG-AUDIT-01` 可独立进行。P1 必须在 P2 之前全部完成。
5. **P2 未完成不得删双模式（P3）**。
6. **第一刀、Phase A、搬家阶段都不搬文件、不改用户可见交互/视觉、不按命名方案改已有导出名**。归位只在 P2。
7. **`createCustomControl` 不挡上述卡点**，也不得借卡点「顺便做成地基」。

### 8.2 同一阶段内可以并行

| 已解锁阶段 | 可并行 | 不可并行的理由 |
| :--- | :--- | :--- |
| DOC | DOC-02 在 DOC-01 原则段定稿后可开；DOC-03 / DOC-04 不得抢在原则之前定稿 | 都改「唯一规范」时会互相覆盖口径 |
| CUT | **不可拆成可独立合并的并行 PR** | 共享 `installHostRuntime.ts`、`panel-sdk.d.ts`，且要求一次做完整 |
| A | A-01（写队列）与 A-02/A-03/A-04（类型）可两组并行；A-02/A-03/A-04 若同时改 `panel-sdk.d.ts` 必须按 §9 约定合稿 | 不要和 CUT、P2 混在一起 |
| MIG | 8 个 `MIG-*-01` 互相并行；`MIG-AUDIT-01` 与它们并行 | 各改各仓，互不改主仓运行时 |
| P1 | P1-01～P1-07 按各号依赖并行 | 共享清单或调用路径的工作项须协调合稿 |
| P2 | BasicInfo 能力补齐（主仓）与 StageConfig 改名（各专项仓）可并行；MaaFW 近档/中档在基准仓与跟随仓之间有顺序；目录归位与「对照旧版改回偏差」不要同一天改同一批可见组件 | 见 P2 各号 |
| P3 | P3-01 与 P3-02 同一组顺序做（先删分支再删死文件） | 不可与 P2 并行 |
| OPT | 随时可准备，但不得插入必做卡点 | — |

---

## 9. 共享文件与互不踩脚约定

这些文件是「会互相阻碍」的公共点。约定先于开 PR。

| 共享点 | 谁在哪些编号会动 | 互不踩脚约定 |
| :--- | :--- | :--- |
| `docs/plugin/frontend-architecture.md` | DOC-01（主改）；DOC-02/03 只准引用、不准另写一套阶段表 | 它是仓内唯一演进叙述。禁止再新建 `docs/plugin/*plan*` |
| `docs/plugin/component-contracts.md`、`component-drift-comparison.md` | DOC-02 | 在 DOC-01 原则落地后改。漂移文只改「已裁定」状态，不改实测表数字 |
| `docs/plugin/panel-sdk.d.ts` | DOC-03 补已有字段并标注 `usePanel`/`host` 目标，CUT 已正式导出 `usePanel`，A-02/A-03/A-04 补类型 | **禁止借机改 `saveConfig` 签名**（含 `PluginPanelChange.value` 与返回值）。并行改此文件时先合到同一补丁再提 |
| `docs/plugin/ui.md` | DOC-03 主改，DOC-04 只改链接，CUT 已回写运行时与 SDK 状态 | 标准 `build.mjs` 映射与 `__AUTO_MAS_HOST__` 注入键保持一致。各插件仓的映射在 `MIG-*-01` 更新 |
| `frontend/src/host/installHostRuntime.ts` | **仅 CUT** 可改（加 `host` 键）。A/MIG/P2 不得顺手清 `controls` 键或搬此文件 | 第一刀只做加法：注入 `host`。不在此步删除 `controls`、不搬文件 |
| `frontend/src/host/panelRuntime.ts` | **CUT 新建**。之后只有修 `usePanel` 缺陷的跟进可改 | 不要把某仓 bridge 私有签名写进来 |
| `frontend/src/composables/useSaveQueue.ts` | CUT/A 只**调用**，默认不改其合并策略 | 需要改队列内部策略时另立项，不塞进 CUT/A |
| `frontend/src/host/pluginControls.ts` | A-01 拆 `submitChain`；OPT 才动「接渲染器」。CUT 不要改此文件的提交链 | A-01 与 OPT 不得同一 PR |
| `frontend/src/host/usePluginUiRuntime.ts` | P1-03 迁遥测；CUT/A 原则上不动其公开 `PluginPanelContext` 形状 | 补 SDK 按现有运行时抄，不反过来改运行时迁就 SDK |
| 各插件仓 `frontend/src/shared/bridge.ts`、`build.mjs`、`env.d.ts` | 只允许对应 `MIG-*-01` | 主仓人员不在 CUT/A 里「顺便」改插件仓。插件仓之间不互相改 |
| `frontend/src/components/ui/index.ts` 与 `components/` 根目录、`views/EditView/` | **仅 P2 目录归位** | CUT/A/MIG 发现环状依赖只记账，不搬 |
| `frontend/src/views/configEditor/ConfigEditor.vue`、`ConfigBlockList.vue` | **仅 P3** 删除双模式分支 | P2 可以对照旧版修偏差，但不得先删双模式 |

通用约定：

- 需要改共享契约时，PR 标题带编号，并列出「本文未改、请勿顺手改」的共享文件。
- AI 辅助改码时，把本节与第 1 节术语表放进上下文；若生成了禁用说法或跨阶段改动，整段作废。

---

## 10. 模块分组（以仓库真实模块为准）

| 模块 | 仓库中的真实位置 | 主要编号 |
| :--- | :--- | :--- |
| 文档与技能入口 | `docs/plugin/*`、`docs/plugin-development.md`、`frontend/README.md`、`.agents/skills/mas-host-frontend`、`mas-script-adapter` | DOC-01～DOC-04；CUT 后的文档标注更新并入 CUT-05 |
| host 运行时 | `frontend/src/host/installHostRuntime.ts`、`panelRuntime.ts`、`hostRuntime.ts`、`PluginUiMount.vue` | CUT-01、CUT-02、CUT-05 |
| 写队列与 panel | `frontend/src/composables/useSaveQueue.ts`、`usePluginUiRuntime.ts` 的 `PluginPanelContext`、`pluginControls.ts` 里的 `submitChain` | CUT-02、A-01 |
| SDK 与类型 | `docs/plugin/panel-sdk.d.ts`（插件复制为 `env.d.ts`） | DOC-03、CUT-03、A-02、A-03、A-04 |
| 声明式渲染 | `frontend/src/components/declarative/*`、`useDeclarativeOptions.ts` 中的 `DeclarativeHint` | A-04、OPT-01 |
| ui 字面量 | `frontend/src/components/ui/` 及从 `components/` 根、`views/EditView/Script/components/` 的转导出 | A-02（只补类型）、P2-DIR、P2-FIX-01 |
| blocks | `frontend/src/components/blocks/`（含 `BasicInfoBlock`、`ConfigSourceBlock`、`GameBindingBlock` 等） | A-02、P1-07、P2-BASIC、P2-DIR |
| 插件仓迁桥 | 上表 8 仓的 `frontend/src/shared/bridge.ts`、`build.mjs`、`env.d.ts`、页面引用 | MIG-*-01 |
| 无桥 / 零构建面板 | `src_adapter`、`whimbox_adapter`、`baah_adapter`、`okww_adapter`、`hsr_adapter`、`running_overview`、`examples/demo15` | MIG-AUDIT-01（只清点，不迁桥） |
| 宿主边界硬编码 | `scriptAdapters.ts`、`planTypeRegistry.ts`、`usePluginUiRuntime.ts` 遥测、专项 API/Service、`res/i18n`、`declarativeI18n.ts`、`ConfigSourceBlock.vue`。`app/api/scripts/hsr.py` 已迁出（P1-06 / #2366） | P1-01～P1-07 |
| BasicInfo 与用户页 | 主仓 `BasicInfoBlock.vue`；用户页 5 份原 `BasicInfoSection`（涉及 MAA / MaaFW / MaaEnd / SRC / Whimbox） | P2-BASIC-* |
| StageConfig 各专项 | 插件侧 `HSR` / `MAA` / `SRC` 的同名关卡配置 | P2-STAGE-* |
| MaaFW 家族 | 13 个 `MaaFW*` 组件 × `maafw` / `m9a` / `mss` 三仓 | P2-MAAFW-* |
| 目录与命名归位 | `frontend/src/host`、`components/{ui,blocks,declarative,app}`、`views/`、插件包 `ui/` | P2-DIR-* |
| 双模式删除 | `ConfigEditor.vue`、`useDeclarativeConfigEditor.ts`、`ConfigBlockList.vue` | P3-01、P3-02 |

---

## 11. 文档工作项（DOC）

**本轮文档更新已履行 DOC-01～DOC-04**（本文、契约/漂移文、SDK/`ui.md`、入口与技能）。下列各项是已落地记录，不是待办，合入后不必再按「范围」重写一遍。只改了现有文档，未新建计划文，未改运行时代码，未搬文件。编码仍须另行授权。

### DOC-01  重写 `frontend-architecture.md` 为与计划一致的唯一规范

- **模块**：文档与技能入口
- **全局位置**：全部编码和其余文档的准绳。本文即该唯一规范与演进计划。
- **目标**：把已锁定计划吸收进现有「唯一规范」，使开发者只读仓内文档也不会看到两套口径。
- **本轮已在本文落地的范围**（验收用）：
  - 开篇核心句是「宿主产生页面，专项写出页面」。
  - §3.4 / §5.1 为两层零件 + 可选接口，不以 `@auto-mas/controls` 为第三层或逃生舱地基。
  - §5.4 为搬家不装修 / 对照 5.9.0 / 尝试复刻旧版 UI / 不承诺每个像素都一样；禁用「必然有可见界面变化，这是接受的代价」。
  - §7 起按编号写出演进计划。宏观仍是 Phase A（CUT + A 收尾）→ Phase B（先 P1 后 P2）→ Phase C（P3）。**CUT 之后 A 与 MIG 可以并行**（MIG 不等 A 的类型补齐）。删 `submitChain` 在 Phase A 收尾，不是第一刀。`createCustomControl` 不列入 P0 地基或 P2 必做。CUT 验收写「8 仓 bridge 可以删」，P1 解锁只等「8 个 MIG-*-01 已删桥并改走 usePanel」。
  - §5.5 写出命名与目录方案，并写明「第一刀不搬文件，归位放到 P2；搬家时不改已有导出名」。
  - 标明 `@auto-mas/maafw` 本阶段不作为公开层、不立项。当时将 `host` 键与 `usePanel` 标为 P0-1 目标，运行时由后续 CUT 落地。
  - 状态为定稿；与 `ui.md` 冲突时以本文为准。
- **不要做什么**：不新建 `docs/plugin/` 下另一份计划；本项不改运行时代码；不把画布原文另存一份造成双真源。
- **验收**：用 §1 术语表通读全文，作为正文口径的禁用说法为 0（禁用栏里允许出现以便对照）；阶段表与已锁定 6 步一致；能指出第一刀边界和「不搬文件」。
- **依赖**：无（文档阶段第一项）。**可并行**：原则段稳定前，DOC-02 不得定稿。**建议文件**：本文。

### DOC-02  对齐 `component-contracts.md` 与 `component-drift-comparison.md`

- **目标**：契约不再把 controls 与 ui/blocks 并列；漂移文从「待敲定」改为「已裁定」，指向架构 §5.3 与计划裁定。
- **本轮已落地**：
  - 契约标题与 §4：降为可选接口附录，去掉「逃生舱 / 第三层」。
  - 纠正公开导出表：`SettingToggleButton` 不在 `@auto-mas/ui` 的 `index.ts` / SDK 中，应从公开 21 个导出中拿掉或改为「宿主内部，非公开字面量」；`MirrorCdkStatusHint` 是实际导出，应在表中单列。
  - 附 B：「视觉必须来自 ui 字面量、不许自有部分」改为「能复用 ui/blocks 的不要另起一套；专项自有部分允许，但不可自建外壳、写队列、自己请求配置」。
  - 漂移文文首和 §4：改为已裁定（BasicInfo 收进现有 `BasicInfoBlock` 并补 4 项能力；StageConfig ×3 只改名不合并；MaaFW 以 MaaFW-Adapter 为基准）。保留 §0–§3 实测数据。
- **不要做什么**：不改实测数字；不在此时把 `createCustomControl` 写成必做；不搬组件文件。
- **验收**：文中无「待敲定的三项」；无「controls 与 ui/blocks 并列」；三项裁定与计划一字不差。
- **依赖**：DOC-01 原则段已定稿（写入时）。**可并行**：与 DOC-01 的后期校对可交叉，但不得先于原则发布。**建议文件**：`docs/plugin/component-contracts.md`、`docs/plugin/component-drift-comparison.md`。

### DOC-03  补 `panel-sdk.d.ts` 与 `ui.md`（目标与现状必须分开标注）

- **目标**：插件作者和 8 仓搬家组有一份可复制的合同：现有 `panel` 能力写全，`usePanel` / `host` 键写成目标形态，且不会被理解成「代码里已经有了」。
- **本轮已落地（运行时已有字段，按现有行为写入契约，未改运行时、未改 `saveConfig` 签名）**：
  - `panel-sdk.d.ts` 的 `PluginPanelContext` 已补 `groups`、`mount`、`translate`；`ui.md` §4.2 与 SDK 已对齐这些已有字段。
  - SDK 与运行时在 `saveConfig` 相关类型上仍有差异（`PluginPanelChange.value`、返回值形状、若干 `ComputedRef` 的可选性），已记在 `panel-sdk.d.ts` 注释和 `ui.md` §4.2，留给以后的专门类型项，本轮不改签名。
- **本轮先标明目标形态**。后续 CUT 已在宿主注入 `host`，并在 SDK 正式导出 `usePanel`。
  - `ui.md` §4.1 / §5.1 当时先列出目标键 `host` 与标准映射 `'@auto-mas/host': '__AUTO_MAS_HOST__.host'`。
  - `usePanel` 目标契约已写入 `panel-sdk.d.ts` 与 `ui.md`（签名级约束如下，保持这个边界）：

```ts
// DOC-03 确定签名，后续由 CUT-03 正式导出。
declare module '@auto-mas/host' {
  export function usePanel(panel: PluginPanelContext): PluginPanelContext
}

// 锁定约束（写入规范时必须原文保留）：
// 1. 入参必须是宿主已注入的 PluginPanelContext，禁止在 usePanel 内重新 fetch 配置。
// 2. 返回值就是 PluginPanelContext，同一写入口仍是 saveConfig。
// 3. 写操作在内部进入 useSaveQueue；禁止内部再做 submitted / Promise 链。
// 4. 读路径不复制一份配置，仍用 panel.values + panel.configRevision（原地变更，须兼听 revision）。
// 5. 不新增一套配置 API。禁止把下列某仓 bridge 私有签名做成标准（反例）：
//    update(group, fields) / save(keys) / commit(group, fields) / submitted / report(...)
// 6. 实现是代理还是同一对象，合同不必规定；但宿主注入的 panel.saveConfig 本身
//    不能成为绕过队列的第二条路。
// 7. 插件仓统一写：const panel = usePanel(props.panel)
//    必须从 @auto-mas/host 调用；禁止再包一层，禁止各仓自己实现一份 usePanel。
//    「禁止复制 usePanel」指禁止再实现，不是禁止把本 SDK 复制到 env.d.ts。
// 8. 私有业务接口仍走 panel.request，不另拉一条线。
```

  - `ui.md` 已从标准模板去掉 `shared/bridge.ts`；已写清 8 仓统一 `const panel = usePanel(props.panel)`（从 `@auto-mas/host` 导入）；已补写队列与 `configRevision` 纪律；已写明 `examples/demo15` 已直连 `panel.saveConfig`，**不当迁桥样本**；红线 2 已改为目标形态下的 `usePanel` 用法，不再要求仓库里不存在的 `usePanelContext()`。
- **不要做什么**（本轮已遵守）：不实现 `panelRuntime.ts`；不替换 29 个 `AnyComponent = any`（那是 A-02）；不把 `createCustomControl` 写成第三层；不改 `saveConfig` 签名。
- **验收（本轮已满足）**：当时区分了已有字段与待 CUT 实现的契约，标准 `build.mjs` 模板已列出 `host` 映射，8 仓作者可据此准备迁桥，不必照搬 MAA `bridge.ts` 的 `update/commit`。
- **依赖**：DOC-01。**可并行**：DOC-02 定稿后交叉校对导出表。**建议文件**：`docs/plugin/panel-sdk.d.ts`、`docs/plugin/ui.md`。

### DOC-04  入口文档与技能指针

- **目标**：避免贡献者和 Agent 技能默认只读 `ui.md`、把架构文压下去。
- **本轮已落地**：
  - `docs/plugin-development.md`：阶段概述改为计划 6 步；去掉「`@auto-mas/controls` 与 ui/blocks 并列」；测试基线改为 `maa_adapter` + `src_adapter`（改正「SRC/ZzzOd 双下游」笔误）；`demo15` 标明不当迁桥样本。
  - `docs/plugin/testing-and-release.md`：统一推荐 i18n 文件名为 `zh-CN` / `en-US` / `ja-JP`（后端同时接受兼容名，兼容名单列），当时为 CUT 预留的验收现已对应可执行测试。
  - `docs/plugin/host-maintenance.md`：补一句指向架构文的演进说明，不重写触点地图。
  - `frontend/README.md`：目录补上 `host/`、`components/ui|blocks|declarative/`（这是说明现状与目标分层，不是授权搬文件）。
  - `.agents/skills/mas-host-frontend/SKILL.md`、`mas-script-adapter/SKILL.md`：插件前端准绳改为架构文；`@auto-mas/host` 不再只写成 ui+blocks 总称；冲突时以架构文为准，而不是只链 `ui.md`。
  - `CONTRIBUTING.md` 可加一条指向 `docs/plugin-development.md`。根 README 不必大改。`backend.md` 仅在需要时统一 i18n 推荐名。
- **不要做什么**：不新建规范总册；不在技能里授权「现在就改代码」。
- **验收**：从 AGENTS.md → 技能 → 架构文的链路不再把已废弃口径当成准绳；测试文不再写错双下游名字。
- **依赖**：DOC-01～DOC-03 口径已稳定。**建议文件**：见上。

---

## 12. 第一刀（CUT / P0-1）— 本仓把 `@auto-mas/host` 做成真模块

**解锁条件**：DOC-01～DOC-04 已合入；且编码已授权。

**交付方式**：CUT-01～CUT-05 为同一批次分件，必须一次做完整。下面按模块列出，便于分工准备，但**禁止分批合并上线**。

**本仓验收（整包）**：8 个带 `bridge.ts` 的仓**可以**改走 `usePanel` 并删除 `bridge.ts`。不是在本仓删除这些文件。类型补齐不挡这一刀。`createCustomControl` 不作为地基。不搬文件、不改界面。

### CUT-01  在 `installHostRuntime.ts` 增加 `host` 键

- **模块**：host 运行时
- **目标**：`globalThis.__AUTO_MAS_HOST__.host` 存在，并指向 CUT-02 实现的运行时对象。
- **范围**：只在 `AutoMasPluginHost` 与 `installPluginHostRuntime()` 的赋值对象上**增加** `host`。
- **不要做什么**：不删除现有 `controls` 键（那不是本刀范围）；不搬文件；不在此文件实现业务保存逻辑。
- **验收**：类型和运行时都能读到 `__AUTO_MAS_HOST__.host`；旧键仍在。
- **依赖**：与 CUT-02～CUT-05 同批。**建议文件**：`frontend/src/host/installHostRuntime.ts`。
- **标注**：`ui.md` 与本文已将 `host` 列为当前注入键（见 CUT-05）。

### CUT-02  新建 `panelRuntime.ts`，实现 `usePanel`

- **模块**：host 运行时 / 写队列与 panel
- **目标**：提供已锁定签名 `export function usePanel(panel: PluginPanelContext): PluginPanelContext`。
- **范围**：新建 `frontend/src/host/panelRuntime.ts`；由 `host` 键导出 `usePanel`。返回值就是 `PluginPanelContext`，同一写入口仍是 `saveConfig`，其内部必须 `useSaveQueue().enqueue(...)`。读路径不得复制一份配置，仍用 `panel.values` + `configRevision`。实现可以是代理或同一对象，但宿主注入的 `panel.saveConfig` 本身不能成为绕过队列的第二条路（注入时即应走队列，或 `usePanel` 与注入路径共用同一排队入口）。
- **不要做什么**：
  - 不要把 MAA（或其他仓）`bridge.ts` 的 `update` / `save` / `commit` / `submitted` / `report` 做成标准导出。
  - 不要新增一套配置 API，不要在包装器里 `fetch` 配置，不要前端写死默认值兜底。
  - 不要在本文件删除 `submitChain`（那是 A-01）。
  - 不要改 `useSaveQueue` 的合并策略。
- **验收**：单元测试证明（CUT-05）：`host.usePanel` 存在；`usePanel(panel).saveConfig` 经过共享队列；经宿主注入的 `panel.saveConfig` 也不能绕过该队列；并发写不会被 `if (working) return` 吞掉。
- **依赖**：同批 CUT-01。**建议文件**：`frontend/src/host/panelRuntime.ts`，调用 `frontend/src/composables/useSaveQueue.ts`。

### CUT-03  在 `panel-sdk.d.ts` 导出 `usePanel`（插件会整份复制到 `env.d.ts`）

- **模块**：SDK 与类型
- **目标**：8 仓复制 SDK 后，能为 `@auto-mas/host` 的 `usePanel` 得到类型，而不会去手写一份 bridge 类型。
- **范围**：按 DOC-03 已写的目标签名落地为正式导出。保持「只包装 panel、不新增配置 API」的边界。
- **不要做什么**：不替换 29 个 `any`（A-02）；不删不补借机改 `saveConfig` 签名；不在 SDK 里把 `@auto-mas/controls` 升级成第三层模块说明。
- **验收**：从 SDK 复制到假想 `env.d.ts` 后，`import { usePanel } from '@auto-mas/host'` 类型检查通过。
- **依赖**：同批 CUT-01/02；DOC-03 已有目标签名文本。**建议文件**：`docs/plugin/panel-sdk.d.ts`。

### CUT-04  标准 `build.mjs` 映射补上 `@auto-mas/host`

- **模块**：SDK / 文档（主仓只改标准模板，不改 8 仓自己的 `build.mjs`）
- **目标**：主仓 `ui.md` 的标准 globals 含 `'@auto-mas/host': '__AUTO_MAS_HOST__.host'`。
- **范围**：只改主仓文档中的标准模板。各插件仓的 `build.mjs` 在 **MIG-*-01** 改。
- **不要做什么**：不要在本仓「示范性」去改某一个插件仓的 `build.mjs`；不要把 `demo15` 改成迁桥样板。
- **验收**：`ui.md` §5.1 与 §4.1 一致。主仓运行时已注入 `host`，插件仓在 `MIG-*-01` 更新映射。
- **依赖**：同批。**建议文件**：`docs/plugin/ui.md`。

### CUT-05  测试与文档标注回写

- **模块**：host 运行时 / 文档
- **目标**：测试锁住「`host.usePanel` 存在，且写入走共享队列」，文档同步回写宿主实现与 SDK 导出的落地状态。
- **范围**：新增或扩展 `frontend/src/host/` 下测试（及必要时 `useSaveQueue` 相关断言）。回写 `ui.md`、架构文中的「当前 / 目标」标注。
- **不要做什么**：不要用 `examples/demo15` 当迁桥测试夹具；不要在测试里固化某仓 bridge 私有签名。
- **验收**：`PluginUiMount.test.ts` 覆盖注入键与 `usePanel`。两个写入口任一绕过 `useSaveQueue`，或并发写入被吞掉，测试必须失败。运行方式见 [测试与发布](testing-and-release.md) §2.3。
- **依赖**：同批 CUT-01～04。**建议文件**：`frontend/src/host/*.test.ts`、`docs/plugin/ui.md`、`docs/plugin/frontend-architecture.md`。

---

## 13. Phase A 收尾（A）— 仍在本仓

**解锁条件**：CUT 整包验收通过。

**不是第一刀**：拆 `submitChain`、补 29 个签名、`groups`、`DeclarativeHint`。`createCustomControl` 接渲染器不挡本阶段（见 OPT-01）。

不搬文件，不改用户界面习惯。

### A-01  删除 `pluginControls.ts` 中的 `submitChain`，改走 `useSaveQueue`

- **模块**：写队列与 panel
- **目标**：宿主内不再存在第二条配置写链。全前端只剩 `useSaveQueue`（8 仓私有链在 MIG 删除）。
- **范围**：`frontend/src/host/pluginControls.ts` 现有 `submitChain`（约 :132、:347-349）改为排队进 `useSaveQueue`。同步相关测试 `pluginControls.test.ts`、`PluginUiMount.test.ts`。
- **不要做什么**：不要借机把 `createCustomControl` 接进 `DeclarativeControl`（OPT-01）；不要改自定义控件的公开 props 契约；不要改 `useSaveQueue` 内部算法。
- **验收**：仓库内对配置写入的 `submitChain` / 同等私有 Promise 链在 `pluginControls.ts` 中为 0；测试证明自定义控件提交与编辑器保存进入同一队列。
- **依赖**：CUT。**可并行**：A-02、A-03、A-04（只要不改 `pluginControls.ts` 的提交逻辑）。**建议文件**：`frontend/src/host/pluginControls.ts` 及现有测试。

### A-02  把 `AnyComponent = any` 换成 29 个真实签名

- **模块**：SDK 与类型 / ui 字面量 / blocks
- **目标**：按 DOC-02 校正后的契约表校验插件写法。`SwitchTile` 的 `v-model:checked` 对应 `update:checked`，另有显式 `change` 事件。事件名写错或漏传必填 props 时 TypeScript 能报错。
- **范围**：`docs/plugin/panel-sdk.d.ts` 第 117、142 行附近两处 `type AnyComponent = any`，覆盖 ui 21 + blocks 8。双向绑定优先 `defineModel`，保留 `save` 与 `change` 的各自语义，控件透传 `disabled`。
- **不要做什么**：不把未从 `ui/index.ts` 导出的 `SettingToggleButton` 写成公开导出；不搬 `views/` 里 4 个反向导入文件（P2-DIR）；不改组件运行时行为来「迁就」一份错误文档。
- **验收**：`SwitchTile` 使用 `v-model:checked` 或 `:checked` 配 `@update:checked` 能通过类型检查。故意写错事件名（如 `@update:modelValue` 或 `@update:check`）或漏给 Block 传 `panel` 时，类型检查报错。公开导出名单与 `frontend/src/components/ui/index.ts`、`blocks` 导出一致。
- **依赖**：CUT；DOC-02。**可并行**：A-01；与 A-03/A-04 合稿改同一份 SDK。**建议文件**：`docs/plugin/panel-sdk.d.ts`，必要时只改契约表与之一致的段落。

### A-03  补齐 `PluginPanelContext` 已有字段的类型与引用

- **模块**：SDK 与类型
- **目标**：运行时已有的 `groups`（以及 DOC-03 已按现有行为写入的 `mount` / `translate`）在类型上可被插件和主仓块使用，不再靠 `any` 或本地补丁。
- **范围**：核对 SDK 与 `usePluginUiRuntime.ts` 的现有形状。补测试或去掉 `BasicInfoBlock.vue`、`pluginControls.ts` 里因缺 `groups` 产生的类型逃避。
- **不要做什么**：不要借机改 `saveConfig` 签名；不要改运行时去迁就旧 SDK；不要把可选字段的必填性偷偷翻掉（记录差异即可，另开类型项处理）。
- **验收**：`groups` 在 SDK 中存在且与运行时用途一致；主仓中因缺该字段的类型错误为 0。
- **依赖**：CUT；DOC-03。**可并行**：A-01、A-02（合稿）。**建议文件**：`docs/plugin/panel-sdk.d.ts`；只在类型报错处改引用，不改业务。

### A-04  把 `DeclarativeHint` 写入 SDK

- **模块**：声明式渲染 / SDK
- **目标**：插件要读声明式 hint 时，不必翻 `useDeclarativeOptions.ts`。类型从现有 `DeclarativeHint = ComponentHint` 及字段集合抽出，不发明新字段。
- **范围**：把类型写入 `docs/plugin/panel-sdk.d.ts`，并在 `ui.md` 或架构文指出真源已进 SDK。字段以现有为准（架构文曾列：`component / editable / masked / secret / min / max / precision / step / multiple / ordered / path_kind / ...`）。
- **不要做什么**：不要为了「自定义控件」先改 `DeclarativeControl` 的 `kind` 枚举（OPT-01）；不要借机扩展 hint 语义。
- **验收**：SDK 中可引用 `DeclarativeHint`（或与 `ComponentHint` 的公开别名）；与 `useDeclarativeOptions.ts` 字段不冲突。
- **依赖**：CUT。**可并行**：A-01～A-03（SDK 合稿）。**建议文件**：`docs/plugin/panel-sdk.d.ts`、`frontend/src/composables/useDeclarativeOptions.ts`（只读对齐，原则上不改行为）。

---

## 14. 插件仓搬家不装修（MIG）

**解锁条件**：CUT 验收通过（`host.usePanel` 可用，标准映射已写清）。不必等 A-02 类型补齐。

**共同目标**：改走 `usePanel(props.panel)`，删除 `frontend/src/shared/bridge.ts`，改好本仓 `build.mjs`（加上 `@auto-mas/host` 映射），把更新后的 `panel-sdk.d.ts` 整份复制到 `env.d.ts`。现有页面原样交给宿主产生，**不改交互，不改视觉**，不改已有导出名，不搬目录归位（那是 P2）。

**共同不要做什么**：

- 不要装修 UI，不要「顺便」改 StageConfig / BasicInfo 结构（P2 才做）。
- 不要把本仓旧 `bridge` 的 `update` / `commit` / `submitted` 重新实现一遍。
- 不要用 `examples/demo15` 或零构建仓当样板来抄迁桥步骤。
- 不要在搬家 PR 里做 P1 硬编码迁出或 P3 删双模式。

**共同验收**：

- 仓库内不再存在 `frontend/src/shared/bridge.ts`。
- `build.mjs` 的 globals 含 `'@auto-mas/host': '__AUTO_MAS_HOST__.host'`。
- 页面必须从 `@auto-mas/host` 调用，并统一写 `const panel = usePanel(props.panel)`。禁止再包一层，禁止各仓自己实现一份 `usePanel`（把 SDK 复制到 `env.d.ts` 除外）。写入不再走本地 Promise 链。
- 对照搬家前截图 / 5.9.0 习惯：用户能点到的入口和看到的主要结构不变。不要求像素级一致，但禁止主动改版。

**依赖**：CUT。8 个 `MIG-*-01` **互相并行**。主仓在此阶段不改 host 运行时（除非 CUT 跟进缺陷）。

### MIG-MAA-01  MAA 仓删桥

- **仓**：`maa_adapter`（黄金样板仓，但仍按「搬家不装修」自己改，不把它的旧 bridge 签名写成标准）。
- **建议文件**：`plugins/maa_adapter/frontend/src/shared/bridge.ts`（删）、`frontend/build.mjs`、`frontend/src/env.d.ts`、所有 `from '.../shared/bridge'` 的引用。
- **反例**：把 `export function usePanel` 里现有的 `update` / `commit` / `submitted` 原样搬进主仓 `panelRuntime.ts`。
- **依赖 / 并行**：CUT；可与其他 MIG-*-01 并行。

### MIG-BETTERGI-01  BetterGI 仓删桥

- **仓**：`bettergi_adapter`。范围、不要做、验收同本节共同条款。
- **建议文件**：同结构下的 `bridge.ts`、`build.mjs`、`env.d.ts` 与引用点。
- **依赖 / 并行**：CUT；与其他 MIG 并行。

### MIG-MAAFW-01  MaaFW-Adapter 仓删桥

- **仓**：`maafw_adapter`。本项**只删桥、改映射**，不在此时按 13 个组件「统一实现」（那是 P2-MAAFW，且本阶段不新开 `@auto-mas/maafw` 包）。
- **建议文件**：同上。
- **依赖 / 并行**：CUT；与其他 MIG 并行。注意：P2 会以本仓为基准，搬家时更要避免改组件外观。

### MIG-M9A-01  M9A 仓删桥

- **仓**：`m9a_adapter`。只删桥，不在此刻向 MaaFW 仓对齐组件实现。
- **依赖 / 并行**：CUT；与其他 MIG 并行。

### MIG-MSS-01  MSS 仓删桥

- **仓**：`mss_adapter`。只删桥，不在此刻向 MaaFW 仓对齐组件实现。
- **依赖 / 并行**：CUT；与其他 MIG 并行。

### MIG-MAAEND-01  MaaEnd 仓删桥

- **仓**：`maaend_adapter`。只删桥，不把 BasicInfo 扩展字段收进宿主块（P2-BASIC）。
- **依赖 / 并行**：CUT；与其他 MIG 并行。

### MIG-OKNTE-01  OkNte 仓删桥

- **仓**：`oknte_adapter`。只删桥，不改计划表交互。
- **依赖 / 并行**：CUT；与其他 MIG 并行。

### MIG-ZZZOD-01  ZzzOd 仓删桥

- **仓**：`zzzod_adapter`。只删桥。注意：它是带 `frontend/` 与 `bridge.ts` 的仓之一，不要和「零构建基线」混淆（零构建基线是 `src_adapter`）。
- **依赖 / 并行**：CUT；与其他 MIG 并行。

### MIG-AUDIT-01  无桥 / 零构建面板清点（不迁桥）

- **模块**：无桥 / 零构建面板
- **目标**：明确哪些仓不在本波搬家必验收范围内，防止有人把 `demo15` 或 SRC 当迁桥样本，或把无桥仓误当成「还没搬家」。本波**不强制**这些仓改走 `usePanel`。
- **范围**：清点 `src_adapter`、`whimbox_adapter`、`baah_adapter`、`okww_adapter`、`hsr_adapter`、`running_overview`、`examples/demo15`。清点**不能只写「没有 `bridge.ts`」**，还要看有没有：
  1. 私有写链（本地 `submitted` / 自建 Promise 串行、或绕过 `useSaveQueue` 的保存锁）；
  2. 自己 `fetch` 配置，或前端写死默认值兜底；
  3. 自建外壳（自己搞路由壳、保存队伍、离页守卫等本应由宿主提供的东西）。
  若发现以上任一情况，**停下来另开编号报架构师**，不要自动扩大本波验收。`demo15` 始终不当迁桥样本。无 `build.mjs` 如何映射 `@auto-mas/host`，本波不必求解。
- **不要做什么**：不要为「统一」而改这些页面的交互或视觉；不要用它们示范如何删桥；不要在本项扩大范围去收 BasicInfo / StageConfig（P2）；不要把清点变成强制迁 `usePanel`。
- **验收**：有一份清单，区分「8 个必须完成本波 `MIG-*-01`（已删桥并改走 `usePanel`）」与「不纳入本波搬家必验收」的仓；每份无桥面板注明是否发现私有写链 / 自取配置 / 自建外壳（有则已另开编号，无则写明未发现）；文档/PR 描述不再把 demo15 称作迁桥样本。
- **依赖**：CUT（可与 MIG-*-01 并行）。**建议**：记录写在协作说明或主仓架构文的迁移注记中，不新建第三份计划。

---

## 15. P1  收宿主边界（必须在结构收拾之前）

**解锁条件**：对应 8 仓均已删除 `bridge.ts` 并改走 `usePanel`（8 个 `MIG-*-01` 完成）。A 收尾和 `MIG-AUDIT-01` 可独立进行。

**目标**：宿主不再靠硬编码认识专项名字（`pluginId` / `planType` / 专项遥测 / 专项 API / 专项词条）。把这些迁到 manifest / 插件包。宿主提供的 block 只按通用契约读取和写入配置。

**不要做什么**：不要开始 P2 的目录归位、BasicInfo 收口、MaaFW 家族对齐、删双模式；不要改用户能感知的编辑流（除非硬编码迁出不可避免地改变「找不到专项」的失败路径，须在验收里说明）。

### P1-01  `scriptAdapters.ts` 的专项绑定迁到 manifest

- **模块**：宿主边界硬编码
- **目标**：`frontend/src/plugins/scriptAdapters.ts` 中 13 条 `SCRIPT_PLUGIN_BINDINGS`（pluginId → scriptType → logo → 可选 planConfigType）改为由插件 manifest `bindings`（含 icon）提供，宿主只按清单组装。
- **范围**：该文件及读取它的插件中心 / 创建脚本流；同步各插件 manifest。
- **不要做什么**：不要顺便改 logo 文件位置到 ui 目录归位方案之外；不要删除内置 General 的维护路径。
- **验收**：主仓该表不再按专项名字穷举外置插件；新增一个未写入该文件的专项，只要 manifest 正确即可被宿主列出（用测试或对照用例锁住）。
- **依赖**：P1 解锁条件。**建议先做**，因为 P1-02 的计划类型也从 bindings 来。**建议文件**：`frontend/src/plugins/scriptAdapters.ts`、`usePluginScriptTypes.ts`、`pluginScriptTypes.ts`、各插件 `ui/manifest.json`。
- **落文档时**：`host-maintenance.md` 仍把 `SCRIPT_PLUGIN_BINDINGS` 写成现行触点，P1 完成后更新该行。

### P1-02  `planTypeRegistry.ts` 中外置计划类型迁到 bindings

- **模块**：宿主边界硬编码
- **目标**：去掉宿主对 `OKNTE / MAA / MAA_END / MSS` 等外置计划类型的硬编码认知（`planTypeRegistry.ts` 顶部常量及相关分支）。`UNIVERSAL` 作为存量内置计划保留。
- **范围**：`frontend/src/utils/planTypeRegistry.ts`、计划编辑入口、插件 `bindings[].planType`。
- **不要做什么**：不要把 `UniversalPlanTable` 从主仓拆走（它是内置通用计划）；不要合并或改名用户已有的计划类名（计划类名是持久化契约）。
- **验收**：外置计划类型的展示与选择来自插件登记；主仓注册表不再出现 MAA/MaaEnd/MSS/OkNte 专项常量。
- **依赖**：宜在 P1-01 的 bindings 形状稳定后进行；可与 P1-03 并行（不同文件）。**建议文件**：`planTypeRegistry.ts`、`views/plan/components/PlanEditorBody.vue`。

### P1-03  去掉 `usePluginUiRuntime.ts` 中 HSR / Okww / BAAH 专项遥测分支

- **模块**：宿主边界硬编码 / host 运行时
- **目标**：`:398-447` 一带按 `script_type` 的三段专项遥测改为通用事件，宿主不再认识这些名字。
- **范围**：仅遥测分支。不改 `panel.request` 转交语义，不改保存队列。
- **不要做什么**：不要借机改 `PluginPanelContext` 公开形状；不要删除匿名遥测本身。
- **验收**：该文件不再出现专项 `script_type` 字符串分支；通用事件仍能区分成功/失败等已有语义（对照 `analytics` 现有口径）。
- **依赖**：P1 解锁条件。**可并行**：P1-02、P1-05（注意与 P1-04 的 API 迁出不要互相破坏 request 路径）。**建议文件**：`frontend/src/host/usePluginUiRuntime.ts`。

### P1-04  专项 API 模型与 Service 迁出主仓

- **模块**：宿主边界硬编码
- **目标**：迁出宿主前端的专项 API 模型与 Service，插件私有接口继续走 `panel.request`。
- **范围**：`frontend/src/api/models` 与相关 `services` 中的专项部分。
- **不要做什么**：不要手改 OpenAPI 生成文件来「假装迁出」；不要让插件前端改回自己 `fetch` 配置。
- **验收**：主仓前端不再 import 专项模型/Service 才能渲染通用编辑器；插件业务请求仍经 `panel.request`。
- **依赖**：P1-01 的登记方式应已能表达专项能力。宜在 P1-03 之后或与之合稿，避免改同一运行时文件时冲突。与 P1-06 对齐专项路由调用方的切换。

### P1-05  专项词条与声明式词条映射迁出

- **模块**：宿主边界硬编码
- **目标**：`res/i18n/zh_CN.json` 中专项前缀键（架构文记 88 行）迁到插件包；`declarativeI18n.ts` 中 `maafwUpdateChannel*` / `baahUserTag` 等专项映射离开宿主通用引擎。
- **范围**：上述词表与 `frontend/src/components/declarative/declarativeI18n.ts`。
- **不要做什么**：不要改用户可见文案内容（搬家不装修也适用于用词习惯）；不要把插件词条再塞回宿主。
- **验收**：声明式引擎不再按专项字段名写死映射；三语键集规则仍成立；受影响页面文案来自插件 `i18n/`。主仓审计输入 = 宿主词表 + 锁定 wheel + tests/plugin-i18n 增量。
- **依赖**：可与 P1-01 后半并行；与 P1-04 无强制顺序。**建议文件**：`res/i18n/{zh_CN,en,ja}.json`、`declarativeI18n.ts`、相应插件 `i18n/`。

### P1-06  专项 HTTP 路由迁出宿主

- **模块**：宿主边界硬编码
- **已落地（#2366）**：已撤下 `app/api/scripts/hsr.py` 及其路由注册，并移除宿主 MCP 白名单中的旧 HSR 操作。HSR 私有业务接口由插件提供，面板请求走 `panel.request`。
- **本次收口**：删除 `app/models/schema.py` 中旧路由遗留的无引用模型及其导出。
- **不要做什么**：不要在宿主另建 HSR 专用转发分支，不要改通用脚本路由或把插件业务逻辑移入宿主。
- **验收**：旧 `/api/scripts/hsr/*` 返回 404，宿主默认 MCP 白名单已移除旧 HSR 操作。插件入口继续承接原有业务操作，失败时保留相应提示。

### P1-07  移除 `ConfigSourceBlock` 对专项字段的假定

- **模块**：宿主边界硬编码 / blocks
- **目标**：`ConfigSourceBlock` 按通用契约读写配置，由使用方提供实际字段绑定。
- **范围**：`frontend/src/components/blocks/ConfigSourceBlock.vue` 对 `Info.Base` 与 `Info.IfQuickConfig` 的读取、显示条件和写入，以及相关调用方的字段绑定。
- **不要做什么**：不要按 `pluginId` 加分支，不要要求各专项改用同一组字段，不要并入 P2 的目录归位。
- **验收**：Block 内不再写死这两个字段。同一 Block 可按不同绑定读写配置，缺少绑定时不读写对应字段。现有页面保持配置来源和快速配置的原有交互，写入仍走 `panel.saveConfig`。
- **依赖**：P1 解锁条件。与使用方同步字段绑定，可与 P1 其他工作项并行。

**P1 总验收（进入 P2 的门）**：P1-01～P1-07 全部通过。宿主按清单组装，§3.2 所列专项硬编码已清理，含 P1-06 的 HSR 专项 HTTP 路由和 P1-07 的 `ConfigSourceBlock` 专项字段假定。总验收通过后才开 P2。

---

## 16. P2  对照旧版，再收结构，并按命名 / 目录归位

**解锁条件**：P1 总验收通过。

**共同口径**：与 5.9.0 并排对照。对得上的保留。对不上的，先分清是搬家带进来的还是原来就不是同一块——搬家造成的，改回旧版习惯；本来就不是同一块的，不强行合成。尝试复刻旧版 UI，不承诺每个像素都一样，禁止百分百像素复刻作为验收。要砍的是重复实现和搬家偏差，不是用户已经习惯的样子。

本阶段才允许按已锁定命名与目录方案搬文件、改名消歧。搬家时已冻结的导出名，若必须改，只在本阶段做，并同步 8 仓。

**不要做什么**：不要新开 `@auto-mas/maafw` 公开包；不要把 8 仓接入 `createCustomControl` 当作本阶段必做；不要删双模式（P3）；不要合并三个 `StageConfig`。

### 16.1 BasicInfo 与用户页

#### P2-BASIC-01  宿主 `BasicInfoBlock` 补 4 项能力

- **模块**：blocks / BasicInfo 与用户页
- **目标**：在现有 `BasicInfoBlock`（吃 `panel` + `extraFields`）上补：heading、`tag` 只读类型、`tooltip` 富标签、逐字段栅格。以旧版手感为准，不要为迁就某一份硬编码字段把整块写死。
- **范围**：`frontend/src/components/blocks/BasicInfoBlock.vue` 及契约表、SDK 签名（此时可更新该块的真实签名）。
- **不要做什么**：不要把脚本页那份 Name/Path「基本信息」（旧 `EditView/Script/...`，581 行）并入同一块；不要按 MaaEnd/SRC/MAA 某一份字段顺序写死。
- **验收**：契约所列 4 项能力可用 `extraFields` 配置出来；对照 5.9.0 用户页骨架（heading + 基本字段 + 扩展区）手感一致；无专项名字写死在块内。
- **依赖**：P1。**可并行**：P2-STAGE-*（不同模块）。宜在 P2-BASIC-02～06 之前完成。**建议文件**：`BasicInfoBlock.vue`、契约对应节。

#### P2-BASIC-02～06  五份用户页改用补齐后的 `BasicInfoBlock` 并删除旧 Section

各号范围只限该仓 / 该页的旧 `BasicInfoSection`（或等价物）改为 `BasicInfoBlock` + `extraFields`，删除重复实现。不改该页其他专项区块。不装修。

| 编号 | 对象 | 依赖 | 可并行 |
| :--- | :--- | :--- | :--- |
| P2-BASIC-02 | MAA 用户页 | P2-BASIC-01 | 与 03～06 并行 |
| P2-BASIC-03 | MaaFW 用户页 | P2-BASIC-01 | 同上 |
| P2-BASIC-04 | MaaEnd 用户页 | P2-BASIC-01 | 同上 |
| P2-BASIC-05 | SRC 用户页 | P2-BASIC-01 | 同上；SRC 无桥，只收基本信息块，不借机改关卡页 |
| P2-BASIC-06 | Whimbox 用户页 | P2-BASIC-01 | 同上；注意旧版有 `a-tag` 只读，须用新 `tag` 能力，不要砍掉这个习惯 |

- **验收（每号）**：该页不再保留可删除的重复 `BasicInfoSection`；扩展字段仍在；对照 5.9.0 该页基本信息区，搬家偏差已改回。
- **不要做什么**：不要把五份合成一个带专项 `if (pluginId)` 的块。

### 16.2 StageConfig 各专项（只改名消歧，不合并）

三者不是同一件事（词条交集 ≤ 1）。统一会改掉习惯。

| 编号 | 对象 | 目标名（已裁定） | 不要做什么 |
| :--- | :--- | :--- | :--- |
| P2-STAGE-HSR | HSR 关卡配置 | `HSRStageConfig` | 不要并进 MAA/SRC，不要加 Block 后缀（专项不用宿主 Block 后缀） |
| P2-STAGE-MAA | MAA 关卡配置 | `MaaStageConfig` | 同上 |
| P2-STAGE-SRC | SRC 关卡 / 突破材料 | `SrcAscensionMaterials` | 不要因文件名曾叫 StageConfig 就收成通用块；不要写成与 `SrcStageConfig` 二选一 |

- **依赖**：P1。**可并行**：三个仓互相并行，且可与 P2-BASIC-01 并行。
- **验收**：仓库内不再有会误导的通用名 `StageConfigSection` 作为对外名字；行为与视觉不借改名而装修。
- **建议文件**：各专项插件前端对应组件与引用。

### 16.3 MaaFW 家族（基准 = MaaFW-Adapter，不新开公开包）

先完成桥统一（已在 MIG）。本阶段按已裁定：近档直搬，中档改签名，远档再逐个看。对照 5.9.0 修正真正界面偏差，而不是按文件 diff 做界面折中。

**禁止**：立项或发布 `@auto-mas/maafw`；把三个仓的组件搬进宿主当第三套公开字面量。

#### P2-MAAFW-01  在 MaaFW-Adapter 上冻结 13 件基准（近档直搬清单 + 中档签名说明）

- **范围**：`maafw_adapter` 内 13 个 `MaaFW*` 组件。产出基准说明（仍写进现有架构/契约附录，不新建计划文）：近 5、中 4、远 4 的处理方式。
- **不要做什么**：不要改用户习惯来「让另两仓更好合」；不要在基准仓做视觉改版。
- **依赖**：P1；MIG-MAAFW-01 已完成。**建议文件**：MaaFW 仓组件；主仓漂移文只追加「已按基准执行」的状态，不改实测表。

近档（漂移文）：`MaaFWQueueChips`、`MaaFWQueueGlobalOptionsRow`、`MaaFWOptionCaseLabel`、`MaaFWGlobalOptionsPanel`、`MaaFWQueueCard`。

中档：`MaaFWTaskWeekdaysField`、`MaaFWQueueEmptyTemplates`、`MaaFWOptionNotes`、`MaaFWQueueTaskRow`。

远档：`MaaFWDescriptionView`、`MaaFWQueueContextBar`、`MaaFWQueueTemplateModal`、`MaaFWTaskConfigPanel`。

#### P2-MAAFW-02  M9A 按基准收（近档直搬，中档改签名）

- **依赖**：P2-MAAFW-01。**可并行**：与 P2-MAAFW-03 在「近档/中档」上可同时跟，但远档须各自对照基准后再动。
- **不要做什么**：不要另选 M9A 当新的族源。

#### P2-MAAFW-03  MSS 按基准收（近档直搬，中档改签名）

- **依赖**：P2-MAAFW-01。说明同 02。

#### P2-MAAFW-04～07  远档逐个裁决并对照旧版

| 编号 | 组件 |
| :--- | :--- |
| P2-MAAFW-04 | `MaaFWDescriptionView` |
| P2-MAAFW-05 | `MaaFWQueueContextBar` |
| P2-MAAFW-06 | `MaaFWQueueTemplateModal` |
| P2-MAAFW-07 | `MaaFWTaskConfigPanel` |

- 每一号：三仓并排 + 5.9.0 对照，先标「搬家偏差 / 历史本就不同」，只改回偏差，不合成一个新交互。
- **依赖**：P2-MAAFW-01。04～07 可并行准备，但合入同一组件的三仓改动要按仓分 PR 或明确合稿，避免互相覆盖。
- **验收**：每件有书面裁决（可附在 PR，不新建仓内计划文）和可对照的行为说明。

### 16.4 目录与命名归位 / ui 字面量

#### P2-DIR-01  把 `views/` 反向导入的 4 个控件搬进 `components/ui/`

- **对象**：`ProgramUpdateSettings`、`ScriptHardTimeoutField`、`ScriptRunLimitField`、`UpdatePackageMode`（`components/ui/index.ts` 现从 `views/EditView/Script/components/` 反导出）。
- **目标**：消除 ui → views → ui 环状依赖。对外导出名本阶段尽量保持不变（若必须改名，同步 8 仓）。
- **不要做什么**：不要改这些控件的用户可见行为来配合搬家。
- **依赖**：P1。宜与 P2-DIR-02 协调，不要两周改两次导出路径。**建议文件**：上述 4 个 Vue 文件、`ui/index.ts`、引用方。

#### P2-DIR-02  把堆在 `components/` 根目录、本应属于 ui 的零件归位

- **对象**：至少包括现由 `ui/index.ts` 转导出的根目录文件（如 `FieldLabelWithHint`、`PathPickerField`、`NoData`、`MirrorCdkStatusHint`、`PageHeader`、`PageSurface` 等，以当时导出名单为准）。小控件文件名等于导出名；**不要用 `Block` 或 `Section` 后缀**。
- **不要做什么**：不要把认 `panel` 的整块放进 `ui/`；不要把宿主壳放进 `ui/`。
- **依赖**：可与 P2-DIR-01 同一归位批次。**第一刀未曾搬这些文件，本号才搬。**

#### P2-DIR-03  拆掉 Section / Block 双轨，blocks 对外只保留 Block 名

- **对象**：例如 `GameBindingBlock` 包着 `GameBindingSection` 这种对外双轨。对外只保留一层名字，以 `Block` 结尾，只接收 `panel`。内部子组件可以有，但不进公开字面量表。
- **不要做什么**：不要把专项 `StageConfig` 改成宿主 `Block`。
- **依赖**：P2-DIR-01/02 的导出策略应已明确。**建议文件**：`components/blocks/`、`GameBindingSection.vue` 等。

#### P2-DIR-04  按锁定目录表归位其余层（含 `components/app/`），并禁止 ui/blocks 反向依赖 `views/`

- **目录口径（已锁定，此处只执行）**：
  - `frontend/src/host/`：产生页面的运行时（挂载、`panel`、`usePanel`），不放页面和控件。
  - `frontend/src/components/ui/`：`@auto-mas/ui` 全部零件。
  - `frontend/src/components/blocks/`：`@auto-mas/blocks` 全部整块，一律认 `panel`。
  - `frontend/src/components/declarative/`：宿主声明式渲染器，不导出给插件当字面量。
  - `frontend/src/components/app/`：只属于宿主壳的东西（标题栏、总布局、关窗和更新弹层），不会给插件用。
  - `frontend/src/views/`：宿主自己的页面；不得被 `ui` 或 `blocks` 反向导入。
  - 插件包的 `ui/`：与 manifest `pages` 一一对应的页面入口，以及只属于该插件的零件。
- **不要做什么**：不要在归位时改用户能看到的名字或行为；不要把归位做成视觉改版。
- **依赖**：P2-DIR-01～03 完成后再收这一号，避免反复移动。
- **验收**：分层依赖单向；ui/blocks 不再 import `views/`；插件只从 `@auto-mas/ui`、`@auto-mas/blocks`、`@auto-mas/host` 取值的纪律可被检查。

### 16.5 对照旧版的偏差修正（与归位配合，但不另起架构）

#### P2-FIX-01  对照 5.9.0 列出「搬家偏差」清单并改回

- **目标**：在 BasicInfo / StageConfig / MaaFW / 目录归位之外，把仍残留的搬家偏差改回旧习惯。
- **范围**：只改被标记为「搬家造成」的项。历史本来就不是同一块的，记下来不强行合成。
- **不要做什么**：不要以「统一设计系统」为名改用户已习惯的布局；不要把像素差当作必须修的缺陷。
- **依赖**：建议在 P2-BASIC / P2-STAGE / P2-MAAFW 主要收口之后做扫尾，以免两边互改。可与 P2-DIR 后期并行，但同一文件必须合稿。
- **验收**：每条偏差有 5.9.0 对照说明和改回记录。

---

## 17. P3  最后才删双模式

**解锁条件**：P2 全部完成（含目录归位与对照旧版扫尾）。

### P3-01  删除 `ConfigEditor` 对旧 blocks 的分支

- **模块**：双模式删除
- **目标**：去掉 `ConfigEditor.vue` 中约 5 处及 `useDeclarativeConfigEditor.ts` 中约 1 处 `context?.blocks != null` 的旧路径。
- **不要做什么**：不要在本号之前或之中改插件页面结构来「适应只剩整页模式」——那应已在搬家与 P2 完成。不要同时大改外壳视觉。
- **验收**：主路径只按整页 / 声明式降级工作；不再出现旧 blocks 列表分支。
- **依赖**：P2。**建议文件**：`frontend/src/views/configEditor/ConfigEditor.vue`、`useDeclarativeConfigEditor.ts`。

### P3-02  删除 `ConfigBlockList.vue`

- **目标**：过渡兼容组件删除。
- **依赖**：P3-01（先切断引用再删文件）。**不要**与 P3-01 对调顺序导致空窗。
- **验收**：仓库不再存在该过渡组件及其引用；`host-maintenance.md` 相应触点更新。
- **建议文件**：`frontend/src/views/configEditor/ConfigBlockList.vue` 及引用、`docs/plugin/host-maintenance.md`。

---

## 18. 可选工作（OPT）— 不挡任何必做阶段

### OPT-01  将 `createCustomControl` 接进声明式渲染器（可选）

- **模块**：声明式渲染
- **目标**：声明 `component: 'x'` 时，渲染器能找到已注册的可选控件。这是可选接口，不是地基，不是第三层。
- **范围**：`DeclarativeControl.vue` 的 `kind` 解析；注册表。现有 8 仓使用数为 0，**不要求** 8 仓接入。
- **不要做什么**：不要把它写成 P0/P2 必验收；不要与 ui/blocks 并列宣传；不要挡 MIG 或 A。
- **验收**：有测试证明可选注册能渲染；未注册时行为明确失败，不影响只用 ui/blocks 的页面。
- **依赖**：不依赖、也不被必做阶段依赖。建议不要与 A-01 同一 PR。**建议文件**：`frontend/src/components/declarative/DeclarativeControl.vue`、`pluginControls.ts`（仅注册解析，不回退到 `submitChain`）。

---

## 19. 开发组领取对照（简表）

| 现在想做 | 先确认已完成 | 可领取 |
| :--- | :--- | :--- |
| 仓库文档（已履行） | 本轮已完成 DOC-01～DOC-04 | 文档合入后无需再领取 DOC |
| 主仓提供 `@auto-mas/host` 真模块 | 已落地，验收后解锁 A 与 MIG | CUT-01～CUT-05（同一批次） |
| 拆 submitChain / 补类型 | CUT 整包验收 | A-01；A-02～A-04 |
| 删某仓 bridge | CUT 整包验收 | 对应 `MIG-*-01`（8 仓互不阻塞） |
| 收宿主边界 | 8 个 `MIG-*-01` 已删桥并改走 `usePanel` | P1-01～P1-07 |
| 收 BasicInfo / 改名 StageConfig / 收 MaaFW / 搬目录 | P1 全部完成 | 相应 P2-* |
| 删 ConfigBlockList | P2 全部完成 | P3-01 然后 P3-02 |
| 接 createCustomControl | 任意较后空档 | OPT-01 |

---

## 20. 已拍板、写入时必须遵守的结论

原先两处会影响拆分的问题已经拍板，不再作为未决项：

1. **无桥 / 零构建仓**（SRC、Whimbox、BAAH、Okww、HSR、running_overview、demo15）本波**不纳入搬家必验收**，不强制改走 `usePanel`。维持 `MIG-AUDIT-01` 只做清点。清点不能只写「没有 `bridge.ts`」，还要看私有写链、自己 `fetch` 配置、自建外壳；若发现，停下来另开编号报架构师，不要自动扩大本波验收。`demo15` 始终不当迁桥样本。无 `build.mjs` 如何映射 `@auto-mas/host`，本波不必求解。
2. **`usePanel` 签名**锁定为 `export function usePanel(panel: PluginPanelContext): PluginPanelContext`。返回值就是 `PluginPanelContext`，同一写入口仍是 `saveConfig`。写操作在内部进 `useSaveQueue`；读路径不复制配置。实现是代理还是同一对象，合同不必规定；但宿主注入的 `panel.saveConfig` 本身不能成为绕过队列的第二条路。SDK 已正式导出 `usePanel`。迁桥时统一写 `const panel = usePanel(props.panel)`，必须从 `@auto-mas/host` 调用，禁止再包一层，禁止各仓自己实现一份 `usePanel`（把 SDK 复制到 `env.d.ts` 除外）。

另已拍板：

**主仓词表审计三层输入**：词表审计按宿主与主仓源码、`tests/requirements-plugins.txt` 锁定 wheel、`tests/plugin-i18n/` 增量叠加层三层输入，后一层覆盖前一层同键；叠加层只进审计、不进运行时。细则见第 6 节与 [本地联调、验证与发布 2.1](testing-and-release.md)。

远档 4 个 MaaFW 组件的逐个界面裁决仍放在 **P2-MAAFW-04～07** 届时做，不影响现在的阶段切分。
