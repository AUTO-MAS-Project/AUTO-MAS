---
name: mas-plugin-ui
description: >-
  Build or maintain AUTO-MAS plugin UIs and host dynamic editor surfaces:
  3-layer UI blocks (HostBlock, DeclarativeBlock, PluginBlock), ConfigTableColumn,
  MountedFrontend, ui/manifest.json, panel-sdk.js, panel-base.css, panel.request,
  fallback_groups, plugin i18n, optional Vite opaque-origin builds, and host
  ConfigEditor/PluginUiMount bridge maintenance.
---

# MAS Plugin UI

插件界面（托管 / 首次设置 / 账号 / 计划 / 插件设置）与宿主通用编辑器桥接规范。涉及插件后端声明与私有 HTTP 时联动 `mas-plugin-adapter`；涉及宿主 Vue 页面、样式或 AntD 组件改动时联动 `mas-frontend-standards` + `mas-frontend-ui`；涉及配置落盘语义时联动 `mas-data-model`。完整契约见 [docs/plugin/ui.md](../../../docs/plugin/ui.md) 与 [docs/plugin/host-maintenance.md](../../../docs/plugin/host-maintenance.md)。

## 三层积木选型（严格递进）

按 **L1 → L2 → L3** 顺序选型，能用上一层解决就不要下沉：

1. **L1 `HostBlock(name)`**：零前端代码，复用宿主内置业务块。当前可用块名：`game_binding`、`config_restore`、`native_session`、`webhooks`。
2. **L2 `DeclarativeBlock(groups)`**：零前端代码，在 `ScriptEntry` / `UserEntry` / `PlanEntry` 上通过 `Annotated[..., ui(...)]`、`select(option_source=..., depends_on=...)`、`UiVisibility`、脱敏字段与 `ConfigTableColumn`（`_table_key`、`_table_transpose`）组合宿主声明式控件。
   - `ui_blocks` 内分组与页面不可重复，且禁止与向导步骤混用。
3. **L3 `PluginBlock(page_id, fallback_groups=...)`**：仅用于声明式表达不了的局部高交互卡片，随插件 wheel 交付前端产物并通过 `MountedFrontend` 挂载。
   - **可编辑配置块必须提供 `fallback_groups`**，确保产物缺失、版本不兼容或挂载失败时仍可降级编辑。

## 硬红线

- **禁止回流静态页**：新增或外迁专项**严禁**再往主仓 `frontend/src/views/` 添加静态 `entry.ts` 或手写整页 Vue。
- **插件文案单源**：插件文案统一放在插件包 `i18n/{zh-CN,en-US,ja-JP}.json`（配置命名空间 `plugins.<id>.config`），面板通过 `panel.translate(keys)` 读取，不修改宿主 `res/i18n/`。
- **两套主题契约不可混用**：
  - 插件 iframe 面板使用宿主自动注入的 `./_host/panel-base.css`、`:root[data-theme='dark']` 与 `--mas-*` 变量（`--mas-bg-base`、`--mas-bg-elevated`、`--mas-text-primary`、`--mas-border`、`--mas-primary` 等）。
  - 宿主 Vue 页面使用 `html.dark` 与 `--ant-*`（遵守 `mas-frontend-ui`）。

## L3 面板与构建契约

- **Manifest**：包内 `ui/manifest.json` 声明 `manifestVersion: 1`、`pages.<pageId>.web.{entry, panelApi: 1}`；`PluginBlock` 局部块页 `bindings` 设 `[]`，整面板替换才填写 `bindings`（如 `plan` / `settings`）。
- **SDK 通信**：通过 `./_host/panel-sdk.js` 的 `globalThis.connectPanel()` 接入宿主 `MessageChannel` 桥，使用 `getContext()`、`translate()`、`request(method, path, body?)`、`saveConfig(changes, phase)`（`draft` / `commit`）、`runAction()`、`pickPath()`、`confirm()`、`notify()`、`onStateChange()`、`onConfigReloaded()`、`dispose()`；页头、配置锁、保存流与离页守卫归宿主托管。
- **交付形态**：
  - **默认零构建**：优先直接写原生 HTML/JS/CSS（参考 `plugins/src_adapter` 与 `examples/script-adapter-template/`），不把 Vite 变成每个插件的前置依赖。
  - **可选 Vite 构建**：仅在面板交互确实复杂时引入 Vite（参考 `plugins/zzzod_adapter/frontend/`），必须配置 `base: './'` 并以独立 classic script 产物适配 `sandbox="allow-scripts allow-forms"` 的 opaque-origin iframe 与宿主 CSP；打包前保留 `ui/manifest.json` 并验证 wheel 包含全部构建产物。

## 宿主侧维护触点

修改宿主编辑器壳层、声明式组件、桥接或已知迁移专项元数据时，核对以下文件：
- 已知外置专项图标/路由兼容/计划关联：`frontend/src/plugins/scriptAdapters.ts`（`SCRIPT_PLUGIN_BINDINGS`）
- 动态发现与路由：`frontend/src/composables/usePluginScriptTypes.ts`、`frontend/src/router/scriptEditorRoutes.ts`、`frontend/src/utils/planTypeRegistry.ts`
- 通用编辑器与桥接：`frontend/src/views/plugins/ConfigEditor.vue`、`ConfigBlockList.vue`、`useDeclarativeConfigEditor.ts`、`frontend/src/components/PluginUiMount.vue`、`frontend/src/composables/usePluginUiBridge.ts`
- 宿主面板资源与主题投影：`app/plugin/ui_assets/{panel-sdk.js,panel-base.css}`、`frontend/src/composables/pluginPanelTheme.ts`

## 验证

- 宿主契约与挂载：`uv run --no-sync python -m pytest tests/api/test_generic_declarative_editors.py tests/api/test_plugin_frontend_mount.py tests/api/test_plugin_gateway.py -q`
- 宿主前端与 E2E：`yarn --cwd frontend test src/components/declarative/ src/views/plugins/ConfigEditor.test.ts src/components/PluginUiMount.test.ts`、`yarn --cwd frontend e2e --grep '@plugins'`
- 协议变更须同步跑 `plugins/src_adapter/tests/`（原生静态）与 `plugins/zzzod_adapter/tests/test_ui.py`（Vite / CSP / wheel 内容）。
