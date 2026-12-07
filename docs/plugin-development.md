# 插件开发、联调与维护

AUTO-MAS 主程序仓库维护**宿主运行时、核心 SDK（`plugins/auto_mas_core`）及少量存量内置专项**；所有新专项与已外迁专项都在独立插件仓库中开发，通过插件中心安装并在运行期动态注册。

## 内置与外置边界

| 归属 | 专项 / 计划 | 维护方式 |
| --- | --- | --- |
| **外置插件（默认路径）** | `MAA`、`SRC`、`Whimbox`、`BetterGI`、`MaaFW`、`M9A`、`MSS`、`MaaEnd`、`ZzzOd`、`BAAH`、`Okww`、`OkNte`、`HSR`（含各插件计划表）与 `Running-Overview` 工具页 | 独立仓库开发，通过 `ScriptAdapterPlugin` + `ScriptTypeDecl` 动态注册，通用编辑器渲染 |
| **存量内置（仅维护）** | `CLASS_BOOK`：`General`；`PLAN_BOOK`：`UniversalPlanConfig` | 保留在主仓 `app/models/config/`、`app/task/`、`frontend/src/views/EditView/`，**不再新增内置专项** |

## 目录结构

```text
AUTO-MAS/
├── app/                   # 宿主后端、插件运行时与公共 API
├── frontend/src/          # 宿主前端：host/、components/{ui,blocks,declarative}/、views/{configEditor,pluginCenter}/
├── docs/plugin/           # 插件开发专题契约文档与标准类型真源（panel-sdk.d.ts）
├── examples/
│   ├── script-adapter-template/  # 可复制起步的最小专项插件模板
│   └── demo15/                   # 公共 CRUD、配置框架与整面 plan 面板回归样本。已直连 panel.saveConfig，始终不当 8 仓迁桥样本
└── plugins/
    ├── auto_mas_core/     # 主仓跟踪的核心 SDK
    ├── maa_adapter/       # 本地联调黄金样板：Vite + Vue 原生整页组合 + extra 全屏子页（.gitignore 忽略）
    └── src_adapter/       # 本地联调基线：零构建原生面板（.gitignore 忽略）
```

Runtime 运行时，用户插件装在安装根目录的 `plugins/`（同 ID 本地源码优先覆盖发行包），SDK 随 `repo/plugins/auto_mas_core/` 更新。

## 插件界面：宿主外壳 + 原生 Vue 整页组合（`panelApi: 2`）

托管、首次设置、账号、计划、独立子页及插件设置统一由宿主外壳（`frontend/src/views/configEditor/ConfigEditor.vue`）承载，彻底移除旧版 `iframe` 与后端 `ui_blocks` 切片：

1. **纯声明式（零前端代码）**：插件不提供页面脚本时，宿主自动按配置 Schema 渲染 `DeclarativeForm`，同时作为插件脚本异常时的整页兜底。
2. **原生 Vue 页面 + 宿主两层零件**：插件在 `ui/manifest.json` 注册 `panelApi: 2` 页面（`.js` + `.css`），组合 `@auto-mas/ui` 原语（`SectionCard`、`PipelineRow`、`AppModal` 等）与 `@auto-mas/blocks` 标准业务块（`BasicInfoBlock`、`ConfigSourceBlock`、`GameBindingBlock`、`ScriptHooksBlock`、`NotifyBlock`、`WebhooksBlock`、`MaintenanceBlock`、`DeclarativeGroup`），也可以写只属于自己的专项部分，并可通过 `surface: "extra"` + `panel.openPage(pageId)` 挂载独立全屏子页。插件不能自建外壳、写队列或自己请求配置。
   `@auto-mas/host` 已通过宿主的 `host` 键导出 `usePanel`。不要把它仅仅理解成 ui+blocks 的总称。有 `frontend/` 构建链且本波要删 `bridge.ts` 的仓，在 `MIG-*-01` 中更新构建映射并统一写 `const panel = usePanel(props.panel)`。无桥 / 零构建仓本波不强制改走 `usePanel`；`examples/demo15` 不当迁桥样本。

原则：
- 新增或外迁专项**不再**往主仓添加静态 `entry.ts` 或手写整页 Vue（SRC / MAA / 奇想盒 / BetterGI / MaaFW 系列 / MaaEnd / 绝区零一条龙 / BAAH 已移出）。
- 插件文案统一放在包内 `i18n/{zh-CN,en-US,ja-JP}.json`（命名空间 `plugins.<id>`），由宿主 `I18nManager` 解析。
- 插件私有 HTTP（`@plugin_route` / 动态 `api_router`）不运行主仓 `yarn openapi`；面板通过 `panel.request(method, path, body?)` 调用。

## 专题文档导航

- **[插件环境变更、启动与恢复](plugin/environment-changes.md)**：环境变更方案、SDK 配套版本、发行 wheel 与旧档验收，以及分阶段启用边界。
- **[后端与 SDK 契约](plugin/backend.md)**：`pyproject.toml` 元数据、`PLUGIN` 入口、`ScriptAdapterPlugin` / `ScriptTypeDecl`、`ScriptEntry`/`UserEntry`/`PlanEntry`、`UserExpander`、`@plugin_route` 与 `api_router`、包内 i18n。
- **[插件前端架构](plugin/frontend-architecture.md)**（**唯一规范**；与 `ui.md` 冲突时以本文为准）：核心原则「宿主产生页面，专项写出页面」、两层零件、`usePanel` / `useSaveQueue` 纪律、命名与目录、红线，以及按模块分组编号的演进计划（CUT → Phase A 收尾与 MIG 可并行 → P1 → P2 → P3；宏观仍是 Phase A → B → C）。
- **[界面与前端面板契约](plugin/ui.md)**：`panelApi: 2` 原生 Vue 整页挂载、`ui/manifest.json`、`extraPages` 独立子页路由、`PluginPanelContext`、`@auto-mas/host` 的 `usePanel`、标准 `build.mjs` 与工程红线。
- **[宿主组件契约](plugin/component-contracts.md)**：`@auto-mas/ui` / `@auto-mas/blocks` 每个公开导出的 props、事件与双向绑定签名；`createCustomControl` 作为可选接口（不是第三层、不是地基）的接管边界与错误码。漂移组件的实测与**已裁定**结论见 [component-drift-comparison.md](plugin/component-drift-comparison.md)。
- **[宿主维护指南](plugin/host-maintenance.md)**：宿主插件生命周期、动态 CRUD 与实时 OpenAPI、宿主前端路由与注册表中的 manifest 入口和插件图标、通用编辑器与存量内置兼容。
- **[本地联调、验证与发布](plugin/testing-and-release.md)**：本地源码覆盖、`tests/requirements-plugins.txt` 锁定 wheel 回归、`tests/plugin-i18n` 审计叠加层、`maa_adapter`（Vite+Vue 黄金样板）与 `src_adapter`（零构建）双下游基线联调、隔离 E2E 与 PyPI 发布。
- **[LogFlow 接入与迁移](../.agents/skills/mas-script-adapter/references/logflow-api.md)**：在 L4 接入日志节点分析，并验证账号运行树和通知。
