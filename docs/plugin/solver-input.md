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
   - 也可通过 `--catalog`、`--excluded`、`--uninstall`、`--target-sdk`、`--target-binding`、`--sdk-pin-policy`、`--staged-source`、`--target-core-site`、`--platform`、`--python-version`、`--source` 等参数传入或覆盖请求字段。
   - 正常构造输出单个 JSON 对象并退出 `0`（`status = "ok"`）；输入无效、目标 SDK 失配或注册表/配置损坏时输出 `status = "error"` 并退出 `1`。

能力声明登记在 `res/runtime-capabilities.json`（`"solverInput": 1`）。

两条入口都根据现役 venv 根目录中的 `auto-mas-managed-plugins.marker` 选择插件扫描布局。受管布局使用现役解释器的目录，旧布局按原有顺序读取 `plugins/pypi/site-packages` 和宿主目录。CLI 显式提供 `--plugins-site` 时，优先扫描指定目录。宿主 SDK 和依赖仍按目标载体解析。

## 核心合并规则

- **实际 `auto-mas-core` 与 PEP 440 匹配**：读取实际安装环境（`actual_core_version`）或目标源码/提交（`source_core_version`）中的 `auto-mas-core` 版本，不沿用开发态自动顺延或环境变量覆写；显式 `target.sdkVersion` 与载体实际版本不一致时失败关闭。按 PEP 440 匹配目标并显式区分快速迭代期开发修订（`kind = "dev_revision"`，带 `.devN`）与发行 SDK（`kind = "release"`）。
- **已装插件与版本下限**：纳入所有已装发行插件（含已停用项），跳过核心与本地源码，默认保留 `>=<installedVersion>` 下限并与预置/补装 `minVersion` 取较大值。
- **预置、跨版本补装与撤包排除**：合并 T02 `catalog` 的 `presets`（首次安装或显式 `includePresets`）与 `migrations`（按只读配置扫描筛选命中的存量配置项或 `migrationSelection="all"`），合并并始终保留 `excludedVersions`，由 Runtime 将排除项转换成 `!=` 约束。
- **卸载同意与依赖者冲突**：未列入 `confirmedUninstalls` 的插件及其依赖一律保留。当用户选择的卸载项仍被任一保留插件通过 `Requires-Dist`（含穿透非插件共享库）或静态 AST 解析的 `requires -> provides_services` 直接/传递引用时，在 `uninstallConflicts` 列出全部依赖者与关系路径，并置 `readyToSolve = false`、保留该依赖不被静默移除。改选卸载项后重新构造时，继续保留目标 SDK、宿主约束、其余补装项与 `excludedVersions`。

相关契约见[跨进程交接契约（T01）](../runtime-operation-handoff.md)与[发行插件查询（T02）](./release-queries.md)。

## 预检失败与依赖检查

- **目标源码与宿主约束**：默认采用生产绑定模式（`targetBinding = "bound"`），从匹配目标发行版本或提交的源码读取 `res/version.json`、`pyproject.toml` 与 `uv.lock`，也可使用 Runtime 暂存源码或目标 `site-packages`。指定提交时，暂存目录的实际 Git HEAD 必须匹配；省略发行版本时先从目标源码推断，再校验清单和降级。生产绑定模式下，若目标提交不可读、缺少可读的目标载体，或目标暂存/提交缺少 `res/version.json` 与锁定约束，即使请求附带显式 `target.sdkVersion` 或 `hostDependencies`/`hostConstraints` 也失败关闭，分别返回 `TARGET_HOST_METADATA_MISSING` 或 `TARGET_APP_VERSION_MISSING`，并统一附带 `queryIncomplete: true` 和 `retryable: true`。仅在开发手动覆写模式显式传入 `targetBinding = "explicit"`（CLI `--target-binding explicit`）时，才允许在缺少载体时凭显式 `target.sdkVersion`（结果 `sdk.source = "explicit"`）及 `hostDependencies`/`hostConstraints` 构造。
- **清单和配置读取**：发行清单须匹配本次操作的目标和原始升级起点。T02 返回 `missing` / `incomplete`、或随附 `res/version-plugins.json` 损坏/与目标不匹配时均停止构造并返回 `queryIncomplete: true` 与 `retryable: true`，可在查询或修复后重试。已有托管、计划或游戏配置损坏时返回 `CORRUPT_CONFIG`，保留原文件以便修复后重算。
- **停机后的依赖检查**：两条入口共用磁盘发行元数据与静态服务声明，并沿用依赖声明选中的 extras。卸载前无法静态确认相关服务时返回 `SERVICE_METADATA_INCOMPLETE`。已装包的本地构建号保留在展示和精确撤包排除中，范围约束采用对应的 PEP 440 公开版本。

## T07 交接与迁移

两条入口都返回以下可拼装为 T07 `RuntimeSolverInput` 的 `solverInput`。示例省略空列表之外的可选字段。

```json
{
  "schemaVersion": 1,
  "operationId": "01K9T1S000B2C3D4E5F6G7H8J9",
  "target": {
    "appVersion": "v5.10.0-beta.1",
    "sdkVersion": "5.10.0b1",
    "pythonVersion": "3.12.13",
    "platform": "win32-x64"
  },
  "sources": [{ "key": "pypi", "simpleUrl": "https://pypi.org/simple/" }],
  "hostDependencies": ["pydantic>=2"],
  "hostConstraints": [],
  "requirements": ["auto-mas-maa-adapter>=0.1.4"],
  "sdkPinnedPackages": ["auto-mas-maa-adapter"],
  "excludedVersions": {}
}
```

- Electron 在 `readyToSolve = true` 时加入实际现役基线 `baseline`。字段为 `appVersion`、`sdkVersion`，以及已有的 `sourceCommit`、`environmentDigest`、`installedPluginsDigest`、`revocationSnapshotDigest`。热更还要加入 Runtime 返回的受管 `stagedSourceDir`，并在 `target.targetSourceCommit` 携带该暂存目录对应的实际提交。CLI 的 `--staged-source` 是只读元数据来源，受管目录由 Electron 从同一操作的 Runtime 回执取得。拼装完成后由 `RuntimeClient.solveCandidate` 原子写入文件并发起求解。
- 请求可传 `target.sourceChannel`。两条入口都接受带 `key` 和 `simpleUrl` 的源对象以及旧 URL 列表，`--source` 仍可重复传 URL。旧 URL 使用已登记的镜像键或按地址派生的稳定键。源顺序保留，Runtime 据此记录逐源尝试的证据。
- `sdkPinnedPackages` 受快速迭代配套策略 `sdkPinPolicy` 控制（默认 `"auto"`，仅在目标 SDK 为预发布或开发修订时开启；也可显式设为 `"rapid_iteration"` 或 `"none"`）。开启时由发行清单与本轮保留、安装及升级的包求交，包含停用但保留的维护插件和本轮补装的维护插件，供 Runtime 核验实际锁定的 wheel 是否精确依赖目标 SDK；关闭时为空列表。撤包排除保存在 `excludedVersions` 中。
- 原先的 `solverInput.target.sdk` 诊断迁移到响应外层的 `sdk`。预览用的 `inputDigest`、`operationKind`、`originAppVersion` 和 `confirmedUninstalls` 也在外层。预览摘要不含操作编号，候选证据使用 Runtime 对整份交接输入计算的 `solverInputDigest`。
- 重算时传入原操作的 `operationId`。首次请求省略编号时自动生成 ULID。旧预览应使用原始请求重新构造，已落盘并关联候选证据的记录按交接契约重新预检。
- `readyToSolve` 表示 T06 已完成输入构造且没有卸载冲突。目标平台沿用 T07 已支持的 `win32-x64`、`linux-x64` 和 `linux-arm64`，其余平台会返回 `INVALID_PLATFORM`。
