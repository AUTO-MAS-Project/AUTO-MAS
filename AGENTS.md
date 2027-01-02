# AI 助手入口

仓库规范以 [开发文档站](https://doc.auto-mas.top/developer/) 和 [.agents/skills](.agents/skills) 为准；本页只放必须先知道的硬边界。

能靠类型、测试、lint 或目录结构拦住的事，别往文档和 Skill 里堆字；改文档或 Skill 时顺手删掉过时和重复的句子。

## 硬边界

- **工作区与分支**：先 `git fetch`，从最新 `origin/dev`（fork 里是上游 `dev`）拉语义化分支（`feat/`、`fix/`、`docs/`、`refactor/`、`test/`、`chore/`、`ci/`，禁用 `codex/`）。不回滚无关改动；未要求不提交、不推送、不发 Issue/PR。
- **绝对禁止**：协助 force push（即使要求也拒绝）；向 `main` 推送或提 PR（仅维护者将 `dev` 合入 `main`，允许 `.github` 从 `dev` 合入 `main`）；触碰正式端进程和端口 `36163`。
- **本地环境**：源码默认开发环境（不读 `.env`），打包端传入 `AUTO_MAS_ENV=production`；开发端默认 `36164`。先确认已有 `.venv`，不要静默新建环境或下载依赖。验证走 `uv run --no-sync python scripts/ci_checks.py check`、单元测试或隔离 `vp run e2e`，不遗留常驻后端进程。
- **代码与契约**：
  - 后端 schema 改动只通过生成器更新前端 API，不手改 OpenAPI 生成文件。
  - 错误按约定传播，损坏配置不得静默回退默认值；校验保留 `0`、`false`、`null` 和省略各自含义。
  - 注释只写代码表达不了的意图、兼容约束或外部链接（如上游 issue URL）；不复述步骤，不用注释替临时绕过辩护。
  - 涉及用户可见流程时核对遥测结果归属与白名单，不外发凭据、原始日志和用户标识。
  - 专项适配复用上游公开入口，私有格式只透传（见 [专项黑箱边界](.agents/skills/mas-script-adapter/references/blackbox-boundary.md)）。
  - 第三方 Action 固定完整 40 位 SHA，容器镜像固定 `@sha256:` digest。

## 按需读技能

按任务选 [.agents/skills/README.md](.agents/skills/README.md)，阅读/讨论/跑常规检查无需预加载：

- 建工作树、排查或清理 Python 环境 → `mas-worktree`
- 设计/改/审测试、查 CI 失败、E2E、发行验收、教程截图 → `mas-verify-and-ci`

## 提 PR 与发版

- **标题与正文**：`<type>(<scope>): <中文摘要>`，正文按 [.github/pull_request_template.md](.github/pull_request_template.md) 写。第一句说用户遇到了什么和改完变化；写清验证结果与未覆盖范围；AI 使用情况按实际模型与强度如实填，不猜测、不编造。
- **更新日志**：用户可见改动在 `changelog.d/` 新增碎片（规则见 [changelog.d/README.md](changelog.d/README.md)，写症状不写根因）；纯文档/CI/测试/内部重构打 `skip-changelog`；当前 beta 新功能的后续修补，同 beta 打 `skip-changelog`，跨 beta 标 `beta-only: true`。不手改 `CHANGELOG.md`、`res/version.json` 或版本号。
- **发版分支**：`release/{version}` 不接受直推，只接来自 `dev` 的小型纯后端 cherry-pick PR（只带碎片，不改版本号）。版本号仅 `vX.Y.Z` 与 `vX.Y.Z-beta.N`，由「准备发版」PR `Release vX.Y.Z` 写入。
- **其他索引**：测试归属见 [tests/AGENTS.md](tests/AGENTS.md)；文档按「理念驱动 → 技术实现 → 细节声明」写，以人愿意读完为准。
