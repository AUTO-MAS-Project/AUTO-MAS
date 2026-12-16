# 插件本地联调、验证与发布

插件前端规范见 [frontend-architecture.md](frontend-architecture.md)。

## 本地联调

- 插件源码直接放在主仓 `plugins/` 下：单包插件一个目录，多包仓库整仓放进去（发现时会展开 `packages/*`）。本地源码优先于已安装发行包，启动后在插件中心启用。
- 改插件前端后在插件 `frontend/` 运行 `node build.mjs`，重启后台生效，不需要打 wheel 或推 PyPI。
- 共用库也放 `plugins/` 下，`pyproject.toml` 的 `keywords` 含 `auto-mas-library`。
- SDK 版本读 `plugins/auto_mas_core/pyproject.toml` 的 `[project].version`，wheel 用发行元数据；开发期用 `.devN`。详见[插件环境变更](environment-changes.md)。

## 校验边界

1. 插件版本兼不兼容主程序，都不阻断宿主启动：不兼容或失败的插件只不挂载，宿主照常启动。
2. 不兼容一律由下游插件适配上游：不由宿主侧对下游做特殊兼容；修复宿主侧问题时要考虑对全部插件产生的影响。

## 打包与发布

1. 构建后检查 wheel 内容：
   - `i18n/{zh-CN,en-US,ja-JP}.json`（旧名 `zh_CN.json` / `en.json` / `ja.json` 仍兼容）
   - `ui/manifest.json` 及 `*.js` / `*.css` 产物，无 `.html`
   - `Keywords` 含 `auto-mas-plugin` 与 `auto-mas-id:<id>`
2. 插件仓维护 `CHANGELOG.md`，在 `pyproject.toml` 配置 `Changelog` 链接；打 tag 后 CI 构建 wheel 并发布到 PyPI，市场索引自动同步。
3. 测试与发布完整步骤见[插件发布指南](https://doc.auto-mas.top/plugin/start/publish.html)，主仓验证命令见 [scripts/README.md](../../scripts/README.md)。
