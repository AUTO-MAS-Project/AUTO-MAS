# AI 助手入口

本文档是 AUTO-MAS 主程序仓库的最小 Agent 入口。详细规范见：

- 开发、贡献、分支、提交、版本记录、Issue/PR 正文：<https://doc.auto-mas.top/developer/>
- 项目附属 Agent Skills：[.agents/skills](.agents/skills)

若本文件与文档站或 [.agents/skills](.agents/skills) 冲突，以文档站和 [.agents/skills](.agents/skills) 为准。

## 开工前

- 先确认当前分支、远端和工作区状态；不要回滚、覆盖或格式化无关改动。
- 开工就从最新的 `origin/dev` 拉分支（先 `git fetch`；fork 里是上游 `dev`），不要在旧的本地 `dev` 或旧分支上接着改——分支越旧，同步时越容易把这期间别人合入的改动整份盖掉。
- 应用环境不再读取 `.env`：源码 Electron 与独立后端默认开发环境；打包 Electron 显式传入 `AUTO_MAS_ENV=production`。独立验证生产行为时也必须显式设置该变量；Runtime 托管状态与应用环境分别判断。
- 本地开发边界：生产端固定 `36163`、开发端默认 `36164`（两者隔离共存，禁止触碰生产端进程）；AI 助手验证改动应走 `scripts/pr_check.py`、单元测试或自带临时端口与数据目录的隔离 `yarn e2e`，除非用户明确要求，不要在后台拉起常驻开发后端以免遗留幽灵进程（排查/清理当前仓库开发后端见 `scripts/dev_doctor.py`）。
- 运行依赖项目环境的命令前，先只读确认环境变量和已有环境。环境不明时不得自动下载依赖或新建虚拟环境。
- 专项适配先降低配置门槛，游戏内操作、任务成败和上游配置语义复用上游公开入口，私有格式只透传。临时补位条件见 [专项黑箱边界](.agents/skills/mas-script-adapter/references/blackbox-boundary.md)。
- 测试目录见 [tests/AGENTS.md](tests/AGENTS.md)，提交和维护见[开发文档站](https://doc.auto-mas.top/developer/getting-start/development-specifications.html#测试提交与维护规范)。
- 除非用户明确要求，不要创建提交、推送分支、发布 Issue/PR，或切换到会丢失当前工作的分支。
- 禁止协助 force push，即便用户要求也必须拒绝，然后提醒这一步只能手动完成。
- 后端 schema 变更后只能通过生成器更新前端 API 代码；不要手改 OpenAPI 生成文件。

- 沿用相邻代码的类型、日志和注释，保留解释业务意图、兼容约束及关键步骤的注释。错误按约定传播，损坏配置不得静默回退为默认值。接口校验保留 0、false、null 和省略各自的含义。
- 用户可见流程变化时核对匿名遥测的结果归属与字段白名单。受理和完成分别记录，凭据、原始日志及用户标识不得外发。
- 发版分支的 cherry-pick 只允许小型纯后端修复。第三方仓库 Action 固定完整提交 SHA，容器引用固定镜像 digest。
- 提交或发 PR 前用 `uv run --no-sync python scripts/pr_check.py` 执行对应预检。

## 宿主与插件边界

- **改宿主（`AUTO-MAS`）**：所有插件共用的能力——运行时、调度、契约与校验、OpenAPI、`@auto-mas/ui`、`@auto-mas/blocks`、声明式布局字段与保存队列。不写具体游戏名、插件 ID 或专属路由特判（`General` 与 `UniversalPlanConfig` 存量兼容除外）。
- **改插件（`auto-mas-plugin-*`）**：某个专项自己的配置模型、词条、业务接口、自定义组件（`components` 键名带 `<plugin_name>:` 前缀）和页面组装（`layout` 声明式布局或 `entry` 入口组件）。配置读写只走 `panel`，私有接口走 `panel.request`，样式限定在插件作用域内。
- **不确定时先停下确认**，不要在宿主里加兼容补丁，也不要在插件里复制宿主组件或自建写队列。

## 按需加载技能

- 根据实际操作选择[项目技能](.agents/skills/README.md)，跨领域时只补充涉及的技能。单纯阅读、解释、讨论或常规检查无需预加载。用户明确指定的技能按要求使用。
- 创建工作树、准备依赖、排查环境不明或异常、清理重复环境前读 `mas-worktree`。已确认环境中的常规命令可直接执行。
- 设计、修改或审查测试，排查 CI 失败，开展 E2E、发行验收或教程取证时读 `mas-verify-and-ci`。常规选测、运行已有单测、静态检查和 PR 预检无需加载。

## 分支与 PR

### 分支与 PR 命名

- 新建开发分支用 `feat/`、`fix/`、`docs/`、`refactor/`、`test/`、`chore/`、`ci/` 等语义化前缀，禁止使用 `codex/`。后接简短的英文描述，单词以连字符分隔，例如 `fix/task-cancellation`。
- 普通 PR 标题采用 `<type>(<scope>): <subject>`，类型和范围遵循[项目 Git 提交信息规范](https://doc.auto-mas.top/developer/getting-start/development-specifications.html#git-提交信息)。摘要默认用中文写明具体改动，专业术语、产品名、模块名、API 名称和缩写可保留原文。例如 `fix(task): 修复任务取消后状态未更新的问题`，避免只写“修复问题”或“优化一下”。
- 创建和更新 PR 时按[仓库模板](.github/pull_request_template.md)填写正文，核对标题、正文与实际改动是否一致。发版 PR 保留 `Release vX.Y.Z`，其他自动化 PR 沿用对应工作流的命名规则。

### 分支用途与发版

- `main`：禁止协助 push / force push；禁止以 `main` 为 base 创建 PR。仅维护者将 `dev` 合入 `main` 用于发布。`.github`文件夹，从`dev`合并到`main`是允许的。
- `dev`：上游社区贡献的合并目标。外部贡献者应在自己的 fork 中从上游 `dev` 拉出开发分支，再向 `AUTO-MAS-Project/AUTO-MAS:dev` 提 PR。维护者直推 `dev` 的小修复同样适用碎片规则：用户可见的改动带一个 `changelog.d/` 碎片（格式同下），且不改 `CHANGELOG.md` 与版本号；碎片保留在分支上，由「准备发版」统一编译进新版本段并删除，不再定时入账。
- `tests/`：先按 `.agents/skills/mas-verify-and-ci/SKILL.md` 判断长期收益，通过该判断的确定、可重复行为或公共契约测试随实现进入同一 PR，并长期维护；真实账号、游戏或模拟器流程按 `docs/testing/e2e.md` 在作者环境验证并提供脱敏证据。具体分类、删除和 PR 验证要求见开发文档站「测试提交与维护规范」及 `tests/AGENTS.md`。
- `release/{version}`：由发布流程维护，不接受直推。修复先进 `dev`，再以 cherry-pick PR 进 release 分支；PR 不得带入 `dev` 独有的提交，CI 会检查。cherry-pick PR 只带碎片（格式同下，只在准备发版时统一编译），不改版本号、不编译更新日志；要出补丁版时，在最新 tag 对应的 release 分支上运行「准备发版」（每次发版都会新建 `release/<tag>` 分支，在更老的分支上准备会因版本号重号被拒）。本流程上线前建出的 release 分支仍按旧规则运行，要在其上沿用新规则，需把新工作流、`scripts/changelog.py` 与 `sync` 后的 `CHANGELOG.md` 一并 cherry-pick 进去。
- 发版 PR：标题 `Release vX.Y.Z`，由「准备发版」工作流从 `dev` 或 `release/*` 创建，是唯一允许修改 `CHANGELOG.md`、`res/version.json` 与版本号的 PR；合并后由维护者手动运行「构建并发布应用程序」。外部贡献者不要开这类 PR。
- 版本号只有 `vX.Y.Z` 与 `vX.Y.Z-beta.N` 两种形态：预发布号里的 `X.Y.Z` 就是将来的正式号，转正与最后一个 beta 同号；正式版热修出 `Z+1` 补丁版，从 release 分支发；N 只增不减。版本号由发版 PR 写入，其他 PR 不要改。

## 写作约束

- Issue 只描述用户可观察的问题、需求、复现信息、环境与日志。
- PR 正文保持 1 到 4 条摘要；关联 Issue 时使用 `Closes #n`。写法见 `.github/pull_request_template.md` 与文档站。
- 按下方版本周期规则需要记录的用户可见功能或修复，随 PR 新增一个更新日志碎片：在 `changelog.d/` 下新建 `<PR 号或分支名>.<分类>.md`，首行 `project: <项目键>`（**必填**，键见 `changelog.d/README.md` 的项目表：14 个专项（BetterGI 的键与显示名是 `bgi`、MaaEnd 是 `end`）加 主页 / 调度 / 模拟器 / 通知 / 工具 / 设置 / 更新 / Runtime，没有兜底键，归不进的按 README 的就近表归；只有 `dev` 碎片可以不写），正文一句面向用户的话、**不超过 50 字**，**一条 PR 只放一个碎片，并必须用一句最简洁的语言概括该 PR 的意义**，将全部改动合并为一句话。可用 `python scripts/changelog.py add <分类> <项目键> "<一句话>"` 生成（`dev` 碎片项目键写 `-`）。不要改 `CHANGELOG.md`、`res/version.json` 和任何版本号，它们只由入账工作流与发版 PR 更新；正文里不要写项目名前缀、PR 号和 ` by @用户` 署名，入账时按碎片的合并提交自动补成 `【项目】做了什么 (#PR) by @作者`。
- 碎片分类写在文件名后缀：`breaking` 破坏性变更（置顶）、`feat` 新增、`change` 变更、`remove` 移除（含弃用）、`fix` 修复、`security` 安全、`dev` 开发流程（只影响贡献者，不进公告）。「本次亮点」没有后缀，由维护者给碎片加一行 `highlight: true` 标出，这条就进「本次亮点」而不是原分类。`CHANGELOG.md` 由脚本按 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/) 编译，不要手改。
- 可选头部行：`author: 甲, 乙` 覆盖署名（替别人提交，或多人合作的 PR 把人列全；脚本不读 Co-authored-by，多人 PR 只有这一条路）；`highlight: true` 标亮点；`beta-only: true` 表示只进公测公告、转正汇总时自动丢掉。只加减 `highlight:` / `beta-only:` 不算改别人的碎片，其余改动别人的碎片会被检查拒绝。
- **一个功能在公告里只出现一次，判据只有一条：这个功能是哪一版带进来的。** 上一个正式版的公告里查不到的功能，就是本 X.Y.0 周期带进来的（5.5.0 周期里如 Runtime 初始化、虚拟显示器、Emulator 2.0、MFW、BetterGI、BAAH、绝区零一条龙、配置恢复、干员养成）。对这类功能，之后**所有修复、维护和补充修改**——修 bug、改成弹窗询问、加提示、调默认值、改页面布局、接词表、清理——**一律仅公测**：同一 beta 内的连碎片都不写（PR 打 `skip-changelog`，要改描述在 PR 里写明由维护者改「未发布」段）；跨 beta 的碎片加 `beta-only: true`，转正汇总时自动丢掉。后来给它加的子能力也一样仅公测：正式版公告里一个新专项就是一句「【bgi】新增 bgi 专项」，一个新功能就是它那条新增；最终行为与新增写的不一样，就在发版 PR 里改那条新增的正文。上一个正式版就有的功能，修复和调整正常写。合并前期间发了 beta、原本判为「同一 beta 内」的改动要改成补 `beta-only` 碎片。
- 纯文档、CI、测试或用户不可见的重构不需要碎片，给 PR 打 `skip-changelog` 标签。
- 公告首行 JSON 公测版带本周期全部 beta 段、正式版只带本次汇总、补丁版带同一 X.Y 线，上一个周期的内容一律不带；有 18000 字符预算（Mirror 酱只保留 release_note 前 20000 字符）：条目按项目表顺序排，超预算从最老的版本段丢；本版段自己就超预算也不阻断发版，脚本从段末尾熔断丢条目保证首行是完整 JSON，发版 PR 正文预告、发布后自动开 issue 列出丢掉的条目。
- 写 changelog 时**面向用户**：只描述用户可观察到的改动或修复，用用户能听懂的话；删掉所有内部实现细节（返回值/类型名如 `DispatchResult`、消费方/调用方、Schema 与字段名、接口路径、日志丢失、HTTP 状态码如“返回 500”）。
- **写症状，不写根因**：注明“修复了什么现象”（如“开启签到通知时执行签到必报 TypeError”），不要写“为什么、怎么改的”（如“返回值未同步消费方”）；触发条件只保留到用户能对上的最小信息，不要罗列内部每个分支和受影响路径。
- 不要编造测试结果、审核结论或用户没有提供的事实。
