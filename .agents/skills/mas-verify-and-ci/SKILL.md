---
name: mas-verify-and-ci
description: "Use for test design, test changes or review, CI failure diagnosis, SDK versioning and wheel acceptance, Playwright or real E2E workflows, release acceptance, or tutorial capture. Skip routine verification, running selected unit tests, lint, type checks, and normal PR preflight."
---

# 验证、CI 与教程取证

## 选择验证

- 前端（含 Electron）按[前端测试指南](../../../frontend/TESTING.md)的“入库三问”决定去留：同时满足“守高损失故障、静态检查/E2E 挡不住、走真实边界不靠假 mock”的测试随实现入库；单次跑通测试与 `views/` 临时 `.vue` 验收只在 PR 正文贴命令和结果，提交前删除。多步用户交互优先写 Playwright E2E。
- 后端先查旧测试与已有检查。公共契约、迁移、并发保存、配置损坏或取消收尾等高损失回归，优先保留稳定可重复的代表用例。纯文档、样式和静态检查能覆盖的改动使用现有工具。
- 从真实路由、配置类、组件或调度入口复现，断言可观察终态。外部依赖可用边界替身，保留被测领域逻辑，避免私有调用计数、伪造模型和源码文本断言。
- 测试改删合并须对照覆盖清单或前端准入/淘汰条款写明依据与覆盖变化。保留失败证明，CI 红灯本身不足以删用例或降低断言。见 [测试目录](../../../tests/AGENTS.md) 与 [开发规范](https://doc.auto-mas.top/developer/getting-start/development-specifications.html#测试的修改、删除与治理)。

## SDK 契约与配套包验收

- 变更 SDK 导出、宿主服务、生命周期、配置语义或专项归属时，核对插件实际依赖的契约。普通开发沿用当前 SDK。改变契约的普通 `dev` PR 按 [SDK 开发修订与发行 CI](../../../docs/plugin/sdk-version-ci.md) 标记 `sdk-change`，合并后由机器人按下一版 beta 自动分配 `.devN`。仅在需要其他可达目标前缀时才修改 `plugins/auto_mas_core/pyproject.toml` 的版本。纯文档、发行 PR 和 `release/*` 不使用该标签。
- **合入前**验证宿主契约和安装升级流程，可用测试 wheel 联调。**合入后**按 CI 实际写入的最终 `.devN` 和 `sdk/v<SDK 版本>` 指向的提交验收，发布配套预发布包，再从发行源下载同一份 wheel，核对 SHA-256、`Requires-Dist` 和从已装版本升级的结果。
- **准备发版时**按同步后的发行 SDK 复验真实配套包、预置插件、迁移插件和旧配置。按平台记录主程序、SDK、源码提交、Runtime、安装程序、制品摘要及结果。开发修订与发行结果分开记录，缺实际包时保留待验收项。

## 插件环境变更验收

- 按[总时序图](https://github.com/AUTO-MAS-Project/AUTO-MAS/issues/2435)分别检查首次启动、已有安装、整包升级、同 SDK 热更和在线批次。区分预置或补装清单获取失败、撤包查询未完成与依赖无解。核对跨版本补装区间、停用包下限、临时移出后重启及市场手动补装。
- 对照单项和批量操作，检查旧实例的钩子顺序、共享下游去重、重载语境和启用意图。启动接管先确认退出再备份。在线批次须先备份再拆卸，停机后独立核验执行前备份与执行后清单。注入拆卸后换入前中断、末次写入不符、撤包及配置迁移失败，确认不会重放钩子或覆盖备份。
- 核验普通批次在读取配置前恢复同批数据，热更恢复源码并跳过失败提交，整包升级保留新版和 SDK。区分业务就绪、提交和放行。模拟放行回执丢失，核对未回退已提交环境、未重复派发任务。

## CI 与本地预检

- `uv run --no-sync python scripts/pr_check.py --dry-run` 列本地命令，CI 实际步骤以 [工作流](../../../.github/workflows/) 与日志为准。核对 Electron CI 的 `yarn build:main`（本地为 `tsc --noEmit`）、前端单测、E2E harness 自检、插件 wheel 与三平台 mypy 检查。
- 宿主全量测试执行 `uv run --no-sync python -m pytest tests -q`。真实配套插件按[验收说明](../../../docs/plugin/testing-and-release.md)另行准备同一批 wheel，显式运行 `tests/plugin_acceptance`、联合词表审计和插件 E2E。
- 第三方仓库 Action 固定完整 40 位提交 SHA，`docker://` 与容器镜像固定 `@sha256:` digest，本地相对引用无需外部 pin。
- 更新日志遵循 [根入口](../../../AGENTS.md#写作约束) 与 [碎片规则](../../../changelog.d/README.md)。当前周期的新功能在同一 beta 内修订用 `skip-changelog`，跨 beta 用 `beta-only: true`。纯文档、测试等按对应跳过规则处理。

## E2E 与教程

- 从 `frontend/` 运行 `yarn e2e:check` 检查 harness。CI 验证隔离、历史配置种子和启动参数，本机按影响运行 `yarn e2e --grep '<tag>'` 或 `yarn e2e:real --grep '<tag>'`。见 [E2E 文档](../../../docs/testing/e2e.md)。
- `frontend/e2e/run.mjs` 准备与清理隔离数据根，`frontend/playwright.config.ts` 启停服务。`--in-place` 直接使用指定数据根，可能写入 config、data、history、debug。批量入口按白名单逐个运行启用账号，同一专项可能出现多次。
- 教程复用隔离 Playwright 和目标版本渲染界面。固定语言、时区、主题、窗口，以可见状态断言完成。细节见 [教程截图](references/tutorial-capture.md)。
- 证据记录版本、命令、前置条件和脱敏结果。真实运行仅证明所选账号、设备与流程。
