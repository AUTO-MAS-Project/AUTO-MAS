---
name: mas-script-specialized-adapter
description: >-
  Develop, migrate, review, or maintain AUTO-MAS specialized script adapters
  (default: external plugins via auto_mas_core, ScriptAdapterPlugin,
  ScriptTypeDecl, 3-layer UI blocks, @plugin_route; legacy built-in maintenance
  for General and OkNte). Covers black-box boundaries, upstream
  architecture, config restoration, desktop session, and process ownership.
---

# 专项适配

聚焦**黑箱边界、上游架构定线、外置插件声明与三层积木界面**，以及 2 个存量内置专项维护。完整协议见 `docs/plugin-development.md`（及 `docs/plugin/*.md`），最小可复制模板见 `examples/script-adapter-template/`；字段名与签名直接读源码确认。

## 两条硬红线

1. **先降配置门槛**：先消除安装、路径选择、首配和编排的手工步骤，不做运行时不消费的冗余面板。
2. **守住黑箱边界**（详见 [blackbox-boundary.md](references/blackbox-boundary.md)，同时适用于主仓与独立插件仓）：
   - 游戏内操作、任务成败、脚本配置语义优先复用上游入口；上游私有格式只透传，不反推上游内部状态。
   - 运行期写原生配置必须在任务结束时完整还原（成功/失败/取消/崩溃全路径），不能还原即越界。

## 默认路径：外置插件化专项

MAA、SRC、Whimbox、BetterGI、MaaFW、M9A、MSS、MaaEnd、ZzzOd、BAAH、Okww、HSR 均在独立插件仓维护；宿主 `CLASS_BOOK` 仅剩 `General`、`OkNte`（仅维护，**禁止**再往主仓新增 `app/task/*`、`CLASS_BOOK` 条目或静态 `frontend/src/views/*/entry.ts`）。

- **包元数据与入口**：`pyproject.toml` 的 `keywords` 含 `auto-mas-plugin` 与唯一 `auto-mas-id:<id>`（共用库用 `auto-mas-library`），打包纳入 `i18n/*.json` 与 `ui/*`；包顶层 `__init__.py` 导出 `PLUGIN`（继承 `ScriptAdapterPlugin`）与 `PLUGIN_API_VERSION = "6"`。
- **单点声明与 SDK 边界**：配置基类（`ScriptEntry`、`UserEntry`、`PlanEntry`、`PluginConfig`）、配置原语（`ConfigGroup`、`ConfigTableColumn`、`ref` 来自 `auto_mas_core.host.config`）与执行基类（`UserExpander`、`ModeWorker` 等）一律经 `auto_mas_core` 导入；在 `ScriptAdapterPlugin.decl`（`ScriptTypeDecl`）注册托管/账号/可选计划/执行器、`restore_pools` 与桌面分身回调。
- **私有 HTTP 与安全**：动态下拉与面板私有接口用 `@plugin_route`（网关 `/api/plugin/<id>/...`，`include_in_schema=False`）或动态 `BasePlugin.api_router`，**不运行主仓 `yarn openapi`**；面板桥接在锁定态仍允许转发 `GET`/`POST`，**插件自有写端点必须自行校验授权、目标归属与配置锁**。
- **三层积木界面（严格递进 L1 → L2 → L3）**：
  1. **L1 `HostBlock(name)`**：复用宿主业务块（`game_binding`、`config_restore`、`native_session`、`webhooks`），零前端代码。
  2. **L2 `DeclarativeBlock(groups)`**：在 `ScriptEntry`/`UserEntry`/`PlanEntry` 上用 `ui()`/`select()`/`UiVisibility` 与 `ConfigTableColumn` 组合声明式控件，零前端代码（不可与向导步骤混用）。
  3. **L3 `PluginBlock(page_id, fallback_groups=...)`**：仅用于声明式表达不了的局部高交互卡片，随 wheel 交付前端产物并通过 `MountedFrontend` 挂载；**可编辑配置块必须提供 `fallback_groups`**，文案走包内 `i18n/{zh-CN,en-US,ja-JP}.json`。默认零构建原生静态（参考 `plugins/src_adapter`），确有复杂交互才用 Vite 构建（参考 `plugins/zzzod_adapter`）；面板 SDK 与宿主桥接细节见 `../mas-frontend-standards/references/plugin-panels.md`。

## 按需查阅的参考

- 代码约定与架构分类：[adapter-code-norms.md](references/adapter-code-norms.md) · [guide.md](references/guide.md) · [script-frontend-architectures.md](references/script-frontend-architectures.md)
- 子能力：[logbox-api.md](references/logbox-api.md) · [ocr-tools.md](references/ocr-tools.md) · [config-archive.md](references/config-archive.md) · [config-restore.md](references/config-restore.md) · [issue-report.md](references/issue-report.md) · [desktop-session.md](references/desktop-session.md)
- 业务参考案例：
  - 外置插件仓业务边界：`references/examples-{src,maaend,m9a,zzzod,bettergi,whimbox,baah,okww,hsr}.md`
  - 存量内置维护：`references/examples-oknte.md`
- 联动 Skill：调度/锁 `mas-task-scheduler`；计划表 `mas-plan-schedule`；配置 `mas-data-model`；前端/面板桥接 `mas-frontend-standards` + `mas-frontend-ui`。

## 验收

1. 跑 `tests/AGENTS.md` 对应的最小测试；涉及真机/游戏流程按 `mas-e2e` 说明前置条件与证据。
2. **下游联调防漂移**：改动主仓插件协议、三层积木、声明式表单或 `plugins/auto_mas_core/` 时，必须同步跑通本地 `plugins/src_adapter/tests/`（零构建面板基准）与 `plugins/zzzod_adapter/tests/test_ui.py`（Vite 产物 / CSP / wheel 基准）及主仓插件 UI 测试（命令见 `docs/plugin/testing-and-release.md`），并记录双方 commit SHA。

## 日志节点与报告

新接入见 [LogFlow 接入与迁移](references/logflow-api.md)，未迁移专项继续参考 [旧 LogBox](references/logbox-api.md)。
