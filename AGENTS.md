# AI 助手入口

本文档是 AUTO-MAS 主程序仓库的最小 Agent 入口。详细规范见：

- 开发、贡献、分支、提交、版本记录、Issue/PR 正文：<https://doc.auto-mas.top/developer/>
- 项目附属 Agent Skills：[.agents/skills](.agents/skills)

若本文件与文档站或 [.agents/skills](.agents/skills) 冲突，以文档站和 [.agents/skills](.agents/skills) 为准。

## 开工前

- 先确认当前分支、远端和工作区状态；不要回滚、覆盖或格式化无关改动。
- 开工就从最新的 `origin/dev` 拉分支（先 `git fetch`；fork 里是上游 `dev`），不要在旧的本地 `dev` 或旧分支上接着改——分支越旧，同步时越容易把这期间别人合入的改动整份盖掉。
- 应用环境不再读取 `.env`：源码 Electron 与独立后端默认开发环境；打包 Electron 显式传入 `AUTO_MAS_ENV=production`。独立验证生产行为时也必须显式设置该变量；Runtime 托管状态与应用环境分别判断。
- 本地开发边界：生产端固定 `36163`、开发端默认 `36164`（两者隔离共存，禁止触碰生产端进程）；验证改动应走 `scripts/ci_checks.py check`、单元测试或自带临时端口与数据目录的隔离 `vp run e2e`，除非用户明确要求，不要在后台拉起常驻开发后端以免遗留幽灵进程。
- 运行依赖项目环境的命令前，先只读确认环境变量和已有环境。环境不明时不得自动下载依赖或新建虚拟环境。
- 专项适配先降低配置门槛，游戏内操作、任务成败和上游配置语义复用上游公开入口，私有格式只透传。临时补位条件见 [专项黑箱边界](.agents/skills/mas-script-adapter/references/blackbox-boundary.md)。
- 测试目录见 [tests/AGENTS.md](tests/AGENTS.md)，提交和维护见[开发文档站](https://doc.auto-mas.top/developer/getting-start/development-specifications.html#测试提交与维护规范)。
- 除非用户明确要求，不要创建提交、推送分支、发布 Issue/PR，或切换到会丢失当前工作的分支。
- 禁止协助 force push，即便用户要求也必须拒绝，然后提醒这一步只能手动完成。
- 后端 schema 变更后只能通过生成器更新前端 API 代码；不要手改 OpenAPI 生成文件。
- 沿用相邻代码的类型与日志。注释只保留代码表达不了的业务意图、兼容约束或外部依赖链接（如上游 issue URL）；不要写复述步骤或替临时绕过辩护的注释。错误按约定传播，损坏配置不得静默回退为默认值。接口校验保留 0、false、null 和省略各自的含义。
- 用户可见流程变化时核对匿名遥测的结果归属与字段白名单。受理和完成分别记录，凭据、原始日志及用户标识不得外发。
- 发版分支的 cherry-pick 只允许小型纯后端修复。第三方仓库 Action 固定完整提交 SHA，容器引用固定镜像 digest。

## 按需加载技能

- 根据实际操作选择[项目技能](.agents/skills/README.md)，跨领域时只补充涉及的技能。单纯阅读、解释、讨论或常规检查无需预加载。用户明确指定的技能按要求使用。
- 创建工作树、准备依赖、排查环境不明或异常、清理重复环境前读 `mas-worktree`。已确认环境中的常规命令可直接执行。
- 设计、修改或审查测试，排查 CI 失败，开展 E2E、发行验收或教程取证时读 `mas-verify-and-ci`。常规选测、运行已有单测、静态检查和 PR 预检无需加载。
- 遇到同类翻车优先补类型、静态检查、路径边界或测试，再考虑写文字规则；修订文档和 Skill 时先删后加，原则见 [agent-engineering.md](docs/agent-engineering.md)。

## 分支与 PR

### 分支与 PR 命名

- 新建开发分支用 `feat/`、`fix/`、`docs/`、`refactor/`、`test/`、`chore/`、`ci/` 等语义化前缀，禁止使用 `codex/`。后接简短的英文描述，单词以连字符分隔，例如 `fix/task-cancellation`。
- 普通 PR 标题采用 `<type>(<scope>): <subject>`，类型和范围遵循[项目 Git 提交信息规范](https://doc.auto-mas.top/developer/getting-start/development-specifications.html#git-提交信息)。摘要默认用中文写明具体改动，专业术语、产品名、模块名、API 名称和缩写可保留原文。例如 `fix(task): 修复任务取消后状态未更新的问题`，避免只写“修复问题”或“优化一下”。
- 创建和更新 PR 时按[仓库模板](.github/pull_request_template.md)填写正文，核对标题、正文与实际改动是否一致。发版 PR 保留 `Release vX.Y.Z`，其他自动化 PR 沿用对应工作流的命名规则。

### 分支用途与发版

- `main`：禁止协助 push / force push；禁止以 `main` 为 base 创建 PR。仅维护者将 `dev` 合入 `main` 用于发布。`.github`文件夹，从`dev`合并到`main`是允许的。
- `dev`：上游社区贡献的合并目标。外部贡献者应在自己的 fork 中从上游 `dev` 拉出开发分支，再向 `AUTO-MAS-Project/AUTO-MAS:dev` 提 PR。维护者直推 `dev` 的小修复同样适用碎片规则：用户可见的改动带一个 `changelog.d/` 碎片（格式同下），且不改 `CHANGELOG.md` 与版本号；碎片保留在分支上，由「准备发版」统一编译进新版本段并删除，不再定时入账。
- `tests/`：先按 `.agents/skills/mas-verify-and-ci/SKILL.md` 判断长期收益，通过该判断的确定、可重复行为或公共契约测试随实现进入同一 PR，并长期维护；真实账号、游戏或模拟器流程按 `docs/testing/e2e.md` 在作者环境验证并提供脱敏证据。具体分类、删除和 PR 验证要求见开发文档站「测试提交与维护规范」及 `tests/AGENTS.md`。
- `release/{version}`：由发布流程维护，不接受直推。修复先进 `dev`，再以 cherry-pick PR 进 release 分支；PR 不得带入 `dev` 独有的提交，CI 会检查。cherry-pick PR 只带碎片（格式同下，只在准备发版时统一编译），不改版本号、不编译更新日志；要出补丁版时，在最新 tag 对应的 release 分支上运行「准备发版」（每次发版都会新建 `release/<tag>` 分支，在更老的分支上准备会因版本号重号被拒）。本流程上线前建出的 release 分支仍按旧规则运行，要在其上沿用新规则，需一并 cherry-pick 新工作流、`scripts/` 下的 `changelog.py`、`core_version.py`、`version_tags.py` 和 `sync` 后的 `CHANGELOG.md`。
- 发版 PR：标题 `Release vX.Y.Z`，由「准备发版」从 `dev` 或 `release/*` 创建，合并后手动运行「构建并发布应用程序」。发行号以 `res/version.json` 的 `version` 为准。需要改号时重新运行「准备发版」。外部贡献者不要开这类 PR。
- 版本号只有 `vX.Y.Z` 与 `vX.Y.Z-beta.N` 两种形态：预发布号里的 `X.Y.Z` 就是将来的正式号，转正与最后一个 beta 同号；正式版热修出 `Z+1` 补丁版，从 release 分支发；N 只增不减。版本号由发版 PR 写入，其他 PR 不要改。

## 写作约束

**衡量一份文档是否有价值，首先看人类开发者是否愿意读完它。**

- 技术与规范文档（不含 PR 正文）按“理念驱动 → 技术实现 → 细节声明（反模式和特例）”组织，用平实的工程口吻直接陈述，少用口号、加粗标签堆砌和破折号。
- Issue 只描述用户可观察的问题、需求、复现信息、环境与日志。
- PR 正文按下方「写 PR」和[仓库模板](.github/pull_request_template.md)填写。
- 用户可见改动随 PR 新增一个 `changelog.d/` 碎片（格式、模块键、`beta-only` / `highlight` / `author` 规则及首行 JSON 预算统一见 [changelog.d/README.md](changelog.d/README.md)），普通 PR 不要手改 `CHANGELOG.md`、`res/version.json` 或任何版本号。
- **本周期新功能的后续修补仅公测**（同一 beta 内打 `skip-changelog`，跨 beta 标 `beta-only: true`）；纯文档、CI、测试或用户不可见的重构打 `skip-changelog`。
- 更新日志面向用户、**写症状不写根因**，去掉类型名、字段名、接口路径、状态码等实现细节。
- 不要编造测试结果、审核结论或用户没有提供的事实。

### 写 PR

- 第一句先说用户遇到了什么、改完有什么变化。不要用文件名、函数名或提交流程开头。小修复一两句话足够。重构或迁移再解释原因，不必硬凑原型或调用链。
- 只在有兼容限制、风险或审查重点时保留「需要注意的地方」。跨仓时附配套 PR、版本和顺序。解决 Issue 用 `Closes #n`，仅引用用 `Refs #n`。
- 先写验证结论和没测的范围。只改文档、CI 或测试时，写对应检查结果即可。其他改动按[验证记录](https://doc.auto-mas.top/developer/getting-start/development-specifications.html#pr-验证记录)补充必要证据，分清模拟和实测。命令、环境和版本可折叠，不必照抄 GitHub 已显示的提交和 CI。
- 使用 AI 时按实际任务填写。模型和强度相同可合并，换模型、换强度或独立审查另起一行。按模板区分「未显示」和「自动（未显示）」，不猜测。提交者须理解改动并核对结果。
