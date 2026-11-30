# 插件开发、联调与维护

AUTO-MAS 主程序仓库维护**宿主运行时、核心 SDK（`plugins/auto_mas_core`）及少量存量内置专项**；所有新专项与已外迁专项都在独立插件仓库中开发，通过插件中心安装并在运行期动态注册。

## 内置与外置边界

| 归属 | 专项 / 计划 | 维护方式 |
| --- | --- | --- |
| **外置插件（默认路径）** | `MAA`、`SRC`、`Whimbox`、`BetterGI`、`MaaFW`、`M9A`、`MSS`、`MaaEnd`、`ZzzOd`、`BAAH`、`Okww`、`HSR`（含 `MaaPlanConfig`、`MSSPlanConfig`、`MaaEndPlanConfig`、`OkwwPlanConfig` 等插件计划） | 独立仓库开发，通过 `ScriptAdapterPlugin` + `ScriptTypeDecl` 动态注册，通用编辑器渲染 |
| **存量内置（仅维护）** | `CLASS_BOOK`：`General`、`OkNte`；`PLAN_BOOK`：`UniversalPlanConfig`、`OkNtePlanConfig` | 保留在主仓 `app/models/config/`、`app/task/`、`frontend/src/views/EditView/`，**不再新增内置专项** |

## 目录结构

```text
AUTO-MAS/
├── app/                   # 宿主后端、插件运行时与公共 API
├── frontend/src/          # 宿主前端、通用编辑器与 iframe 桥接
├── docs/plugin/           # 插件开发专题契约文档
├── examples/
│   ├── script-adapter-template/  # 可复制起步的最小专项插件模板（L1 + L2 + L3 + Plan + 三语）
│   └── demo15/                   # 公共 CRUD、配置框架与整面 plan 面板回归样本
└── plugins/
    ├── auto_mas_core/     # 主仓跟踪的核心 SDK
    ├── src_adapter/       # 本地克隆的下游基准：零构建原生 L3 面板（.gitignore 忽略）
    └── zzzod_adapter/     # 本地克隆的下游基准：可选 Vue/Vite L3 面板与复杂私有 HTTP（.gitignore 忽略）
```

Runtime 运行时，用户插件装在安装根目录的 `plugins/`（同 ID 本地源码优先覆盖发行包），SDK 随 `repo/plugins/auto_mas_core/` 更新。

## 插件界面：三层积木选型

托管、首次设置、账号、计划及插件设置统一由后端通过 `ui_blocks` 编排，前端由通用壳（`ConfigEditor.vue` / `ConfigBlockList.vue`）渲染。按 **L1 → L2 → L3** 递进选型：

1. **L1 `HostBlock(name)`**：零前端代码，复用宿主内置业务块（`game_binding`、`config_restore`、`native_session`、`webhooks`）。
2. **L2 `DeclarativeBlock(groups)`**：零前端代码，在 `ScriptEntry` / `UserEntry` / `PlanEntry` 上用 `Annotated[..., ui(...)]`、`select(...)`、`UiVisibility` 与 `ConfigTableColumn` 组合声明式控件与表格。
3. **L3 `PluginBlock(page_id, fallback_groups=...)`**：仅用于声明式表达不了的局部高交互卡片，由插件随 wheel 交付前端产物并通过 `MountedFrontend` 挂载；可编辑配置块必须提供 `fallback_groups` 兜底，页头、配置锁、保存与离页守卫归宿主。

原则：
- 新增或外迁专项**不再**往主仓添加静态 `entry.ts` 或手写整页 Vue（SRC / MAA / 奇想盒 / BetterGI / MaaFW 系列 / MaaEnd / 绝区零一条龙 / BAAH 已移出）。
- 插件文案统一放在包内 `i18n/{zh-CN,en-US,ja-JP}.json`（命名空间 `plugins.<id>`），由宿主 `I18nManager` 解析。
- 插件私有 HTTP（`@plugin_route` / 动态 `api_router`）不运行主仓 `yarn openapi`；面板通过 `panel.request(method, path, body?)` 调用，宿主薄封装放 `frontend/src/services/`。

## 专题文档导航

- **[后端与 SDK 契约](plugin/backend.md)**：`pyproject.toml` 元数据、`PLUGIN` 入口、`ScriptAdapterPlugin` / `ScriptTypeDecl`、`ScriptEntry`/`UserEntry`/`PlanEntry`、`UserExpander`、`@plugin_route` 与 `api_router`、包内 i18n。
- **[界面与前端面板契约](plugin/ui.md)**：L1/L2/L3 完整用法、`ui/manifest.json`、`panel-sdk.js` 公开 API、`panel-base.css` 与 `--mas-*` 主题、锁/草稿/保存、零构建静态 vs 可选 Vite opaque-origin 打包。
- **[宿主维护指南](plugin/host-maintenance.md)**：宿主插件生命周期、动态 CRUD 与实时 OpenAPI、宿主前端路由与 `SCRIPT_PLUGIN_BINDINGS`、通用编辑器与 `MessageChannel` 桥、主题投影与存量内置兼容。
- **[本地联调、验证与发布](plugin/testing-and-release.md)**：本地源码覆盖、`tests/requirements-plugins.txt` 锁定 wheel 回归、SRC/ZzzOd 双下游基线联调、隔离 E2E 与 PyPI 发布。
- **[LogFlow 接入与迁移](../.agents/skills/mas-script-specialized-adapter/references/logflow-api.md)**：在 L4 接入日志节点分析，并验证账号运行树和通知。
