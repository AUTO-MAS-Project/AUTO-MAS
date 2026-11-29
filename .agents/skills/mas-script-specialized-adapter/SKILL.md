---
name: mas-script-specialized-adapter
description: >-
  Evaluate AUTO-MAS specialized script adapter boundaries by upstream
  architecture, black-box rules, config restoration, desktop session, and
  process ownership, or maintain legacy built-in adapters (General, Okww, OkNte,
  HSR, BAAH). For external pluginized adapter packaging/SDK load
  mas-plugin-adapter; for plugin UI blocks/panels load mas-plugin-ui.
---

# 专项适配

聚焦**黑箱边界、上游架构分类、进程/配置还原/桌面分身归属**以及存量内置专项维护。新专项与已外迁专项的插件包、SDK 声明与私有 HTTP 见 `mas-plugin-adapter`；三层积木与插件前端面板见 `mas-plugin-ui`。字段名、文件位置和接口签名直接读源码确认。

## 两条硬红线

1. **先降配置门槛**：先消除安装、路径选择、首配和编排的手工步骤，不做运行时不消费的冗余面板。
2. **守住黑箱边界**（详见 [blackbox-boundary.md](references/blackbox-boundary.md)，同时适用于主仓与独立插件仓）：
   - 游戏内操作、任务成败、脚本配置语义优先复用上游入口；上游私有格式只透传，不反推上游内部状态。
   - 运行期写原生配置必须在任务结束时完整还原（成功/失败/取消/崩溃全路径），不能还原即越界。

## 架构归属（默认外置插件化）

- **外置插件专项（默认路径）**：MAA、SRC、Whimbox、BetterGI、MaaFW、M9A、MSS、MaaEnd、ZzzOd 均在独立插件仓维护，通过 `ScriptAdapterPlugin` + `ScriptTypeDecl` 注册，配置继承 `ScriptEntry`/`UserEntry`/`PlanEntry`，表格用 `ConfigTableColumn`，界面按 `HostBlock` → `DeclarativeBlock` → `PluginBlock` 三层组合。完整开发指引见 `docs/plugin-development.md` 与 `examples/script-adapter-template/`。
- **存量内置专项（仅维护）**：宿主 `CLASS_BOOK` 仅保留 `General`、`Okww`、`OkNte`、`HSR`、`BAAH`。新增专项**禁止**再往主仓添加 `app/task/*`、`CLASS_BOOK` 条目或静态 `frontend/src/views/*/entry.ts`。

## 按需查阅的参考

- 代码约定与架构分类：[adapter-code-norms.md](references/adapter-code-norms.md) · [guide.md](references/guide.md) · [script-frontend-architectures.md](references/script-frontend-architectures.md)
- 子能力：[logbox-api.md](references/logbox-api.md) · [ocr-tools.md](references/ocr-tools.md) · [config-archive.md](references/config-archive.md) · [config-restore.md](references/config-restore.md) · [issue-report.md](references/issue-report.md) · [desktop-session.md](references/desktop-session.md)
- 业务参考案例：
  - 外置插件仓业务边界：`references/examples-{src,maaend,m9a,zzzod,bettergi,whimbox}.md`
  - 存量内置维护：`references/examples-{okww,oknte,hsr,baah}.md`
- 联动 Skill：插件后端 `mas-plugin-adapter`；插件界面 `mas-plugin-ui`；调度/锁 `mas-task-scheduler`；配置 `mas-data-model`；宿主前端 `mas-frontend-standards` + `mas-frontend-ui`。

## 验收

1. 跑 `tests/AGENTS.md` 对应的最小测试；涉及真机/游戏流程按 `mas-e2e` 说明前置条件与证据。
2. **下游联调防漂移**：改动主仓插件协议、三层积木、声明式表单或 `plugins/auto_mas_core/` 时，必须同步跑通本地 `plugins/src_adapter/tests/`（原生静态面板基准）与 `plugins/zzzod_adapter/tests/test_ui.py`（Vite 产物 / CSP / wheel 基准）及主仓插件 UI 测试（命令见 `docs/plugin/testing-and-release.md`），并记录双方 commit SHA。
