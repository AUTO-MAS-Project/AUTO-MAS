# 开发起步 / Quick Start

**只看这一个文件，即可完成「装环境 → 拉代码 → 装依赖 → 启动源码 → 排障 → 提 PR」全流程**，无需在多份文档之间来回跳转。其他专题按需查阅文末索引。

## 1. 安装前置工具（仅首次）

Python 3.12（`.python-version`）、Node.js 24（`frontend/.node-version`）和 Yarn 4（`frontend/yarn.lock`）都由 `uv` 与 `vp` 自动接管，**不需要手动安装 Python、Node.js 或执行 `corepack enable`**。

| 工具 | Windows（PowerShell） | macOS / Linux | 用途 |
| --- | --- | --- | --- |
| **Git** | `winget install --id Git.Git -e` | 系统包管理器 | 拉取与提交代码 |
| **uv** | `winget install --id=astral-sh.uv -e` | `curl -LsSf https://astral.sh/uv/install.sh \| sh` | 后端 Python 环境与依赖（建议 0.12+） |
| **vp（Vite+）** | `irm https://vite.plus/ps1 \| iex` | `curl -fsSL https://vite.plus \| bash` | 前端运行时、包管理、构建与测试 |
| **VC++ 运行库** | [下载最新 x64 可再发行包](https://learn.microsoft.com/zh-cn/cpp/windows/latest-supported-vc-redist?view=msvc-170) | 不需要 | Windows 原生运行依赖 |

> 装完后**关闭并重新打开终端**（IDE 需重启），确认工具就绪：
>
> ```powershell
> git --version; uv --version; vp --version; vp env doctor
> ```
>
> 若国内环境安装 `vp` 或 `uv` 较慢，可改用对应官方安装包；根目录 `.env` 已废弃，后端不再读取 `.env`。

## 2. 拉取代码并安装依赖

从最新的 `dev` 分支开始（准备提 PR 时先新建语义分支，不要在旧本地 `dev` 上直接改）：

```powershell
git clone --branch dev https://github.com/AUTO-MAS-Project/AUTO-MAS.git
cd AUTO-MAS

# 准备提交改动时，从最新 origin/dev 切出分支：
# git fetch origin dev && git switch --no-track -c feat/<你的功能名> origin/dev

# 1. 后端：创建/复用根目录 .venv，并按 uv.lock 安装运行与开发依赖（含 pytest / Ruff / mypy）
uv sync --locked

# 2. 前端：按 yarn.lock 安装依赖
Set-Location frontend
vp install --frozen-lockfile
Set-Location ..

# 3. 环境自检（只探测开发端口 36164 / 5173，绝不触碰正式版 36163）
uv run --no-sync python scripts/dev_doctor.py
```

### 镜像源切换（下载慢或超时时，仅当前终端生效）

不要为了换源去改仓库里的 `frontend/.yarnrc.yml`、`pyproject.toml` 或锁文件，直接用环境变量临时覆盖即可：

```powershell
# 后端 PyPI（uv）
$env:UV_DEFAULT_INDEX = "https://pypi.tuna.tsinghua.edu.cn/simple"

# 前端依赖与 Electron（vp 底层调用 Yarn 4）
$env:YARN_NPM_REGISTRY_SERVER = "https://registry.npmmirror.com"
$env:ELECTRON_MIRROR = "https://npmmirror.com/mirrors/electron/"

# 仅跑 E2E 安装 Chromium 时需要
$env:PLAYWRIGHT_DOWNLOAD_HOST = "https://npmmirror.com/mirrors/playwright"
```

设完后直接重跑 `uv sync --locked` 或 `vp install --frozen-lockfile`。若要恢复默认源，关闭终端或执行 `Remove-Item Env:UV_DEFAULT_INDEX, Env:YARN_NPM_REGISTRY_SERVER, Env:ELECTRON_MIRROR, Env:PLAYWRIGHT_DOWNLOAD_HOST -ErrorAction SilentlyContinue`。

> **注意**：`uv` 用 `UV_DEFAULT_INDEX`（不是 `pip` 的 `PIP_INDEX_URL`），Yarn 4 用 `YARN_NPM_REGISTRY_SERVER`（不是 `npm_config_registry`）。`vp run dev` 首次下载 Runtime 会按 **CNB 优先、GitHub 兜底** 自动切换。

## 3. 启动源码

开发端默认监听 `http://127.0.0.1:36164`（接口文档 `/docs`），与正式安装版 `36163` 隔离、可同时运行。**需要调试模拟器或窗口操作时，请以管理员身份打开终端或 IDE**（开发态不会自动提权）。

### 方式 A：直接跑起来（推荐）

```powershell
Set-Location frontend
vp run dev
```

Windows 会按 `res/runtime-version.txt` 自动下载并校验缓存 Runtime，编译 Electron 主进程、拉起 Vite（`5173`）与后端；关闭窗口时自动回收后端进程树。

### 方式 B：给 Python 后端打断点

```powershell
# 终端一（仓库根目录）
uv run --no-sync python main.py

# 终端二（frontend/ 目录）
vp run dev:frontend
```

需要 VS Code 断点配置时，运行 `uv run --no-sync python scripts/dev_doctor.py --init-vscode` 自动生成 `.vscode/launch.json`（不覆盖已有文件）。关闭前端窗口不会停止独立后端。

### 方式 C：纯浏览器预览 / 非 Windows

```powershell
# 终端一（frontend/ 目录）
vp run backend

# 终端二（frontend/ 目录，多 worktree 并行可加 -- --port 5174）
vp run web
```

> 改主仓源码时若本地 `plugins/` 下躺着旧 SDK 版本的插件仓，启动前可在当前终端临时设置 `$env:AUTO_MAS_PLUGIN_DEV_COMPLIANCE = '0'` 跳过 `BASE-S03` 静态拦截（不影响发布合规）。

## 4. 每次拉取 `dev` 后的 3 步检查

大部分「拉下 `dev` 启动必报错」都源于依赖或本地插件滞后。更新代码后顺手跑这 3 行：

```powershell
uv sync --locked
Set-Location frontend; vp install --frozen-lockfile; Set-Location ..
uv run --no-sync python scripts/dev_doctor.py
```

## 5. 启动报错速查

先按报错关键词对照下表；需要翻日志时，后端日志在 `debug/app.log`（从最近一条 `应用运行环境: development` 往下看），Runtime 监督日志在 `%APPDATA%\frontend-dev\auto-mas-runtime\debug\runtime\`。

| 报错关键词 / 现象 | 常见根因 | 修复命令 / 处理 |
| --- | --- | --- |
| `ENVIRONMENT_BROKEN` / `development path is missing` | 根目录没有实体 `.venv` | 运行 `uv sync --locked` |
| `ENVIRONMENT_BROKEN` / `development path is a reparse point` | 用符号链接或目录联接代替 `.venv` | 删掉链接后运行 `uv sync --locked` 建实体目录，或改用方式 B（分离调试） |
| `插件或业务初始化失败` / `缺少必需插件：…等 N 个`（`app.log` 含 `BASE-S03/CORE_VERSION_MISMATCH`） | `dev` 推进了 `plugins/auto_mas_core` 的 `.devN` 版本，本地 `plugins/` 旧插件被拦截为 `FAULT_LOAD` | 更新对应插件仓库，或临时设 `$env:AUTO_MAS_PLUGIN_DEV_COMPLIANCE = '0'` 后启动 |
| `缺少必需插件：general_adapter`（或新拆分的专项插件） | 本地旧 `config/scripts.yaml` 引用了新拆出的外置插件，但 `plugins/` 尚未放入对应源码 | 把对应插件仓放到 `plugins/` 下，或清理无关旧测试配置 |
| 报错后点「重试」提示 `自动业务放行确认超时` / `后端被强制停止，未确认数据落盘` | 上一次启动失败后残留后端收尾状态 | 关闭窗口，运行 `uv run --no-sync python scripts/dev_doctor.py --kill-dev`，排掉首条真实报错后再起 |
| Runtime 下载超时 | CNB 与 GitHub Releases 均不可达 | 按 `res/runtime-version.txt` 手动下载 `auto-mas-runtime-<版本>.exe`，设置 `$env:AUTO_MAS_RUNTIME_EXE = '<绝对路径>'` |
| 端口 `5173` / `36164` 被占用 | 残留开发进程或开了多个 worktree | 运行 `scripts/dev_doctor.py --kill-dev`；第二个 worktree 改用方式 C 并传 `-- --port 5174` |
| `debug/app.log` 满屏 `pytest-of-*` 报错 | 本地跑过 pytest 后日志也写入了同一文件 | 搜索最近一段 `应用运行环境: development` 开始排查 |

## 6. 改完代码与提 PR

常用检查命令：

- **改了后端 HTTP schema**：在 `frontend/` 运行 `vp run openapi` 更新客户端，**禁止手改 `frontend/src/api/`**。
- **改了 Python 依赖**：同步维护 `pyproject.toml`、`requirements.txt`，并运行 `uv lock` 提交 `uv.lock`。
- **前端日常检查**：在 `frontend/` 运行 `vp check`（Lint + 格式化）、`vp run typecheck`、`vp test`。
- **后端单测**：在根目录运行 `uv run --no-sync python -m pytest <测试路径> -q`。

提 PR 前在根目录跑完这两步：

```powershell
# 1. 用户可见改动新增 1 条更新日志碎片（不超过 50 字；纯文档/测试/CI 跳过此步并给 PR 打 skip-changelog 标签）
uv run --no-sync python scripts/changelog.py add <fix|feat|change> <项目键> "<一句话说明>"

# 2. 按改动路径一键跑完相关 CI 门禁（纯文档/测试/CI 加 --skip-changelog）
uv run --no-sync python scripts/pr_check.py
```

全绿后推送分支并向 `AUTO-MAS-Project/AUTO-MAS:dev` 提 PR，按 [PR 模板](.github/pull_request_template.md)写清改动、验证结果与未测范围（用过 AI 时按模板填写实际模型、版本和推理强度）。

## 7. 按需延伸阅读

跑通之后，只有修改对应模块时才需要看：

| 主题 | 文档 |
| --- | --- |
| 全部主仓文档索引 | [docs/README.md](docs/README.md) |
| 前端目录、架构边界与单测规则 | [frontend/README.md](frontend/README.md)、[frontend/ARCHITECTURE.md](frontend/ARCHITECTURE.md)、[frontend/TESTING.md](frontend/TESTING.md) |
| 借用安装版环境 / 精简 worktree | [docs/developer-backend.md](docs/developer-backend.md) |
| 插件开发、SDK 契约与联调 | [docs/plugin-development.md](docs/plugin-development.md) |
| 浏览器隔离 E2E 与 `@real` 真机验证 | [docs/testing/e2e.md](docs/testing/e2e.md) |
| WebSocket / 调度 / 升级交接 | [docs/websocket-architecture.md](docs/websocket-architecture.md)、[docs/task-scheduler.md](docs/task-scheduler.md)、[docs/runtime-operation-handoff.md](docs/runtime-operation-handoff.md) |
| 线上完整开发者文档站 | [doc.auto-mas.top/developer/](https://doc.auto-mas.top/developer/) |

---

Welcome to contribute to AUTO-MAS! Follow this single file from zero to a running app:

1. Install **Git**, **uv** (`winget install --id=astral-sh.uv -e`), **vp / Vite+** (`irm https://vite.plus/ps1 | iex` on Windows; `curl -fsSL https://vite.plus | bash` on macOS/Linux), and **VC++ Redistributable** (Windows). Python 3.12 (`.python-version`), Node.js 24 (`frontend/.node-version`), and Yarn 4 (`frontend/yarn.lock`) are managed automatically.
2. Clone `dev` (branch off latest `origin/dev` for PRs): `git clone --branch dev https://github.com/AUTO-MAS-Project/AUTO-MAS.git && cd AUTO-MAS`
3. Install locked deps and diagnose: `uv sync --locked && cd frontend && vp install --frozen-lockfile && cd .. && uv run --no-sync python scripts/dev_doctor.py`
4. Launch: `cd frontend && vp run dev` (fullstack on Windows, port `36164`), or split `uv run --no-sync python main.py` + `cd frontend && vp run dev:frontend` for backend breakpoints.
5. Before opening a PR to `dev`: add a changelog fragment for user-visible changes (`uv run --no-sync python scripts/changelog.py add <type> <project> "<summary>"`), run `uv run --no-sync python scripts/pr_check.py` (pass `--skip-changelog` for docs/tests/CI-only PRs), and fill out the [PR template](.github/pull_request_template.md).

# 重要事项 / Important Terms

您通过任意方式提交代码到 **AUTO-MAS-Project** 下属任意仓库，即代表您理解并同意以下条款：

- 您授权 **AUTO-MAS Team** 使用您所提交代码的部分权利：

    1. **版权许可**  
    您授予 **AUTO-MAS Team** 一项永久的、全球性的、不可撤销的、免版税的、非独占的版权许可，允许其使用、复制、修改、分发、公开演示和展示您的贡献，并基于您的贡献创作衍生作品。

    2. **专利许可**  
    您同时授予 **AUTO-MAS Team** 一项永久的、全球性的、不可撤销的、免版税的专利许可，覆盖您贡献中所必需的专利权利。

    3. **保留权利**  
    您仍保有您原创贡献的版权和署名权。您的姓名将作为作者保留在 Git 提交历史及项目致谢中。

- **AUTO-MAS Team** 的所有权利均授权给 [DLmaster (@DLmaster361)](https://github.com/DLmaster361)，仅该被授权人能代表 **AUTO-MAS Team** 行使全部权利。补充细则如下：

    1. 无法联系到 [DLmaster (@DLmaster361)](https://github.com/DLmaster361) 时，**AUTO-MAS Team** 相关事务由 [AUTO-MAS 主要开发者](https://github.com/orgs/AUTO-MAS-Project/teams/core) 依据社区共识处理。
    
    2. [DLmaster (@DLmaster361)](https://github.com/DLmaster361) 退出项目时，必须将 **AUTO-MAS Team** 的所有授权移交给另一项目开发者。

    3. [AUTO-MAS 主要开发者](https://github.com/orgs/AUTO-MAS-Project/teams/core) 绝对多数通过时，允许取消对 [DLmaster (@DLmaster361)](https://github.com/DLmaster361) 的授权，由 [AUTO-MAS 主要开发者](https://github.com/orgs/AUTO-MAS-Project/teams/core) 重新授权给其他项目开发者。

以上条款用于保证 **AUTO-MAS-Project** 项目拥有清晰的责任主体，能够对侵权者采取法律手段进行法律维权，并确保 **AUTO-MAS Team** 的权利不会被滥用。

By submitting code—via any means—to any repository under **AUTO-MAS-Project**, you acknowledge and agree to the following terms:

- You grant the development team of **AUTO-MAS-Project**, namely the **AUTO-MAS Team**, certain rights to your submitted code:

    1. **Copyright License**  
    You grant the **AUTO-MAS Team** a perpetual, worldwide, irrevocable, royalty-free, non-exclusive copyright license to use, copy, modify, distribute, publicly perform, and display your contribution, and to create derivative works based on it.

    2. **Patent License**  
    You also grant the **AUTO-MAS Team** a perpetual, worldwide, irrevocable, royalty-free patent license to practice any patent claims necessarily infringed by your contribution.

    3. **Reserved Rights**  
    You retain full ownership of the copyright and authorship of your original contribution. Your name will be preserved as an author in Git commit history and project acknowledgments.

- All rights of the **AUTO-MAS Team** are exclusively delegated to [DLmaster (@DLmaster361)](https://github.com/DLmaster361), who alone may represent the **AUTO-MAS Team** in exercising all such rights. The following supplementary provisions apply:

    1. If [DLmaster (@DLmaster361)](https://github.com/DLmaster361) becomes unreachable, matters concerning the **AUTO-MAS Team** shall be handled by the [AUTO-MAS Core Developers](https://github.com/orgs/AUTO-MAS-Project/teams/core) according to community consensus.

    2. Should [DLmaster (@DLmaster361)](https://github.com/DLmaster361) leave the project, they must transfer all delegated rights of the **AUTO-MAS Team** to another project developer.

    3. The [AUTO-MAS Core Developers](https://github.com/orgs/AUTO-MAS-Project/teams/core) may, by an absolute majority vote, revoke the delegation to [DLmaster (@DLmaster361)](https://github.com/DLmaster361) and reassign it to another project developer.

These terms ensure that the **AUTO-MAS-Project** maintains a clear legal representative, enabling effective enforcement against infringement and preventing misuse of the **AUTO-MAS Team**’s rights.
