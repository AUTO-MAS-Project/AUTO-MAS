# 插件界面与原生前端挂载契约（`panelApi: 2`）

AUTO-MAS 插件前端采用**宿主原生 Vue 3 模块挂载**（无 `iframe`、无 `MessageChannel` 沙箱）。托管、首次设置、账号、计划、独立子页与插件设置统一由宿主外壳（[ConfigEditor.vue](../../frontend/src/views/configEditor/ConfigEditor.vue)）承载，主仓库不存放任何专项静态前端页面。

> 与 [frontend-architecture.md](frontend-architecture.md) 冲突时以**架构文为准**。架构文是插件前端唯一规范。
> 核心原则：宿主产生页面，专项写出页面。配置只走 `panel`，保存只走 `useSaveQueue`。专项页面可以有自有部分，但不能自建外壳、写队列或自己请求配置。

---

## 1. 架构分层：宿主外壳 + `@auto-mas/host` + 插件整页

一个插件的任意编辑页（托管 / 账号 / 计划 / 独立子页）只需二选一：

1. **纯声明式（零前端代码）**
   - 插件不提供对应页面脚本时，宿主自动用 `DeclarativeForm` 渲染整个配置 Schema。
   - 表单默认按分组声明顺序渲染；需要调整分组顺序时声明 `ui_group_order`，见 §1.1。
   - 当插件页面加载失败或渲染抛出异常时，宿主同样自动整页降级为 `DeclarativeForm`，保障配置始终可编辑。
2. **原生 Vue 整页组合（推荐用于有定制交互的专项）**
   - 插件 Python 配置模型**只描述纯数据结构与业务校验**，页面布局交给插件自己的 Vue 结构；不要再声明 `ui_blocks`（旧版块布局，计划移除）。
   - 插件在 `ui/manifest.json` 登记 `panelApi: 2` 页面（输出 `.js` + `.css`，不含 `.html`）。
   - 宿主负责外框壳（路由、顶栏返回 / 配置恢复 / 文档、大图标标题、配置锁、保存队列、离页守卫与账号底部 `WebhookManager`）；插件导出标准 Vue 3 整页组件，像写普通页面一样自由组合宿主 `@auto-mas/blocks`、`@auto-mas/ui` 与自有业务组件。

宿主通过 `host` 键提供 `usePanel`。带 `frontend/` 构建链的插件统一这样取 `panel`，不要再包一层，也不要自己实现一份 `usePanel`：

```ts
import { usePanel } from '@auto-mas/host'
const panel = usePanel(props.panel)
```

```vue
<!-- 示例：插件账号页组合宿主标准块与自有业务组件 -->
<template>
  <a-form :model="formData" layout="vertical" class="config-form">
    <BasicInfoBlock :panel="panel" :extra-fields="['Id', 'Password', 'Server']" />
    <ConfigSourceBlock
      :panel="panel"
      :show-import="false"
      :base-binding="{ group: 'Info', field: 'Base' }"
      :quick-config-binding="{ group: 'Info', field: 'IfQuickConfig' }"
    />
    <SectionCard variant="plain" :title="t('core.edit.taskConfiguration')">
      <!-- 专项自有部分允许，但不要自建外壳、写队列或自己 fetch 配置 -->
      <TaskPipelineSection v-if="formData.Info.IfQuickConfig" v-model:form-data="formData" />
    </SectionCard>
    <ScriptHooksBlock :panel="panel" />
    <NotifyBlock :panel="panel" />
  </a-form>
</template>
```

### 1.1 声明式表单的分组顺序（`ui_group_order`）

声明式表单按配置类里分组的**声明顺序**自上而下渲染，基类继承来的分组（`game` / `info` / `notify`）天然排在前面。需要调整顺序时在配置类上声明 `ui_group_order`：

```python
from auto_mas_core import UserEntry


class DemoUserConfig(UserEntry):
    # 通知放最后；列出的分组按此顺序排，未列出的分组按声明顺序接在后面
    ui_group_order = ("game", "info", "Account", "notify")
```

- 只影响摆放顺序，不改变字段、校验、显隐与保存；分组本身仍由 `_cfg_group_fields` 决定。
- 分组名要写**声明时的分组名**，大小写一致：基类账号信息组是 `info` / `notify`，专项自定义的分组是 `Info` / `Notify` / `Account` 等。
- 未列出的分组按声明顺序排在列出的分组之后；引用未知或重复分组会在配置类定义时直接报错。
- 与 `ui_blocks` 不能共用。

> **`ui_blocks` 是旧版块布局**：仍兼容已有专项，但计划移除，新插件不要声明（官方示例 `demo15` 就不声明）。需要自带整页布局时走 `ui/manifest.json` 的 `pages` + `bindings`（§3），宿主块（游戏绑定、Webhook 等）由宿主壳按默认位置渲染。

### 原生配置操作

托管和账号配置继承 `action.edit_native` 与 `action.view_native`。适配器通过
`ScriptTypeDecl.supported_modes` 声明支持的模式，通过字段 UI 提示控制入口的显示、隐藏和禁用。

宿主通过 `/api/config/triggers/write` 提交原生操作，触发器返回的是后台任务 UUID。
专项业务启动配置任务时，在 `task.created` 与运行、近期终态快照中携带 `taskId` 和 `backgroundTaskId`。关联只使用后台任务 UUID，不另传配置 UUID；托管与账号身份沿用任务树。页面先订阅任务通知再提交触发器，响应丢失或断线时从已有任务快照恢复关联，保存和关闭使用配置任务自己的 `taskId`。

```python
from auto_mas_core import UiVisibility, UserEntry, ui_visibility


class DemoUser(UserEntry):
    @ui_visibility("action.edit_native")
    def _edit_native_visibility(self) -> UiVisibility:
        return self.native_config_visibility()
```

声明式页面由宿主渲染原生配置入口。原生 Vue 整页可使用 `ConfigSourceBlock` 或
`panel.startNativeSession()` 接入同一触发器。会话由调度任务维持，只读查看关闭时保留原配置。

---

## 2. 前端目录分组与单向依赖规范

### 2.1 主仓库前端（`frontend/src/`）

| 目录 | 职责 | 依赖方向 |
| --- | --- | --- |
| `src/host/` | 原生插件挂载底座：`hostRuntime.ts`（DOM 脚本/样式加载器）、`installHostRuntime.ts`（注入 `__AUTO_MAS_HOST__`）、`usePluginUiRuntime.ts`（`PluginPanelContext`）、`PluginUiMount.vue` | 仅依赖 `components/ui/`、`components/blocks/` 与 `services/`，不依赖 `views/` |
| `src/components/ui/` | 宿主与插件共享视觉与表单原语（`@auto-mas/ui`） | 纯展示/受控控件，禁止反向 import `views/` |
| `src/components/blocks/` | 宿主标准业务块（`@auto-mas/blocks`），每个组件只接收 `:panel="panel"` | 仅依赖 `components/ui/`、`components/declarative/` 与 `host/`，内部实现放在 `internal/`，不进入公共导出表 |
| `src/components/app/` | 标题栏、总布局、关闭与更新弹层等窗口壳 | 仅供宿主使用 |
| `src/components/declarative/` | 通用声明式表单与表格引擎 | 纯通用，禁止任何专项名称或业务特判 |
| `src/views/configEditor/` | 通用配置编辑器外壳与状态编排（托管 / 账号 / 计划 / 独立子页） | 组合 `host/`、`components/ui/`、`components/declarative/` |
| `src/views/pluginCenter/` | 插件中心管理页（`installed/`、`market/`、`updates/`、`settings/`、`components/`） | 独立业务视图 |

> **单向依赖红线**：分层遵循 `views/` → `components/blocks/` → `components/ui/`。`yarn lint` 检查 UI、业务块、声明式渲染器与插件运行时对 `views/` 和窗口壳的反向导入。主仓库前端禁止硬编码专项插件逻辑。

### 2.2 插件仓库前端标准模板（以 `AUTO-MAS-MAA-Adapter` 为黄金样板）

```text
<AUTO-MAS-*-Adapter>/
├── frontend/
│   ├── package.json / tsconfig.json / build.mjs   # Vite/Rolldown IIFE 构建，external 映射 __AUTO_MAS_HOST__
│   └── src/
│       ├── env.d.ts               # 直接整份复制主仓库 docs/plugin/panel-sdk.d.ts（禁止散写重复接口）
│       ├── entries/               # 与 manifest.json pages 一一对应的极简入口（每个 3~5 行）
│       │   ├── script.ts
│       │   ├── user.ts
│       │   ├── cultivation.ts     # 按需声明的 extra 独立全屏子页入口
│       │   └── plan.ts
│       ├── pages/                 # 顶层页面组件（ScriptPage / UserPage / CultivationPage / PlanPage）
│       ├── shared/                # 跨页基础设施（保持精简：i18n.ts / openExternal.ts / types.ts）。不要保留或再实现 bridge.ts / 本地 usePanel
│       ├── features/              # 按业务域内聚拆分（每域自含组件 + composable + 私有 API，避免 30+ 文件平铺）
│       │   ├── stage/
│       │   ├── pipeline/
│       │   ├── depot/
│       │   └── cultivation/
│       └── styles/
│           └── panel.css          # 复用宿主 --ant-* 变量，严禁自带主题变量系统
└── src/<package>/
    ├── config/                    # 纯 Python Pydantic 配置模型（分组顺序用 ui_group_order，见 §1.1）
    ├── api/                       # 插件私有 FastAPI 路由
    ├── i18n/{zh-CN,en-US,ja-JP}.json  # 推荐文件名（这九个字符）。后端同时接受兼容名 zh_CN.json / en.json / ja.json
    └── ui/                        # manifest.json + 编译产物 *.js / *.css（严禁残留 .html）
```

> 极简插件（仅少量控件）可不使用 `frontend/` 构建链，直接在 `src/<package>/ui/` 编写 `.js` + `.css`（参考 `examples/demo15/src/demo15/ui/`）：显式赋值 `globalThis.__AUTO_MAS_PLUGIN_MODULE__ = defineComponent(...)`，通过 `globalThis.__AUTO_MAS_HOST__` 解构 `vue`、`ui`、`blocks`、`antd`，并用 `@scope (.mas-plugin-root[data-plugin-id='<id>'])` 隔离样式。零构建插件可直接调用宿主注入的 `props.panel.saveConfig`，无需强制经 `@auto-mas/host` 包装。

---

## 3. `ui/manifest.json`、独立子页（`extraPages`）与多客户端扩展

```json
{
  "manifestVersion": 1,
  "pages": {
    "script":      { "web": { "entry": "script.js",      "panelApi": 2, "styles": ["script.css"] } },
    "user":        { "web": { "entry": "user.js",        "panelApi": 2, "styles": ["user.css"] } },
    "cultivation": { "web": { "entry": "cultivation.js", "panelApi": 2, "styles": ["cultivation.css"] } },
    "plan":        { "web": { "entry": "plan.js",        "panelApi": 2, "styles": ["plan.css"] } }
  },
  "bindings": [
    { "surface": "script", "scriptType": "MAA",           "page": "script" },
    { "surface": "user",   "scriptType": "MAA",           "page": "user" },
    { "surface": "extra",  "scriptType": "MAA",           "page": "cultivation" },
    { "surface": "plan",   "planType":   "MaaPlanConfig", "page": "plan" }
  ]
}
```

- **入口校验**：`web` 入口必须以 `.js` 结尾且 `panelApi === 2`；`styles` 中每一项必须为包内存在的 `.css` 文件。
- **模块导出约定**：每个页面 `.js` 以 IIFE 执行并将根 Vue 组件挂到 `globalThis.__AUTO_MAS_PLUGIN_MODULE__`（支持组件对象或 `{ default: Component }`），组件接收 `props.panel: PluginPanelContext`。
- **DOM 与样式边界**：宿主 [PluginUiMount.vue](../../frontend/src/host/PluginUiMount.vue) 将组件挂载在 `<div class="mas-plugin-root" :data-plugin-id="mount.pluginName" :data-plugin-page="mount.pageId">` 内，同时将 `styles` 通过 `<link>` 插入主文档。插件与 MAS 共用同一份 DOM，**所有样式必须严格限制在插件作用域内**。
- **独立全屏子页**：在 `bindings` 中声明 `surface: "extra"`，宿主经 `ConfigEditorContext.extraPages` 下发并通过通用路由按需加载挂载（不阻塞主编辑页首屏）：
  - 托管子页：`/scripts/:scriptId/edit/plugin/:scriptType/page/:pageId`
  - 账号子页：`/scripts/:scriptId/users/:userId/edit/plugin/:scriptType/page/:pageId`
- **工具页插件**：声明 `{"surface": "tools", "page": "overview"}`，可通过 `panel.requestLocal("POST", "/frame", body)` 请求本机工具端点，并支持 `showDesktopSession` / `onDesktopSessionChange`。
- **多客户端演进（如 Qt Quick / QML）**：`pages.<pageId>` 按客户端键分发（`app/plugin/frontend.py` 已校验 `"qt-quick": ".qml"`）。未提供对应客户端入口的插件在对应客户端自动整页降级为声明式表单，支持双端长期共存、逐个插件平滑迁移。

---

## 4. 宿主共享运行时（`globalThis.__AUTO_MAS_HOST__`）与 `panel` API

### 4.1 宿主注入的共享依赖

**当前代码**注入的键（`installHostRuntime.ts`）是：

```ts
globalThis.__AUTO_MAS_HOST__ = {
  vue,          // Vue 3 运行时
  vueI18n,      // vue-i18n（直接读取宿主实时三语词表）
  antd,         // Ant Design Vue 4
  icons,        // @ant-design/icons-vue
  ui,           // @auto-mas/ui（SectionCard / PipelineRow / AppModal / SwitchTile / FieldLabelWithHint / PathPickerField / ScriptHardTimeoutField / ScriptRunLimitField / ProgramUpdateSettings / UpdatePackageMode / MirrorCdkStatusHint / ...）
  blocks,       // @auto-mas/blocks（BasicInfoBlock / ConfigSourceBlock / GameBindingBlock / ScriptHooksBlock / NotifyBlock / WebhooksBlock / DeclarativeGroup）
  controls,     // 现有运行时键，仅承载 createCustomControl 等可选接口；不是与 ui/blocks 并列的第三层
  host,         // @auto-mas/host，至少导出 usePanel
  vuedraggable, // 兼容 .default 互操作
  dayjs,        // 兼容 .default 互操作
}
```

标准构建映射为 `'@auto-mas/host': '__AUTO_MAS_HOST__.host'`。不要把 `@auto-mas/host` 仅仅理解成 ui+blocks 的总称。

- 类型真源见 [panel-sdk.d.ts](panel-sdk.d.ts)。插件仓库可原样复制到 `frontend/src/env.d.ts`，使用 `@auto-mas/host`、`@auto-mas/ui`、`@auto-mas/blocks` 和 `vue-i18n` 的类型声明。SDK 已正式从 `@auto-mas/host` 导出 `usePanel`。禁止各仓自己再实现一份 `usePanel`。
- 主题与样式：直接使用宿主 AntD CSS 变量（`--ant-color-*`、`--ant-border-radius-*`），自动跟随浅色 / 深色主题与自定义外观，禁止另起一套主题系统或使用已废弃的 `--mas-*` 变量。
- 样式隔离：Vue SFC 页面与组件优先使用 `<style scoped>`；共享 `panel.css` 或无构建 `.css` 必须包裹在 `@scope (.mas-plugin-root[data-plugin-id='<id>']) { ... }` 或插件唯一根类名内。

### 4.2 `PluginPanelContext`（`props.panel`）公开能力

| 属性 / 方法 | 说明 |
| --- | --- |
| `values` / `groups` / `fieldErrors` / `configRevision` | 当前配置文档的响应式数据、字段提示、校验错误与修订号 |
| `locked` / `busy` / `locale` / `target` / `mount` | 锁定态、忙碌态、当前语言、目标 ID 与挂载元信息 |
| `scriptName` / `scriptType` / `hasBackupTargets` / `nativeSessionActive` / `nativeSessionLoading` | 宿主壳上下文与原生会话状态 |
| `t(key, params?)` / `translate(keys)` | 读取插件包内 `i18n/` 三语词条 |
| `saveConfig(changes, phase = 'commit')` | 写入并保存指定字段补丁（`phase='draft'` 暂存草稿，`'commit'` 立即提交回读） |
| `registerBeforeLeave?.(guard)` | 在切换账号、离开配置编辑页或正常关闭应用前执行，返回 `false` 拦截，返回 `true` 放行 |
| `runAction(group, field, value?)` | 触发后端配置动作 |
| `request(method, path, body?)` | 调用当前插件 `/api/plugin/<id><path>` 私有接口 |
| `pickPath(options)` / `confirm(options)` / `notify(severity, message)` | 调用宿主原生路径选择器、统一确认弹窗、全局提示消息 |
| `openPage(pageId, query?)` / `back()` | 打开当前托管/账号的独立全屏子页或返回主编辑页 |
| `openExternal(url)` | 用系统默认应用打开 `http://`、`https://` 或 `mailto:` 链接 |
| `openScriptSettings()` / `startNativeSession()` / `openRestoreModal()` | 跳托管设置、启动原生配置会话、打开配置恢复弹窗 |
| `onConfigReloaded(fn)` | 订阅宿主回读最新配置事件 |

其中 `groups` / `mount` / `translate` 的声明见 [panel-sdk.d.ts](panel-sdk.d.ts)。`groups` 的字段提示可从 `@auto-mas/host` 导入 `DeclarativeHint`。当前 SDK 类型与运行时存在以下细节差异：

- `PluginPanelChange.value`：SDK 是 `PluginPanelValue`（`string | number | boolean | null`），运行时 `PluginUiChange.value` 是 `unknown`。
- `saveConfig` 返回值：SDK 是 `{ ok: boolean; code?: string; message?: string }`，运行时是判别联合——成功为 `{ ok: true; readbackRevision?: number }`，失败为 `{ ok: false; code: string; message: string; fieldErrors?: Record<string, string> }`。
- `scriptName` / `scriptType` / `hasBackupTargets` / `nativeSessionActive` / `nativeSessionLoading`：SDK 为可选，运行时为必填 `ComputedRef`。

`registerBeforeLeave` 返回手动注销函数，面板卸载、重载或降级时宿主也会自动清理；守卫回调会收到本次执行专属的 `{ signal, confirm }`，守卫内确认请使用 `context.confirm` 并配合 `context.signal`（不要在迟到的守卫回调里调用面板级 `panel.confirm`）。单次离页或关窗中所有插件守卫共用 10 秒总超时预算：单个守卫抛错时，宿主记录错误、关闭其守卫弹窗并继续执行后续守卫；总预算耗尽时，宿主记录错误、关闭本次插件守卫弹窗并跳过剩余插件守卫，宿主自身的保存队列、未保存草稿确认与原生会话停止仍照常保护（仍建议以冲刷在途写入与快速校验为主，避免放置长耗时交互确认）。旧宿主和未接入离页守卫的容器中该方法为 `undefined`，插件应使用可选链或 `typeof panel.registerBeforeLeave === 'function'` 检测，且 `saveConfig` 沿用原有契约。

`panel.values` 是原地变更，浅层 `watch` 不触发，必须兼听 `panel.configRevision`。写配置必须进入唯一队列 `useSaveQueue`，禁止 `if (working) return` 这种会吞保存的锁。

带 `frontend/` 构建链的插件页统一使用宿主提供的 `usePanel`：

```ts
import { usePanel } from '@auto-mas/host'
const panel = usePanel(props.panel)
```

签名为 `export function usePanel(panel: PluginPanelContext): PluginPanelContext`。同一写入口仍是 `saveConfig`，写操作在内部进 `useSaveQueue`。宿主注入的 `panel.saveConfig` 本身不能成为绕过队列的第二条路。禁止再包一层，禁止自己实现一份 `usePanel`。零构建插件可直接调用宿主注入的 `props.panel.saveConfig`。

---

## 5. 构建模板、工程红线与避坑清单

### 5.1 标准 `build.mjs` External 映射

```js
const globals = {
  vue: '__AUTO_MAS_HOST__.vue',
  'vue-i18n': '__AUTO_MAS_HOST__.vueI18n',
  'ant-design-vue': '__AUTO_MAS_HOST__.antd',
  '@ant-design/icons-vue': '__AUTO_MAS_HOST__.icons',
  '@auto-mas/ui': '__AUTO_MAS_HOST__.ui',
  '@auto-mas/blocks': '__AUTO_MAS_HOST__.blocks',
  '@auto-mas/host': '__AUTO_MAS_HOST__.host',
  vuedraggable: '__AUTO_MAS_HOST__.vuedraggable',
  dayjs: '__AUTO_MAS_HOST__.dayjs',
}
```

宿主运行时通过 `__AUTO_MAS_HOST__.host` 注入 `@auto-mas/host`，各插件仓在 `build.mjs` 中按上表配置 external 映射即可。

### 5.2 必须遵守的 7 条工程红线

1. **禁止静态打包词表 JSON**：插件前端严禁 `import locale from '.../zh-CN.json'` 或兼容名 `zh_CN.json`（会导致每个 bundle 膨胀 40~50 KB 且丧失实时切换语言能力），必须通过宿主 `vue-i18n`（`useI18n()` / `panel.t()`）动态读取三语词表。包内推荐文件名为 `i18n/{zh-CN,en-US,ja-JP}.json`；后端同时接受兼容名 `zh_CN.json` / `en.json` / `ja.json`。
2. **禁止在 `setup()` 同级先 `provide` 再 `inject`**：Vue 3 的 `inject()` 只向父级查找。顶层页面统一写 `const panel = usePanel(props.panel)`（从 `@auto-mas/host` 导入），再把这份 `panel` 传给子组件；不要使用仓库里并不存在的 `usePanelContext()`，也不要各仓自己实现一份 `usePanel`。
3. **禁止在账号页重复挂载 `<WebhooksBlock>`**：当 `context.blocks == null`（整页模式）且账号含 Webhook 时，宿主 [ConfigEditor.vue](../../frontend/src/views/configEditor/ConfigEditor.vue) 已在底部统一渲染 `WebhookManager`，避免页面出现两份 Webhook。
4. **禁止在 `src/<package>/ui/` 残留旧版文件**：严禁保留 `.html`、`panel-sdk.js`、`panel-base.css` 或未引用的旧 bundle。
5. **严禁样式污染主文档**：插件样式文件严禁出现 `:root`、`html`、`body`、`*`、裸元素选择器（`button`、`input`、`h2`、`fieldset` 等）以及未限定作用域的 `.ant-*` 覆盖；所有非 SFC scoped 样式必须包在 `@scope (.mas-plugin-root[data-plugin-id='<id>'])` 或插件唯一根类名内。
6. **保持单文件与功能域清晰**：单页不要堆砌超过 500 行的超级 composable；按业务域拆分 `features/<domain>/`，让 `UserPage` 与 `extra` 子页只加载各自需要的状态与接口。配置只从宿主注入的 `props.panel` 读（`values` + `configRevision`），带构建链的插件经 `usePanel(props.panel)` 取得同一份配置，零构建插件可直连 `props.panel`；写入共用 `panel.saveConfig`，由宿主送入 `useSaveQueue`，避免在每个插件重复手写状态同步胶水或自建 `submitted` 链。
7. **Wheel 打包与三零验收**：`pyproject.toml` 必须将 `ui/*.json`、`ui/*.js`、`ui/*.css` 与 `i18n/*.json` 打入 wheel；每个页面上线前须验证 **0 控制台报错、0 兜底回退横幅、0 裸 i18n key**。
