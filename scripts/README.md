# 脚本与本地验证工具

## 本地开发环境诊断与辅助（`dev_doctor.py`）

检查依赖就绪状态（后端 `uv`/`.venv`、前端 `vp`、`frontend/node_modules`、Windows Runtime 缓存、根目录残留 `.env` 提示）、开发端口（默认 `36164`；不探测正式版 `36163`）和当前仓库残留的开发后端进程，支持按需清理开发后端或生成可选的 `.vscode/launch.json` 模板。若本地插件合规预检触发 `BASE-S03`，会直接给出临时跳过环境变量提示。

```powershell
python scripts/dev_doctor.py                # 诊断依赖、端口、Runtime 缓存与当前仓库开发后端
python scripts/dev_doctor.py --kill-dev     # 仅清理当前仓库的 main.py 开发后端（绝不触碰正式版）
python scripts/dev_doctor.py --init-vscode  # 按需生成极简 .vscode/launch.json（不覆盖已有文件）
```

设置 `AUTO_MAS_DEV_ENV_ROOT` 后，诊断与 VS Code 配置共用 [worktree 预检](../docs/developer-backend.md#精简-worktree可选)。只有通过预检的共享解释器才会写入 `launch.json`；该模板只提供后端断点入口，不使用可能创建工作树 `.venv` 的 `vp run dev`。未使用共享池时保持独立开发模板。

## CI 检查真源与本地 PR 预检（`.github/ci-checks.toml` / `ci_checks.py`）

所有 PR 检查项统一声明在 [`.github/ci-checks.toml`](../.github/ci-checks.toml) 中，由单一脚本 [`scripts/ci_checks.py`](ci_checks.py) 执行（`scripts/pr_check.py` 保留为兼容转发入口）。前端检查命令统一通过 `vp` 执行：

- GitHub Actions 各独立工作流通过 `scripts/ci_checks.py run <ID>` 执行表内检查；
- 本地通过 `scripts/ci_checks.py check`（或 `scripts/pr_check.py`）按当前改动路径自动串联对应门禁；检查项分为 `fast`（秒级静态/规范/元数据）与 `full`（含完整单测与构建）两档；
- `tests/scripts/test_pr_check.py` 校验检查表与 `.github/workflows/*.yml` 的双向一致性，防止两边漂移。

```powershell
python scripts/ci_checks.py list                                   # 列出全部 CI 检查项与档位
python scripts/ci_checks.py run RUFF-F821                          # 按 ID 运行单条 CI 检查
python scripts/ci_checks.py check --fast                           # 仅跑秒级检查
python scripts/ci_checks.py check                                  # 按 diff 跑完整门禁（等同 pr_check.py）
python scripts/ci_checks.py check --skip-changelog                 # 纯文档/测试/CI 改动
python scripts/ci_checks.py check --all --dry-run                  # 查看全部本地门禁
```

## 本地打包与 Runtime 验证

在仓库根目录使用 PowerShell 7 运行：

```powershell
pwsh -NoProfile -File scripts/build-local-package.ps1
```

生成的测试包首次初始化会拉取 `dev` 分支后端，之后按同分支更新流程跟进新提交；脚本不会自动发布或上传产物。

## Runtime 版本与更新策略

- **打包内置版本**：记录在 `res/runtime-version.txt`。CI 按该文件下载对应 Release 的 Runtime、校验 `SHA256SUMS.txt` 并打入安装包。内置版本**仅作离线兜底**。
- **完整初始化时的版本决策**：首次安装、本体更新及初始化重试时，应用会在 `bootstrap` 之前解析线上最新 Runtime（CNB 优先、GitHub 兜底；哈希校验只取官方 `SHA256SUMS.txt`）。仅当线上版本高于本地时替换，日常启动不检查 Runtime 更新。
- **后端自动更新（managed 模式）**：启动后首次检查当前后端分支，之后每 10 分钟检查一次。发现新提交后后台下载并在标题栏提示「下次启动生效」，下次启动时再替换仓库并同步依赖。

## 本地 RDP 组件版本与开发联调

主程序正式安装包与 PR/CI 验证包均不再随包携带本地 RDP 预览客户端与 RDP Wrapper：

- **精确钉扎版本**：记录在 `res/local-rdp-version.txt`（如 `v0.1.0`）。客户端切换到「本地多用户」时，按该文件精确匹配 `data.auto-mas.top` 上的 `auto-mas/Resource/local-rdp` 版本并按需下载校验，落地到 `resources/`（打包态）或 `frontend/build-native/`（开发态）。
- **独立打包与发版**：由 `.github/workflows/build-local-rdp.yml` 将 `local-rdp/` 与 `rdp-wrapper/` 合并打包为 `AUTO-MAS-Local-RDP-<版本>-win-x64.zip`（含 `manifest.json` 校验清单）并上传到数据分享中心（仓库变量 `DATACENTER_LOCALRDP_FILE_ID`）。支持手动 `workflow_dispatch` 触发；`build-app.yml` 发版时也会自动检查当前 `res/local-rdp-version.txt` 是否已发布，若未发布则自动补发。
- **开发端锁定标记（防远端覆盖）**：本地联调自编译组件时，可设置环境变量 `AUTO_MAS_LOCAL_RDP_DEV=1`（或 `true` / `yes`），或在组件目录（开发态 `frontend/build-native/`、打包态 `resources/`）放置 `.local-rdp-dev` 或 `local-rdp/.dev` 标记文件。生效后设置页会显示「开发模式（已锁定）」，同时阻止远端下载覆盖与 `frontend/scripts/dev.cjs` 启动时自动覆写本地组件。

## 联调本地编译的 Runtime

可以先编译本地 Runtime 并做快速校验，无需等待官方 Release：

```powershell
# 1. 编译本地 Runtime
Set-Location <AUTO-MAS-Runtime 路径>
$env:GOCACHE = Join-Path $env:TEMP 'auto-mas-runtime-verify'
go build -buildvcs=false -o bin/auto-mas-runtime.exe ./cmd/auto-mas-runtime
if ($LASTEXITCODE -ne 0) { throw 'Runtime build failed' }

# 2. 仅校验 Runtime 能力与打包前置条件（不生成完整安装包）
Set-Location <AUTO-MAS 路径>
pwsh -NoProfile -File scripts/build-local-package.ps1 `
  -LocalRuntimePath '<AUTO-MAS-Runtime 路径>/bin/auto-mas-runtime.exe' `
  -VerifyRuntimeOnly -SkipInstall
if ($LASTEXITCODE -ne 0) { throw 'Runtime verification failed' }
```

去掉 `-VerifyRuntimeOnly` 即执行完整本地打包（校验源码版本一致性、Runtime SHA-256、alpha 后端能力、`workspace stage` 与 `bootstrap --if-needed`，并输出安装包与解压目录）。`-SkipInstall` 仅在前端依赖已安装时使用。

## 运行本地验证包的注意事项

运行带 `-LocalRuntimePath` 打出的验证包时，**必须设置 `AUTO_MAS_RUNTIME_EXE` 并从管理员 PowerShell 启动**：

```powershell
$env:AUTO_MAS_RUNTIME_EXE = '<AUTO-MAS-Runtime 路径>/bin/auto-mas-runtime.exe'
& '<AUTO-MAS 路径>/dist/AUTO-MAS-<版本>-local-<时间戳>/win-unpacked/AUTO-MAS.exe'
```

原因如下：

1. 本地编译的 Runtime 自报版本为 `dev`；若不设置 `AUTO_MAS_RUNTIME_EXE`，下次完整初始化时会被线上最新版原地覆盖。设置该变量后，桌面端会直接启动指定 exe 并跳过随本体更新。
2. `AUTO-MAS.exe` 的清单要求 `requireAdministrator`。双击图标或从普通终端启动会触发 UAC 重新拉起，导致子进程丢失普通终端里的环境变量。
