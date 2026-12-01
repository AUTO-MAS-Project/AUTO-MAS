# 插件界面与原生前端挂载契约（`panelApi: 2`）

AUTO-MAS 插件前端采用**宿主原生 Vue 3 模块挂载**（无 `iframe`、无 `MessageChannel` 沙箱）。托管、首次设置、账号、计划、独立子页与插件设置统一由宿主外壳（[ConfigEditor.vue](../../frontend/src/views/configEditor/ConfigEditor.vue)）承载，主仓库不存放任何专项静态前端页面。

---

## 1. 架构分层：宿主外壳 + `@auto-mas/host` + 插件整页

一个插件的任意编辑页（托管 / 账号 / 计划 / 独立子页）只需二选一：

1. **纯声明式（零前端代码）**
   - 插件不提供对应页面脚本时，宿主自动用 `DeclarativeForm` 渲染整个配置 Schema。
   - 当插件页面加载失败或渲染抛出异常时，宿主同样自动整页降级为 `DeclarativeForm`，保障配置始终可编辑。
2. **原生 Vue 整页组合（推荐用于有定制交互的专项）**
   - 插件 Python 配置模型**不再声明 `ui_blocks`**，只描述纯数据结构与业务校验。
   - 插件在 `ui/manifest.json` 登记 `panelApi: 2` 页面（输出 `.js` + `.css`，不含 `.html`）。
   - 宿主负责外框壳（路由、顶栏返回 / 配置恢复 / 文档、大图标标题、配置锁、保存队列、离页守卫与账号底部 `WebhookManager`）；插件导出标准 Vue 3 整页组件，像写普通页面一样自由组合宿主 `@auto-mas/blocks`、`@auto-mas/ui` 与自有业务组件。

```vue
<!-- 示例：插件账号页自由组合宿主标准块与自有业务组件（参考 AUTO-MAS-MAA-Adapter） -->
<template>
  <a-form :model="formData" layout="vertical" class="config-form">
    <BasicInfoBlock :panel="panel" :extra-fields="['Id', 'Password', 'Server']" />
    <ConfigSourceBlock :panel="panel" :show-import="false" />
    <SectionCard variant="plain" :title="t('core.edit.taskConfiguration')">
      <TaskPipelineSection v-if="formData.Info.IfQuickConfig" v-model:form-data="formData" />
    </SectionCard>
    <ScriptHooksBlock :panel="panel" />
    <NotifyBlock :panel="panel" />
  </a-form>
</template>
```

---

## 2. 前端目录分组与单向依赖规范

### 2.1 主仓库前端（`frontend/src/`）

| 目录 | 职责 | 依赖方向 |
| --- | --- | --- |
| `src/host/` | 原生插件挂载底座：`hostRuntime.ts`（DOM 脚本/样式加载器）、`installHostRuntime.ts`（注入 `__AUTO_MAS_HOST__`）、`usePluginUiRuntime.ts`（`PluginPanelContext`）、`PluginUiMount.vue` | 仅依赖 `components/ui/`、`components/blocks/` 与 `services/`，不依赖 `views/` |
| `src/components/ui/` | 宿主与插件共享视觉与表单原语（`@auto-mas/ui`） | 纯展示/受控控件，禁止反向 import `views/` |
| `src/components/blocks/` | 宿主标准业务块（`@auto-mas/blocks`），每个组件只接收 `:panel="panel"` | 仅依赖 `components/ui/`、`components/declarative/` 与 `host/`，新组件禁止反向 import `views/` |
| `src/components/declarative/` | 通用声明式表单与表格引擎 | 纯通用，禁止任何专项名称或业务特判 |
| `src/views/configEditor/` | 通用配置编辑器外壳与状态编排（托管 / 账号 / 计划 / 独立子页） | 组合 `host/`、`components/ui/`、`components/declarative/` |
| `src/views/pluginCenter/` | 插件中心管理页（`installed/`、`market/`、`updates/`、`settings/`、`components/`） | 独立业务视图 |

> **单向依赖红线**：分层遵循 `views/` → `components/blocks/` → `components/ui/`；禁止在 `components/`、`host/` 中新增对 `views/` 的反向导入，禁止在主仓库任何前端文件中硬编码专项插件逻辑。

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
│       ├── shared/                # 跨页基础设施（保持精简：bridge.ts / i18n.ts / panelContext.ts / openExternal.ts / types.ts）
│       ├── features/              # 按业务域内聚拆分（每域自含组件 + composable + 私有 API，避免 30+ 文件平铺）
│       │   ├── stage/
│       │   ├── pipeline/
│       │   ├── depot/
│       │   └── cultivation/
│       └── styles/
│           └── panel.css          # 复用宿主 --ant-* 变量，严禁自带主题变量系统
└── src/<package>/
    ├── config/                    # 纯 Python Pydantic 配置模型（不再写 ui_blocks）
    ├── api/                       # 插件私有 FastAPI 路由
    ├── i18n/{zh_CN,en,ja}.json    # 完整三语词表，运行时由宿主 I18nManager 注入
    └── ui/                        # manifest.json + 编译产物 *.js / *.css（严禁残留 .html）
```

> 极简插件（仅少量控件）可不使用 `frontend/` 构建链，直接在 `src/<package>/ui/` 编写 `.js` + `.css`（参考 `examples/demo15/src/demo15/ui/`）：显式赋值 `globalThis.__AUTO_MAS_PLUGIN_MODULE__ = defineComponent(...)`，通过 `globalThis.__AUTO_MAS_HOST__` 解构 `vue`、`ui`、`blocks`、`antd`，并用 `@scope (.mas-plugin-root[data-plugin-id='<id>'])` 隔离样式。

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

```ts
globalThis.__AUTO_MAS_HOST__ = {
  vue,          // Vue 3 运行时
  vueI18n,      // vue-i18n（直接读取宿主实时三语词表）
  antd,         // Ant Design Vue 4
  icons,        // @ant-design/icons-vue
  ui,           // @auto-mas/ui（SectionCard / PipelineRow / AppModal / SwitchTile / FieldLabelWithHint / PathPickerField / ScriptHardTimeoutField / ScriptRunLimitField / ProgramUpdateSettings / UpdatePackageMode / MirrorCdkStatusHint / ...）
  blocks,       // @auto-mas/blocks（BasicInfoBlock / ConfigSourceBlock / GameBindingBlock / ScriptHooksBlock / NotifyBlock / WebhooksBlock / MaintenanceBlock / DeclarativeGroup）
  vuedraggable, // 兼容 .default 互操作
  dayjs,        // 兼容 .default 互操作
}
```

- 类型真源：[panel-sdk.d.ts](panel-sdk.d.ts)（插件仓库原样复制到 `frontend/src/env.d.ts`，导入 `@auto-mas/host`、`@auto-mas/ui`、`@auto-mas/blocks`、`vue-i18n` 即可获得完整类型检查）。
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
| `runAction(group, field, value?)` | 触发后端配置动作 |
| `request(method, path, body?)` | 调用当前插件 `/api/plugin/<id><path>` 私有接口 |
| `pickPath(options)` / `confirm(options)` / `notify(severity, message)` | 调用宿主原生路径选择器、统一确认弹窗、全局提示消息 |
| `openPage(pageId, query?)` / `back()` | 打开当前托管/账号的独立全屏子页或返回主编辑页 |
| `openExternal(url)` | 使用系统默认浏览器安全打开 `http(s)` 外链 |
| `openScriptSettings()` / `startNativeSession()` / `openRestoreModal()` | 跳托管设置、启动原生配置会话、打开配置恢复弹窗 |
| `onConfigReloaded(fn)` | 订阅宿主回读最新配置事件 |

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
  vuedraggable: '__AUTO_MAS_HOST__.vuedraggable',
  dayjs: '__AUTO_MAS_HOST__.dayjs',
}
```

### 5.2 必须遵守的 7 条工程红线

1. **禁止静态打包 `zh_CN.json`**：插件前端严禁 `import locale from '.../zh_CN.json'`（会导致每个 bundle 膨胀 40~50 KB 且丧失实时切换语言能力），必须通过宿主 `vue-i18n`（`useI18n()` / `panel.t()`）动态读取三语词表。
2. **禁止在 `setup()` 同级先 `provide` 再 `inject`**：Vue 3 的 `inject()` 只向父级查找；顶层页面调用自身 composable 时必须显式传入 `props.panel`，仅子组件使用 `inject`（`usePanelContext()`）。
3. **禁止在账号页重复挂载 `<WebhooksBlock>`**：当 `context.blocks == null`（整页模式）且账号含 Webhook 时，宿主 [ConfigEditor.vue](../../frontend/src/views/configEditor/ConfigEditor.vue) 已在底部统一渲染 `WebhookManager`，避免页面出现两份 Webhook。
4. **禁止在 `src/<package>/ui/` 残留旧版文件**：严禁保留 `.html`、`panel-sdk.js`、`panel-base.css` 或未引用的旧 bundle。
5. **严禁样式污染主文档**：插件样式文件严禁出现 `:root`、`html`、`body`、`*`、裸元素选择器（`button`、`input`、`h2`、`fieldset` 等）以及未限定作用域的 `.ant-*` 覆盖；所有非 SFC scoped 样式必须包在 `@scope (.mas-plugin-root[data-plugin-id='<id>'])` 或插件唯一根类名内。
6. **保持单文件与功能域清晰**：单页不要堆砌超过 500 行的超级 composable；按业务域拆分 `features/<domain>/`，让 `UserPage` 与 `extra` 子页只加载各自需要的状态与接口，优先直接消费 `props.panel.values` / `props.panel.saveConfig`，避免在每个插件重复手写百行状态同步胶水。
7. **Wheel 打包与三零验收**：`pyproject.toml` 必须将 `ui/*.json`、`ui/*.js`、`ui/*.css` 与 `i18n/*.json` 打入 wheel；每个页面上线前须验证 **0 控制台报错、0 兜底回退横幅、0 裸 i18n key**。
