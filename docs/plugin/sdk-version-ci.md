# SDK 开发修订与发行 CI

主程序开发期间保留最近发行的主程序版本。SDK 契约变更可使用下一目标版本的 `.devN`；发行时 SDK 必须等于主程序版本的 PEP 440 表示，例如 `v5.10.0-beta.2` 对应 `5.10.0b2`。

## 提交 SDK 变更

在合入 `dev` 的普通 PR 上添加 `sdk-change` 标签，并在 Core `pyproject.toml` 的 `[project].version` 声明目标开发版本，例如 `5.10.0b2.dev1`。PR 中的完整 SDK 版本必须大于或等于当前 `dev` 的 SDK 版本；通过检查后，合并分配取目标前缀，不改写开发者分支。

- 当前 `dev` 与目标前缀不同：采用 PR 前缀，从 `.dev1` 开始。
- 前缀相同：在 `dev` 当前修订上加一。
- 没有 `sdk-change`：不推进 SDK；若 PR 明确修改了版本值，必需的“格式检查”会要求补标签。
- `sdk-change` 与发行 PR 的 `release` 不同时使用，也不用于 `release/*` 分支。

例如当前 `dev` 为 `5.10.0b2.dev8`，PR 声明相同版本时，合并后分配 `5.10.0b2.dev9`；声明 `5.10.0b2.dev1` 则拒绝。PR 检查、合并队列及实际分配均拒绝版本回退，防止发行后重新启用旧目标或从新目标切回旧目标，重复分配已有版本。标签表达契约变更意图，CI 不自行推断任意代码是否改变契约。

## 合并后分配

“CI 构建产物”有两个作业。只有主仓库的 `dev` push 进入版本分配队列；分配作业直接使用受限环境，按合并顺序补齐积压的 SDK 变更，追加一笔只调整 Core 版本的提交。多个开发修订可以合为一次回写，构建最终版本即可。只串行分配，Windows 打包不占用分配队列。

| 触发方式 | 打包所用提交 |
| --- | --- |
| 自动 push，发生分配 | 使用机器人回写的提交；原运行负责打包，机器人 push 和同批已包含的 SDK 变更不再各打一份。 |
| 自动 push，无待分配项 | 使用触发 push 的提交。 |
| 手动构建（普通或 alpha） | 使用触发时的提交；不参与分配，也不等待自动构建。alpha 的 `sourceCommit` 记录该提交，启动后仍由 Runtime 跟随 `dev`。 |
| PR | 使用本次 PR 的合并测试提交；同一 PR 更新时取消旧包。 |

回写提交的 `SDK-Allocation` 记录原 PR、合并 SHA 和分配版本，`SDK-Version-Checkpoint` 记录续办基线，`SDK-Build-Source` 记录负责打包的 push SHA。若已推送但作业未写出 SHA，**重跑原来的自动运行**即可找回原提交，即使 `dev` 已有更新也不改取最新版本。若尚未推送，分配器继续补办；并发推送使远端前进时重新计算，其他推送失败直接报告。

补办积压时，完整版本回退检查使用该 PR 合并前实际的 `dev` 版本。同批尚未写入的分配号仅用于递增，不会反过来要求已合并的合法 PR 修改版本；目标前缀始终不得回退。

## 机器人配置

安装专用 GitHub App，仅授权主仓库：`Contents: Read and write`、`Pull requests: Read-only`。在 `dev` 的规则集中为该 App 配置 `Always` 例外，其他开发者继续沿用 PR 与合并队列。

- Actions 仓库变量：`SDK_VERSION_APP_CLIENT_ID`。
- 创建 Environment `sdk-version`，部署分支策略仅允许准确分支名 `dev`。
- 在该 Environment 中设置 Secret `SDK_VERSION_APP_PRIVATE_KEY`，填写完整 PEM 私钥；删除仓库级同名 Secret。

只有 `dev` 的分配作业声明 `environment: sdk-version`。PR、合并队列与普通构建不接收或转交私钥；环境分支限制阻止 PR 源码获取密钥。分配作业用官方 `actions/create-github-app-token` 换取短期安装令牌，令牌仅用于读取已合并 PR 与推送版本提交，不修改开发者 PR 分支。

## 现有发版流程

`scripts/changelog.py sync`、日常入账与普通 PR 检查保留开发 SDK。准备发版仍使用现有工作流，由 `scripts/changelog.py release` 把 Core 版本同步为本次主程序目标；发行 PR 的 `check` 和构建前的 `guard` 拒绝旧 SDK、残留 `.devN` 或其他不一致版本。

准备发版在修改文件前按所选分支校验；发行 PR、合并队列和分配器读取发行提交时也拒绝回退。例如 `b2.dev7 → b2` 可以发行，`b3.dev1 → b2` 会被拒绝。旧 `release/*` 分支的热修使用该分支自己的基线。

当前动态声明的 `_version.py` 写入只是静态来源切换前的兼容分支，已标记待移除；静态 SDK PR 合入后直接使用 Core `[project].version`。运行时静态来源切换由后续 PR 完成，本 CI PR 不改变宿主的运行时版本读取。

对应任务：T20 #2520（本 PR 承接 CI 部分）、T21 #2521。配套插件的可获取性、精确 SDK 依赖及旧档验收继续由 T16 #2451、T19 #2468 负责。
