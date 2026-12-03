# 漂移组件对照（供裁定统一基准）

> 生成时间：2026-12-03 · 数据源：`git show v5.9.0:` + 8 个插件仓工作区
> 用途：为「组件库里每个块以谁为准」提供实测依据。本文只列事实与判据，**结论由维护者敲定**。

---

## 0. 方法与口径

- 行数 = `Measure-Object -Line`；差异行数 = `Compare-Object (Get-Content)`，双向计数。
- 哈希 = SHA256 前 8 位，用于判断「字节相同」；**哈希不同 ≠ 语义不同**（缩进、注释亦计入）。
- 字段口径：`Info.<Field>` 引用 + 字面字段名，去重排序。

---

## 1. `BasicInfoSection.vue` ×6（用户编辑页 5 份 + 脚本编辑页 1 份）

### 1.1 逐份画像

| # | 位置 | 行数 | 扩展字段（按渲染顺序） | 栅格 | 标签写法 | 根节点 | 保存 | disabled |
| :- | :--- | --: | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | `EditView/User/MaaFWUserEdit/` | 88 | Account(text) · Password(password) | `:xs="24" :md="8"` | `span.form-label` | `.form-section` | `emitSave('Info.*')` | — |
| 2 | `MAAUserEdit/` | 106 | Id(text) · Password · Server(select) | `:span="12"` | `FieldLabelWithHint` | `.form-section` | `emitSave('Info.*')` | 有 |
| 3 | `MaaEndUserEdit/` | 145 | Id · Password · Resource(select) · 采集节点(select) | `:xs :sm :md` 三档 | `FieldLabelWithHint` + `span.form-label` | **`.basic-info-section`** | `emitSave('Info.*')` | 有 |
| 4 | `SRCUserEdit/` | 185 | Id · Password · Server · 配置来源提示(只读块) | `:span="12"/"24"` | `a-tooltip` + `FieldLabelWithHint` | `.form-section` | `emitSave('Info.*')` | 有 |
| 5 | `WhimboxUserEdit/` | 143 | 账号标签(`a-tag`) · 配置来源提示(`a-tag`) | `:span="8"/"24"` | `FieldLabelWithHint` | `.form-section` | **`emit('save', ...)`** | 有 |
| 6 | `EditView/Script/MaaFWScriptEdit/` | 581 | Name · Path（脚本而非用户） | 2 处 | 混合 | `.form-section` | 自持 | 自持 |

> 第 6 份是**脚本**编辑页的「基本信息」，字段是 `Name/Path`，与用户编辑页无重叠，不该并入同一个块。实际可合并的是 **5 份**。

### 1.2 第 1 行共同的骨架（5 份全部一致）

```text
<UserAccountHeading v-if="heading" :user-name :options />
<div class="section-header"><h3>{{ t('core.edit.basicInfo') }}</h3></div>
<UserBasicInfoFields v-model:user-name / :status / :remained-day / :notes  @save-* />
<a-row :gutter="24">   <-- 扩展字段区
```

**骨架零漂移**，漂移全部集中在扩展字段区（栅格、标签、保存签名、只读展示）。

### 1.3 各维度的并集与谁最全

| 维度 | 各份取值 | 最全者 |
| :--- | :--- | :--- |
| 扩展字段数 | 2 / 3 / 4 / 4 / 2 | **#3 MaaEnd**（4，且含 select + 只读混排） |
| 响应式栅格 | 固定 `span` ×3 份 / `xs:sm:md` ×1 份 | **#3 MaaEnd** |
| 标签能力 | `span.form-label` / `FieldLabelWithHint` / `a-tooltip` 富文本 | **#4 SRC**（唯一支持多行 tooltip） |
| 保存签名 | `emitSave('Info.*')` ×4 / `emit('save',...)` ×1 | **#1/#2/#3/#4 主流**（#5 Whimbox 是异类） |
| 只读展示字段 | 仅 #5（`a-tag`，无输入框） | **#5 Whimbox**（现有 `extraFields` 的 text/password/select 覆盖不到） |
| `disabled` 透传 | #1 缺 | #2/#3/#4/#5 有 |

### 1.4 宿主已有的那个块

`frontend/src/components/blocks/BasicInfoBlock.vue`（176 行，dev 上已存在）：

- 吃 `panel` + `extraFields: Array<string | BasicInfoExtraField>`，`type: 'text' | 'password' | 'select'` + `options`
- 标签/提示走 `panel.t('Info.<field>.label' | '.description')`，缺失回落 `core.edit.*`
- 栅格：1–2 个扩展字段 `:md="12"`，3+ 个 `:md="8"`（第 133 行）
- 保存：`panel.saveConfig([{ group: 'Info', field, value }], 'commit')`
- **缺**：`UserAccountHeading`（第 1 行）、`a-tag` 只读字段、`a-tooltip` 富标签、逐字段栅格覆盖

### 1.5 候选基准（供裁定）

| 候选 | 优点 | 代价 |
| :--- | :--- | :--- |
| **A. 宿主 `BasicInfoBlock` 骨架**（推荐） | 已按 `extraFields` 参数化；标签走 `panel.t` 不写死词条；`panel.saveConfig` 已对；1:1 / 1:1:1 规则已在 | 需补 4 项：heading、`a-tag` 只读类型、`a-tooltip` 富标签、逐字段栅格 |
| B. `MaaEnd` 为主干 | 字段最多（4）；唯一全响应式 | 根类名 `.basic-info-section` 是漂移产物；仍是硬编码字段，要回退到参数化 |
| C. `SRC` 为主干 | 标签能力最强（tooltip 富文本） | 185 行里大段 SRC 专属提示文案；`:span` 固定不响应式 |
| D. `MAA` 为主干 | 最简洁可读（106 行） | 字段最少（3）；标签能力最弱 |

> 若选 A，5 份的差异会变成 `extraFields` 配置 + 新增 3 个可选能力（`tag` 类型、`tooltip` 标签、`col` 覆盖），**无一份需要保留文件**。
> 若选 B/C/D，等于把某一份的字段顺序与文案固化进库，其余 4 份反向适配。

---

## 2. `StageConfigSection.vue` ×3（同名，但不是同一个东西）

### 2.1 画像

| 位置 | 行数 | props | 触发事件 | ant 布局标签 | t() 调用 | 输入控件 | 最后改动 |
| :--- | --: | --: | --: | --: | --: | --: | :--- |
| `EditView/User/HSRUserEdit/` | 310 | 8 | 3 | 6 | 9 | 4 | 2026-10-28 refactor(i18n) |
| `MAAUserEdit/` | 374 | 17 | 2 | 11 | 30 | 3 | 2026-11-02 fix(maa): 计划关卡显示 |
| `SRCUserEdit/` | 799 | 1 | 2 | 16 | **170** | **56** | 2026-11-24 fix(src): 密伶之径配置 |

### 2.2 语义重叠度：接近零

| 组合 | core.* 词条交集 |
| :--- | --: |
| HSR ∩ MAA | **0** |
| HSR ∩ SRC | **1** |
| MAA ∩ SRC | **0** |

### 2.3 内容对照（首屏）

- **HSR**：副本类型下拉（`hsrStageType`）+ 副本下拉（`hsrStage`，带 `CHANNEL_TIP_KEYS`）+ 虚构叙事起始日 + 遗器自动分解
- **MAA**：当前/最后的关卡 + 剿灭 + 理智药数量 + 计划联动（`goPlan` / `fromPlan` / `alternateStageHint`）
- **SRC**：刷取类型（遗器/材料/饰品）+ 当前生效关卡 + 各元素突破材料 8 组 × 多档（`ascensionMaterialFire1..4` 等，56 个输入控件）

### 2.4 结论建议

**不建议统一。** 三者只是文件名相同，功能无交集（两两词条交集 ≤1）。统一会把 1,483 行塞进一个块并引入 3 套互斥语义。

建议动作：**改名消歧**，让「同名」不再暗示「同类」——
`HSRStageConfig` / `MaaStageConfig` / `SrcStageConfig`（或 `SrcAscensionMaterials`）。

---

## 3. MaaFW 家族 ×13 组件 ×3 仓（M9A / MaaFW / MSS）

### 3.1 三仓距离矩阵（13 组件 diff 行累计）

| | MaaFW | M9A | MSS |
| :--- | --: | --: | --: |
| **MaaFW** | — | 517 | 574 |
| **M9A** | 517 | — | 549 |
| **MSS** | 574 | 549 | — |
| **到另两仓之和（medoid 判据）** | 1091 | **1066** | 1123 |

三仓等距，**没有天然源头**；M9A 略居中心，但与 MaaFW 仅差 2.3%。

### 3.2 逐组件距离分档

| 组件 | MaaFW | M9A | MSS | MaaFW↔MSS | MaaFW↔M9A | 档 |
| :--- | --: | --: | --: | --: | --: | :- |
| `MaaFWQueueChips` | 68 | 68 | 67 | 1 | **0** | 近（与 M9A 字节相同） |
| `MaaFWQueueGlobalOptionsRow` | 47 | 47 | 45 | 8 | 10 | 近 |
| `MaaFWOptionCaseLabel` | 41 | 41 | 36 | 11 | 6 | 近 |
| `MaaFWGlobalOptionsPanel` | 58 | 64 | 60 | 14 | 39 | 近 |
| `MaaFWQueueCard` | 138 | 145 | 143 | 23 | 19 | 近 |
| `MaaFWTaskWeekdaysField` | 113 | 109 | 108 | 32 | 20 | 中 |
| `MaaFWQueueEmptyTemplates` | 98 | 104 | 104 | 36 | 22 | 中 |
| `MaaFWOptionNotes` | 97 | 102 | 98 | 45 | 29 | 中 |
| `MaaFWQueueTaskRow` | 346 | 347 | 338 | 55 | 28 | 中 |
| `MaaFWDescriptionView` | 179 | 182 | 166 | **62** | 48 | 远 |
| `MaaFWQueueContextBar` | 74 | 93 | 108 | **82** | 75 | 远 |
| `MaaFWQueueTemplateModal` | 260 | 266 | 270 | **88** | 32 | 远 |
| `MaaFWTaskConfigPanel` | 244 | 284 | 215 | **117** | 189 | 远 |
| **合计** | **1763** | **1852** | **1758** | 574 | 517 | |

分档：近 5 / 中 4 / 远 4。

### 3.3 漂移的性质（抽 `MaaFWQueueGlobalOptionsRow` 实证）

```text
M9A:  defineProps<{ t: Panel['t'] ... }>          <-- 只吃 t
MSS:  const props = defineProps<{ panel: Panel }>()
      const { t } = props.panel                    <-- 吃整个 panel
```

差异是**桥接层签名**（`shared/bridge.ts` 的 8 份副本各派不同），不是视觉或业务。
典型漂移还包括 `MaaFWTaskConfigPanel`：MaaFW 版 `import type { Panel } from '../../shared/bridge'` + `queueImageUrl` 图标管道，MSS 版没有。

### 3.4 候选基准（供裁定）

| 候选 | 理由 | 代价 |
| :--- | :--- | :--- |
| **A. MaaFW-Adapter**（推荐） | 语义之家：MaaFW 是通用引擎，M9A/MSS 是它的两个具名特化；仓库名即组件名 | 行数最少（1763），`QueueContextBar`/`TaskConfigPanel` 是三者中偏离最大的一侧 |
| B. M9A-Adapter | 数学上的 medoid（1066，最小） | 与 MaaFW 仅差 2.3%，优势不显著；组件却叫 `MaaFW*`，放 M9A 仓语义别扭 |
| C. MSS-Adapter | `TaskConfigPanel` 最短（215） | 总和最大（1123）；`QueueContextBar` 最长（108） |
| D. 逐组件选最近 | 理论上最优 | 13 个组件分散到 3 仓，失去「一个家族一个源」的可维护性 |

> 若选 A：13 个里 5 个近档可直接搬，4 个中档改桥接签名，4 个远档需逐个裁决。
> 无论选谁，`shared/bridge.ts` 必须先在宿主侧统一（见 `frontend-architecture.md` 第 2 节），否则 8 份副本会继续产出新的漂移。

---

## 4. 待敲定的三项（一句话版）

| # | 组件 | 事实 | 候选 |
| :- | :--- | :--- | :--- |
| 1 | `BasicInfoSection` ×5 | 骨架零漂移，差异全在扩展字段区 | 宿主 `BasicInfoBlock` 参数化（补 4 项能力） / MaaEnd / SRC / MAA |
| 2 | `StageConfigSection` ×3 | 词条交集 ≤1，是三件不同的事 | 建议不统一，改名消歧 |
| 3 | `MaaFW*` ×13 ×3 仓 | 三仓等距，无天然源头；差异主要是桥接签名 | MaaFW-Adapter / M9A / MSS / 逐组件 |
