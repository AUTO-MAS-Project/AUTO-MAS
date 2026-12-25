# 前端代码放在哪里

从 `src/modules/<功能名>/` 找页面、组件、状态和数据处理。只有一个调用方时，先和调用方放在一起。没有内容的子目录无需创建。只为已经实现或明确即将落地的设计写契约、辅助函数和兼容分支。

| 目录 | 职责 | 可以使用 |
| --- | --- | --- |
| `app/` | 组装应用、注册路由、初始化、窗口布局与常驻订阅 | 各层，包括按需加载的页面 |
| `modules/` | 业务页面、各自的状态和操作 | 当前模块、其他模块公开入口、`plugin-host/`、`platform/`、`shared/`、`api/` |
| `plugin-host/` | 插件契约层：契约类型、挂载运行时、组件池与蓝图、9 个公开 Block、声明式表单、共享配置控件（`widgets/`） | `plugin-host/`、`platform/`、`shared/`、`api/` |
| `platform/` | 宿主基础设施与共享数据层（`config/` 保存队列、`i18n/`、`websocket/`、`logs/`、`telemetry/`、`appearance/`、`games/`、`scripts/`、`tasks/`、`plugins/`、`update/` 及宿主内部共用 `ui/`） | `platform/`、`shared/`、`api/` |
| `shared/` | 纯通用工具、基础 UI（`shared/ui/` = 对外 `@auto-mas/ui`）、通用组件（`shared/components/`）、样式和静态资源 | 仅 `shared/` 和外部依赖 |
| `api/` | OpenAPI 自动生成的客户端 | 通过现有生成脚本维护 |

## 公开入口与边界

- 跨业务模块引用走 `public.ts` 或 `public/` 下的独立文件，组件与数据查询分开加载，避免导入查询时连带加载整个页面。
- `shared/ui/` 是对外公开的 `@auto-mas/ui`（插件也能用）；`platform/ui/` 仅限宿主内部共用，不对插件暴露。
- `internal/` 目录禁止被其父目录之外的文件导入。被多处共用的配置控件放在 `plugin-host/widgets/` 或 `shared/components/`。
- 跨进程边界：`modules/` 仅可从 `electron/` 导入跨进程协议定义（类型或纯常量），真实 IPC 调用走 `platform/` 或 `window.electronAPI`。
- 插件契约集中在 `plugin-host/`，内部类型从 `plugin-host/contract.ts` 导入；`.github/ci-checks.toml` 只在 `frontend/src/plugin-host/**` 变动时触发后端全量测试。

## 统一拼装模型（组件池 + 蓝图）

- 宿主与插件的组件平等注册到 `PanelRegistry`（`plugin-host/composition/registry.ts`）；`composition/hostBlocks.ts` 导出预置 9 个公开 Block 的 `defaultHostRegistry`，插件可按 `<plugin_name>:<name>` 注册自己的区块或字段级控件。
- 页面蓝图（`BlueprintNode[]`）是纯数据指令，只描述“摆什么、什么顺序、绑哪组/哪字段、静态 `showWhen` 与 `span`”，禁止在蓝图中写逻辑；`usePluginUiRuntime.ts` 为每次挂载创建 `defaultHostRegistry.extend()` 子注册表，校验 `components` 键名带 `<plugin_name>:` 前缀并加载对应 `.js` 资源，`PluginUiMount.vue` 向页面提供 `PANEL_CONTEXT_KEY` / `PANEL_REGISTRY_KEY`，支持挂载 `entry` 页面或纯 `blueprint` 页面（经 `BlueprintRenderer.vue` 与 `DeclarativeField.vue` 统一按名调度）。
- 不确定某项改动属于宿主仓还是插件仓时，直接查 [插件前端架构 §3.0](../docs/plugin/frontend-architecture.md#30-改哪边先查这张表)。

## 检查

在 `frontend/` 运行 `yarn typecheck`。它会先执行 `scripts/check-boundaries.mjs`，检查：

1. 顶层目录白名单（防 `views/`、`components/`、`host/` 回流）
2. 单向层依赖（`shared` < `platform` < `plugin-host` < `modules` < `app`）
3. 任何 `*/internal/*` 文件禁止被父目录之外导入
4. 跨业务模块只走 `public` 入口且无循环依赖
5. `@auto-mas/{ui,blocks,controls}` 运行时导出集合与 `PluginPanelContext` 字段集合均与 `docs/plugin/panel-sdk.d.ts` 1:1 一致

检查通过后再运行 Vue 类型检查。
