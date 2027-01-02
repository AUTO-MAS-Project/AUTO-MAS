# AUTO-MAS Frontend

基于 Vue 3 + TypeScript + Ant Design Vue + Electron 的桌面端应用。

## 技术栈

- **框架**：Vue 3 + TypeScript + Vue Router 4
- **UI 组件**：Ant Design Vue 4.x、`@ant-design/icons-vue`
- **工具链**：Vite+（`vp` CLI：环境管理、Vite、Vitest、Oxlint、Oxfmt），底层锁文件保持 Yarn 4（`packageManager: "yarn@4.18.1"` + `yarn.lock`）
- **桌面端**：Electron

## 目录结构

```text
src/
├── api/                 # OpenAPI 自动生成的后端客户端（勿手改）
│   ├── core/
│   ├── models/
│   └── services/
├── app/                 # 组装层：可引下面所有层
│   ├── bootstrap/
│   ├── initialization/
│   ├── layout/
│   ├── lifecycle/
│   ├── router/
│   └── App.vue
├── core/                # 宿主基础设施与跨模块共享数据（不对插件公开）
│   ├── api/
│   ├── appearance/
│   ├── config/
│   ├── games/
│   ├── i18n/
│   ├── lifecycle/
│   ├── logs/
│   ├── navigation/
│   ├── notifications/
│   ├── plans/
│   ├── plugins/
│   ├── runtime/
│   ├── scripts/
│   ├── services/
│   ├── tasks/
│   ├── telemetry/
│   ├── types/
│   ├── ui/
│   ├── update/
│   └── websocket/
├── modules/             # 业务功能模块，跨模块只走 public 入口
│   ├── activity/
│   ├── desktop-session/
│   ├── devtools/
│   ├── games/
│   ├── history/
│   ├── home/
│   ├── logs/
│   ├── mascot/
│   ├── mystery/
│   ├── plan/
│   ├── plugin-center/
│   ├── queue/
│   ├── scheduler/
│   ├── scripts/
│   ├── settings/
│   ├── taskboard/
│   ├── theme-store/
│   ├── tools/
│   └── update/
├── plugin-panel/        # 插件边界层
│   ├── blocks/
│   ├── declarative/
│   ├── runtime/
│   ├── widgets/
│   ├── installHostRuntime.ts
│   ├── pluginControls.test.ts
│   └── pluginControls.ts
├── shared/              # 最底层通用积木（ui/ 对外对应 @auto-mas/ui）
│   ├── assets/
│   ├── composables/
│   ├── styles/
│   ├── ui/
│   └── utils/
├── desktopMascot.ts
├── desktopMascotMenu.ts
├── env.d.ts
├── localRdpPreview.ts
├── main.ts
└── remoteEntry.ts
```

完整分层与依赖边界见 [`ARCHITECTURE.md`](ARCHITECTURE.md)；插件前端接入见 [`docs/plugin/frontend-architecture.md`](../docs/plugin/frontend-architecture.md)。宿主通过 `host` 键注入 `@auto-mas/host`（导出 `usePanel`），`@auto-mas/ui` 与 `@auto-mas/blocks` 分别位于 `shared/ui/` 与 `plugin-panel/blocks/`。

## 安装依赖

推荐安装全局 [Vite+ (`vp`)](https://viteplus.dev/)，Node.js 版本由 `.node-version` 声明（当前 `24`），`vp` 会自动调用仓库声明的 Yarn 4。

```powershell
vp install --frozen-lockfile
```

如果 Electron 二进制下载缓慢或失败，可使用 npmmirror 镜像安装：

```powershell
$env:ELECTRON_MIRROR = "https://npmmirror.com/mirrors/electron/"
vp install --frozen-lockfile
```

## 开发调试

按需要选择以下三种方式之一。所有方式默认均以**开发环境**运行；需要验证生产行为时，显式设置 `AUTO_MAS_ENV=production`。

### 1. 完整桌面端（Electron + Runtime，推荐）

源码 Electron 默认通过 Runtime 的 `development` 模式监督当前检出，端口默认 `36164`（与正式安装版 `36163` 隔离，可同时运行）。Runtime 不会自动创建或同步 `.venv`，需先在仓库根目录准备 Python 环境：

```powershell
# 仓库根目录
uv sync --locked

# 进入 frontend/ 启动桌面端（Windows 首次会自动下载并校验缓存 Runtime）
Set-Location frontend
vp run dev
```

- 如需使用本地编译的 Runtime，在开发终端设置 `$env:AUTO_MAS_RUNTIME_EXE = '<path/to/auto-mas-runtime.exe>'` 覆盖默认缓存。该变量仅在源码启动、显式选择开发后端或使用本地验证包时生效。日常安装版使用随包 Runtime。
- `vp run dev`（与 `vp run dev:fullstack` 相同）会自动屏蔽宿主 IDE 可能注入的 `ELECTRON_RUN_AS_NODE`，使用 Rolldown 编译主进程并并行启动 Vite 与 Electron，后台持续运行 Electron 类型检查。
- 渲染层支持 Vite HMR；修改 Electron 主进程代码后需重启 Electron 生效。
- 默认通过 `AUTO_MAS_HTTP_PORT` 指定端口（1024–65535，默认 `36164`）；退出 Electron 时会经 Runtime 一并关闭后端进程树。如需多 worktree 并行预览，因 `vp run dev` 固定监听 Vite `5173`，请对第二个 worktree 使用 `vp run backend` + `vp run web -- --port <其他端口>`。

在 Apple Silicon Mac 上，先按照上述步骤准备源码依赖。开发环境需要包含 [Runtime #53](https://github.com/AUTO-MAS-Project/AUTO-MAS-Runtime/pull/53) 的 arm64 Runtime。进入对应版本的 AUTO-MAS-Runtime 源码目录，运行以下命令安装到个人工具目录，然后在主项目的 `frontend/` 运行 `vp run dev`。

```sh
mkdir -p ~/.local/bin
go build -o ~/.local/bin/auto-mas-runtime ./cmd/auto-mas-runtime
```

也可以用 `AUTO_MAS_RUNTIME_EXE` 指定已构建的可执行文件。建议把源码和工具放在后台作业可以读取的目录（例如 `~/Developer` 和 `~/.local/bin`）。Runtime 读取源码目录中已准备好的 `.venv`，两种源码启动方式共用源码目录里的配置和任务记录；Runtime 状态默认保存在开发版用户目录的 `auto-mas-runtime/` 子目录。此前试用过独立 profile 的用户可在旧版导出配置，再在新版导入。首次启动会校验并准备固定版本的 uv。

### 2. 独立后端 + 浏览器预览（无需 Runtime）

适合快速调试共享的 Vue 页面与 HTTP/WebSocket 交互（不启动 Electron，不覆盖 preload、原生窗口或 Runtime 监督）：

```powershell
# 终端一（frontend/ 目录）：启动独立后端，默认端口 36164
vp run backend

# 终端二（frontend/ 目录）：启动浏览器预览
vp run web
```

如需使用 80 等低端口，在两个终端手动指定端口启动：

```powershell
# 终端一（仓库根目录）
$env:AUTO_MAS_HTTP_PORT = '80'
uv run --locked python main.py

# 终端二（frontend/ 目录）
$env:AUTO_MAS_HTTP_PORT = '80'
vp run web
```

关闭浏览器标签页不会停止独立后端，由终端自行管理。

### 3. 独立后端 + 桌面端（仅调试前端）

希望前端重启不影响正在运行的后端时，在两个终端分别运行：

```powershell
# 终端一（frontend/ 目录）
vp run backend

# 终端二（frontend/ 目录）：只启动 Electron、Vite 与主进程编译
vp run dev:frontend
```

若 Vite 已启动，可用 `vp run electron-dev:frontend` 单独拉起 Electron。该入口传入 `--connect-existing-backend`（默认连接 36164，可用 `AUTO_MAS_HTTP_PORT` 覆盖），退出时只断开连接，保留后端及其运行中的任务。

## 常用命令

前端单测准入清单与 6 条禁止项见[前端测试指南](./TESTING.md)。

```powershell
vp run build       # 构建桌面端产物
vp lint            # Oxlint 静态检查（或 vp run lint）
vp lint --fix      # 自动修复 lint 问题（或 vp run lint:fix）
vp fmt             # Oxfmt 格式化（或 vp run format）
vp run typecheck   # Vue 渲染层类型检查与边界检查
vp test            # 运行 Vitest 单元测试（或 vp run test）
```
