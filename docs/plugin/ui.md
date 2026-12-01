# 插件界面与原生前端挂载契约（`panelApi: 2`）

AUTO-MAS 插件前端采用**宿主原生 Vue 3 模块挂载**（无 `iframe`、无 `MessageChannel` 沙箱）。托管、首次设置、账号、计划、独立子页与插件设置统一由宿主外壳（[ConfigEditor.vue](../../frontend/src/views/configEditor/ConfigEditor.vue)）承载，主仓库不存放任何专项静态前端页面。

---

## 1. 架构分层：宿主外壳 + `@auto-mas/host` + 插件页面

一个插件的任意编辑页（托管 / 账号 / 计划 / 独立子页）只需二选一：

1. **纯声明式（零前端代码）**
   - 插件不提供对应页面脚本时，宿主自动用 `DeclarativeForm` 渲染整个配置 Schema。
   - 当插件页面加载失败或渲染抛出异常时，宿主同样自动整页降级为 `DeclarativeForm`，保障配置始终可编辑。
2. **原生 Vue 页面（推荐用于有定制交互的专项）**
   - 插件在 `ui/manifest.json` 登记页面（`panelApi: 2`，输出 `.js` + `.css`，不含 `.html`）。
   - 宿主负责外框壳（路由、顶栏返回/配置恢复/文档、大图标标题、配置锁、保存队列与离页守卫），插件导出标准 Vue 3 组件接管页面主体，直接从宿主共享库 `@auto-mas/host` 组合标准业务块（`blocks`）和视觉原语（`ui`）。

```vue
<!-- 示例：插件账号页自由组合宿主标准块与自有业务组件 -->
<template>
  <BasicInfoBlock :panel="panel" :extra-fields="['Id', 'Password', 'Server']" />
  <ConfigSourceBlock :panel="panel" />
  <TaskPipelineSection v-if="panel.values.Info?.IfQuickConfig" :panel="panel" />
  <ScriptHooksBlock :panel="panel" />
  <NotifyBlock :panel="panel" />
  <WebhooksBlock :panel="panel" />
</template>
```

---

## 2. 目录分组规范

### 2.1 主仓库前端（`frontend/src/`）

| 目录 | 职责 |
| --- | --- |
| `src/host/` | 原生插件挂载底座：`hostRuntime.ts`（纯 DOM 加载器）、`installHostRuntime.ts`（注入 `__AUTO_MAS_HOST__`）、`usePluginUiRuntime.ts`（`PluginPanelContext`）、`PluginUiMount.vue` |
| `src/components/ui/` | 宿主与插件共享视觉原语（`@auto-mas/ui`）：`SectionCard`、`PipelineRow`、`AppModal`、`SwitchTile`、`FieldLabelWithHint`、`PathPickerField`、`NumberStepper`、`ConfirmActionButton` 等 |
| `src/components/blocks/` | 宿主标准业务块（`@auto-mas/blocks`）：`BasicInfoBlock`、`ConfigSourceBlock`、`GameBindingBlock`、`ScriptHooksBlock`、`NotifyBlock`、`WebhooksBlock`、`MaintenanceBlock`、`DeclarativeGroup` |
| `src/components/declarative/` | 通用声明式表单与表格引擎（纯通用，禁止专项特判） |
| `src/views/configEditor/` | 通用配置编辑器外壳与状态编排（托管 / 账号 / 计划 / 独立子页） |
| `src/views/pluginCenter/` | 插件中心管理页（已安装 / 市场 / 更新 / 插件全局设置） |

### 2.2 插件仓库前端（Vite + Vue 模板）

```text
<AUTO-MAS-*-Adapter>/
├── frontend/
│   ├── package.json / tsconfig.json / build.mjs   # Rolldown/Vite IIFE 构建，external 指向 __AUTO_MAS_HOST__
│   └── src/
│       ├── entries/               # 与 manifest.json pages 一一对应的打包入口（script.ts / user.ts / cultivation.ts / plan.ts）
│       ├── pages/                 # 整页组件与独立全屏子页（ScriptPage.vue / UserPage.vue / CultivationPage.vue / PlanPage.vue）
│       ├── components/            # 本插件专有区块、弹窗与复用组件
│       ├── shared/                # bridge.ts / i18n.ts / panelContext.ts / 私有 API 封装
│       └── env.d.ts               # 直接复制主仓库 docs/plugin/panel-sdk.d.ts
└── src/<package>/
    ├── config/                    # 纯 Python Pydantic 配置模型与业务校验
    ├── api/                       # 插件私有 HTTP 路由
    ├── i18n/{zh-CN,en-US,ja-JP}.json
    └── ui/                        # manifest.json + 编译产物 *.js / *.css（无 .html）
```

> 零构建插件无需 `frontend/` 目录，直接在 `src/<package>/ui/` 编写 `.js` + `.css`，通过 `globalThis.__AUTO_MAS_HOST__` 调用 `vue.h`、`ui.*`、`blocks.*` 即可。

---

## 3. `ui/manifest.json` 与独立子页面（`extraPages`）

```json
{
  "manifestVersion": 1,
  "pages": {
    "user":        { "web": { "entry": "user.js",        "panelApi": 2, "styles": ["user.css"] } },
    "cultivation": { "web": { "entry": "cultivation.js", "panelApi": 2, "styles": ["cultivation.css"] } },
    "plan":        { "web": { "entry": "plan.js",        "panelApi": 2, "styles": ["plan.css"] } }
  },
  "bindings": [
    { "surface": "user",  "scriptType": "MAA",           "page": "user" },
    { "surface": "extra", "scriptType": "MAA",           "page": "cultivation" },
    { "surface": "plan",  "planType":   "MaaPlanConfig", "page": "plan" }
  ]
}
```

- **入口校验**：`web` 入口必须以 `.js` 结尾且 `panelApi === 2`；`styles` 中每一项必须为包内存在的 `.css` 文件。
- **模块导出约定**：每个页面 `.js` 以 IIFE 执行并将根 Vue 组件挂到 `globalThis.__AUTO_MAS_PLUGIN_MODULE__ = { default: Component }`，组件接收 `props.panel: PluginPanelContext`。
- **独立全屏子页**：在 `bindings` 中声明 `surface: "extra"`，宿主经 `ConfigEditorContext.extraPages` 下发并通过通用路由挂载：
  - 托管子页：`/scripts/:scriptId/edit/plugin/:scriptType/page/:pageId`
  - 账号子页：`/scripts/:scriptId/users/:userId/edit/plugin/:scriptType/page/:pageId`
- **工具页插件**：声明 `{"surface": "tools", "page": "overview"}`，可通过 `panel.requestLocal("POST", "/frame", body)` 请求带 `local_tool=True` 的本机工具端点，并支持 `showDesktopSession` / `onDesktopSessionChange`。

---

## 4. 宿主共享运行时（`globalThis.__AUTO_MAS_HOST__`）与 `panel` API

### 4.1 宿主注入的共享依赖

```ts
globalThis.__AUTO_MAS_HOST__ = {
  vue,          // Vue 3 运行时
  vueI18n,      // vue-i18n（直接读取宿主实时三语词表，插件产物禁止再静态打包 zh_CN.json）
  antd,         // Ant Design Vue 4
  icons,        // @ant-design/icons-vue
  ui,           // @auto-mas/ui（SectionCard / PipelineRow / AppModal / SwitchTile / FieldLabelWithHint / PathPickerField / ScriptHardTimeoutField / ScriptRunLimitField / ProgramUpdateSettings / UpdatePackageMode / MirrorCdkStatusHint / ...）
  blocks,       // @auto-mas/blocks（BasicInfoBlock / ConfigSourceBlock / GameBindingBlock / ScriptHooksBlock / NotifyBlock / WebhooksBlock / MaintenanceBlock / DeclarativeGroup）
  vuedraggable, // 兼容 .default 互操作
  dayjs,        // 兼容 .default 互操作
}
```

插件仓库可直接复制 [panel-sdk.d.ts](panel-sdk.d.ts) 到 `frontend/src/env.d.ts`，即可获得 `@auto-mas/host`、`@auto-mas/ui`、`@auto-mas/blocks` 与 `vue-i18n` 的完整 TypeScript 声明。

所有样式直接复用宿主 AntD CSS 变量（`--ant-color-*`、`--ant-border-radius-*`），自动跟随浅色/深色主题与自定义外观，禁止另起一套隔离主题系统。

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

## 5. 构建与打包要求

1. 使用 `build.mjs` 将每个 `pages` 入口分别打包为独立 IIFE（`.js` + `.css`）输出至 `src/<package>/ui/`，并将 `vue`、`ant-design-vue`、`@ant-design/icons-vue`、`@auto-mas/ui`、`@auto-mas/blocks`、`vuedraggable`、`dayjs` external 映射到 `globalThis.__AUTO_MAS_HOST__`。
2. `pyproject.toml` 必须将 `ui/*.json`、`ui/*.js`、`ui/*.css` 打入 wheel；插件单测需覆盖 `MountedFrontend` 挂载、资源响应与 wheel 内容校验。
3. 严禁在 `src/<package>/ui/` 残留旧版 `.html` 或引用已移除的 `panel-sdk.js` / `panel-base.css`。
