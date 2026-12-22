# `.github/` 目录索引

GitHub Actions 强制要求 `.github/workflows/` 保持单层平铺（子目录会被忽略），因此工作流文件不建子目录、也不合并成巨型文件；脚本、说明文档和复合 Action 按职责分类存放。

## 目录结构

| 路径 | 用途 |
| :--- | :--- |
| `workflows/` | 仅放 GitHub Actions YAML 工作流（不放脚本或依赖文件） |
| `actions/` | 复合 Action（Windows 打包与本地 RDP 构建步骤） |
| `scripts/ci/` | CI 辅助脚本（如 Electron 预下载校验） |
| `scripts/release/` | 发版与 CNB 上传脚本及其 `requirements.txt`（供 `build-app.yml` 和 `.cnb.yml` 调用） |
| `scripts/ops/` | 仓库维护脚本（Issue 自动打标、同步 `.github/` 到 `main`） |
| `docs/` | `.github/` 相关维护说明（Issue 自动关闭、Runtime 签名） |
| `ci-checks.toml` | PR 检查清单单一真源（由 `scripts/ci_checks.py` 与 `tests/scripts/test_pr_check.py` 读取） |
| `ISSUE_TEMPLATE/`、`pull_request_template.md`、`dependabot.yml` | GitHub 固定路径，请勿移动 |

## 工作流分块

### 1. PR 门禁

- `format-check.yml`（`Frontend Checks`）：格式、Ruff `F821`、Vue 类型检查、i18n 与前端检查
- `python-tests.yml`（`Python Tests`）：后端 `pytest` 与平台类型契约检查
- `check-uv-lock.yml`（`检查 uv 锁文件`）：校验 `uv.lock` 与依赖清单一致
- `check-sdk.yml`（`SDK Checks`）：SDK 版本变更与契约检查
- `check-changelog.yml`（`检查更新日志`）：更新日志碎片与版本号检查
- `check-reverts.yml`（`检查误回退`）：检查 PR 是否误回退近期提交
- `plugin-framework-review.yml`（`插件框架合规审查 (Project #6)`）：插件框架相关 PR 审查

### 2. 打包、发版与渠道

- `ci-package.yml`（`CI 构建产物`）：Windows 打包验证与 `dev` SDK 开发修订分配
- `prepare-release.yml`（`准备发版`）：手动编译碎片并创建 `Release vX.Y.Z` PR
- `build-app.yml`（`构建并发布应用程序`）：发版构建、标签推送、触发 CNB 与镜像发布
- `build-sign-runtime.yml`（`构建并签名 Runtime`）：构建并签名 Runtime 产物
- `mirrorchyan.yml`（`MirrorChyan 上传最新版本`）：上传最新发行版到 MirrorChyan
- `mirrorchyan-release-note.yml`（`MirrorChyan 更新版本说明`）：同步发行版更新说明到 MirrorChyan

### 3. 仓库运维与 Issue

- `sync-cnb.yml`（`Sync to CNB`）：同步分支与标签到 CNB（`build-app.yml` 也会按文件名触发）
- `sync-github-main.yml`（`同步 dev 工作流到 main PR`）：同步 `.github/` 到 `main`
- `weekly-format.yml`（`Scheduled formatting`）：定时格式化检查/提交
- `issue-auto-label.yml`（`自动标记 Issue`）：新 Issue 自动打标
- `issue-auto-close.yml`（`检查 Issue 勾选与日志`）：巡检 Issue 勾选与日志并自动关闭

### 4. 对外插件契约（请勿改名）

- `plugin-compliance-reusable.yml`：外部插件仓库 `workflow_call` 复用入口
- `plugin-compliance-wheel-reusable.yml`：预构建 wheel 合规检查入口
- `plugin-acceptance.yml`：合并后插件配套验收入口

> 提示：线上 `dev` 分支保护规则绑定的是 job 显示名（`格式检查`、`检查 uv.lock 与依赖清单一致`、`pytest (ubuntu-latest)`、`pytest (windows-latest)`、`SDK 契约检查`），调整工作流时不要随意改名。
