# 联合求解输入构造（T06）

在线业务后端与启动修复（无业务后端）共用 `app/plugin/runtime/solver_input.py` 的同一构造内核，使插件中心批量变更、升级预检、同 SDK 热更和无后端启动修复在相同平台、发行源、目标 SDK 与插件集合下得到等价的 `solverInput` 及可展示插件条目。

## 两条等价入口

1. **在线后端 HTTP 入口**（仅本机回环客户端，`include_in_schema=False`）：
   - `POST /api/plugin/solver-input`
   - 请求体遵循 `SolverInputRequest` JSON；从当前 `Config.plugin_registry`、`Config.plugin_catalog`、`Config.setting.uv.preferred_mirror` 与磁盘元数据只读快照构造。
2. **启动修复本地只读 CLI 入口**（业务后端停机可用，零插件加载、零磁盘写入、不导入 `app.core`）：
   ```powershell
   python -m app.plugin.solver_input --data-root <DATA_ROOT> --repo-root <REPO_ROOT> --request <REQUEST_JSON>
   ```
   - 也可通过 `--catalog`、`--excluded`、`--uninstall`、`--target-sdk`、`--staged-source`、`--target-core-site`、`--platform`、`--python-version`、`--source` 等参数传入或覆盖请求字段。
   - 正常构造输出单个 JSON 对象并退出 `0`（`status = "ok"`）；输入无效、目标 SDK 失配或注册表/配置损坏时输出 `status = "error"` 并退出 `1`。

能力声明登记在 `res/runtime-capabilities.json`（`"solverInput": 1`）。

## 核心合并规则

- **实际 `auto-mas-core` 与 PEP 440 匹配**：读取实际安装环境（`actual_core_version`）或目标源码/提交（`source_core_version`）中的 `auto-mas-core` 版本，不沿用开发态自动顺延或环境变量覆写；显式 `target.sdkVersion` 与载体实际版本不一致时失败关闭。按 PEP 440 匹配目标并显式区分快速迭代期开发修订（`kind = "dev_revision"`，带 `.devN`）与发行 SDK（`kind = "release"`）。
- **已装插件与版本下限**：纳入所有已装发行插件（含已停用项），跳过核心与本地源码，默认保留 `>=<installedVersion>` 下限并与预置/补装 `minVersion` 取较大值。
- **预置、跨版本补装与撤包排除**：合并 T02 `catalog` 的 `presets`（首次安装或显式 `includePresets`）与 `migrations`（按只读配置扫描筛选命中的存量配置项或 `migrationSelection="all"`），合并并始终保留 `excludedVersions`（同步产出 `!=` 级 `exclusionConstraints` 与顶层 `requirements` 排除项）。
- **卸载同意与依赖者冲突**：未列入 `confirmedUninstalls` 的插件及其依赖一律保留。当用户选择的卸载项仍被任一保留插件通过 `Requires-Dist`（含穿透非插件共享库）或静态 AST 解析的 `requires -> provides_services` 直接/传递引用时，在 `uninstallConflicts` 列出全部依赖者与关系路径，并置 `readyToSolve = false`、保留该依赖不被静默移除。改选卸载项后重新构造时，继续保留目标 SDK、宿主约束、其余补装项与 `excludedVersions`。

相关契约见[跨进程交接契约（T01）](../runtime-operation-handoff.md)与[发行插件查询（T02）](./release-queries.md)。
