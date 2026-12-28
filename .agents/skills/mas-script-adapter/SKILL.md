---
name: mas-script-adapter
description: "Use for changes to script adapters, their SDK declarations, private APIs or panels, config recovery, execution session capabilities, or plan registration. Skip shared host mechanisms, queue dispatch, and community sign-in."
---

# 专项适配与计划声明

- 先说明减少了哪一步手工配置或编排操作，再核对上游公开入口和发行形态。遵循 [专项黑箱边界](references/blackbox-boundary.md)。
- 新专项走外置插件。复用 [适配器模板](../../../examples/script-adapter-template/) 和 [插件协议](../../../docs/plugin-development.md)，从 `auto_mas_core` 导入基类。内置专项只维护 General。
- `ScriptAdapterPlugin.decl` 的 `ScriptTypeDecl` 登记托管、账号、计划、执行器、恢复池和执行会话能力。包导出 `PLUGIN`，在发行依赖中声明兼容的 `auto-mas-core`，wheel 带上声明的 UI 与三语词表。
- UI 采用无 iframe 的 `panelApi: 2` 原生 Vue 整页挂载。唯一规范是 [插件前端架构](../../../docs/plugin/frontend-architecture.md)，与 [ui.md](../../../docs/plugin/ui.md) 冲突时以架构文为准。简单插件不写前端走宿主声明式；有定制交互的专项参照 [MAA](https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-maa) 的页面结构，移除后端 `ui_blocks`。前端按 `src/{env.d.ts, entries/, pages/, shared/, styles/, features/<domain>/}` 组织（`env.d.ts` 原样复制主仓 `docs/plugin/panel-sdk.d.ts`，禁止再实现一份 `usePanel`；`shared/` 不保留自建 `bridge.ts`）。组合 `@auto-mas/ui` 与 `@auto-mas/blocks`，专项自有部分允许，但不能自建外壳、写队列或自己请求配置。带 `frontend/` 构建链的插件在 `build.mjs` 中映射 `@auto-mas/host` 并统一写 `const panel = usePanel(props.panel)`；零构建插件可直接调用宿主注入的 `props.panel.saveConfig`。独立全屏页通过 `surface: "extra"` 与 `panel.openPage(pageId)` 挂载。禁止静态打包词表 JSON，统一经宿主 `vue-i18n` 读取三语词表（推荐文件名 `zh-CN` / `en-US` / `ja-JP`）。
- 私有接口走 `@plugin_route` 或动态 `BasePlugin.api_router`，自有写端点校验权限、目标归属与锁。面板桥锁定时仍可转发请求。插件私有变更不运行宿主 OpenAPI 生成，动态类型化端点可出现在实时 schema。
- 新计划使用 `PlanEntry` 与 `ScriptTypeDecl.plan_type`，保持类名稳定。账号用带类型约束的 `ref(...)`，宿主通用编辑器自动发现。存量内置计划见 [计划兼容](references/plans.md)。
- 共享、账号独立、原生三类配置来源以专项契约为准，临时覆写按账号隔离。配置会话、执行与归档统一解析 owner，原生改写在成功、异常、取消、崩溃恢复时均须还原。
- 使用现有 [归档](references/config-archive.md)、[恢复](references/config-restore.md)、[日志采集](references/logbox-api.md) 和 [问题包](references/issue-report.md) 基座。进程与分身支持见 [执行会话](references/desktop-session.md)。
- 新接入或迁移日志节点见 [LogFlow 接入与迁移](references/logflow-api.md)。
- 本地源码沿用开发重载。验证 wheel 前移开同 ID 的本地源码，按 [SDK 标签](../../../docs/plugin/sdk-version-ci.md#用-sdk-标签定位验收宿主) 固定验收宿主。快速迭代期按每个实际开发修订和发行 SDK 分别发包，核对 wheel 的 `Requires-Dist` 精确锁定 `auto-mas-core==<目标版本>`。旧 SDK 仍受支持时为新目标提升插件主版本，先补发可升级的替代包再撤回旧包。见[验收时点](../mas-verify-and-ci/SKILL.md#sdk-契约与配套包验收)。
- 区分[在线重载、正式卸载与进程退出](../mas-host-config-api/SKILL.md#插件登记变更与恢复)。在 `teardown_blockers()` 中只读取并报告占用，`on_teardown()` 释放退出资源。临时移出不会调用卸载钩子。只有挂载了原实例才会执行 `on_unload()`，不要依赖它处理每次退出。
- 迁移验收固定真实发行 wheel、宿主及旧档，检查账号、计划、队列引用、面板保存回读和消息转接；缺包时保留原数据与恢复入口。见 [恢复与业务就绪](../../../docs/plugin/environment-changes.md#恢复与业务就绪)。
- 插件实现和测试由 [仓库索引](references/adapter-repositories.md) 定位。变更跨仓 SDK、声明表单或面板协议时，按 [下游联调](../../../docs/plugin/testing-and-release.md) 核对零构建面板和构建产物，记录双方版本。

## 账号历史

- 专项手写 `HistoryWrite`，在账号执行范围内逐条 `await History.record(record)`。查看 `HistorySaveError.record_saved`，记录已入库时禁止重发。分身按运行节点租约代写，忽略本地路径。旧 `TaskHistorySession` 只兼容保存。
- 截图按尝试关联到各自的日志记录。脚本进程已经启动且确认最终失败时才可在停止进程前请求 `wants` 中的可选录制服务。由专项决定附件归属，隔离服务异常并传播任务取消。LogFlow 只处理日志。参见 [专项迁移](../../../docs/plugin-development.md#专项历史与可选录制)。
