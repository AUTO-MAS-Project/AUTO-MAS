# 发行版与源码共用开发后端

安装版默认使用发行后端、发行版 Python 环境与日常数据。通过环境变量 `AUTO_MAS_BACKEND_REPO` 启动时，安装版会直接加载本地开发源码，**复用同一个 Python 环境**并使用**独立的开发数据目录**，无需在源码目录另建 `.venv`。

## 启动方式

1. 先正常启动一次安装版完成初始化，然后从系统托盘退出。
2. 双击源码根目录的 `启动源码后端.cmd`，确认 Windows 的管理员提示，再选择要使用的发行版 `AUTO-MAS.exe`。

也可在**管理员 PowerShell** 中手动设置 `AUTO_MAS_BACKEND_REPO` 并启动安装版。先提权能让桌面程序继承当前终端里的环境变量。

```powershell
$env:AUTO_MAS_BACKEND_REPO = '<AUTO-MAS 源码路径>'
& '<安装目录>\AUTO-MAS.exe'
```

也可用辅助脚本生成启动脚本；附加 `--copy-data` 会将日常配置与数据复制为独立测试副本（已有开发配置时拒绝覆盖）：

```powershell
python scripts/prepare-developer-backend.py --source . --base '<安装目录>' --copy-data
```

## 隔离与行为差异

- **数据与实例隔离**：使用源码侧独立配置和数据，开发端口默认 `36164`，浏览器数据、单实例锁和快捷键与日常实例分开。
- **自动调度默认暂停**：防止误触日常任务；如需测试自动调度，显式设置 `AUTO_MAS_DEVELOPER_AUTOMATION=1`。手动点击运行仍会执行配置里的真实脚本与账号。
- **Python 环境复用**：源码与发行版共用安装目录下的 `runtime/environment/venv` 及其中的发行插件。开发数据根只保存自己的配置、数据和本地源码插件。请使用已具备所需插件的专用测试包，在该包正常启动时通过受管流程准备插件。不要对它执行 `uv sync` 或下方的开发迁移脚本。
- **桌面更新与恢复日常模式**：开发模式下暂停桌面应用更新且禁报匿名统计。关闭开发实例后，从不含 `AUTO_MAS_BACKEND_REPO` 的环境正常启动即恢复日常模式。
- **未打包开发 Electron**：使用 `AUTO_MAS_BACKEND_RUNTIME_ROOT` 指定要复用的发行目录。

## 独立源码环境的旧插件迁移

Linux、Intel Mac 或直接运行源码后端时，`yarn backend` 从当前 Python 环境加载发行插件。开发模式关闭在线插件批次。旧档案的插件若只在 `plugins/pypi/site-packages`，启动时可能提示缺少必需插件。先关闭开发实例，确认没有设置 `AUTO_MAS_BACKEND_REPO`，在仓库根目录使用独立的开发环境。首次创建环境用 `uv sync --locked --group dev`。已有环境需要同步时加 `--inexact`，避免移除锁外的插件。

```sh
# 默认读取当前检出的旧档案。只列出需要的发行包，不联网、不安装。
uv run --no-sync python scripts/prepare_dev_plugins.py
# 用可信目录中的同版本 wheel 预检，确认打印的目标环境和清单后执行。
uv run --no-sync python scripts/prepare_dev_plugins.py --wheel-dir ./wheels
uv run --no-sync python scripts/prepare_dev_plugins.py --wheel-dir ./wheels --apply
```

旧档案在其他位置时加 `--data-root <含 plugins 的目录>`。也可将 `--wheel-dir ./wheels` 换成 `--from-pypi`，按旧包名与版本查询 PyPI，排除已撤回的制品并核对下载摘要。私有包请用本地 wheel。若配置了 `UV_PROJECT_ENVIRONMENT`，该目录会成为安装目标，其他共用它的工作树也会看到这些插件。

脚本保留原目录，只迁移带插件或共享库标记的发行包，按当前源码 SDK 核对插件身份和依赖。旧安装未完成时，先用旧版完成安装或恢复现场。缺包、版本冲突或 SDK 不兼容时按提示准备匹配的环境，脚本不会替换宿主依赖。完成后在 `frontend/` 下用 `yarn backend` 和 `yarn dev:frontend` 启动。

## 精简 worktree（可选）

新建 worktree 只检出源码。使用 PowerShell 7 和 PATH 中的 `uv` 进行检查或运行；以下入口不会调用 `uv sync`，也不会创建工作树 `.venv`；只有显式 `Prepare` 可下载专用测试包的固定版 uv。不使用共享环境的贡献者可以继续采用现有开发流程。AI 应先读 [mas-worktree](../.agents/skills/mas-worktree/SKILL.md)，在只读核对当前终端、Windows 用户与系统变量以及实际环境后再运行依赖相关命令；下面的准备示例不是 worktree 初始化步骤。若 AI 已误建 `.venv`，按 Skill 先验证保留环境及副本来源，再单独处理，默认不清理。

### 用一份专用测试包联调

准备一份包含 #2054 且打包时生成了 `resources/worktree-profile-isolation.json` 的完整 Windows 测试包。旧版测试包即使 Python 与 Runtime 兼容也不可用于这个入口，不要手工补该能力文件。把包存放在所有工作树和日常安装之外，在独立的 Windows 测试账号或虚拟机内完成首次正常启动和初始化后退出；随后手动创建专用测试包标记并登记：

```powershell
$testApp = 'D:\MAS-Test'
New-Item -ItemType File (Join-Path $testApp '.automas-dev-install')
git config --local automas.backendAppRoot $testApp
./scripts/dev-backend.ps1 Check
# 仅当预检提示固定版 uv 缺失或不匹配时，显式准备此测试包：
# ./scripts/dev-backend.ps1 Prepare
# ./scripts/dev-backend.ps1 Check
./scripts/dev-backend.ps1 Start
```

`-AppRoot` 可单次覆盖登记路径，`Check`、`Prepare` 与 `Start` 须指向同一个专用测试包。预检同时核对现有 Python 环境和该包 Runtime 固定使用的 uv，系统 PATH 里的 uv 只用于核对锁定依赖，不能替代包内版本。`Check` 和 `Start` 都不会补下载；`Prepare` 由该包的 Runtime 补齐固定版本 uv，各工作树共用这一份，不改变 PATH、日常安装或现有 Python 环境。仅 `Start` 需要管理员 PowerShell；工具不会自行提权、复制日常配置或打开自动任务开关。启动时才把 `AUTO_MAS_BACKEND_REPO` 传给子进程，Electron 在当前工作树的 `.automas-dev-electron/` 内取桌面锁并保存会话，不导入或回退到旧 `frontend-dev` 目录；后端使用该工作树的配置与数据库。不要将这些目录链接到其他工作树或日常安装，也不要把指向真实脚本的日常配置当作测试数据。开发后端使用 36164，`Start` 同一时间只允许一个实例；关闭前一个开发实例后再换工作树。若解释器或锁定的运行依赖不匹配，请另准备匹配的专用测试包；不要在现有包里同步依赖。

### 运行 Python 测试（默认与多 worktree）

常规开发直接在仓库根目录建 `.venv` 即可：

```powershell
uv sync --locked --group dev
uv run --no-sync pytest tests/models/test_queue_config.py -q
```

如果同时开多个 `uv.lock` 相同的 git worktree，不想每个目录都留一份 `.venv`，用 `uv` 自带的 `UV_PROJECT_ENVIRONMENT` 指向仓库外一个固定目录即可（同盘下 `uv` 缓存本身也是硬链接）：

```powershell
$env:UV_PROJECT_ENVIRONMENT = 'D:\MAS-Test-Python'
uv sync --locked --group dev
uv run --no-sync pytest tests/models/test_queue_config.py -q
```

- 分支改了 `uv.lock` 时，换一个目录或回到各自 `.venv`，避免互相覆盖。
- 仓库现有的 `scripts/dev-backend.ps1` 和 `scripts/dev_doctor.py` 只是按锁文件哈希管理这个路径的辅助脚本（通过 `AUTO_MAS_DEV_ENV_ROOT`），按需使用即可，不是必选项。
- 清理时直接删掉对应目录即可。

## 可选前端工具包

Developer Pro 前端工具包仅包含前端源码、Node、Yarn 与前端依赖，直接连接上述源码后端，不复制 Python 环境也不修改后端代码。

## 相关契约

- 受管环境下的跨进程操作记录、原生锁、停稳态备份与升级/回滚交接规范见 [runtime-operation-handoff.md](./runtime-operation-handoff.md)。
