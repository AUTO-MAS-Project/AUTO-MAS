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

## 发行件与旧档验收

环境变更方案尚在 [#2435](https://github.com/AUTO-MAS-Project/AUTO-MAS/issues/2435) 分阶段实施。发行件验收从实际发行源取得官方、第三方及旧档迁移样本，核对 wheel 的 `Requires-Dist` 是否支持实际目标 Core，固定宿主和合规规则提交，并记录构建、检查、发布及候选复核的同一制品摘要。快速迭代期对维护范围内的配套 wheel，另按发版要求核对 `auto-mas-core==<已验SDK>`。Windows、Linux 使用各自实际适配的制品，通用 wheel 可共用。源码联调、锁定旧 wheel 回归、候选通过和正式发行验收分别记录。影子检查（shadow check）与显式严格检查分别记录未运行、通过或失败。

预构建 wheel 工作流按平台上传 `plugin-compliance-<runner>-<run_attempt>`，其中的 `plugin-compliance.json` 记录完整 `host_commit`、平台、求解目标 `host_core_version` 和各文件的 SHA-256。默认发行模式从固定宿主提交的 Core `pyproject.toml` 静态声明读取版本；历史动态声明只读解析其原 `_version.py` 常量。用 `provenance[].path` 查 `artifact_coverage` 可见该文件每条规则的结果。未选中的平台变体连同摘要和原因记录在 `skipped_wheels`，未执行的动态探针可查 `runtime_skips`。发布核验时取 `provenance[].path` 或 `skipped_wheels[].path` 的最后一段作为文件名，按平台、文件名和完整摘要对照实际发行件。

默认 `shadow` 保留违规诊断，`enforce-strict` 遇违规返回 1，报告中 `blocked` 为真。工具故障或候选批次缺件、重名时，即使影子模式也返回 2，报告中 `tool_error` 为真。参数错误也返回 2。核验实际目标发行环境时，用 `--target-core-site <目录>` 读取其中 Core 的发行元数据，Check 会核对它和当前受信的宿主源码 SDK 是否一致。

市场维护方固定规则版本，按实际发布 wheel 的 SHA-256 复跑严格检查并签发收录证据。发行客户端执行版本、依赖、环境完整性、撤包和交接校验。独立 Check 用于开发、CI 与市场收录。

社区候选的原生工具、编译扩展、仅有字节码的模块和可明确识别的加壳入口会触发 BASE-S14。常规压缩后的 JavaScript 可以提交。市场维护方核实来源后使用 `--candidate-origin official` 标记官方制品，或使用 `--allow-artifact <SHA256> "<豁免原因>"` 批准特定 wheel。报告保留命中的制品路径、豁免原因和其他规则的检查结果。

SDK 契约变更合入 `dev` 并完成分号后，按宿主实际 SDK 版本验证并发布配套预发布包，再从发行源确认可下载、可从已装版本升级。旧 SDK 仍受支持时，新目标的插件主版本须提升，旧线继续维护。撤回旧包前核实每条受支持 SDK 线都有替代包。

准备发版时，按与主程序版本对应的发行 SDK 重新验证配套包。覆盖预置和迁移插件及旧档，在实际宿主检查面板保存回读、配置升级、任务和排序、账号引用与宿主消息。

将通过验收的宿主、Runtime、安装程序和 wheel 列入[支持表](acceptance/support-table.md)，附平台、版本、提交及各阶段制品摘要。阶段命令与状态口径见[发行件验收](acceptance/README.md)：`scripts/plugin_release_acceptance.py` 从 Simple 发行源核对精确 SDK、T04 `provenance` 摘要与已装版本升级，缺包归「待验收」。用这组发行件执行[四条路径和故障恢复验收](environment-changes.md#发行验收)后再启用新入口。

## 打包与发布

1. 构建后检查 wheel 内容：
   - `i18n/{zh-CN,en-US,ja-JP}.json`（旧名 `zh_CN.json` / `en.json` / `ja.json` 仍兼容）
   - `ui/manifest.json` 及 `*.js` / `*.css` 产物，无 `.html`
   - `Keywords` 含 `auto-mas-plugin` 与 `auto-mas-id:<id>`
2. 插件仓维护 `CHANGELOG.md`，在 `pyproject.toml` 配置 `Changelog` 链接；打 tag 后 CI 构建 wheel 并发布到 PyPI，市场索引自动同步。
3. 测试与发布完整步骤见[插件发布指南](https://doc.auto-mas.top/plugin/start/publish.html)，主仓验证命令见 [scripts/README.md](../../scripts/README.md)。
