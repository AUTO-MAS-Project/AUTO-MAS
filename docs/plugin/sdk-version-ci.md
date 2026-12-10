# SDK 开发修订与发行 CI

主程序开发期间保留最近发行的主程序版本。SDK 契约变更可使用下一目标版本的 `.devN`；发行时 SDK 必须等于主程序版本的 PEP 440 表示，例如 `v5.10.0-beta.2` 对应 `5.10.0b2`。

## 提交 SDK 变更

在合入 `dev` 的普通 PR 上添加 `sdk-change` 标签，并在 Core `pyproject.toml` 的 `[project].version` 声明目标开发版本，例如 `5.10.0b2.dev1`。PR 中的修订号供本地调试，合并后 CI 只取去掉 `.devN` 后的目标前缀，不改写开发者分支。

- 当前 `dev` 与目标前缀不同：采用 PR 前缀，从 `.dev1` 开始。
- 前缀相同：在 `dev` 当前修订上加一。
- 没有 `sdk-change`：不推进 SDK；若 PR 明确修改了版本值，必需的“格式检查”会要求补标签。
- `sdk-change` 与发行 PR 的 `release` 不同时使用，也不用于 `release/*` 分支。

例如当前 `dev` 为 `5.10.0b2.dev8`，PR 声明 `5.10.0b2.dev1`，合并后分配 `5.10.0b2.dev9`。标签表达契约变更意图，CI 不自行推断任意代码是否改变契约。

## 合并后分配

“分配 SDK 开发修订”工作流串行扫描 `dev` 的实际合并顺序。机器人追加一个只改 SDK 版本文件的提交；它不会重新打开 PR，也不会修改开发者的本地工作树。业务合并与版本提交之间有短暂窗口，调试包构建会等待分配完成并固定实际源码提交。

分配提交的 `SDK-Allocation` 记录原 PR、合并 SHA 和分配版本，`SDK-Version-Checkpoint` 记录续办基线。并行合并或工作流取消造成的积压会按顺序补齐。重复运行不会重复分配；并发推送导致远端前进时重新计算，其他推送失败直接报告。

该工作流可手动运行，默认 `verify_only=true`，仅验证 App 认证和仓库访问。要补办分配，在 `dev` 上设为 `false`；其他分支禁止回写版本。

## 机器人配置

安装专用 GitHub App，仅授权主仓库：`Contents: Read and write`、`Pull requests: Read-only`。在 `dev` 的规则集中为该 App 配置 `Always` 例外，其他开发者继续沿用 PR 与合并队列。

- Actions 仓库变量：`SDK_VERSION_APP_CLIENT_ID`。
- Actions 仓库秘密：`SDK_VERSION_APP_PRIVATE_KEY`，填写完整 PEM 私钥。

工作流用官方 `actions/create-github-app-token` 换取短期安装令牌，令牌仅用于读取已合并 PR 与推送版本提交。不读取或修改任何开发者 PR 分支。

## 现有发版流程

`scripts/changelog.py sync`、日常入账与普通 PR 检查保留开发 SDK。准备发版仍使用现有工作流，由 `scripts/changelog.py release` 把 Core 版本同步为本次主程序目标；发行 PR 的 `check` 和构建前的 `guard` 拒绝旧 SDK、残留 `.devN` 或其他不一致版本。

当前动态声明的 `_version.py` 写入只是静态来源切换前的兼容分支，已标记待移除；静态 SDK PR 合入后直接使用 Core `[project].version`。运行时静态来源切换由后续 PR 完成，本 CI PR 不改变宿主的运行时版本读取。

对应任务：T20 #2520（本 PR 承接 CI 部分）、T21 #2521。配套插件的可获取性、精确 SDK 依赖及旧档验收继续由 T16 #2451、T19 #2468 负责。
