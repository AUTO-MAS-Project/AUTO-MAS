# 插件本地联调、验证与发布

插件前端的唯一规范见 [frontend-architecture.md](frontend-architecture.md)；与本文或 `ui.md` 冲突时以架构文为准。

## 1. 本地源码联调

1. **统一放在主仓 `plugins/` 下**（不配置外部多路径）：单包插件仓库直接克隆或复制到 `plugins/<插件目录>`（例如 `plugins/maa_adapter`、`plugins/src_adapter`）；多包仓库（Monorepo，如 `AUTO-MAS-HSR-Adapter`、`AUTO-MAS-MaaFW`、`AUTO-MAS-SignFlow`）直接整仓克隆或复制到 `plugins/<仓库目录>`，宿主发现、源码监视与 `plugin_compliance_check.py --dev` 预检会自动展开 `plugins/<仓库目录>/packages/<子包>`，无需为子包逐个建目录联接。新建专项也可直接复制模板 `examples/script-adapter-template/` 到 `plugins/example_adapter/`。
2. 同 ID 本地源码包自动优先覆盖 `plugins/pypi/` 中已安装的发行包；启动宿主后在插件中心启用即可。需要只启用部分本地源码时，可通过 `AUTO_MAS_DEV_PLUGINS` 或 `.automas-dev-plugins.toml` 的 `plugins = [...]` 按子包目录名、`auto-mas-id` 或多包仓库目录名筛选（核心 SDK `auto_mas_core` 始终保留）。
3. **实际 SDK 版本**：源码宿主读取 `plugins/auto_mas_core/pyproject.toml` 的 `[project].version`，wheel 使用发行元数据。开发契约修订采用 `.devN`；不再从主程序版本推算，也不读取 `AUTO_MAS_DEV_CORE_VERSION`。登记、求解、环境记录和合规检查使用同一实际身份。合并修订分配与发行同步分别由 T20 #2520、T21 #2521 跟进，见[插件环境变更](environment-changes.md)。
4. 修改插件前端后只需在插件 `frontend/` 运行 `node build.mjs` 生成 `src/<pkg>/ui/*.{js,css}` 并重启开发后端即可生效，**开发期无需打包 Python wheel 或推送 PyPI**。
5. 未发布的共用库同样直接放在 `plugins/<库目录>` 或多包仓库的 `plugins/<仓库目录>/packages/<库目录>`（`pyproject.toml` 的 `keywords` 含 `auto-mas-library`）；需先卸载共享环境里的同名发行包，修改后重启后端生效。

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

### 2.3 宿主面板与保存队列回归

在 `frontend/` 运行 `yarn test src/host src/composables/useSaveQueue.test.ts`。`src/host/PluginUiMount.test.ts` 覆盖以下契约：

- 安装宿主运行时后，`globalThis.__AUTO_MAS_HOST__.host.usePanel` 可调用，原有注入键仍可用。
- 宿主注入的 `panel.saveConfig` 与 `usePanel(panel).saveConfig` 都经过同一条 `useSaveQueue`。
- 两个入口的并发保存按入队顺序执行，前一笔保存期间到达的写入也会执行。

### 2.4 本地 PR 预检

在主仓提交前运行：

```powershell
uv run --no-sync python scripts/pr_check.py
# 纯文档 / Skill / 测试 / CI 改动使用：
uv run --no-sync python scripts/pr_check.py --skip-changelog
```

### 2.5 发行件与旧档验收

环境变更方案尚在 [#2435](https://github.com/AUTO-MAS-Project/AUTO-MAS/issues/2435) 分阶段实施。发行件验收从实际发行源取得官方、第三方及旧档迁移样本，核对 wheel 的 `Requires-Dist` 是否支持实际目标 Core，固定宿主和合规规则提交，并记录构建、检查、发布及候选复核的同一制品摘要。快速迭代期对维护范围内的配套 wheel，另按发版要求核对 `auto-mas-core==<已验SDK>`。Windows、Linux 使用各自实际适配的制品，通用 wheel 可共用。源码联调、锁定旧 wheel 回归、候选通过和正式发行验收分别记录。影子检查（shadow check）与显式严格检查分别记录未运行、通过或失败。

预构建 wheel 工作流按平台上传 `plugin-compliance-<runner>-<run_attempt>`，其中的 `plugin-compliance.json` 记录完整 `host_commit`、平台、求解目标 `host_core_version` 和各文件的 SHA-256。默认发行模式从固定宿主提交的 Core `pyproject.toml` 静态声明读取版本；历史动态声明只读解析其原 `_version.py` 常量。用 `provenance[].path` 查 `artifact_coverage` 可见该文件每条规则的结果。未选中的平台变体连同摘要和原因记录在 `skipped_wheels`，未执行的动态探针可查 `runtime_skips`。发布核验时取 `provenance[].path` 或 `skipped_wheels[].path` 的最后一段作为文件名，按平台、文件名和完整摘要对照实际发行件。

默认 `shadow` 保留违规诊断，`enforce-strict` 遇违规返回 1，报告中 `blocked` 为真。工具故障或候选批次缺件、重名时，即使影子模式也返回 2，报告中 `tool_error` 为真。参数错误也返回 2。核验实际目标发行环境时，用 `--target-core-site <目录>` 读取其中 Core 的发行元数据，Check 会核对它和当前受信的宿主源码 SDK 是否一致。

市场维护方固定规则版本，按实际发布 wheel 的 SHA-256 复跑严格检查并签发收录证据。发行客户端执行版本、依赖、环境完整性、撤包和交接校验。独立 Check 用于开发、CI 与市场收录。

社区候选的原生工具、编译扩展、仅有字节码的模块和可明确识别的加壳入口会触发 BASE-S14。常规压缩后的 JavaScript 可以提交。市场维护方核实来源后使用 `--candidate-origin official` 标记官方制品，或使用 `--allow-artifact <SHA256> "<豁免原因>"` 批准特定 wheel。报告保留命中的制品路径、豁免原因和其他规则的检查结果。

SDK 契约变化合入前，核验可下载、可从已装版本升级的配套预发布包。旧 SDK 仍受支持时，新目标的插件主版本须提升，旧线继续维护；撤回旧包前核实每条受支持 SDK 线都有替代包。正式配套覆盖预置和迁移插件及旧档，在实际宿主检查面板保存回读、配置升级、任务和排序、账号引用与宿主消息。

将通过验收的宿主、Runtime、安装程序和 wheel 列入支持表，附平台、版本、提交及各阶段制品摘要。用这组发行件执行[四条路径和故障恢复验收](environment-changes.md#发行验收)后再启用新入口。

## 3. 打包与发布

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
