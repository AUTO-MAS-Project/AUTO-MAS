---
name: mas-verify-and-ci
description: "Use when selecting verification, modifying or reviewing tests, reproducing CI or PR checks, running Playwright or real E2E, or capturing a user tutorial. Don't use for implementing the behavior under test or simply rerunning a selected test."
---

# 验证、CI 与教程取证

## 选择验证

- 先查旧测试与已有检查。公共契约、迁移、并发保存、配置损坏或取消收尾等高损失回归，优先保留稳定可重复的代表用例。纯文档、样式和静态检查能覆盖的改动使用现有工具。
- 从真实路由、配置类、组件或调度入口复现，断言可观察终态。外部依赖可用边界替身，保留被测领域逻辑，避免私有调用计数、伪造模型和源码文本断言。
- 测试改删先确认生产路径、失效原因和替代保障。保留失败证明，在 PR 说明覆盖变化。CI 红灯本身不足以删用例或降低断言。见 [测试目录](../../../tests/AGENTS.md) 与 [开发规范](https://doc.auto-mas.top/developer/getting-start/development-specifications.html#测试的修改、删除与治理)。

## 插件环境变更验收（目标设计）

- 使用可追溯的实际发行宿主、Runtime、安装程序与精确配套 wheel，记录平台、SDK、源码提交、制品摘要和结果；区分候选通过与正式发行验收。按支持范围验证首次及正常启动、在线批次、整包升级和同 SDK 热更。见 [发行验收](../../../docs/plugin/environment-changes.md#发行验收)。
- 分别验证在线备份后停稳并核验末次写入、启动接管先确认退出后备份；注入无解、查询未完成、候选失配、停机与备份失败。核对普通批次在读取配置前恢复同批数据、热更跳过失败提交、整包升级保留新版及撤包排除。见 [恢复与业务就绪](../../../docs/plugin/environment-changes.md#恢复与业务就绪)。

## CI 与本地预检

- `uv run --no-sync python scripts/pr_check.py --dry-run` 列本地命令，CI 实际步骤以 [工作流](../../../.github/workflows/) 与日志为准。核对 Electron CI 的 `yarn build:main`（本地为 `tsc --noEmit`）、前端单测、E2E harness 自检、插件 wheel 与三平台 mypy 检查。
- 宿主全量测试执行 `uv run --no-sync python -m pytest tests -q`。真实配套插件按[验收说明](../../../docs/plugin/testing-and-release.md)另行准备同一批 wheel，显式运行 `tests/plugin_acceptance`、联合词表审计和插件 E2E。
- 插件校验失败只约束插件本身，不阻断宿主启动；边界规则见[校验边界](../../../docs/plugin/testing-and-release.md#校验边界)。
- 更新日志遵循 [根入口](../../../AGENTS.md#写作约束) 与 [碎片规则](../../../changelog.d/README.md)。当前周期的新功能在同一 beta 内修订用 `skip-changelog`，跨 beta 用 `beta-only: true`。纯文档、测试等按对应跳过规则处理。

## E2E 与教程

- 从 `frontend/` 运行 `yarn e2e:check` 检查 harness。CI 验证隔离、历史配置种子和启动参数，本机按影响运行 `yarn e2e --grep '<tag>'` 或 `yarn e2e:real --grep '<tag>'`。见 [E2E 文档](../../../docs/testing/e2e.md)。
- `frontend/e2e/run.mjs` 准备与清理隔离数据根，`frontend/playwright.config.ts` 启停服务。`--in-place` 直接使用指定数据根，可能写入 config、data、history、debug。批量入口按白名单逐个运行启用账号，同一专项可能出现多次。
- 教程复用隔离 Playwright 和目标版本渲染界面。固定语言、时区、主题、窗口，以可见状态断言完成。细节见 [教程截图](references/tutorial-capture.md)。
- 证据记录版本、命令、前置条件和脱敏结果。真实运行仅证明所选账号、设备与流程。
