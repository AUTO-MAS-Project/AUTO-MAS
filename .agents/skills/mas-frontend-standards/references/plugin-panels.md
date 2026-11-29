# 插件面板（L3 `PluginBlock`）与宿主通用编辑器桥接

适用于插件 iframe 面板开发（含非专项插件设置/通知面板）及宿主通用编辑器与桥接维护。完整契约见 `docs/plugin/ui.md` 与 `docs/plugin/host-maintenance.md`。

## 边界区分（宿主 Vue vs 插件 iframe）

| 维度 | 宿主 `frontend/`（遵守 `mas-frontend-standards` / `mas-frontend-ui`） | 插件 iframe 面板（`MountedFrontend`） |
| --- | --- | --- |
| 主题变量 | `html.dark` + `--ant-*`（禁止 `[data-theme='dark']`） | `./_host/panel-base.css` + `:root[data-theme='dark']` + `--mas-*`（由 `pluginPanelTheme.ts` 投影） |
| HTTP 调用 | `@/api` 生成客户端（主仓 schema 变更跑 `yarn openapi`） | `panel.request(method, path, body?)`（经网关 `/api/plugin/<id>/...`，**不跑 `yarn openapi`**） |
| i18n | `res/i18n/{zh_CN,en,ja}.json` | 插件包 `i18n/{zh-CN,en-US,ja-JP}.json`（`panel.translate(keys)`） |
| 交付形态 | 主仓 Vite + Electron 打包 | 随插件 wheel 打包（默认零构建原生静态，复杂面板可选 Vite `base: './'` + classic script） |

## 面板开发红线

- **禁止回流静态页**：新增或外迁插件不再往主仓 `frontend/src/views/` 添加静态 `entry.ts` 或整页 Vue。
- **可编辑 L3 块必须配 `fallback_groups`**：确保产物缺失或挂载失败时能降级到声明式表单。
- **Manifest**：`ui/manifest.json` 声明 `manifestVersion: 1`、`pages.<pageId>.web.{entry, panelApi: 1}`；局部块页 `bindings: []`，整面板替换才填 `bindings`。
- **SDK 通信**：通过 `./_host/panel-sdk.js` 的 `globalThis.connectPanel()` 获取 `getContext`、`translate`、`request`、`saveConfig(changes, phase)`（`draft`/`commit`）、`runAction`、`pickPath`、`confirm`、`notify`、`onStateChange`、`onConfigReloaded`、`dispose`；页头、配置锁、保存流与离页守卫归宿主。
- **CSP 与 opaque-origin**：宿主用 `sandbox="allow-scripts allow-forms"` iframe；引入 Vite 时必须 `base: './'`、保留 `ui/manifest.json`、输出独立 classic script，并在插件单测检查 CSP 与 wheel 内容（参考 `plugins/zzzod_adapter/tests/test_ui.py`）。

## 宿主侧维护触点

- 已知迁移专项元数据：`frontend/src/plugins/scriptAdapters.ts`（`SCRIPT_PLUGIN_BINDINGS`）
- 发现与路由：`usePluginScriptTypes.ts`、`scriptEditorRoutes.ts`、`planTypeRegistry.ts`
- 通用编辑器与桥：`ConfigEditor.vue`、`ConfigBlockList.vue`、`useDeclarativeConfigEditor.ts`、`PluginUiMount.vue`、`usePluginUiBridge.ts`
- 宿主面板资源与主题投影：`app/plugin/ui_assets/{panel-sdk.js,panel-base.css}`、`pluginPanelTheme.ts`

## 验证入口

- 后端挂载与网关：`uv run --no-sync python -m pytest tests/api/test_generic_declarative_editors.py tests/api/test_plugin_frontend_mount.py tests/api/test_plugin_gateway.py -q`
- 宿主前端与 E2E：`yarn --cwd frontend test src/components/declarative/ src/views/plugins/ConfigEditor.test.ts src/components/PluginUiMount.test.ts`、`yarn --cwd frontend e2e --grep '@plugins'`
