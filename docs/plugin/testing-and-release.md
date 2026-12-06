# 插件本地联调、验证与发布

插件前端的唯一规范与演进编号见 [frontend-architecture.md](frontend-architecture.md)；与本文或 `ui.md` 冲突时以架构文为准。

## 1. 本地源码联调

1. 将独立插件仓库克隆或目录联接到主仓 `plugins/<插件目录>`（例如 `plugins/maa_adapter`、`plugins/src_adapter`），或将模板 `examples/script-adapter-template/` 复制到 `plugins/example_adapter/`。
2. 同 ID 本地源码包自动优先覆盖已安装的发行包；启动宿主后在插件中心启用即可。
3. **开发态 SDK 版本**：源码开发环境（`is_development_environment()`）下，宿主通过 `effective_core_version()` 自动将预发布号顺延一版（例如 `v5.10.0-beta.1` → `v5.10.0-beta.2`），以便直接加载面向下一周期的新插件；如需模拟特定版本，可设置环境变量 `AUTO_MAS_DEV_CORE_VERSION`。
4. 修改插件前端后只需在插件 `frontend/` 运行 `node build.mjs` 生成 `src/<pkg>/ui/*.{js,css}` 并重启开发后端即可生效，**开发期无需打包 Python wheel 或推送 PyPI**。
5. 未发布的共用库同样可放在 `plugins/<库目录>`（`pyproject.toml` 的 `keywords` 含 `auto-mas-library`）；需先卸载共享环境里的同名发行包，修改后重启后端生效。

## 2. 按契约分层验证

### 2.1 主仓锁定 wheel 与宿主核心回归

主仓 CI 使用 `tests/requirements-plugins.txt` 锁定的已发布插件 wheel，确保主仓改动不破坏现有生态：

```powershell
uv sync --locked --group dev
uv run --no-sync python scripts/prepare_test_plugins.py

# 按契约跑宿主后端插件测试
uv run --no-sync python -m pytest `
  tests/api/test_generic_declarative_editors.py `
  tests/api/test_plugin_gateway.py `
  tests/api/test_plugin_frontend_mount.py -q

# 宿主前端单测、词表审计与隔离 E2E
Set-Location frontend
yarn test src/components/declarative/ src/host/PluginUiMount.test.ts src/views/configEditor/ConfigEditor.test.ts src/views/pluginCenter/PluginSettingsPage.test.ts src/router/index.test.ts
yarn audit:i18n --check
yarn e2e --grep '@plugins'
```

`yarn audit:i18n` 的输入分三层，后一层覆盖前一层同键：宿主 `res/i18n`（core）和主仓已有 `plugins/*/src/*/i18n`；`scripts/prepare_test_plugins.py` 按 `tests/requirements-plugins.txt` 装进 `.test-plugins` 的已发布锁定 wheel（锁表只在正式发版后更新）；`tests/plugin-i18n/` 审计叠加层只进审计、不进运行时，`I18nManager` 不得读取。叠加层是增量：只放锁定 wheel 尚未提供且当前宿主检出仍在引用的 `plugins.*` 键，禁止整包拷贝插件词表。锁表里没有的插件也只通过叠加层补宿主仍在用的键，不要把它们写进 `requirements-plugins.txt`。`manifest.json` 是来源锚定（`id`/`repository`/`commit`/`source`），不是锁表替代；CI 不拉取插件仓，真正生效的是提交进主仓的 JSON。跑词表门禁前仍须先执行 `prepare_test_plugins.py`，叠加层不能替代锁定 wheel。

「仍在引用」包括 `scriptMetadata` 等非 `t()` 字面量，不能只看审计是否报「源码缺 key」。某插件正式发版并更新锁表后，必须删掉叠加层里已被新 wheel 覆盖的键；若已无剩余增量，则删除其目录和 manifest 条目。

### 2.2 双下游真实联调（防漂移门禁）

修改宿主插件协议、原生挂载运行时（`src/host/`）、`@auto-mas/ui`、`@auto-mas/blocks`、声明式表单或 `plugins/auto_mas_core/` 时，**不能只跑主仓 mock 或旧 wheel**，必须用本地最新下游源码跑通双基线：

- **Vite + Vue 整页组合黄金基线（`maa_adapter`，含托管 / 账号 / `extra` 全屏子页 / 计划表）**：

```powershell
Set-Location plugins/maa_adapter/frontend
npx vue-tsc --noEmit
node build.mjs

Set-Location ../../..
$env:AUTO_MAS_HOST_SOURCE = (Get-Location).Path
$env:PYTHONPATH = "$((Get-Location).Path)\plugins\maa_adapter\src"
uv run --no-sync python -m pytest plugins/maa_adapter/tests/ -q
```

- **零构建原生面板基线（`src_adapter`）**：

```powershell
$env:AUTO_MAS_HOST_SOURCE = (Get-Location).Path
$env:PYTHONPATH = "$((Get-Location).Path)\plugins\src_adapter\src"
uv run --no-sync python -m pytest plugins/src_adapter/tests/ -v
```

- **界面三零实测门禁**：启动开发端并用 Playwright 或 Electron 打开插件各页面（托管 / 账号 / 独立子页 / 计划表），确认 **0 控制台报错、0 兜底回退横幅（`插件界面不可用`）、0 裸 i18n key**。

提交验证记录时，需同时注明：宿主 commit SHA、下游插件 commit SHA，以及本次测试跑的是本地源码还是锁定 wheel。

### 2.3 第一刀（CUT）相关验收

在 `frontend/` 运行 `yarn test src/host src/composables/useSaveQueue.test.ts`。`src/host/PluginUiMount.test.ts` 覆盖以下契约。

- 安装宿主运行时后，`globalThis.__AUTO_MAS_HOST__.host.usePanel` 可调用，原有注入键仍可用。
- 宿主注入的 `panel.saveConfig` 与 `usePanel(panel).saveConfig` 都经过同一条 `useSaveQueue`。
- 两个入口的并发保存按入队顺序执行，前一笔保存期间到达的写入也会执行。

CUT 的本仓验收是让 8 个带 `bridge.ts` 的插件仓**可以**删桥，各仓在 `MIG-*-01` 完成迁移。无桥 / 零构建仓与 `examples/demo15` 不当迁桥样本，也不纳入本波搬家必验收。

### 2.4 本地 PR 预检

在主仓提交前运行：

```powershell
uv run --no-sync python scripts/pr_check.py
# 纯文档 / Skill / 测试 / CI 改动使用：
uv run --no-sync python scripts/pr_check.py --skip-changelog
```

## 3. 打包与发布

快速迭代期，为每个受支持的宿主发行版本单独验证和发布配套插件包，并检查 wheel 的 `Requires-Dist` 是否用 `==` 锁定对应的 `auto-mas-core`。旧 SDK 仍受支持时，切换锁定版本的配套包应提升插件主版本号，旧 SDK 的修复沿用原版本线。

同版本后端热更使用 `release/<版本标签>`，例如 `release/v5.10.0-beta.1`。热更 PR 必须保持 SDK 源码、契约和版本。需要改动 SDK 时，随新版本发布整包及其配套插件。若要从旧版本线发布补丁整包，从最新标签对应的热更分支建立独立的准备分支，例如 `release/v5.9-stable`，再在准备分支上运行「准备发版」和「构建并发布应用程序」。

1. **构建前检查 wheel 内容**：运行 `python -m build` 后检查 `.whl` 归档，确认包含：
   - `i18n/{zh-CN,en-US,ja-JP}.json`（推荐名）。后端同时接受兼容名 `zh_CN.json` / `en.json` / `ja.json`
   - `ui/manifest.json` 及全部 `*.js` / `*.css` 产物（无 `.html` 残留）
   - 元数据中 `Keywords` 含 `auto-mas-plugin` 与 `auto-mas-id:<id>`
2. **发布到 PyPI**：插件仓维护 `CHANGELOG.md`（标题格式 `## [版本] - 日期`），在 `pyproject.toml` 配置公开 `Changelog` 链接；按插件仓库现有发版流打 tag 后 CI 自动构建 wheel 并发布到 PyPI，市场索引自动同步。
3. **主仓前端测试包（按需）**：
   ```powershell
   gh workflow run ci-package.yml --repo AUTO-MAS-Project/AUTO-MAS --ref dev -f alpha=true
   ```
4. 完整发版步骤见[插件发布指南](https://doc.auto-mas.top/plugin/start/publish.html)。
