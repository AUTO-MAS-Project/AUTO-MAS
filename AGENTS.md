# AI 助手入口

开发、贡献、分支、提交、版本记录与 Issue/PR 规范见[开发文档站](https://doc.auto-mas.top/developer/)，附属技能见 [.agents/skills](.agents/skills)；冲突时以文档站和技能为准。

## 基本约束

- 从最新 `origin/dev` 拉分支；未明确要求不提交、不推送、不创建 Issue/PR；禁止 force push，用户要求也拒绝并提示只能手动操作。
- 使用 worktree 时先读 [mas-worktree](.agents/skills/mas-worktree/SKILL.md)。
- 本地开发端默认 `36164`，生产端 `36163` 禁止触碰；验证走 `scripts/verify.py`、单测或隔离 `yarn e2e`，不要后台拉起常驻开发后端。
- 应用不读 `.env`：源码 Electron 与独立后端默认开发环境，验证生产行为需显式设置 `AUTO_MAS_ENV=production`。
- 提交或发 PR 前运行 `uv run --no-sync python scripts/verify.py`（纯文档/测试/CI 改动可加 `--skip-changelog`）。
- 后端 schema 变更用生成器更新前端 API，不手改 OpenAPI 生成文件。
- 用户可见改动在 `changelog.d/` 放一个碎片，规则见 [changelog.d/README.md](changelog.d/README.md)；不要修改 `CHANGELOG.md`、`res/version.json` 或版本号。
- 第三方仓库 Action 固定完整提交 SHA，容器引用固定镜像 digest。

## 分支

- `main`：禁止 push / force push，禁止以其为 base 建 PR；仅维护者从 `dev` 合入发布。
- `dev`：社区 PR 合并目标；外部贡献从 fork 向上游 `dev` 提 PR。
- `release/{version}`：只接受来自 `dev` 的 cherry-pick PR，只带碎片。
- 发版 PR 由「准备发版」工作流创建，是唯一允许改 `CHANGELOG.md`、`res/version.json` 与版本号的 PR。

## 按场景加载技能

- [mas-worktree](.agents/skills/mas-worktree/SKILL.md)：工作树环境检查与解释器复用
- [mas-host-config-api](.agents/skills/mas-host-config-api/SKILL.md)：宿主配置、迁移、HTTP、WebSocket、MCP
- [mas-host-frontend](.agents/skills/mas-host-frontend/SKILL.md)：宿主前端、面板桥与匿名遥测
- [mas-script-adapter](.agents/skills/mas-script-adapter/SKILL.md)：专项插件与配置恢复
- [mas-task-dispatch](.agents/skills/mas-task-dispatch/SKILL.md)：运行树、队列与派发
- [mas-community](.agents/skills/mas-community/SKILL.md)：社区签到、便笺与通知
- [mas-verify-and-ci](.agents/skills/mas-verify-and-ci/SKILL.md)：选测、CI 复现与 E2E
