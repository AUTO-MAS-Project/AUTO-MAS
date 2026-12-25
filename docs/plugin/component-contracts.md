# 宿主组件契约（`@auto-mas/ui` / `@auto-mas/blocks`）

> 状态：**现行规范**
> 配套文档：[frontend-architecture.md](frontend-architecture.md)。
> **类型签名唯一真源**：[panel-sdk.d.ts](panel-sdk.d.ts)（运行时导出集合与之一致，由 `frontend/scripts/check-boundaries.mjs` 在 `yarn typecheck` 时自动校验）。本文只记录语义规则、约束与非显式不变量，不再重复维护完整 props 镜像表。
> `createCustomControl` 是可选接口，见 §4。

---

## 0. 为什么需要这份文档

宿主按 `props` 名、事件名和双向绑定键名识别组件，不按组件来源或名字判断。

---

## 1. 命名与事件总则

| 规则 | 说明 |
| :--- | :--- |
| 双向绑定优先 `defineModel` | 默认键名 `modelValue`；带名字的用 `defineModel<T>('checked')` 对应 `v-model:checked` |
| 写入完成用 `save` 事件 | 与「值变了」(`change`) 区分：`save` 表示"该落盘了"，携带待提交值 |
| 禁止同时暴露 `change` 与 `update:X` 表示同一件事 | `update:X` 同步 `v-model` 的值，显式 `change` 可另外通知控件变化，见下表 |
| 所有控件必须透传 `disabled` | 缺 `disabled` 的控件视为未完成 |

---

## 2. `@auto-mas/ui`（22 个导出，不认 `panel`）

构成：以 `frontend/src/shared/ui/index.ts` 的公开导出为准，共 22 个（与 `panel-sdk.d.ts` 自动对账）。`frontend/src/platform/ui/`（如 `SettingToggleButton.vue`、`ExecutionSessionSelect.vue`）只给宿主内部使用，**不是** `@auto-mas/ui` 的公开导出，不要写进插件契约。

### 2.1 写入型与选择型控件（有状态）

| 组件 | 双向绑定 | 事件与关键语义 |
| :--- | :--- | :--- |
| **`SwitchTile`** | `v-model:checked`（必） | `update:checked` · `change: [checked: boolean]`（显式额外事件） |
| **`ScriptRunLimitField`** | `v-model`（默认 `modelValue`，必） | 落盘用 `@save: [value: T]`，变化通知 `@change` |
| **`ScriptHardTimeoutField`** | `v-model:value`（必） | 落盘用 `@save: []`（无参），读值走 `v-model:value` |
| **`NumberStepper`** | `v-model` | 支持 `valueLabel`（`zeroLabel` 即将移除）；事件 `change` / `blur` / `step` |
| **`OptionCapsule`** | `v-model:value` | 分段胶囊单选；事件 `update:value` · `change` |
| **`PathPickerField`** | `v-model` | `mode` / `placeholder` / `pickLabel` 必填；选路径由宿主弹窗（`@pick`） |
| **`UpdatePackageMode`** | `v-model` | `full` / `incremental` 切换；事件 `update:modelValue` · `change` |
| **`ProgramUpdateSettings`** | 事件驱动（`enabled` / `channel` / `cdk` / `saveCdk`） | 提供 `package-mode` 与 `cdk-status` 插槽 |
| **`FieldLabelWithHint`** / **`ConfirmActionButton`** | — | 标签提示（纯展示）/ 二次确认按钮（`title`、`confirm` 必填） |

### 2.2 容器（4 个）与展示型（8 个）

| 组件 | 关键约束与语义 |
| :--- | :--- |
| **`SectionCard`** | `collapsible`（`true` 点左侧箭头 / `"header"` 点标题行）。注意 **`container-type: inline-size` 不能关**：`DeclarativeForm.vue` 的 `@container (max-width: 640px)` 依赖 plain 卡作为查询容器 |
| **`AppPage`** | 页面根骨架，`layout` 支持 `scroll` / `fill` |
| **`AppModal`** | `open` 双向绑定，支持 `size` / `layer` / `footer`；暴露 `requestClose()` |
| **`ConfigEditShell`** | 配置编辑外壳；事件 `retry` |
| 展示型 | `PipelineRow` / `StateView` / `StatusChip` / `NoData` / `PageHeader` / `PageSurface` / `SettingRow` / `MirrorCdkStatusHint`（无写入通道，具体 props 见 `panel-sdk.d.ts`） |

---

## 3. `@auto-mas/blocks`（9 个导出，认 `panel`）

所有 block 的公共 props：**`panel: PluginPanelContext`（必填）**。

| 组件 | 自己写盘？ | 关键约束与语义 |
| :--- | :-: | :--- |
| **`BasicInfoBlock`** | 有（失焦或选择时提交） | 支持 `heading` 与 `extraFields`（`text`/`password`/`select`/`tag`）。`select` 按单值字符串保存；`type: 'tag'` 只读解析状态标签 JSON，空值显示 `-`。 |
| **`ConfigRestoreBlock`** | 有（通过配置恢复 API） | 复用宿主 `ConfigRestoreSection`，通过编辑页注入上下文读写备份池；蓝图包含 `config-restore` 时宿主自动隐藏页尾重复实例。默认 `embedded: true`。 |
| **`ConfigSourceBlock`** | 有（由绑定决定） | 通过 `baseBinding` / `quickConfigBinding`（`{ group, field }`）绑定配置来源与快速配置字段；缺失绑定时不读写。字段存在性由 `panel.values` 或 `panel.groups` hints 判定。 |
| **`DeclarativeGroup`** | 有 | 薄包装，转给 `DeclarativeForm blockMode`；账号面 `info` 分组使用宿主默认账号布局。 |
| **`ExecutionSessionBlock`** | 有（`execution_session.target`） | 仅在 `panel.values.value.execution_session` 存在且 `!panel.target.userId` 时展示；也被 `GameBindingBlock` 内部复用。 |
| `GameBindingBlock` / `ScriptHooksBlock` | 有（含内部子块） | 托管游戏绑定 + 执行会话 / 前后置脚本钩子。 |
| `NotifyBlock` / `WebhooksBlock` | 无 / 子块管理 | 通知分组（基于 `DeclarativeGroup`）/ Webhook 列表。 |

**blocks 纪律**：可以认 `panel`，**不得认 `pluginId`**。任何 block 内出现具体 pluginId / 游戏名 / 该插件专属字段名的假定，即违规。

---

## 4. `createCustomControl`（可选接口）

### 4.1 `createCustomControl(spec)`

`frontend/src/plugin-host/pluginControls.ts`。

传入：`name`（须匹配 `/^[a-z0-9][a-z0-9_-]{1,63}$/`）· `component: Component` · `valueType`（`string` / `number` / `boolean` / `array` / `object` / `any`）· 可选 `validateValue`。

返回的包装组件 props：**`panel`（必填）· `group`（必填）· `field`（必填）· `disabled` · `controlProps`**。
内部组件收到的 props：`modelValue` · `disabled` · `getPopupContainer` · `listHeight`；事件：`update:modelValue`（→ draft）· `commit`（→ commit）。

### 4.2 包装器接管范围

| 接管 | 不接管 |
| :--- | :--- |
| `modelValue` 双向绑定 | 布局（24 格栅格、`@container 640px` 降单列） |
| `commit` 时机 | 字段标签（`DeclarativeField.vue` 的 `FieldLabelWithHint`，词条按 `组名.字段名.label` 查） |
| 值类型契约（`spec.valueType`） | 校验提示渲染（`DeclarativeField.vue`） |
| 自定义校验 | — |
| 只能写当前已声明字段（未声明抛 `UI_CONTROL_UNDECLARED_FIELD`） | — |
| 强制合并 `editable=false` / `masked` / `locked` / `busy` 到 `disabled` | — |

包装器只负责组件本身的渲染和写入校验；位置、标签、报错展示和保存时机仍由宿主负责。

### 4.3 错误码全集

`UI_CONTROL_INVALID_NAME` · `UI_CONTROL_INVALID_COMPONENT` · `UI_CONTROL_INVALID_VALUE_TYPE` · `UI_CONTROL_INVALID_VALIDATOR` · `UI_CONTROL_MISSING_PANEL` · `UI_CONTROL_MISSING_TARGET` · `UI_CONTROL_UNDECLARED_FIELD` · `UI_CONTROL_FIELD_READ_ONLY` · `UI_CONTROL_VALUE_TYPE_MISMATCH` · `UI_CONTROL_VALIDATION_FAILED`

### 4.4 统一拼装与现状说明

`DeclarativeGroup` 与 `BlueprintRenderer` 均支持传入 `registry?: PanelRegistry`（由 `createPanelRegistry` / `createHostRegistry` 创建）；`DeclarativeField` 在 `hint.widget` 命中注册表中的自定义控件时直接渲染该包装组件，并保留标签、提示、报错、显隐与 24 格布局。`PluginControlContractError` 也在 `@auto-mas/controls` 中导出。后端 `ui/manifest.json` 的 `pages.<id>.web` 支持声明可选 `entry`、`components`（`{ kind: "control" | "block", entry: "*.js" }`，键名必须以 `<plugin_name>:` 为前缀且后缀非空，与宿主块区分身份并防止覆写）和 `blueprint`（`BlueprintNode[]`）；`usePluginUiRuntime.ts` 为每次挂载创建 `defaultHostRegistry.extend()` 子注册表并校验、加载 `components` 资源，`PluginUiMount.vue` 提供 `PANEL_CONTEXT_KEY` 与 `PANEL_REGISTRY_KEY`，在无 `entry` 时直接通过 `BlueprintRenderer` 渲染蓝图。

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
