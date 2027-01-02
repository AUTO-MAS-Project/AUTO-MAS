# 联合求解输入构造（T06）

Electron 在启动时直接整理本轮要求，运行期间通过业务后端取得业务快照。两个阶段均把完整的 `solverInput` 交给 Runtime 联合求解，由 Runtime 核验原生锁、候选环境和目标源码。

## 启动与修复

此时业务后端尚未启动。Electron 不需要旧版或目标版本的 Python 模块，也不调用本机业务接口。

- 首装和跨版本升级从已核验的发行预置读取目标 SDK、Python、平台和宿主约束。首装合并预置项，升级只追加原起点之后至目标版本的补装项。
- 同 SDK 热更接管先由 Runtime 核对暂存提交、实际 SDK 和宿主依赖声明。Electron 按操作编号和宿主摘要核对交接输入，仅复用目标身份、宿主依赖、约束和源。当前提交的加载下限来自该提交的项目声明。旧热更交接缺少宿主摘要时，先由 Runtime 用原求解证据和原生锁核对输入。已有安装缺少可用的宿主记录时，只能回用与当前提交相同、文件摘要校验通过的发行预置。
- Electron 只读插件登记、配置索引和发行包的 `dist-info/METADATA`。受管环境读取 venv，旧布局优先读取 `plugins/pypi/site-packages`。修复时按隔离或恢复结果选择目录。已装插件、停用项、补装要求、已确认的卸载选择和撤包结果按本轮状态重新合并。
- 启动时遇到无解，由桌面端使用本地插件条目和 Runtime 证据展示冲突。用户改选后重新求解。只有环境就绪后才启动业务后端。

## 运行期间与诊断

已就绪的本机业务后端通过 `POST /api/plugin/solver-input` 提供业务快照。该接口使用 `SolverInputRequest`，能力声明为 `res/runtime-capabilities.json` 中的 `solverInput: 1`。

开发时可单独运行以下命令诊断 Python 输入构造逻辑。桌面端启动和修复均不执行该命令。

```powershell
python -m app.plugin.solver_input --data-root <DATA_ROOT> --repo-root <REPO_ROOT> --request <REQUEST_JSON>
```

可通过 `--catalog`、`--excluded`、`--uninstall`、`--target-sdk`、`--staged-source`、`--target-core-site`、`--platform`、`--python-version`、`--source` 等参数覆盖请求字段。显式传入 `--plugins-site` 时优先扫描指定目录。成功时输出单个 JSON 对象并退出 `0`，输入无效、SDK 失配或配置损坏时退出 `1`。

## 核心合并规则

- **实际 `auto-mas-core` 与 PEP 440 匹配**：读取实际安装环境（`actual_core_version`）或目标源码/提交（`source_core_version`）中的 `auto-mas-core` 版本，不沿用开发态自动顺延或环境变量覆写；显式 `target.sdkVersion` 与载体实际版本不一致时失败关闭。按 PEP 440 匹配目标并显式区分快速迭代期开发修订（`kind = "dev_revision"`，带 `.devN`）与发行 SDK（`kind = "release"`）。对已确定的目标版本，预览和验包都按显式版本范围检查，允许范围内的开发版和预发布版。仅写包名、直接引用 URL 或仅在额外功能中声明 SDK，都不能证明兼容。
- **已装插件与版本下限**：纳入所有已装发行插件（含已停用项），跳过核心与本地源码，默认保留 `>=<installedVersion>` 下限并与预置/补装 `minVersion` 取较大值。
- **在线市场批次**先核对条目 ID、包名、插件名及展示版本，展示版本仅用于校验市场快照。新装按目标 SDK、宿主加载下限、目录下限和其他依赖联合选择最高可用版本，升级还须高于已装版本。首次预置、补装与在线选版时，Runtime 都让受维护插件的预发布版参与比较，其他依赖仍沿用 uv 的默认规则。确认页展示目标锁选中的实际版本。单独指定版本的非市场请求仍严格遵从指定版本。
- **游戏配置归属**由宿主在游戏插件成功启用时写入 `plugin_registry.yaml` 的 `info.config_types.game`，值为 `games.yaml` 索引使用的配置类名。启动检查按这份登记核对必需插件及其版本下限，在线预检和停机修复据此统计游戏数量。插件停用后仍可识别归属。同名的托管配置单独统计。旧档尚无对应登记时，沿用历史游戏类型映射，预检期间不加载插件或回写配置。
- **预置、跨版本补装与撤包排除**：合并 T02 `catalog` 的 `presets`（首次安装或显式 `includePresets`）与 `migrations`（原始升级区间内的全部节点，无需旧配置引用，目录中的其他可选专项不自动安装），合并并始终保留 `excludedVersions`，由 Runtime 将排除项转换成 `!=` 约束。
- **卸载同意与依赖者冲突**：本轮预置与区间补装均为必需约束。选择卸载必需项时即使没有依赖者也会返回 `required_by_release`，允许改选。未列入 `confirmedUninstalls` 的插件及其依赖一律保留。启动时按本地登记展示依赖者，并在目标锁仍包含卸载项时阻断换入。在线构造输入时，若用户选择的卸载项仍被任一保留插件通过 `Requires-Dist`（含穿透非插件共享库）或静态 AST 解析的 `requires -> provides_services` 直接/传递引用时，在 `uninstallConflicts` 列出全部依赖者与关系路径，并置 `readyToSolve = false`、保留该依赖不被静默移除。改选卸载项后重新构造时，继续保留目标 SDK、宿主约束、其余补装项与 `excludedVersions`。

相关契约见[跨进程交接契约（T01）](../runtime-operation-handoff.md)与[发行插件查询（T02）](./release-queries.md)。

## 预检失败与依赖检查

- **目标源码与宿主约束**：存在已验证的本地目标载体（Runtime 暂存源码或当前仓库中可读的目标提交）时，以该目标的 `res/version.json`、`pyproject.toml` 与 `uv.lock` 为准；请求附带不一致的 `pyprojectToml`、`uvLock` 或 `hostDependencies`/`hostConstraints` 时拒绝求解（`TARGET_HOST_METADATA_MISMATCH`）。宿主锁必须完整，约束按完整字符串排序后输出。发行预置和整包升级预检用同一份求解代码把插件迁移下限加入宿主约束，不会因此安装未选中的插件。重启接管时沿用随包完整约束，按目标随包表和宿主下限单独校验其中的迁移下限。相同目标、目录和基线应生成相同的原生锁，复核已准备的候选。尚不存在本地目标源码时（如检查更新、尚未下载目标版本），继续接受发行源提供的 `pyprojectToml`、`uvLock`、`target.sdkVersion` 以及旧入口的 `hostDependencies`/`hostConstraints`，但宿主文件必须与目标 `appVersion` 对应。Runtime 暂存源码已由 Runtime 钉住并核验提交，宿主直接读取其工作树，不调用系统 Git；只有当前仓库中的目标提交才按提交读取。省略发行版本时先从目标源码推断，再校验清单和降级。已验证的目标源码缺少 `res/version.json` 时返回 `TARGET_APP_VERSION_MISSING`；缺少宿主锁定约束（包括无法读取源码且没有足够的远端元数据）时返回 `TARGET_HOST_METADATA_MISSING`。两者均附带 `queryIncomplete: true` 与 `retryable: true`。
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
  "requirements": ["auto-mas-maa-adapter>=0.1.10"],
  "allowSdkRanges": true,
  "sdkPinnedPackages": ["auto-mas-maa-adapter"],
  "excludedVersions": {}
}
```

- Electron 在 `readyToSolve = true` 时加入实际现役基线 `baseline`。字段为 `appVersion`、`sdkVersion`，以及已有的 `sourceCommit`、`environmentDigest`、`installedPluginsDigest`、`revocationSnapshotDigest`。热更还要加入 Runtime 返回的受管 `stagedSourceDir`，并在 `target.targetSourceCommit` 携带该暂存目录对应的实际提交。CLI 的 `--staged-source` 是只读元数据来源，受管目录由 Electron 从同一操作的 Runtime 回执取得。拼装完成后由 `RuntimeClient.solveCandidate` 原子写入文件并发起求解。
- 请求可传 `target.sourceChannel`。两条入口都接受带 `key` 和 `simpleUrl` 的源对象以及旧 URL 列表，`--source` 仍可重复传 URL。旧 URL 使用已登记的镜像键或按地址派生的稳定键。显式源保留顺序，仍受 Runtime 的显式镜像策略约束。
- 自动选源时省略 `sources`，不要传空数组。随包预置中的单条默认 PyPI 源只用于发行构建，整包接管时移除，已核验的在线显式选源仍可复用。
- 支持 T14.16 的 Runtime 将求解和下载分开规划。`candidate solve` 按 `metadataOrder` 逐源隔离求解，`candidate prepare` 通过中继按 `artifactOrder` 下载锁定制品。主程序不会把回环地址或测速结果写入求解输入。
- 后端升级兼容性预检直接向各 HTTPS 上游执行 `uv pip compile`，与 T14.16 求解一样，HTTP 超时为 30 秒，单源上限为 90 秒。缺版本或仅当前可见版本无解时继续换源，明确约束冲突立即停止。所有源均缺版本才据此判定无解，混有网络故障或超时则提示检查未完成。
- 启用预检结果缓存时，内置源集合相同且仅顺序变化可复用解析结果。含自定义源时保留顺序，切换源集合也会重新求解。实际调用 uv 时仍按当前顺序逐源使用独立的临时缓存目录，避免前一源的元数据影响后一源。
- `sdkPinnedPackages` 由发行清单与本轮保留、安装及升级的包求交，包含停用但保留的维护插件和本轮补装的维护插件；`allowSdkRanges: true` 表示 Runtime 核验这些 wheel 的有效 `auto-mas-core` 版本要求是否包含本次固定的 SDK。旧输入缺省时仍要求精确依赖。撤包排除保存在 `excludedVersions` 中。
- 原先的 `solverInput.target.sdk` 诊断迁移到响应外层的 `sdk`。预览用的 `inputDigest`、`operationKind`、`originAppVersion` 和 `confirmedUninstalls` 也在外层。预览摘要不含操作编号，候选证据使用 Runtime 对整份交接输入计算的 `solverInputDigest`。
- 预检结果外层的 `installedPackages` 保存现装包规范名与版本，对照锁仅展示新增、变更和移除的包及插件数据影响。修复页读取本轮失败证据中的可选插件，将卸载选择交给启动主循环统一重算。
- 重算时传入原操作的 `operationId`。首次请求省略编号时自动生成 ULID。旧预览应使用原始请求重新构造，已落盘并关联候选证据的记录按交接契约重新预检。
- `readyToSolve` 表示 T06 已完成输入构造且没有卸载冲突。目标平台沿用 T07 已支持的 `win32-x64`、`linux-x64` 和 `linux-arm64`，其余平台会返回 `INVALID_PLATFORM`。
