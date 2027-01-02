# AUTO-MAS Skills

直接按任务选用以下技能，跨领域改动只加载涉及的场景。共同规则见 [仓库入口](../../AGENTS.md)。

| 场景 | Skill |
| --- | --- |
| 工作树环境检查、共享解释器、重复环境清理 | [mas-worktree](mas-worktree/SKILL.md) |
| 宿主配置、迁移、API、MCP、插件登记与批次恢复 | [mas-host-config-api](mas-host-config-api/SKILL.md) |
| 宿主前端、预检与更新交接、通用面板桥、匿名遥测 | [mas-host-frontend](mas-host-frontend/SKILL.md) |
| 专项插件、适配器面板、执行会话、计划声明、归档恢复 | [mas-script-adapter](mas-script-adapter/SKILL.md) |
| 任务树、队列触发、持锁、取消、分身派发与更新后恢复调度 | [mas-task-dispatch](mas-task-dispatch/SKILL.md) |
| SignFlow 首次迁移与旧签到配置兼容 | [mas-community](mas-community/SKILL.md) |
| 测试设计与维护、CI 排障、E2E、SDK 与发行验收、教程截图 | [mas-verify-and-ci](mas-verify-and-ci/SKILL.md) |

技能正文放在 `SKILL.md`，Codex 界面元数据放在 `agents/openai.yaml`。较深的项目契约按需放在 `references/`。未自动发现技能的客户端可直接读取对应入口。

维护技能时优先删掉过时或已被工具兜底的文字，不把单次复盘无节制堆进 `SKILL.md`；能用路径命名、类型、lint 或测试锁死的边界优先落进代码与 `.github/ci-checks.toml`（原则见 [agent-engineering.md](../../docs/agent-engineering.md)）。改完从主仓根目录运行 `uv run --no-sync python scripts/check_skills.py`。这是独立本地检查。社区业务 PR 无需修改技能目录。

## 触发回归示例

在仓库根目录分别新建会话，不点名技能，核对实际读取的 `SKILL.md`。以下假定环境已确认，且没有额外任务。技能出现在可用列表中不算读取正文。

| 请求 | 预期加载 |
|---|---|
| 解释工作树里这个函数如何调用现有 HTTP 接口 | 无 |
| 跑已有单测、lint、类型检查和常规 PR 预检 | 无 |
| 修复普通异步函数的空值处理，不改调度逻辑 | 无 |
| 新建工作树并复用已有 Python 环境 | `mas-worktree` |
| 给宿主新增持久化设置项和对应 Vue 控件 | `mas-host-config-api`、`mas-host-frontend` |
| 修复在未启动后端时把临时移出显示为正式卸载的问题 | `mas-host-frontend` |
| 修复旧插件拆卸后覆盖本批执行前备份的问题 | `mas-host-config-api` |
| 修复更新重启后开机队列重复运行的问题 | `mas-task-dispatch` |
| 验收 SDK 开发修订的配套预发布包 | `mas-verify-and-ci` |
| 只改专项插件的私有面板 | `mas-script-adapter` |
| 修复任务取消后运行树未收尾的问题 | `mas-task-dispatch` |
| 排查 SignFlow 首次迁移后丢失旧签到开关的问题 | `mas-community` |
| 排查 CI 中失败的测试并补回归用例 | `mas-verify-and-ci` |

本目录按 [AGPL-3.0](LICENSE) 分发。
