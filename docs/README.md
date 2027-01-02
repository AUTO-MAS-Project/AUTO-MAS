# 主仓开发文档索引

本页按任务索引 `docs/` 及其周边权威文档。新增或修订文档不限数量，守住以下 4 条即可：

- **一件事一个家**：现有文档装不下才新建，并挂进本页索引；别处只放链接，不抄全文。
- **不手抄真源**：检查清单、参数表、默认值、字段定义只指向 `.github/ci-checks.toml` 或定义源码。
- **写边界和命令**：少写内部调用步骤，能靠类型、测试、lint 或目录名拦住的别堆成文字。
- **改代码顺手退文档**：机制退役或改名路径时，同一 PR 改掉或删掉旧段落，不留“曾经这样做”。

## 环境、启动与日常工具

- [CONTRIBUTING.md](../CONTRIBUTING.md)：首次准备、拉新 `dev` 两步同步、启动选型、启动报错速查、提 PR 预检（单页跑通）。
- [developer-backend.md](developer-backend.md)：借用安装版 Python 环境、精简 worktree 联调与专用测试包。
- [macos.md](macos.md)：Apple Silicon macOS 源码运行与过渡示例。
- [scripts/README.md](../scripts/README.md)：`ci_checks.py`、本地打包与 Runtime 联调。

## 前端与测试

- [frontend/README.md](../frontend/README.md)：前端目录结构、`vp` 常用命令与三种调试模式。
- [frontend/ARCHITECTURE.md](../frontend/ARCHITECTURE.md)：前端五层架构、公开入口与依赖边界检查。
- [frontend/TESTING.md](../frontend/TESTING.md)：前端单测准入清单与 6 条禁止项。
- [frontend/AUDITING.md](../frontend/AUDITING.md)：Knip 与 jscpd 本地治理扫描。
- [testing/e2e.md](testing/e2e.md)：浏览器隔离 E2E、`@real` 真机流程与合并后配套插件验收。
- [testing/rdp-recovery.md](testing/rdp-recovery.md)：RDP 解锁与恢复测试。
- [tests/AGENTS.md](../tests/AGENTS.md)：后端 pytest 目录归属与隔离夹具。

## 架构与运行机制

- [task-scheduler.md](task-scheduler.md)：任务调度架构概览。
- [websocket-architecture.md](websocket-architecture.md)：WebSocket 子系统与统一信封契约。
- [runtime-operation-handoff.md](runtime-operation-handoff.md)：跨进程操作记录、原生锁与升级交接契约。
- [managed-update-prefetch.md](managed-update-prefetch.md)：托管更新预下载机制。
- [desktop-session.md](desktop-session.md)：桌面分身验收说明。
- [remote-web.md](remote-web.md)：远程网页管理入口。
- [appearance-package.md](appearance-package.md)：外观包 V2 规范。

## 插件与 SDK

- [plugin-development.md](plugin-development.md)：插件开发、联调与维护总入口（含工具箱插件、执行会话与历史录制）。
- [plugin/backend.md](plugin/backend.md)：插件后端与 SDK 契约。
- [plugin/frontend-architecture.md](plugin/frontend-architecture.md)：插件前端架构（唯一规范，`panelApi: 2`）。
- [plugin/ui.md](plugin/ui.md)：插件界面与原生前端挂载契约。
- [plugin/component-contracts.md](plugin/component-contracts.md)：`@auto-mas/ui` / `@auto-mas/blocks` 公开组件契约。
- [plugin/host-maintenance.md](plugin/host-maintenance.md)：宿主插件生命周期与维护指南。
- [plugin/environment-changes.md](plugin/environment-changes.md)：插件环境变更、启动与恢复。
- [plugin/service-contracts.md](plugin/service-contracts.md)：跨插件服务类型契约与 `api.pyi` 生成校验。
- [plugin/solver-input.md](plugin/solver-input.md)：启动与运行期联合求解输入（`solverInput`）构造与诊断。
- [plugin/sdk-version-ci.md](plugin/sdk-version-ci.md)：SDK 开发修订与发行 CI。
- [plugin/testing-and-release.md](plugin/testing-and-release.md)：插件本地联调、双下游基线验收与发布。
- [plugin/acceptance/README.md](plugin/acceptance/README.md)：发行件验收与支持表。
- [maafw-plugin-migration.md](maafw-plugin-migration.md)：MFW、M9A、MSS 插件化说明。
