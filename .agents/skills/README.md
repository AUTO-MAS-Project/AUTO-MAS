# AUTO-MAS Skills

直接按任务选用以下技能，跨领域改动只加载涉及的场景。共同规则见 [仓库入口](../../AGENTS.md)。

| 场景 | Skill |
| --- | --- |
| 工作树环境检查、共享解释器、重复环境清理 | [mas-worktree](mas-worktree/SKILL.md) |
| 宿主配置、迁移、API、MCP | [mas-host-config-api](mas-host-config-api/SKILL.md) |
| 宿主前端、通用面板桥、匿名遥测 | [mas-host-frontend](mas-host-frontend/SKILL.md) |
| 专项插件、适配器面板、计划声明、归档恢复 | [mas-script-adapter](mas-script-adapter/SKILL.md) |
| 任务树、队列触发、持锁、取消与分身派发 | [mas-task-dispatch](mas-task-dispatch/SKILL.md) |
| 社区签到、便笺、凭据与通知 | [mas-community](mas-community/SKILL.md) |
| 选测、CI 复现、E2E、教程截图 | [mas-verify-and-ci](mas-verify-and-ci/SKILL.md) |

技能正文放在 `SKILL.md`，Codex 界面元数据放在 `agents/openai.yaml`。较深的项目契约按需放在 `references/`。未自动发现技能的客户端可直接读取对应入口。

维护技能时从主仓根目录运行 `uv run --no-sync python scripts/check_skills.py`。这是独立本地检查。社区业务 PR 无需修改技能目录。

本目录按 [AGPL-3.0](LICENSE) 分发。
