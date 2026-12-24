# 宿主组件契约（`@auto-mas/ui` / `@auto-mas/blocks`）

> 状态：**现行规范**
> 配套唯一规范：[frontend-architecture.md](frontend-architecture.md)。与架构文冲突时以架构文为准。
> 本文是「组件字面量」的唯一真源，`panel-sdk.d.ts` 中的公开类型与本表逐条一致。
> `createCustomControl` 是可选接口，见 §4；不与 ui/blocks 并列成第三层，也不作为地基。

---

## 0. 为什么需要这份文档

宿主既然"不关心组件来自谁"，就必须让下游能被"认出来"。
认出来的方式不是名字，是**契约**：`props` 名、事件名、双向绑定的键名。

---

## 1. 命名与事件总则

| 规则 | 说明 |
| :--- | :--- |
| 双向绑定优先 `defineModel` | 默认键名 `modelValue`；带名字的用 `defineModel<T>('checked')` 对应 `v-model:checked` |
| 写入完成用 `save` 事件 | 与「值变了」(`change`) 区分：`save` 表示"该落盘了"，携带待提交值 |
| 禁止同时暴露 `change` 与 `update:X` 表示同一件事 | `update:X` 同步 `v-model` 的值，显式 `change` 可另外通知控件变化，见下表 |
| 所有控件必须透传 `disabled` | 缺 `disabled` 的控件视为未完成 |

---

## 2. `@auto-mas/ui`（21 个导出，不认 `panel`）

构成：以 `frontend/src/components/ui/index.ts` 的公开导出为准，共 21 个（`ProgramUpdateSettings`、`ScriptHardTimeoutField`、`ScriptRunLimitField`、`UpdatePackageMode` 与 `MirrorCdkStatusHint` 已全部归位到 `frontend/src/components/ui/`）。`SettingToggleButton` 在 `components/SettingToggleButton.vue`，只给宿主内部使用，**不是** `@auto-mas/ui` 的公开导出，不要写进插件契约。

### 2.1 写入型控件（有状态）

| 组件 | 双向绑定 | 其他 props | 事件 | 备注 |
| :--- | :--- | :--- | :--- | :--- |
| **`SwitchTile`** | `v-model:checked`（`defineModel<boolean>('checked', {required:true})`） | `title`(必) `description` `icon` `variant`(tile/card) `disabled` `loading` | `update:checked` · **`change: [checked: boolean]`** | `v-model:checked` 对应 `update:checked`，`@change` 是显式声明的额外事件 |
| **`ScriptRunLimitField`** | `v-model`（默认 `modelValue`，`defineModel<T>({required:true})`） | `kind`(daily/…) `label` `hint` `enhanced` | `save: [value: T]` · `change: [value: number \| string \| null]` | 落盘用 `@save` |
| **`ScriptHardTimeoutField`** | `v-model:value`（`defineModel<number>('value', {required:true})`） | `fullWidth` | `save: []`（**无参**） | 落盘用 `@save`，读值走 `v-model:value` |
| **`NumberStepper`** | `v-model` | `min/max/step/precision/unit/valueLabel` `zeroLabel`（兼容，即将移除） `disabled` `ariaLabel` | `change: [number \| null]` `blur` `step` | — |
| **`PathPickerField`** | `v-model` | `mode`(file/folder) `placeholder` `pickLabel`（以上必填）`size` `disabled` `pickDisabled` | `pick` | 选路径由宿主弹窗 |
| **`FieldLabelWithHint`** | — | `text` `hint` `variant`(secondary/form) | — | 纯展示 |
| `ConfirmActionButton` | — | `title`、`confirm` 回调必填，可传 `description`、`okText`、`cancelText` 等 | — | 二次确认 |

### 2.2 容器（4 个）与展示型（9 个）

| 组件 | props | 说明 |
| :--- | :--- | :--- |
| **`SectionCard`** | `title` `subtitle` `icon` `variant`(card/plain/sub) `density`(default/compact) `collapsible`（`true` 点击左侧箭头，`"header"` 点击标题行、箭头居右） `anchorId`；插槽 leading/default/title/actions/footer | ⚠️ **`container-type: inline-size` 不能关**。`DeclarativeForm.vue:260` 的 `@container (max-width: 640px)` 依赖 plain 卡作为查询容器 |
| **`AppPage`** | `layout`(scroll/fill) `maxWidth` | 页面根骨架（44 行） |
| **`AppModal`** | `open`(v-model) `size` `layer` `footer` | 事件 `ok`、`cancel`，可调用 `requestClose()` |
| **`ConfigEditShell`** | — | 配置编辑外壳（74 行） |
| `PipelineRow` / `StateView` / `StatusChip` / `NoData` / `PageHeader` / `PageSurface` / `SettingRow` | 见源码 | 展示型，无写入通道 |
| **`MirrorCdkStatusHint`** | 见源码 | 展示型，已归位至 `components/ui/` 并由 `ui/index.ts` 导出 |

---

## 3. `@auto-mas/blocks`（7 个导出，认 `panel`）

所有 block 的公共 props：**`panel: PluginPanelContext`（必填）**。

| 组件 | 额外 props | 自己写盘？ | 说明 |
| :--- | :--- | :-: | :--- |
| **`BasicInfoBlock`** | `heading?`、`extraFields?: Array<string \| BasicInfoExtraField>` | 有（`Info` 编辑字段失焦或选择时提交） | `heading` 在分区标题前显示账号名、图标和调用方提供的保存状态。`type: 'tag'` 只读展示状态标签 JSON，空值显示 `-`。`tooltip` 按字符串列表显示多行提示，`grid.xs` 和 `grid.md` 覆盖列跨度，`grid.startRow` 从新行开始。账号仍声明大写 `Info` 时改为读写大写字段（即将移除），`extraFields` 写 `'Id'` 或 `'id'` 均可。 |
| **`ConfigSourceBlock`** | `baseBinding?: ConfigFieldBinding` `quickConfigBinding?: ConfigFieldBinding` `options` `alertMessage` `showActions` `showQuickConfig` `quickConfigReadonly` `compact` `embedded` | 有（由绑定决定） | 使用方通过 `baseBinding` 和 `quickConfigBinding` 分别绑定配置来源与快速配置字段（`{ group, field }`）。缺失 `baseBinding` 时不读写配置来源。缺失 `quickConfigBinding` 或 `showQuickConfig=false` 时不读写快速配置。字段存在性由 `panel.values` 或 `panel.groups` hints 判定。导入原生配置由专项声明触发器。 |
| **`DeclarativeGroup`** | `groups: string[]` | 有（×2） | 薄包装，转给 `DeclarativeForm blockMode` |
| `GameBindingBlock` | — | 无 | 15 行 |
| `NotifyBlock` | — | 无 | 11 行，用 `DeclarativeGroup`。账号仍声明大写 `Notify` 时改为读写大写字段（即将移除） |
| `ScriptHooksBlock` | — | 有（×2） | 35 行。账号仍声明大写 `Info` 时改为读写大写字段（即将移除） |
| `WebhooksBlock` | — | 无 | 17 行 |

**blocks 纪律**：可以认 `panel`，**不得认 `pluginId`**。任何 block 内出现具体 pluginId / 游戏名 / 该插件专属字段名的假定，即违规。

---

## 4. `createCustomControl`（可选接口，不是第三层，不是地基）

### 4.1 `createCustomControl(spec)`

`frontend/src/host/pluginControls.ts:98`（358 行）。

传入：「name」（须匹配 `/^[a-z0-9][a-z0-9_-]{1,63}$/`）· `component: Component` · `valueType`（string / number / boolean / array / object / any）· 可选 `validateValue`。

返回的包装组件 props：**`panel`（必填）· `group`（必填）· `field`（必填）· `disabled` · `controlProps`**。
内部组件收到的 props：`modelValue` · `disabled` · `getPopupContainer` · `listHeight`；事件：`update:modelValue`（→ draft）· `commit`（→ commit）。

### 4.2 包装器接管什么 / 不接管什么

| 接管 | 不接管 |
| :--- | :--- |
| `modelValue` 双向绑定 | **布局**：`.declarative-field-grid` 决定 2 列 / `wide` 跨列 / `@container 640px` 降单列 |
| `commit` 时机（:367-373） | **标签**：`DeclarativeField.vue:110` 的 `FieldLabelWithHint`，词条按「组名.字段名.label」查 |
| 值类型契约（`spec.valueType`，:248-255） | **校验提示渲染**（`DeclarativeField.vue:149-151`） |
| 自定义校验（:256-263） | — |
| **只能写当前已声明字段**（:191-200，未声明抛 `UI_CONTROL_UNDECLARED_FIELD`） | — |
| 强制合并 editable=false / masked / locked / busy 到 `disabled`（:213-223） | — |

**自由度在"怎么画这个格子"，不在"画在哪、叫什么、什么时候存"。**

### 4.3 错误码全集

`UI_CONTROL_INVALID_NAME` · `UI_CONTROL_INVALID_COMPONENT` · `UI_CONTROL_INVALID_VALUE_TYPE` · `UI_CONTROL_INVALID_VALIDATOR` · `UI_CONTROL_MISSING_PANEL` · `UI_CONTROL_MISSING_TARGET` · `UI_CONTROL_UNDECLARED_FIELD` · `UI_CONTROL_FIELD_READ_ONLY` · `UI_CONTROL_VALUE_TYPE_MISMATCH` · `UI_CONTROL_VALIDATION_FAILED`

> 定位：声明式表单要嵌专项控件时的可选接口，不与 `@auto-mas/ui`、`@auto-mas/blocks` 并列成第三层。

### 4.4 现状说明

当前声明式渲染器（`DeclarativeControl.vue`）只认固定 `kind` 枚举，尚未接入 `createCustomControl` 注册表；包装器本身在宿主单测中保留覆盖。

---

## 5. 长期集成约束

插件侧必须做到：

1. **能复用 `ui` / `blocks` 的不要另起一套。** 专项页面可以有只属于自己的部分，但不要借此再画一套通用 AntD 变体去替代本可复用的字面量。
2. **状态必须来自 `panel`**，不许自己存一份配置，不许自己 `fetch` 配置，不许前端写死默认值兜底。
3. **写入走已注入 `panel` 的 `saveConfig`。** 带构建链的插件统一写 `const panel = usePanel(props.panel)`（从 `@auto-mas/host` 导入），零构建插件可直接调用 `props.panel.saveConfig`；两者共用同一条 `useSaveQueue`，不得自建保存请求或写队列。
4. **样式必须作用域隔离**（`@scope` 或 SFC scoped），不许裸 `.ant-*`。
5. **不要自建外壳**（路由壳、保存队伍、离页守卫等由宿主提供）。

宿主侧必须承诺：

1. `ui` 的每个导出**行为稳定**；改签名属破坏性变更，需同步下游插件。
2. `blocks` 的每个导出**不假定下游字段**。
3. `panel` 的时序语义（架构文档 §4.3）**不变**。
