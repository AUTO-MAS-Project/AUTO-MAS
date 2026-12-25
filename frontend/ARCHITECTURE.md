# 前端代码放在哪里

从 `src/modules/<功能名>/` 找页面、组件、状态和数据处理。只有一个调用方时，先和调用方放在一起。没有内容的子目录无需创建。

| 目录 | 职责 | 可以使用 |
| --- | --- | --- |
| `app/` | 组装应用、注册路由、初始化、窗口布局与常驻订阅 | 各层，包括按需加载的页面 |
| `modules/` | 业务页面、各自的状态和操作 | 当前模块、其他模块公开入口、宿主、通用层、生成客户端 |
| `host/` | Electron 桥接、插件面板、配置、实时通信、全局资源及跨页面宿主接口 | 宿主、通用层、生成客户端 |
| `shared/` | 纯工具、基础 UI、样式和静态资源 | 通用层和外部依赖 |
| `api/` | OpenAPI 自动生成的客户端 | 通过现有生成脚本维护 |

## 公开入口

跨模块使用 `public.ts` 或 `public/` 下的独立文件。入口只公开实际需要的能力。组件与数据查询分开加载，避免导入查询时连带加载整个页面。

- 插件中心通过 `@/modules/scripts/public/users` 读取脚本账号。列表请求状态、滚动位置和页面刷新保留在脚本管理内部。
- 首页和任务面板通过 `@/modules/activity/public` 使用同一组活动数据。
- 页面使用 `useNavigateTo()` 取得当前应用的导航函数。路由实例由 `app/router/instance.ts` 创建，守卫由 `app/router/index.ts` 注册。启动流程只依赖已创建的实例。

新增跨模块调用前检查能否由应用层组合，避免模块互相导入。插件对外暴露的 UI、块组件和面板能力分别由 `shared/ui/`（`@auto-mas/ui`）、`host/blocks/`（`@auto-mas/blocks`）和 `host/installHostRuntime.ts` 维护；`host/ui/` 仅用于宿主内部共享组件，不对插件暴露。`modules/` 仅可从 `electron/` 导入跨进程协议定义（类型或纯常量），真实 IPC 调用走 `host/` 或 `window.electronAPI`。

## 检查

在 `frontend/` 运行 `yarn typecheck`。它会先执行 `scripts/check-boundaries.mjs` 检查 Vue 脚本和 TypeScript 源码中的本地导入、再导出、字面量动态导入、未知顶层目录，以及 `@auto-mas/{ui,blocks,controls}` 运行时导出与 `docs/plugin/panel-sdk.d.ts` 的一致性，再运行 Vue 类型检查。测试文件允许组合多个模块。运行时拼接的路径、样式引用和真实桌面行为需要另行验证。
