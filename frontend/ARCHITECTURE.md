# 前端代码放在哪里

从 `src/modules/<功能名>/` 找页面、组件、状态和数据处理。只有一个调用方时，先和调用方放在一起。没有内容的子目录无需创建。只为已经实现或明确即将落地的设计写契约、辅助函数和兼容分支。完整 `src/` 目录树见 [README.md](README.md#目录结构)。

| 目录 | 职责 | 可以使用 |
| --- | --- | --- |
| `app/` | 组装应用、注册路由、初始化、窗口布局与常驻订阅 | 各层，包括按需加载的页面 |
| `modules/` | 业务页面、各自的状态和操作 | 当前模块、其他模块公开入口、`plugin-panel/`、`core/`、`shared/`、`api/` |
| `plugin-panel/` | 插件契约层：契约类型、挂载运行时、组件注册表与页面组装（`composition/`）、9 个公开 Block（对外契约薄壳）、声明式表单、共享配置控件（`widgets/`，内部复用实现） | `plugin-panel/`、`core/`、`shared/`、`api/` |
| `core/` | 宿主基础设施与共享数据层（`config/` 保存队列、`i18n/`、`websocket/`、`logs/`、`telemetry/`、`appearance/`、`games/`、`scripts/`、`tasks/`、`plugins/`、`update/` 及宿主内部共用 `ui/`） | `core/`、`shared/`、`api/` |
| `shared/` | 纯通用工具、基础 UI（`shared/ui/` 对外对应 `@auto-mas/ui`）、通用逻辑、样式和静态资源 | 仅 `shared/` 和外部依赖 |
| `api/` | OpenAPI 自动生成的客户端 | 通过现有生成脚本维护 |

## 公开入口与边界

- 跨业务模块引用走 `public.ts` 或 `public/` 下的独立文件，组件与数据查询分开加载，避免导入查询时连带加载整个页面。
- `shared/ui/` 是对外公开的 `@auto-mas/ui`（插件也能用）；`core/ui/` 仅限宿主内部共用，不对插件暴露。
- `internal/` 目录默认只供父目录内部使用，新增顶层目录与 `internal/` 边界由本文与 Code Review 把关。被多处共用的配置控件放在 `plugin-panel/widgets/` 或 `shared/ui/`。
- 跨进程边界：`modules/` 仅可从 `electron/` 导入跨进程协议定义（类型或纯常量），真实 IPC 调用走 `core/` 或 `window.electronAPI`。
- 插件契约集中在 `plugin-panel/`，内部类型从 `plugin-panel/contract.ts` 导入；`.github/ci-checks.toml` 只在 `frontend/src/plugin-panel/**` 变动时触发后端全量测试。

## 组件注册表与页面组装

下层是组件注册表，上层是页面组装方式（插件可二选一）：

- **组件注册表（`PanelRegistry`）**：`plugin-panel/composition/registry.ts` 提供注册表；`composition/hostBlocks.ts` 导出预置 9 个公开 Block 的 `defaultHostRegistry`。插件可按 `<plugin_name>:<name>` 注册自己的区块或字段级控件，与宿主组件平等按名取用。`usePluginUiRuntime.ts` 为每次挂载创建 `defaultHostRegistry.extend()` 子注册表，校验 `components` 键名带 `<plugin_name>:` 前缀并加载对应 `.js` 资源。
- **页面组装与降级边界**：宿主直接渲染声明式 `layout`（`LayoutRenderer.vue` + `DeclarativeField.vue`），只有 `<plugin_name>:xxx` 插件组件单独套错误边界——挂了只降级它自己那一格；完整自定义 Vue 页面（`entry` / `extra`）由 `PluginUiMount.vue` 整页挂载并负责整页降级回 `DeclarativeForm`。
  - **声明式布局（`layout: LayoutNode[]`）**：纯数据列表，只描述“摆什么、什么顺序、绑哪组/哪字段、静态 `showWhen` 与 24 列 `span`”，禁止写逻辑；
  - **入口组件（`entry`）**：插件自行编写 Vue 页面并按需调用注册表或共享块。

## 检查

在 `frontend/` 运行 `yarn typecheck`。它会先执行 `scripts/check-boundaries.mjs`，自动检查 3 条高收益硬规则：

1. 单向层依赖（`shared` < `core` < `plugin-panel` < `modules` < `app`）
2. 跨业务模块只走 `public` 入口且无循环依赖
3. `@auto-mas/{ui,blocks,controls}` 运行时导出集合与 `PluginPanelContext` 字段集合均与 `docs/plugin/panel-sdk.d.ts` 1:1 一致

顶层目录划分与 `internal/` 归属交由本文与 Code Review 约定。检查通过后再运行 Vue 类型检查。
