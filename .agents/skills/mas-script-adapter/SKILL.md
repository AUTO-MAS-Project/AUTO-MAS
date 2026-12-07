---
name: mas-script-adapter
description: "Use when adding or maintaining a script adapter, SDK declaration, private API and panel, config recovery, desktop capability, or plan type. Don't use for the shared host bridge, queue dispatch, or community sign-in."
---

# 专项适配与计划声明

- 先说明减少了哪一步手工配置或编排操作，再核对上游公开入口和发行形态。遵循 [专项黑箱边界](references/blackbox-boundary.md)。
- 新专项走外置插件。复用 [适配器模板](../../../examples/script-adapter-template/) 和 [插件协议](../../../docs/plugin-development.md)，从 `auto_mas_core` 导入基类。内置专项只维护 General。
- `ScriptAdapterPlugin.decl` 的 `ScriptTypeDecl` 登记托管、账号、计划、执行器、恢复池和分身能力。包导出 `PLUGIN` 及与宿主匹配的 `PLUGIN_API_VERSION`，wheel 带上声明的 UI 与三语词表。
- UI 采用无 iframe 的 `panelApi: 2` 原生 Vue 整页挂载。唯一规范是 [插件前端架构](../../../docs/plugin/frontend-architecture.md)，与 [ui.md](../../../docs/plugin/ui.md) 冲突时以架构文为准。简单插件不写前端走宿主声明式；有定制交互的专项参照 `AUTO-MAS-MAA-Adapter` 的**页面结构**（不要抄它的旧 `bridge.ts` 签名，它也不是把某仓私有 API 做成标准的依据），移除后端 `ui_blocks`。前端按 `src/{env.d.ts, entries/, pages/, shared/, styles/, features/<domain>/}` 组织（`env.d.ts` 原样复制主仓 `docs/plugin/panel-sdk.d.ts` 是允许的，禁止再实现一份 `usePanel`；`shared/` 不要保留自建 `bridge.ts`）。组合 `@auto-mas/ui` 与 `@auto-mas/blocks`，专项自有部分允许，但不能自建外壳、写队列或自己请求配置。宿主已通过 `host` 键提供 `usePanel`。本波要删桥的仓在 `MIG-*-01` 中更新 `build.mjs`，并从 `@auto-mas/host` 导入 `usePanel`，统一写 `const panel = usePanel(props.panel)`。独立全屏页通过 `surface: "extra"` 与 `panel.openPage(pageId)` 挂载。禁止静态打包词表 JSON，统一经宿主 `vue-i18n` 读取三语词表（推荐文件名 `zh-CN` / `en-US` / `ja-JP`）。`examples/demo15` 与无桥 / 零构建仓本波不纳入搬家必验收，demo15 始终不当迁桥样本。
- 私有接口走 `@plugin_route` 或动态 `BasePlugin.api_router`，自有写端点校验权限、目标归属与锁。面板桥锁定时仍可转发请求。插件私有变更不运行宿主 OpenAPI 生成，动态类型化端点可出现在实时 schema。
- 新计划使用 `PlanEntry` 与 `ScriptTypeDecl.plan_type`，保持类名稳定。账号用带类型约束的 `ref(...)`，宿主通用编辑器自动发现。存量内置计划见 [计划兼容](references/plans.md)。
- 共享、账号独立、原生三类配置来源以专项契约为准，临时覆写按账号隔离。配置会话、执行与归档统一解析 owner，原生改写在成功、异常、取消、崩溃恢复时均须还原。
- 使用现有 [归档](references/config-archive.md)、[恢复](references/config-restore.md)、[日志采集](references/logbox-api.md) 和 [问题包](references/issue-report.md) 基座。进程与分身支持见 [桌面分身](references/desktop-session.md)。
- 新接入或迁移日志节点见 [LogFlow 接入与迁移](references/logflow-api.md)。
- 插件环境变更属于 [目标设计](../../../docs/plugin/environment-changes.md#发行验收)，开发态沿用现有装载。快速迭代时按实际 `auto-mas-core` SDK（含开发修订）验证并发行精确配套 wheel；保留受支持旧 SDK 的兼容线，核对发行制品摘要和可升级性。
- 迁移验收固定真实发行 wheel、宿主及旧档，检查账号、计划、队列引用、面板保存回读和消息转接；缺包时保留原数据与恢复入口。见 [恢复与业务就绪](../../../docs/plugin/environment-changes.md#恢复与业务就绪)。
- 插件实现和测试由 [仓库索引](references/adapter-repositories.md) 定位。变更跨仓 SDK、声明表单或面板协议时，按 [下游联调](../../../docs/plugin/testing-and-release.md) 核对零构建面板和构建产物，记录双方版本。
