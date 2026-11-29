# 插件本地联调、验证与发布

## 1. 本地源码联调

1. 将独立插件仓库克隆到主仓 `plugins/<插件目录>`（例如 `plugins/src_adapter`、`plugins/zzzod_adapter`），或将模板 `examples/script-adapter-template/` 复制到 `plugins/example_adapter/`。
2. 同 ID 本地源码包自动优先覆盖已安装的发行包；启动宿主后在插件中心启用即可。
3. 未发布的共用库同样可放在 `plugins/<库目录>`（`pyproject.toml` 的 `keywords` 含 `auto-mas-library`）；需先卸载共享环境里的同名发行包，修改后重启后端生效。

## 2. 按契约分层验证

### 2.1 主仓锁定 wheel 回归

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
yarn test src/components/declarative/ src/views/plugins/ConfigEditor.test.ts src/components/PluginUiMount.test.ts
yarn audit:i18n --check
yarn e2e --grep '@plugins'
```

### 2.2 双下游真实联调（防漂移门禁）

修改宿主插件协议、三层积木、声明式表单、`panel-sdk.js` / `panel-base.css` 或 `plugins/auto_mas_core/` 时，**不能只跑主仓 mock 或旧 wheel**，必须用本地最新下游源码跑通双基线：

- **无构建原生 L3 面板基线（`src_adapter`）**：

```powershell
$env:AUTO_MAS_HOST_SOURCE = (Get-Location).Path
$env:PYTHONPATH = "$((Get-Location).Path);$((Get-Location).Path)\plugins\src_adapter\src"
uv run --no-sync python -m pytest plugins/src_adapter/tests/ -v
```

- **可选 Vite 构建 + CSP + wheel 产物基线（`zzzod_adapter`）**：

```powershell
$env:AUTO_MAS_HOST_SOURCE = (Get-Location).Path
$env:PYTHONPATH = "$((Get-Location).Path);$((Get-Location).Path)\plugins\zzzod_adapter\src"
uv run --no-sync python -m pytest plugins/zzzod_adapter/tests/test_ui.py -v
```

提交验证记录时，需同时注明：宿主 commit SHA、下游插件 commit SHA，以及本次测试跑的是本地源码还是锁定 wheel。

### 2.3 本地 PR 预检

在主仓提交前运行：

```powershell
uv run --no-sync python scripts/pr_check.py
# 纯文档 / Skill / 测试 / CI 改动使用：
uv run --no-sync python scripts/pr_check.py --skip-changelog
```

## 3. 打包与发布

1. **构建前检查 wheel 内容**：运行 `python -m build` 后检查 `.whl` 归档，确认包含：
   - `i18n/{zh-CN,en-US,ja-JP}.json`
   - `ui/manifest.json` 及全部静态/构建产物（若含 L3 面板）
   - 元数据中 `Keywords` 含 `auto-mas-plugin` 与 `auto-mas-id:<id>`
2. **发布到 PyPI**：插件仓维护 `CHANGELOG.md`（标题格式 `## [版本] - 日期`），在 `pyproject.toml` 配置公开 `Changelog` 链接；发布 PyPI 后市场索引自动同步。
3. **主仓前端测试包（按需）**：
   ```powershell
   gh workflow run ci-package.yml --repo AUTO-MAS-Project/AUTO-MAS --ref dev -f alpha=true
   ```
4. 完整发版步骤见[插件发布指南](https://doc.auto-mas.top/plugin/start/publish.html)。
