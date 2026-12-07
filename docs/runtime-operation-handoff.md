# 跨进程操作记录、原生锁与交接契约（v1）

- **跟踪议题**：主线 `#2435` / T01 `#2436`
- **对应 Runtime 契约**：`AUTO-MAS-Runtime/doc/契约补充-v1-增补3.md`（**C23–C28**，协议版本仍保持 Runtime protocol v1，不破坏既有 `hello` / NDJSON 事件语义与既有四个状态文件的严格 schema）
- **权威共享样例**：[`docs/fixtures/operation-handoff/`](./fixtures/operation-handoff/)（含 `manifest.json` 与 6 份样例，与 `AUTO-MAS-Runtime/testdata/handoff/` 字节级同源）
- **契约校验入口**：[`tests/core/test_operation_handoff_fixtures.py`](../tests/core/test_operation_handoff_fixtures.py)

---

## 1. 目标、范围与版本口径

### 1.1 目标与适用范围

本文档冻结 AUTO-MAS 侧跨 **Electron、AUTO-MAS-Runtime、Python 后端、Windows 安装程序（Inno Setup）** 四方的变更与交接契约，覆盖：

1. 首次初始化（`first_run`）；
2. 现存安装的无后端或启动期环境修复（`existing_install_repair`）；
3. 整包 / 跨 SDK 升级（`full_upgrade`）；
4. 同 SDK 源码热更新（`same_sdk_hot_update`）；
5. 在线插件批次（`online_plugin_batch`：安装 / 更新 / 卸载 / 组合修复）；
6. 写前意图与单文件回执归并、在线连续写冻结屏障、换入后统一未写入证明守卫、安装器空窗保护、异常崩溃重启接管、降级阻断、分阶段族基线核验、失败自动回滚与无后端修复页路由。

| Runtime 契约编号 | 本文对应章节 | 冻结内容 |
| --- | --- | --- |
| **C23** | 第 2 节 | 三方职责边界修订与 Runtime 对外能力定位 |
| **C24** | 第 2.2、3 节 | 统一操作编号、独立候选命名空间、跨进程操作记录、写前意图与单文件回执 schema、原生锁与安装器交接、读写权限矩阵 |
| **C25** | 第 4 节 | 操作阶段、四方能力声明、T02 分命令状态映射、T03 受控关闭鉴权与严格结算门禁 |
| **C26** | 第 5 节 | 在线批次与启动接管两条路径演练（连续写冻结屏障、SQLite 自包含快照、跨语言 `writeWatermark`、双时点、双还原执行者与恢复读取顺序） |
| **C27** | 第 6 节 | 重启辨认规则（版本集合 `{1}`、锁优先接管、权威降级源、写前归并、分阶段族基线、换入后统一未写入证明守卫）与全 17 阶段路由 |
| **C28** | 第 7 节 | 共享样例清单（含 `manifest.json` 与真实 `uv 0.12.3` 联合锁溯源）及跨仓库落点对照 |

### 1.2 协议版本演进规则

操作记录显式携带两个独立版本号字段：

- `schemaVersion`（支持集合 `{1}`）：操作记录 JSON 结构与核心字段语义版本。
- `handoffProtocol`（支持集合 `{1}`）：跨进程阶段机、写前意图、交接前提、锁语义与恢复规则版本。

演进约束：

1. **v1 内增量兼容**：允许追加可选字段、新增能力键或扩展开放集合；消费方必须按已知字段读取并忽略未知可选字段。
2. **非支持版本与畸形记录失败关闭**：凡 `schemaVersion ∉ {1}` 或 `handoffProtocol ∉ {1}`（含缺失、`0`、负数、非整数或 `> 1`）一律分类为 `unknown_handoff_protocol`；版本均在 `{1}` 内但缺少必填核心字段（如 `kind`/`stage`/`operationId`）一律分类为 `malformed_operation_record`。两者均**失败关闭且零删改现场**（见第 6.1 节）。
3. **破坏性演进**：凡变更既有必填字段语义、削弱换入前提或改动原生锁语义，必须递增 `schemaVersion` 或 `handoffProtocol`，并同步更新跨仓共享样例与契约测试。

### 1.3 SDK 版本与快速迭代期单独规则

- **精确等值约束**：所有外置插件包对宿主 SDK 的依赖必须声明精确等值约束 `auto-mas-core==<SDK>`（例如 `auto-mas-core==5.10.0b1`），禁止使用宽松区间绕过跨 SDK 校验。
- **发行版本号与 PEP 440 映射**：应用发行号（`appVersion`，严格满足 `vX.Y.Z` 或 `vX.Y.Z-beta.N`）与 Python 包 SDK 版本号（`sdkVersion`，遵循 **PEP 440**）严格一一映射（例如 `v5.10.0-beta.1` ↔ `5.10.0b1`、`v5.10.0-beta.2` ↔ `5.10.0b2`、`v5.9.0` ↔ `5.9.0`）；受管求解始终以精确 `sdkVersion` 为锚点。
- **快速迭代期 `.devM` 递进规则**：当同一公测周期内或开发联调期间 SDK 接口发生不兼容演进、但尚未发布新 beta 发行号时，允许以 PEP 440 开发版后缀 `.devM`（`M` 为正整数且严格单调递增，例如 `5.10.0b2.dev1` → `5.10.0b2.dev2`）递进；求解器对其同样按精确 `auto-mas-core==5.10.0b2.dev1` 约束处理，不得自动放宽至无后缀版本。生产发行态严格以 `res/version.json` 对应版本为准；开发源码态沿用 `effective_core_version` 与 `AUTO_MAS_DEV_CORE_VERSION` 口径。

---

## 2. 四方职责与读写权限矩阵（C23 / C24）

### 2.1 四方职责边界修订（C23）

| 参与方 | 明确职责 | 明确非职责 / 红线 |
| --- | --- | --- |
| **Electron** | 编排全流程、呈现影响预览与收集用户确认（在途任务策略 `wait`/`stop` 与显式卸载列表 `confirmedUninstalls`）；作为 `active.json` **单一主写者**，执行写前意图落盘（`attemptSeq`/`pendingIntent`）、消费回执并归档至 `history/<operationId>.json`；写入 `solver-input.json` 与 `installer-handoff.json`；路径 A 下携 `AUTO_MAS_DESKTOP_CONTROL_TOKEN` 发受控关闭请求；启动期优先完成 `active.json` 与安装器空窗辨认再放行清理或启动；整包升级交接安装器；提供**无后端修复页** | 不直接操控 `uv` / Python 环境目录或强杀进程树；不改写 `native.uv.lock` 原文；未完成操作接管辨认前不得触发旧 `recoverUpdateMaterials()` 或 `cleanup` |
| **AUTO-MAS-Runtime** | 使用受管固定版 `uv`（当前 `0.12.3`）执行联合求解、按源隔离暂存并原样保留 `native.uv.lock` 与 `evidence.json`；在 `runtime/candidates/<operationId>/` 独立命名空间准备/校验候选 venv 与暂存源码并执行原子换入与回滚；停稳态复核 `watermarkIntervalProven == true` 及跨语言 `writeWatermark` 或执行兜底/启动接管 WAL 合并快照备份；原子覆写单文件 `runtime-receipt.json`；无后端/`full_upgrade` 失败或停稳态回滚时执行 `runtime_quiescent` 数据还原并写 `restore-receipt.json`；管理受管后端进程树（Job Object）、`backend` / `mutation` 互斥锁及 4 项交接环境变量白名单注入 | **不代理业务 HTTP/WS 流量**；**不解读插件业务语义、市场规则或自主决策卸载任何插件**（卸载清单仅透传 `userDecisions.confirmedUninstalls`）；不修改业务配置内容（停稳态备份与故障时原样还原归档除外）；**不自更新** |
| **Python 后端** | 在线阶段经 HTTP 提供同轮联合求解输入内容（不直接写盘 `solver-input.json`）；用户确认后按 **T03 (`#2438` / PR `#2459`)** `ChangeGate`（`ownerId = "operation:<operationId>"`）执行 `change-drain` 停接单与排空，支持 `reason = "update_restart"` 与定时续跑锚点 `timedResumeFrom`；在线批次排空后全程持连续写冻结屏障（`writeFreezeBarrier`）计算 `preBackupWatermark`、以 `sqlite3.Connection.backup()` 打包、复算 `postBackupWatermark` 证明区间无写入并写 `backup-manifest.json`；新进程带操作号启动后加载插件、迁移配置并经 `/api/core/health` 上报严格结算就绪或失败阶段；受 `AUTO_MAS_RESTORE_MANIFEST` 触发时**在导入 `Config`、读取 `setting.yaml` 或打开任何 SQLite 数据库之前**执行 `python_pre_config` 还原并写 `restore-receipt.json` | 不拉起安装程序；不直接写 `active.json`；不绕过 Runtime 修改现网受管 venv |
| **Windows 安装程序**（Inno Setup） | 校验目标版本严格高于现装版本（拒降级）并确认旧 Electron 与旧后端已退出；安装全程持有不可继承的 `runtime-state/operations/installer.lock`；严格保留用户数据、操作记录及独立候选命名空间；完成文件覆盖后原子写出 `installer-receipt.json`、释放 `installer.lock`，并以 Inno `[Run] nowait` 拉起新版 Electron | 严禁删除、清空或改写 `config/`、`data/`、`history/`、`plugins/`、`runtime-state/operations/`、`runtime/candidates/<operationId>/` 以及 `backup/`；不获取或删除 `operation.lock` |

### 2.2 按文件与阶段读写权限矩阵（C24）

> 约定：`W` = 唯一主写（原子临时文件 + `fsync` + `replace`）、`W*` = 仅对应场景主写、`R` = 只读核验、`L` = 原生文件锁持有、`X` = 禁止写删。

| 路径（相对 `<app-root>`） | Electron | Runtime | Python | 安装程序 | 允许写入阶段与不变量 |
| --- | --- | --- | --- | --- | --- |
| `runtime-state/operations/active.json` | **W（唯一主写）** | R | R（可选） | R / **X（禁删禁改）** | 全生命周期由 Electron 推进（含 `attemptSeq` / `pendingIntent`）；结案后归档并移除活跃指针 |
| `runtime-state/operations/operation.lock` | **L（独占获取/释放）** | R / 协同检测（不抢占主写权） | X（不持有） | R（只读检测、保留；不获取、不删除） | 仅由当前活跃 Electron 编排进程以句柄亲和不可继承锁持有 |
| `runtime-state/operations/installer.lock` | R（启动门禁有界等待释放，不抢占） | R（只读检测） | X | **L（安装覆盖期独占持有）** | 安装覆盖期间阻断任何第三方 Electron 启动并发接管；写出 `installer-receipt.json` 后释放 |
| `runtime-state/operations/<operationId>/solver-input.json` | **W（文件写者）** | R（只读消费） | 经 HTTP 提供在线输入内容（不直接写盘） | **X（禁删禁改）** | `metadata_checking` / `solving` 开始前冻结，求解期间只读 |
| `runtime-state/operations/<operationId>/native.uv.lock` | R（核对哈希） | **W（唯一写者，原样写出）** | R | **X（禁删禁改）** | `solving` 阶段产出后**不可原地修改**；中继同步只改写临时副本 |
| `runtime-state/operations/<operationId>/evidence.json` | R（展示/诊断） | **W（唯一写者）** | R | **X（禁删禁改）** | `metadata_checking` / `solving` / 失败取证阶段写入，保留逐源原始尝试 |
| `runtime-state/operations/<operationId>/backup-manifest.json` | R（核对摘要） | **W***（仅 `runtime_startup` 或 `rebacked_up`） | **W***（仅在线批次 `python_online`） | **X（禁删禁改）** | 单文件原子覆写；须在归档 `testzip()` 验证、`fsync`、原子改名及水印区间证明后落盘 |
| `runtime-state/operations/<operationId>/runtime-receipt.json` | R（核对回执与归并） | **W（唯一写者）** | 禁止写删（仅允许只读诊断，不驱动业务） | **X（禁删禁改）** | 单文件原子覆写；绑定 `(operationId, attemptSeq, step)`，供崩溃后前置归并消费 |
| `runtime-state/operations/<operationId>/installer-handoff.json` | **W（旧 Electron 两次原子落盘交接意图与安装器身份）** | R（只读诊断） | 禁止写删 | R（核验目标版本、旧主进程与候选上下文） | 先写 `state = "spawning"`（`installerIdentity = null`）阻断抢占，spawn 后释放锁前补记 `state = "launched"` 与实际 `installerIdentity`（`graceWindowSeconds = 30`） |
| `runtime-state/operations/<operationId>/installer-receipt.json` | R（新版 Electron 接管必检，**绝不越权写入**；缺失时核验通过后补记到 `active.json`） | R（只读诊断） | 禁止写删 | **W（安装完成唯一写者）** | 单文件原子覆写；安装覆盖完成并落盘 `completedAt` 后、释放 `installer.lock` 前写出 |
| `runtime-state/operations/<operationId>/restore-receipt.json` | R（核对回执） | **W***（`executor = "runtime_quiescent"`：无后端/`full_upgrade` 失败还原及推荐停稳回滚） | **W***（`executor = "python_pre_config"`：经 `AUTO_MAS_RESTORE_MANIFEST` 在导入 `Config` 前还原） | **X（禁删禁改）** | 单文件原子覆写；必须先验归档与 `sqliteSnapshotSelfContained == true` 后才允许清旁车并写成功回执 |
| `runtime-state/operations/history/<operationId>.json` | **W（唯一写者，结算归档）** | R | 禁止写删（仅允许只读诊断，不驱动业务） | **X（禁删禁改）** | 仅在结算终态归档 |
| `runtime/candidates/<operationId>/{venv,repo,installer}/` | R（定位/核对摘要） | **W**（`venv/`、`repo/` 准备/换入/清理）；Electron 写 `installer/` 暂存包 | 禁止写删（仅允许只读诊断，不驱动业务） | **X（禁删禁改）** | T01 独立隔离命名空间，与旧 `repo.update-*` / `.frontend-updates/*` 零冲突 |
| `backup/AUTO-MAS-op-<operationId>.zip` | R（定位/核对摘要） | W*（停稳态）/ R（校验/还原） | W*（在线批次）/ R（还原） | **X（禁删禁改）** | 与 `backup-manifest.json` 同批生成，归档 SHA-256 写入 `active.json` |

---

## 3. 统一操作编号、隔离目录、写前意图、回执与原生锁（C24）

### 3.1 统一操作编号（`operationId`）

- 采用标准 **26 位 Crockford Base32 ULID**（高 48 位为毫秒级 Unix 时间戳，低 80 位为加密安全随机数）。
- 字符集严格为大写 `0123456789ABCDEFGHJKMNPQRSTVWXYZ`（排除 `I`、`L`、`O`、`U`），且**首字符必须 `<= '7'`**（确保 128-bit 无溢出）。
- 从发起元数据/求解开始直至业务就绪结算或回滚归档，Electron、Runtime、Python、安装程序四方全链路传递并关联同一个 `operationId`。

### 3.2 隔离目录布局与启动清理保护规则

操作交接文件集中存放在 `<app-root>/runtime-state/operations/` 下，与 Runtime 既有四个严格 schema 状态文件严格分离；T01 所有暂存候选（虚拟环境、暂存源码、安装包）统一收归 `runtime/candidates/<operationId>/` 独立命名空间，**不再使用**旧 `repo.update-*`（避免与 Runtime `internal/cleanup/cleanup.go:469` 冲突）和 `.frontend-updates/*`（避免与 Electron `updateStaging.ts:244` 冲突）：

```text
<app-root>/
├── runtime-state/
│   ├── backend.json                              # Runtime 既有严格 schema（不改动）
│   ├── mutation.json                             # Runtime 既有严格 schema（不改动）
│   ├── update.json                               # Runtime 既有严格 schema（不改动）
│   ├── environment.json                          # Runtime 既有严格 schema（不改动）
│   └── operations/                               # T01 跨进程操作记录域
│       ├── active.json                           # 当前活跃操作记录（Electron 单一主写）
│       ├── operation.lock                        # 跨进程句柄亲和不可继承排他锁
│       ├── installer.lock                        # 安装覆盖期不可继承排他锁（Installer 持有）
│       ├── <operationId>/
│       │   ├── solver-input.json                 # 联合求解冻结输入（Electron 落盘）
│       │   ├── native.uv.lock                    # uv 原生锁文件（Runtime 原样保留）
│       │   ├── evidence.json                     # 逐源原始尝试与故障证据（Runtime 写入）
│       │   ├── backup-manifest.json              # 单文件覆写：同批三目录备份清单与水印区间证明
│       │   ├── runtime-receipt.json              # 单文件覆写：Runtime 绑定 attemptSeq 的回执
│       │   ├── installer-handoff.json            # 旧 Electron 写出的安装交接上下文与宽限窗口
│       │   ├── installer-receipt.json            # 单文件覆写：安装程序覆盖完成回执
│       │   └── restore-receipt.json              # 单文件覆写：Runtime 或 Python 还原回执
│       └── history/
│           └── <operationId>.json                # 终态归档快照
├── runtime/
│   └── candidates/
│       └── <operationId>/                        # T01 独立候选隔离命名空间
│           ├── venv/                             # 独立候选虚拟环境
│           ├── repo/                             # 固定目标 Commit 暂存源码目录
│           └── installer/
│               └── AUTO-MAS-Setup.exe            # 整包升级安装包暂存位置
└── backup/
    └── AUTO-MAS-op-<operationId>.zip             # 同批三目录（config/data/history）自包含归档
```

**启动期与清理保护红线**：

1. Electron 启动时，**必须在调用既有 `recoverUpdateMaterials()` 或触发 Runtime `cleanup` 之前**完成 `runtime-state/operations/active.json` 的接管辨认（包括未知协议版本与畸形记录保全、以及安装器锁空窗检查）。
2. 当 `active.json` 处于活跃中、未知协议版本、畸形不可解析或尚未被当前进程取得所有权（unowned）时，Electron 清理逻辑与 Runtime `cleanup` 都必须**失败关闭、原样保留 `runtime/candidates/<operationId>/` 与 `runtime-state/operations/`**，严禁误删在途候选或交接现场。

### 3.3 `active.json` 字段规范、写前意图与单文件回执 Schema

所有时间戳均使用 UTC ISO-8601 `Z` 格式；路径字段均为相对 `<app-root>` 的 POSIX 斜杠路径（`processHandoff.*.executable` 为本机绝对可执行文件路径）。

- **哈希格式口径**：
  - `lock.sha256`：裸 64 位小写十六进制 SHA-256（直接对应 `native.uv.lock` 原始字节摘要，不带前缀）。
  - 侧车摘要与归档哈希（`baseline.*Digest`、`candidate.installerSha256`、`candidate.candidateDigest`、`backup.archiveSha256`、`backup.*Watermark`、`pendingIntent.expectedArtifactDigest`、`receipt.artifactDigest`）：统一使用 `"sha256:<64位小写hex>"` 前缀格式。
- **线上 `active.json` 字段 vs 共享样例信封字段区分**：
  - 下表字段属于**线上 `active.json` 运行期契约字段**。
  - 共享样例文件额外包含的顶层 `scenario`、`fixtureProvenance`、`lock.fixtureFile`、`restoreReadOrder`、`walkthroughSteps` 属于**仅样例使用的信封/演练元字段（fixture-only）**，线上 `active.json` 不写入也不依赖它们。

| 字段 | 类型 / 约束 | 语义说明 |
| --- | --- | --- |
| `schemaVersion` | `int`（支持集合 `{1}`） | 操作记录结构版本号 |
| `handoffProtocol` | `int`（支持集合 `{1}`） | 交接协议版本号 |
| `operationId` | `string`（26 位 ULID） | 全局唯一操作编号 |
| `attemptSeq` | `int`（单调正整数 `>= 1`） | 同一 `operationId` 内关键副作用步骤的尝试序号，用于回执防重放与陈旧回执剔除 |
| `pendingIntent` | `{ attemptSeq, step, targetStage, issuedAt, expectedArtifactDigest? } \| null` | 写前意图记录；派发关键副作用前写入，确认回执并推进阶段后清为 `null` |
| `kind` | 见第 4.1 节（5 项冻结枚举） | 本次操作类别 |
| `stage` | 见第 4.1 节（17 项冻结枚举） | 当前或最后抵达的阶段 |
| `status` | 见第 4.2 节（9 项冻结枚举） | 当前生命周期状态或终态结果 |
| `writer` | `"electron"` | 标识顶层文件唯一主写者 |
| `createdAt` / `updatedAt` | UTC ISO-8601 字符串 | 创建与最近一次原子提交时间 |
| `target` | `object` | 目标规格：`appVersion`、`originAppVersion`（发起前版本）、`lastSuccessfulAppVersion`（仅在严格业务就绪后推进）、`sdkVersion`、`pythonVersion`、`platform`、`targetSourceCommit`（40 位小写 hex）、`sourceChannel` |
| `baseline` | `object` | 发起操作时冻结的 6 项基线指纹：`appVersion`、`sdkVersion`、`sourceCommit`（40 位小写 hex）、`environmentDigest`、`installedPluginsDigest`、`revocationSnapshotDigest` 及 `capturedAt` |
| `lock` | `object \| null` | 求解成功时记录：`path`（`runtime-state/operations/<operationId>/native.uv.lock`）、`sha256`（裸 64 位小写 hex）、`sizeBytes`、`uvVersion`、`preservedVerbatim`（固定 `true`）、`generatedAt`；未产生可行解时固定 `null` |
| `candidate` | `object \| null` | 独立候选产物：`venvDir`（`runtime/candidates/<id>/venv`）、`stagedSourceDir`（`runtime/candidates/<id>/repo \| null`）、`installerPath`（`runtime/candidates/<id>/installer/AUTO-MAS-Setup.exe \| null`）、`installerSha256`、`candidateDigest`、`verifiedAt`；未准备时为 `null` |
| `userDecisions` | `object` | 用户确认项：`inFlightTaskPolicy`（`"wait"` \| `"stop"` \| `null`）、`confirmedUninstalls`（用户显式确认卸载列表，默认 `[]`）、`confirmedAt` |
| `backup` | `object` | 同批三目录备份记录：`executor`、`backupId`、`manifestPath`、`archivePath`、`archiveSha256`、`directories`（固定 `["config", "data", "history"]`）、`sqliteSnapshotSelfContained`、`sqliteSnapshotMethod`（`"sqlite_online_backup"` \| `"quiescent_wal_checkpoint_truncate"` \| `null`）、`preBackupWatermark`、`postBackupWatermark`、`writeWatermark`、`watermarkIntervalProven`（布尔值）、`completedAt`、`verifiedAtStop`（5 项枚举）、`restoreRequiredBeforeConfigLoad`（布尔值） |
| `processHandoff` | `object` | 进程交接身份：`changeGateOwnerId`（`"operation:<operationId>" \| null`）、`owner`（`{ pid, startedAt, executable }`）、`previousOwner`（旧 Electron `{ pid, startedAt, executable } \| null`）、`oldBackend`（`{ pid, startedAt, exitReason, timedResumeFrom, exitedAt, quiescentVerifiedAt? } \| null`）、`installer`（`{ pid, startedAt, executable, handoffPath, lockPath, graceWindowSeconds, launchedAt, completedAt, exitedAt, receiptPath, takeoverVerifiedByElectron?, takeoverVerifiedAt? } \| null`） |
| `failureEvidence` | `object` | 结构化结果与原始证据：`outcome`（7 项枚举）、`failedStage`（并集域）、`code`、`retryable`、`evidencePath`、`t02CatalogStatus?`、`t02YanksStatus?`、`t02QueryCommand?`、`t02QueryStatus?`、`sourceAttempts[]`（每项显式区分 `tool: "t02_cli" \| "uv"`、`source`、`exitCode`、可选 `t02JsonStatus`、`queryIncomplete`、`status`）、`missingPackages[]`、`conflicts[]`、`revokedPackages[]`、`excludedVersions`（`Record<string, string[]>`）、`recoveryResult`（4 项枚举） |

#### 单文件原子覆写布局、四份独立回执 Schema 与分类型推进条件

每种角色在 `<app-root>/runtime-state/operations/<operationId>/` 下采用**单文件原子覆写布局**（不生成多份按序号命名的历史回执文件），四类回执各自拥有独立必填字段 Schema 与**专属绑定及推进判据（严禁混用通用字段列表去校验全部回执）**：

| 回执文件 | 合法写者 | 必填字段 Schema | 绑定校验（不匹配一律拒收） | 推进 `active.json` 的充分必要判据 |
| --- | --- | --- | --- | --- |
| **`runtime-receipt.json`** | `runtime`（唯一写者） | `{ schemaVersion, operationId, attemptSeq, step, status ("succeeded" \| "failed"), outcome (必填：成功固定 "none"，失败取 failureEvidence.outcome), artifactDigest, writtenAt }` | `operationId == active.operationId`、`attemptSeq == active.attemptSeq`、`step == pendingIntent.step` | `status == "succeeded"`、`outcome == "none"` 且 `artifactDigest == pendingIntent.expectedArtifactDigest`（若该步存在预期摘要） |
| **`backup-manifest.json`** | `python`（`python_online`）或 `runtime`（`runtime_startup` / `rebacked_up`） | `{ schemaVersion, operationId, attemptSeq, executor, archivePath, archiveSha256, directories, sqliteSnapshotSelfContained, sqliteSnapshotMethod, preBackupWatermark, postBackupWatermark, writeWatermark, watermarkIntervalProven, completedAt }` | `operationId == active.operationId`、`attemptSeq == active.attemptSeq`、`archivePath` 指向本操作归档 `backup/AUTO-MAS-op-<operationId>.zip` | `sqliteSnapshotSelfContained == true`、`watermarkIntervalProven == true`、`preBackupWatermark == postBackupWatermark == writeWatermark`、`directories == ["config", "data", "history"]`，且磁盘归档真实 SHA-256 等于 `archiveSha256` |
| **`restore-receipt.json`** | `runtime`（`runtime_quiescent`）或 `python`（`python_pre_config`） | `{ schemaVersion, operationId, attemptSeq, executor ("runtime_quiescent" \| "python_pre_config"), manifestPath, archiveSha256, sqliteSnapshotSelfContainedVerified, sidecarsRemoved, status, writtenAt }` | `operationId == active.operationId`、`attemptSeq == active.attemptSeq`、`manifestPath` 与 `archiveSha256` 匹配 `active.backup` | `status == "succeeded"`、`sqliteSnapshotSelfContainedVerified == true`、`sidecarsRemoved == true`（且须在三目录还原核验后清理旁车） |
| **`installer-receipt.json`** | `installer`（**唯一写者**） | `{ schemaVersion, operationId, attemptSeq, targetAppVersion, status, completedAt, writtenAt }` | `operationId == active.operationId`、`attemptSeq == active.attemptSeq`、`targetAppVersion == active.target.appVersion` | `status == "succeeded"`、`completedAt` 非空，且接管现场 `currentAppVersion == active.target.appVersion` |

#### 写前意图（Write-Ahead Intent）四步顺序与单文件崩溃前置归并

为消除「副作用已落地但 `active.json` 未推进」以及「上一次尝试遗留的单文件陈旧回执误导新尝试」两类崩溃窗口，所有关键副作用步骤必须严格执行 4 步写前协议：

1. **写前落盘意图**：Electron 递增（或冻结当前）`attemptSeq`，在 `active.json` 中原子写入 `attemptSeq` 与 `pendingIntent = { attemptSeq, step, targetStage, issuedAt, expectedArtifactDigest? }` 并执行 `fsync` + 原子替换。
2. **执行器验绑执行**：执行器先校验接收到的 `(operationId, attemptSeq, step)` 与 `active.json` 一致，再执行磁盘副作用。
3. **单文件原子覆写绑定回执**：执行器完成副作用后，按上表对应回执的独立 Schema 原子覆写该角色的单个回执文件。
4. **按回执类型校验并推进**：Electron 按上表**对应回执类型的专属绑定与推进判据**核验通过后，再原子推进 `active.json.stage = targetStage` 并清空 `pendingIntent = null`。

**前置归并优先级（必须在进入第 6.2 节 17 阶段路由表之前执行）**：

- **陈旧回执剔除**：若磁盘上该角色的单文件回执满足 `receipt.operationId != active.operationId` 或 `receipt.attemptSeq < active.attemptSeq`，必须立即拒收，回退以磁盘真实事实为准。
- **事实优先级**：**磁盘真实目录身份与完整性校验** > **匹配 `(operationId, attemptSeq)` 的单文件绑定回执** > **`active.json.pendingIntent` / `stage`**。
- **三类可达单文件崩溃窗口演练**：
  - **窗口 1（`interrupted-handoff.json#cases.crashAfterSwapBeforeReceipt`）**：换入已完成、但单文件 `runtime-receipt.json` 尚未写出（`runtimeReceiptOnDisk = null`）。前置归并按磁盘真实身份（`diskSwapState = "new_candidate_active_previous_preserved"` 且现网摘要匹配 `expectedArtifactDigest`）直接推进至 `starting_backend`，不重复换入（`reexecuteSwap = false`）。
  - **窗口 2A（`interrupted-handoff.json#cases.staleRuntimeReceiptRejected`）**：单文件覆盖模型下，磁盘上仅残留上一次 `attemptSeq = 1` 的失败回执（`outcome = "swap_failed"`），第 2 次尝试尚未覆写即崩溃。前置归并拒收 `attemptSeq = 1`（`rejectedStaleAttemptSeq = 1`），核查磁盘仍为旧环境（`old_environment_intact`），回退 `verifying_handoff` 重试。
  - **窗口 2B（`interrupted-handoff.json#cases.matchingRuntimeReceiptAdvancesActive`）**：单文件 `runtime-receipt.json` 已被原子覆写为匹配 `attemptSeq = 2`、`status = "succeeded"`、`outcome = "none"`、`artifactDigest == expectedArtifactDigest` 的成功回执，但 Electron 尚未更新 `active.json` 即崩溃。前置归并消费该匹配回执并核对磁盘身份，直接推进至 `starting_backend`（`reexecuteSwap = false`）。

### 3.4 可执行原生锁与安装程序交接协议（C24）

| 锁层 | 锁名 / 对象 | 可执行平台原语 | 持有方与语义 |
| --- | --- | --- | --- |
| **第一层（Runtime 受管互斥锁）** | `backend` | Runtime 受管互斥机制 | 由 `backend supervise` 持有；保护现网运行中的后端进程树（Job Object）与活跃运行目录。换入临界区前必须确认进程退出且释放 |
| **第一层（Runtime 受管互斥锁）** | `mutation`（含 **`AcquireStaging`**） | Runtime 受管互斥机制 | 常规 `mutation` 与 `backend` 互斥；**`AcquireStaging`** 模式允许在 `backend` 锁仍被持有时并行准备与校验独立候选（`runtime/candidates/<operationId>/{venv,repo}/`），待进入 `swapping` / `rolling_back` 临界区时再要求升级为独占变更并确认 `backend` 锁空闲 |
| **第二层（跨进程操作交接锁）** | `runtime-state/operations/operation.lock` | **Windows**：`CreateFileW`（**`bInheritHandle = FALSE`**，`FILE_SHARE_READ \| FILE_SHARE_WRITE`，**禁止 `FILE_SHARE_DELETE`**）+ `LockFileEx(LOCKFILE_EXCLUSIVE_LOCK \| LOCKFILE_FAIL_IMMEDIATELY)` 锁定**固定字节区间 `offset = 0, length = 1`**；**POSIX**：`open(..., O_CLOEXEC)` + `flock(LOCK_EX \| LOCK_NB)` | 保证同一 `<app-root>` 任意时刻至多一个 Electron 编排实例推进 `active.json`；**句柄亲和、不可继承**（避免子进程意外继承锁句柄，规避 Windows Named Mutex 的线程亲和陷阱）。优雅退出时显式解锁并关闭句柄；进程崩溃由 OS 内核自动释放 |
| **安装覆盖期互斥锁** | `runtime-state/operations/installer.lock` | 同上不可继承文件锁（`bInheritHandle = FALSE` / `O_CLOEXEC`） | 由运行中的安装程序独占持有，阻断安装覆盖期间任何第三方新启动 Electron 并发接管 |
| **旧主程序退出探测互斥量** | `AppMutex=AUTO_MAS_Installer_Mutex` | Inno Setup（见 `res/packaging/AUTO-MAS.iss`） | 由**运行中的 Electron 持有**，使 Inno Setup 在覆盖安装文件前可靠检测旧主程序已退出（安装器自身的单实例互斥由 Inno `SetupMutex` 承担） |

**可执行安装程序交接流程（两次原子落盘）与两大 Windows 空窗封堵**：

1. **封堵锁空窗抢占（两次落盘 + 锁空窗保护，含 `cases.crashAfterInstallerSpawnBeforeIdentityWrite`）**：
   - **第 1 次落盘（spawn 前写意图，持有 `operation.lock` 与 `AppMutex`）**：旧 Electron 确认旧后端退出并记录 `oldBackend.exitedAt` 后，将自身身份写入 `processHandoff.previousOwner`、推进写前意图 `pendingIntent(step = "installer_handoff", targetStage = "verifying_handoff")`，并**在 spawn 安装程序之前**先原子持久化 `runtime-state/operations/<operationId>/installer-handoff.json`，写入 `state = "spawning"`、`operationId`、`attemptSeq`、`targetAppVersion`、`oldElectronIdentity`、`installerExecutable`、`handoffIssuedAt`、`graceWindowSeconds: 30` 与 **`installerIdentity: null`**，立即建立抢占阻断标记。
   - **拉起安装程序**：随后拉起位于隔离候选目录的安装程序：`AUTO-MAS-Setup.exe /OPERATIONID=<ULID> /TARGETVERSION=<vX.Y.Z[-beta.N]> /OLDOWNERPID=<pid>`。
   - **第 2 次落盘（spawn 后、释放锁前补记实际身份）**：安装程序成功创建进程后，旧 Electron **在释放 `operation.lock` 与 `AppMutex` 之前**再次原子覆写 `installer-handoff.json`，将 `state` 更新为 `"launched"` 并补记实际操作系统进程身份 `installerIdentity = { pid, startedAt, executable }`，随后才释放两把锁并退出。
   - **后续启动的抢占守卫**：**任何后续新启动的 Electron 获取 `operation.lock` 后**，必须立即重读 `active.json`、`installer-handoff.json`（无论 `state == "spawning"` 还是 `state == "launched"`）、`installer.lock`、`installer-receipt.json` 以及操作系统进程状态（`state == "launched"` 时查 `installerIdentity`；若旧 Electron 在 spawn 后、第 2 次落盘前崩溃导致 `state == "spawning"` 且 `installerIdentity == null`，对照 `cases.crashAfterInstallerSpawnBeforeIdentityWrite`，则以 `installer.lock`、`graceWindowSeconds` 宽限期与目标可执行路径共同判定）：只要 `installer.lock` 仍被占用、或 `installerIdentity` 进程仍存活、或处于 `state == "spawning"` / `graceWindowSeconds` 宽限期内且未观察到安装器确认退出或 `installer-receipt.json`，就**严禁发起并发重试、取消操作或拉起后端**（仅允许有界等待或直接退出）。
2. **安装覆盖与 `[Run] nowait` 语义**：
   - 安装程序复核 `TARGETVERSION > 已装版本` 且旧 Electron / 旧后端已退出后，独占获取不可继承的 `installer.lock`，完成覆盖安装并保留全部六类根目录（及 `backup/`），原子写出 `installer-receipt.json`（含 `completedAt`、`status = "succeeded"`），释放 `installer.lock`，最后经 Inno `[Run] nowait` 拉起新版 Electron。
   - **`[Run] nowait` 仅用于拉起新版 Electron**：交接成功与否**严格绑定于 `installer-receipt.json`**（或下方经完整校验后由 Electron 记入 `active.json` 的接管核验），**不以 `installer.exitedAt` 为判定依据**（因此真实 Windows 时序满足 `installer.completedAt < owner.startedAt <= installer.exitedAt`）。
3. **封堵「文件已覆盖但未写出 `installer-receipt.json`」空窗（对照 `cases.installerOverwrittenWithoutReceipt`，严格遵守唯一写者边界）**：
   - 若启动接管时观察到 `installer.lock` 已空闲、安装程序已退出、`installer-receipt.json` 缺失，但 **`currentAppVersion == target.appVersion`**：
     - 新版 Electron 校验安装文件与清单完整性（`res/version.json`、随包 Runtime 与主程序可执行文件均匹配 `target.appVersion`），并按阶段族 B 校验换入前 5 项旧环境基线完全匹配 `record.baseline`；
     - 全部通过时，**Electron 严禁越权写出 `installer-receipt.json`**（保持安装程序为该文件的唯一写者），而是在自身唯一主写的 **`active.json`（`processHandoff.installer.takeoverVerifiedByElectron = true`、`takeoverVerifiedAt`、`receiptPath = null`）** 中落盘经核验的接管记录，并直接推进 `active.json.stage = "verifying_handoff"`（**不得**因缺回执拒绝接管，更**不得**要求按严格 `>` 规则重新覆盖安装）；
     - 若文件损坏或不完整，则失败关闭转入无后端修复页（`status = "needs_repair"`）。

---

## 4. 阶段全集、四方能力声明与 T02/T03 对接（C25）

> 以下 `kind`、`stage`、`status` 属于 `runtime-state/operations/active.json` 的跨进程编排契约，严格区别于 Runtime NDJSON 协议既有的 25 个 `stage` 与 13 个 `state.status`。

### 4.1 操作类型 `kind`（5 项）与操作阶段 `stage`（17 项）

- **`kind`（5 项冻结枚举）**：`first_run`、`existing_install_repair`、`full_upgrade`、`same_sdk_hot_update`、`online_plugin_batch`。
- **`stage`（17 项冻结枚举）**：
  - **终态约定**：`cancelled` 与 `failed` **不属于 `stage` 枚举**；取消、中止、需修复、已回滚等终态结果统一由 `status` 承载，`stage` 保留发生该终态时最后抵达的阶段。

| `stage` | 主导方 | 含义与推进条件 |
| --- | --- | --- |
| `initialized` | Electron | 已生成 `operationId`、冻结初始上下文并开始操作 |
| `metadata_checking` | Electron / Runtime | 按 T02 分命令核验 `catalog` 与 `yanks`（不设独立替换包命令）；`incomplete` 或 `catalog=missing` 时置 `status = "needs_repair"` |
| `solving` | Electron / Runtime | 冻结 `solver-input.json` 并按源隔离执行受管 `uv` 联合求解，产出 `native.uv.lock` 原文或 `evidence.json` |
| `preview_ready` | Electron | 求解完成且已整理依赖变更与影响面数据，可呈现给用户 |
| `awaiting_confirmation` | Electron | 展示影响预览并等待用户确认 `inFlightTaskPolicy`（`wait`/`stop`）与 `confirmedUninstalls` |
| `draining_and_preparing` | Python / Runtime | 确认后 Electron 以 `ownerId = "operation:<operationId>"` 触发 `change-drain` 停接单并排空，同时 Runtime 持 `AcquireStaging` 并行准备与校验独立候选 |
| `backing_up` | Python（路径 A）/ Runtime（路径 B） | 路径 A 持连续 `writeFreezeBarrier` 完成前后水印校验与自包含打包；路径 B 停稳态执行 WAL 合并快照备份，写出 `backup-manifest.json` |
| `stopping_backend` | Electron / Runtime | 路径 A 由 Electron 携控制令牌发 `POST /api/core/close {"reason":"update_restart"}` 再向 Runtime 发 `stdin shutdown`；确认根进程与 Job 清空并释放 `backend` 锁，记录 `oldBackend.exitedAt` |
| `installer_handoff` | Electron / 安装程序 | 先写 `installer-handoff.json` 再释放锁交接安装器；安装器持 `installer.lock` 覆盖文件、写 `installer-receipt.json` 后以 `nowait` 拉起新版 Electron |
| `waiting_restart_handoff` | Electron | 候选已校验就绪，等待用户重启应用或下次启动接管换入 |
| `verifying_handoff` | Electron / Runtime | 停稳态复核换入三前提：旧进程退出与 `backend` 锁空闲（记录 `quiescentVerifiedAt`）、对应阶段族基线未漂移且候选/锁哈希完整、`watermarkIntervalProven == true` 且水印一致（否则强制 `rebacked_up`） |
| `swapping` | Runtime | 原子换入新候选环境（及可选匹配源码），保留旧环境副本并单文件覆写绑定 `attemptSeq` 的 `runtime-receipt.json` |
| `starting_backend` | Runtime | 注入 4 项操作交接监督环境变量拉起目标受管后端进程树并等待健康接口连通（与 `migrating_and_loading` 共用换入后未写入证明重启守卫） |
| `migrating_and_loading` | Python | 新后端按需执行配置前还原、加载必需插件、执行配置迁移并经 `/api/core/health` 上报严格结算就绪或失败阶段 |
| `settling` | Electron / Runtime | 满足**严格结算门禁**后推进权威 `initializedVersion` / `lastSuccessfulAppVersion`、清理保留旧副本与候选目录 |
| `rolling_back` | Runtime / Python | 换入或业务就绪失败后停失败后端、换回旧环境并在验证快照自包含后还原同批三目录与清 SQLite 旁车 |
| `completed` | Electron | 结算完成并归档至 `history/<operationId>.json`（`status = "ready"`） |

### 4.2 其余冻结枚举全集

| 字段 | 冻结枚举全集 | 说明 |
| --- | --- | --- |
| `status`（9 项） | `in_progress`、`waiting_confirmation`、`waiting_handoff`、`waiting_restart`、`ready`、`rolled_back`、`needs_repair`、`cancelled`、`aborted` | 承载进行中、等待态及各类终态结局 |
| `backup.executor`（3 项） | `none`、`python_online`、`runtime_startup` | 标识尚未备份、在线热备或停稳态备份执行方 |
| `backup.verifiedAtStop`（5 项） | `pending`、`reused`、`rebacked_up`、`created_quiescent`、`invalid` | 停稳态备份复核状态；`invalid` 表示校验失败或 WAL 合并不可证，严禁放行换入 |
| `processHandoff.oldBackend.exitReason`（3 项） | `normal`、`restart`、`update_restart` | 对齐 T03 退出原因枚举 |
| `failureEvidence.outcome`（7 项） | `none`、`unsolvable`、`query_incomplete`、`verification_failed`、`swap_failed`、`startup_failed`、`restore_failed` | 机器可读失败类别 |
| `failureEvidence.failedStage` | `null` \| 任意 `active.json.stage`（17 项） \| 任意 Python `/api/core/health` `failureStage`（`pre_config_restore`、`plugin_load`、`config_migration`、`business_start`） | 并集值域，精确锚定编排阶段或后端业务启动子阶段 |
| `failureEvidence.recoveryResult`（4 项） | `not_needed`、`restored_previous`、`kept_new_sdk_restored_data`、`needs_manual_repair` | 失败后的自动恢复结局 |

### 4.3 四方能力声明、受控关闭鉴权、环境变量过滤与严格结算门禁（C25）

#### 1. Runtime 能力声明与 `uv` 环境变量过滤

- **`version` 命令 `result.details.features`**（支持时为布尔值 `true`）：
  `operationHandoffV1`、`jointPluginSolve`、`isolatedCandidateSwap`、`quiescentBackupVerify`、`commitPinnedStaging`。
- **预留 `hello.capabilities`**（严格满足正则 `^[a-z0-9.]+$`，**禁用下划线**）：
  `operation.handoff.v1`、`candidate.solve.v1`、`candidate.swap.v1`、`backup.quiescent.v1`、`workspace.stage.commit.v1`。
- **受监督环境变量隔离要求（对齐 C20 / `internal/uv/runner.go`）**：
  Runtime 必须将以下 4 项交接环境变量全部登记至 `internal/uv/runner.go` 的 `canonicalSupervisionEnvironmentKey` 白名单中：**宿主环境中的同名变量（大小写不敏感）一律剥离**，仅允许 Runtime 按操作上下文显式注入：

| 环境变量 | 取值 / 示例 | 语义 |
| --- | --- | --- |
| `AUTO_MAS_OPERATION_ID` | `01K9T1B000A1B2C3D4E5F6G7H8` | 当前关联的跨进程操作编号 |
| `AUTO_MAS_START_REASON` | `"normal"` \| `"restart"` \| `"update_restart"` \| `"recovery"` | 标识本次启动原因（对齐 T03 业务启动语义） |
| `AUTO_MAS_TIMED_RESUME_FROM` | `2026-12-07T02:00:15Z` | 带时区的 UTC ISO-8601 基准时间，供 T03 定时任务引擎补算停接单窗口 |
| `AUTO_MAS_RESTORE_MANIFEST` | `<app-root>\runtime-state\operations\<id>\backup-manifest.json` | 仅当需要由 Python 执行 `python_pre_config` 还原时注入；须在 `main.py:304`（`from app.core import Config`）与 `setting.yaml`/SQLite 打开前执行 |

#### 2. Python 能力声明、T03 受控关闭鉴权与严格结算门禁

- **`res/runtime-capabilities.json` 扩展键**（正整数协议版本；未声明或 `< 1` 视为不支持）：
  `deferredBusinessStart`（已有 `1`）、`changeDrain`、`onlineSolverInput`、`onlineBatchBackup`、`preConfigRestore`、`businessReadyStage`、`updateRestartHandoff`。
- **`GET /api/core/health` 可选扩展字段**：
  `operationId` (`string | null`)、`businessStage` (`string | null`)、`failureStage` (`"pre_config_restore" | "plugin_load" | "config_migration" | "business_start" | null`)、`failureCode` (`string | null`)、`restoreStatus` (`"not_needed" | "pending" | "restored" | "failed" | null`)。
- **T03 (`#2438` / PR `#2459`) 精确接线与受控关闭鉴权**：
  - `ChangeGate` 的 `ownerId` 固定为 `"operation:<operationId>"`（写入 `processHandoff.changeGateOwnerId`）。
  - 在路径 A 关闭旧后端时，由**持有 `AUTO_MAS_DESKTOP_CONTROL_TOKEN` 的 Electron** 先核实 `ChangeGate.isDrained == true` 且在线备份完成，随后携带 `X-Auto-Mas-Desktop-Control` 请求头发送 `POST /api/core/close {"reason":"update_restart"}`：
    - 若收到 HTTP `403` / `409`（`change_not_sealed` / `change_not_drained`）：**严禁继续进入换入**，必须重新封门或继续等待排空 / 经用户同意升级为 `inFlightTaskPolicy = "stop"`；
    - 确认后端受理关闭后再向 Runtime 发送 `stdin shutdown`，同时完整保留 Runtime C21（无需持控制令牌的兜底关闭）与 C15（根进程已退出时跳过重复 `POST /api/core/close`）契约。
- **严格结算门禁（Strict Settlement Gate）**：
  从 `settling` 推进至 `completed` 并更新权威 `initializedVersion` / `lastSuccessfulAppVersion`，必须**同时满足**以下 5 项条件，缺一不可：
  1. `health.operationId == active.operationId`；
  2. `health.businessStatus == "ready"`；
  3. `health.businessStage == "ready"`；
  4. `health.failureStage == null`；
  5. `health.startupActivation == "active"`（仅在未启用延迟业务启动时允许 `null`）。
  - **严禁**仅凭 `health.ready == true` 或延迟启动尚未放行时的 `backgroundStatus == "ready"` + `startupActivation == "pending"` 提前结算或推进版本。

#### 3. 缺失能力时的失败关闭与受控降级

1. **核心必需能力缺失一律失败关闭**：Runtime 缺失 `operationHandoffV1` / `jointPluginSolve` / `isolatedCandidateSwap`，或需要执行 Python 配置前还原但 Python 未声明 `preConfigRestore`（且无法由 Runtime 执行 `runtime_quiescent` 还原）时，必须中止执行、保留现网环境并给出明确升级/修复引导。
2. **受控降级与语义边界声明**：当旧版 Python 尚未声明 `changeDrain` 或 `onlineBatchBackup` 时，不允许走路径 A 在线热备，必须显式退回**路径 B 停稳态路径**（以 `normal` / `restart` 方式关闭旧后端，再由具备 `quiescentBackupVerify` 的 Runtime 执行 `runtime_startup` 停稳备份），且**明确不保证 `timedResumeFrom` 定时任务无缝续跑**，须在确认页明示用户。

### 4.4 T02 (`#2437` / PR `#2428`) 分命令状态到交接语义的映射表

> **`unsolvable` 与 `query_incomplete` 边界**：
> - **`outcome = "unsolvable"`（`retryable = false`）**：适用于元数据与撤包查询均**完整**（`t02CatalogStatus == "ok"` 且 **`t02YanksStatus ∈ {"ok", "yanked"}`** 且全部查询源与求解源均 `queryIncomplete == false`）但联合求解无可行解的场景——包括无撤包时的常规冲突（对照 `unsolvable.json`）以及**已查清撤包、带入 `excludedVersions` `!=` 排除约束后仍无可行解**（对照 `cases.yankedCompleteUnsolvable`）。
> - **`outcome = "query_incomplete"`（`retryable = true`）**：严格用于未查完/输入不可用的场景（`catalog ∈ {"missing", "incomplete"}`、`yanks == "incomplete"` 或任意源 `queryIncomplete == true`）；**绝不得把已查清撤包排除后的真无解误归为 `query_incomplete` 重试，也不得把上游缺失或查询不完整误归为 `unsolvable`**。

| T02 子命令（`python -m app.plugin.release_query`） | 返回状态 | 交接与求解处置 |
| --- | --- | --- |
| **`catalog`** | `ok` | 发行清单（`presets` 与跨版本 `migrations`）完整，继续进入撤包检查与联合求解 |
| **`catalog`** | `missing` | **阻断本路径并报告发行清单缺失**：记 `outcome = "query_incomplete"`、`code = "RELEASE_MANIFEST_MISSING"`、`retryable = true`（对照 `cases.catalogReleaseManifestMissing`，**严禁归入 `unsolvable`**） |
| **`catalog`** | `incomplete` | 阻断路径（含网络失败、文件损坏、标签不符或 `reason = "invalid_input"`），记 `outcome = "query_incomplete"`、`retryable = true`，进入重试/修复页 |
| **`yanks`** | `ok` | 撤包查询**完整**且当前受检版本均未撤回，保留既有 `excludedVersions` 继续求解 |
| **`yanks`** | `yanked` | **完整查询下的有效撤包事实（不视为上游错误，也不属于 `query_incomplete`）**：将 `既往快照 ∪ 本轮新确认` 合并写入 `excludedVersions`，向受管 `uv` 下发精确 `!=` 排除约束（**同样门禁同时施加于新候选与回滚目标**）；若带入该排除集合联合求解后无满足目标 SDK 的可行解，必须判定为确定 **`outcome = "unsolvable"`**（`retryable = false`，对照 `cases.yankedCompleteUnsolvable`） |
| **`yanks`** | `incomplete` | 注册表损坏（`invalid_registry`）、输入异常（`invalid_input`）或官方索引未查清/超时：强制保留 `既往快照 ∪ 本轮新确认` 至 `excludedVersions`（对照 `query-incomplete.json`，`t02QueryCommand = "yanks"`），阻断求解、自动启动与自动还原，记 `outcome = "query_incomplete"`、`retryable = true` |

> **T02 CLI 退出码、`t02JsonStatus` 与 `uv 0.12.3` 退出码严格分离（对齐 `app/plugin/release_query.py:55` 实码）**：
> - `sourceAttempts[]` 每条记录必须以 `tool` 字段显式区分执行器（`"t02_cli"` 或 `"uv"`）：
>   - **`tool = "t02_cli"`**（`python -m app.plugin.release_query`）：实码仅在 JSON `status == "ok"` 时返回退出码 **`0`**；`status` 为 **`"yanked"`、`"missing"`、`"incomplete"`** 时**一律返回退出码 `1`**。调用方必须按 `t02JsonStatus` 分支处置（例如 `yanks` 返回 `exitCode = 1` + `t02JsonStatus = "yanked"` + `queryIncomplete = false` 时仍属完整查询，可继续把 `excludedVersions` 送入联合求解）。
>   - **`tool = "uv"`**（固定 `uv 0.12.3`）：`0` 表示求解成功；**该映射仅单向成立——当求解诊断已证明依赖无解（且全部源 `queryIncomplete == false`）时，原始退出码应为 `1`（`ExitStatus::Failure`）；但绝不得只看到退出码 `1` 就反推为无解**（`uv 0.12.3` `lock` 对读取发行物或依赖元数据失败同样返回 `1`，此类失败须标 `queryIncomplete = true`、`status = "artifact_read_failed"` 并归为 `outcome = "query_incomplete"`、`retryable = true`，严禁结算成 `unsolvable`，对照 `cases.uvExitOneArtifactReadFailed`）；**`2`（`ExitStatus::Error`）** 表示工具/CLI 错误（同样严禁判无解）。

> **T02 → T06 → T07 替换 wheel 核验分工（对齐已合入的 `#2428`）**：T02 **不提供**独立的求解前替换包查询子命令，只交付 `catalog` 清单与 `yanks` 撤包排除项；T06（`#2441`）将 `excludedVersions` 与目标 SDK、宿主约束及预置/补装要求合并为求解输入；**T07（`#2442` / Runtime `T15.2`）在 `uv` 联合求解完成后，直接对实际候选锁（`native.uv.lock`）中选中的 wheel 核验发行源、文件名、SHA-256 及锁定 wheel 元数据中的精确 `auto-mas-core==<SDK>` `Requires-Dist`**。

---

## 5. 两条端到端路径演练、连续写冻结屏障与恢复读取顺序（C26）

### 5.1 连续在线写冻结屏障、SQLite 自包含快照与跨语言 `writeWatermark`

#### 1. 路径 A 连续写冻结屏障（`writeFreezeBarrier`）

为彻底消除「拷贝文件入 ZIP 后、计算水印前发生写入导致归档与水印脱节，进而停机后被误判 `reused`」的数据窗口，路径 A（`executor = "python_online"`）必须对全部受保护写入者——包括 **`ChangeGate` 封门排空、`config_manager` 写入/触发器封门刷盘、`Downloads`/`FluxDown` 停写确认、插件 HTTP 写网关与开发热重载监视器封门、`History` 写入器暂停刷盘**——持有**单一、不可中断的连续写冻结屏障（`writeFreezeBarrier`）**，完整覆盖以下 4 步：

1. 在冻结屏障内对 `config/`、`data/`、`history/` 计算 **`preBackupWatermark`**；
2. 保持屏障不释放，执行 `sqlite3.Connection.backup()` 生成独立 SQLite 快照并拷贝全部受保护文件入暂存 ZIP，完成 `zipfile.testzip()` 校验、`fsync` 与原子改名落盘 `backup/AUTO-MAS-op-<operationId>.zip`；
3. **在释放屏障之前**重算 **`postBackupWatermark`** 并强制断言 **`preBackupWatermark == postBackupWatermark`**（证明归档内容、SQLite 快照与水印出自同一个零写入静止区间，记录 `watermarkIntervalProven = true`）；
4. 原子写出 `backup-manifest.json`（含 `writeWatermark = postBackupWatermark`、`preBackupWatermark`、`postBackupWatermark`、`watermarkIntervalProven`、`sqliteSnapshotSelfContained = true`、`sqliteSnapshotMethod = "sqlite_online_backup"`）。

**失败关闭规则（对照 `interrupted-handoff.json#cases.onlineBackupMutatedBeforeWatermark`）**：

- 只要 `preBackupWatermark != postBackupWatermark`、或 `watermarkIntervalProven != true`、或无法证明屏障连续不断开，Runtime 在 `verifying_handoff` **严禁判定 `reused`**（**即便停机后磁盘水印 `quiescentDiskWatermark` 恰好等于 `postBackupWatermark` 也必须拒绝复用**），必须强制在停稳态执行兜底重备（`allowReuseOnlineBackup = false`、`requiredVerifiedAtStop = "rebacked_up"`、`executor = "runtime_startup"`）。

#### 2. 停稳态 SQLite 自包含快照与旁车删除前置条件

- **停稳态备份（`executor = "runtime_startup"` 或 `verifiedAtStop = "rebacked_up"`）**：在确认旧后端根进程与 Job Object 完全清空后，执行 `quiescent_wal_checkpoint_truncate`（或等价验证的独立自包含快照）合并全部 WAL 脏页，前后水印一致（`watermarkIntervalProven = true`）再打包；若无法证明 WAL 已彻底合并并生成自包含快照，必须**失败关闭记 `verifiedAtStop = "invalid"`**，严禁放行换入，更严禁私自丢弃磁盘上的 `-wal` / `-shm` / `-journal`。
- **旁车删除硬前置条件**：恢复阶段只有在**先校验 `backup-manifest.json` 明确声明 `sqliteSnapshotSelfContained == true`、核验归档 SHA-256 一致、并完成三目录还原校验之后**，才允许删除目标目录中残留的 `-wal` / `-shm` / `-journal` 旁车文件。

#### 3. 跨语言确定性 `writeWatermark` 公式（Python ↔ Go 字节等价）

1. 扫描 `<app-root>` 下的 `config/`、`data/`、`history/` 三个目录，**按共享排除清单过滤**：
   `data/replays`、`data/history-capture`、`config/maafw_runtime_pool`、`config/maafw_agent_venvs`、`config/desktop-session`、`data/mfw`、`data/maafw_blobs`、`data/maafw_update_cache`、`*.maafw.log`、`*.project.log`、`config/upgrade-backup-state.json*`、`data/.upgrade-backup-migrating*`。
2. 保留所有活跃普通文件（**包含活跃 SQLite 主库及磁盘上当前存在的 `-wal` / `-journal` 文件字节**），将相对 `<app-root>` 路径统一规范化为 POSIX `/` 分隔的 UTF-8 字符串。
3. 按规范化相对路径的 **UTF-8 字节字典序**升序排序。
4. 对每个文件按 `<relpath>\0<sizeBytes>\0<sha256hex>\n` 逐行拼接（`\n` 结尾，`<sha256hex>` 为文件内容裸 64 位小写 hex），对完整字节流计算 SHA-256 并格式化为 `"sha256:<64位小写hex>"`。

### 5.2 路径 A：在线插件批次（对照 `online-batch-success.json`）

- 共享样例：[`docs/fixtures/operation-handoff/online-batch-success.json`](./fixtures/operation-handoff/online-batch-success.json)（`operationId`: `01K9T1B000A1B2C3D4E5F6G7H8`，溯源提交 `4a023c1c7a7df7bede6b724f87e07ee3d2c3199e`，`v5.10.0-beta.1` / `5.10.0b1`，Runtime 固定 `uv 0.12.3`）
- 关键不变量：
  1. `backup.executor = "python_online"`、`sqliteSnapshotSelfContained = true`、`preBackupWatermark == postBackupWatermark == writeWatermark`、`watermarkIntervalProven = true`；
  2. **`backup.completedAt`（`02:01:10Z`）严格先于 `processHandoff.oldBackend.exitedAt`（`02:01:14Z`）**；
  3. 停稳态核验 `watermarkIntervalProven == true` 且跨语言 `writeWatermark` 一致 → `verifiedAtStop = "reused"`（否则强制 `"rebacked_up"`，不可证自包含则 `"invalid"` 并中止）；
  4. **换入三前提**全部满足才放行 `swapping`。

```mermaid
sequenceDiagram
    participant E as Electron (主写 active.json)
    participant P1 as 旧 Python 后端
    participant R as AUTO-MAS-Runtime
    participant P2 as 新 Python 后端

    E->>P1: 1. 经 HTTP 获取求解输入，Electron 落盘 solver-input.json 与写前意图
    E->>R: 1. solving：受管 uv 0.12.3 按源隔离联合求解
    R-->>E: 产出 native.uv.lock (161900B 原样+SHA-256) 与证据
    E->>E: 2. 影响预览与用户确认 (policy=wait)
    par 并行排空与候选准备 (AcquireStaging)
        E->>P1: 2. 以 ownerId=operation:<id> 触发 change-drain 停接单并排空
        E->>R: 2. draining_and_preparing：准备 runtime/candidates/<id>/venv
    end
    P1->>P1: 3. backing_up (02:01:10Z)：持连续 writeFreezeBarrier 算 preWatermark -> sqlite_online_backup 打包 -> 算 postWatermark 证明一致 -> 写 backup-manifest.json
    E->>P1: 4. stopping_backend：携 X-Auto-Mas-Desktop-Control 发 POST /api/core/close (update_restart)
    E->>R: 4. 发送 stdin shutdown，Runtime 确认 Job 清空并释放 backend 锁 (02:01:14Z)
    E->>R: 5. verifying_handoff：复核三前提、watermarkIntervalProven=true 与跨语言 writeWatermark (reused/rebacked_up)
    E->>R: 6. swapping：写前意图 attemptSeq=1，原子换入新候选并覆写单文件 runtime-receipt.json
    R->>P2: 7. starting_backend / migrating_and_loading：注入 4 项交接环境变量 (AUTO_MAS_START_REASON=update_restart)
    P2-->>R: /api/core/health 满足严格结算门禁 (operationId/businessStatus/businessStage/startupActivation)
    E->>R: 8. settling / completed：结算同 operationId，清理旧环境并归档 history/
```

| 步骤 | `stage` | 主导方 | 样例时间 / 关键状态 | 说明 |
| --- | --- | --- | --- | --- |
| 1 | `solving` | `electron_and_runtime` | `lock.generatedAt = 02:00:08Z`，`uvVersion = 0.12.3` | 后端经 HTTP 提供整批输入，Electron 写 `solver-input.json` 与写前意图，Runtime 用固定 `uv 0.12.3` 联合求解并原样保存 `native.uv.lock` |
| 2 | `draining_and_preparing` | `python_and_runtime` | `changeGateOwnerId = operation:<id>`，`verifiedAt = 02:00:58Z` | 确认后触发 `change-drain` 按 `wait` 排空，同时 Runtime 持 `AcquireStaging` 并行准备 `runtime/candidates/<id>/venv` |
| 3 | `backing_up` | `python_online` | **`backup.completedAt = 02:01:10Z`**，`watermarkIntervalProven = true` | 持连续 `writeFreezeBarrier` 计算 `preBackupWatermark`、以 `sqlite_online_backup` 打包落盘、复算 `postBackupWatermark` 证明一致并写 `backup-manifest.json` |
| 4 | `stopping_backend` | `electron_and_runtime` | **`oldBackend.exitedAt = 02:01:14Z`** | Electron 携控制令牌发 `POST /api/core/close (update_restart)` 后发 `stdin shutdown`，Runtime 确认 Job 清空并释放 `backend` 锁 |
| 5 | `verifying_handoff` | `runtime_and_electron` | `verifiedAtStop = "reused"` | 停稳态复核候选摘要、锁哈希、`watermarkIntervalProven == true` 及跨语言 `writeWatermark` |
| 6 | `swapping` | `runtime` | `attemptSeq = 1` | 原子换入独立候选 venv，保留旧环境并覆写匹配 `attemptSeq = 1` 的单文件 `runtime-receipt.json` |
| 7 | `migrating_and_loading` | `python` | `AUTO_MAS_START_REASON=update_restart` | 新后端带 4 项监督环境变量启动，满足严格结算门禁全部 5 项条件 |
| 8 | `completed` | `electron_and_runtime` | `updatedAt = 02:01:42Z`，`status = "ready"` | 结算同一 `operationId`，清理保留旧环境并归档至 `history/01K9T1B000A1B2C3D4E5F6G7H8.json` |

### 5.3 路径 B：启动接管 / 整包升级（对照 `startup-handoff-success.json`）

- 共享样例：[`docs/fixtures/operation-handoff/startup-handoff-success.json`](./fixtures/operation-handoff/startup-handoff-success.json)（`operationId`: `01K9T1S000B2C3D4E5F6G7H8J9`，`v5.9.0` → `v5.10.0-beta.1` / `5.10.0b1`，`uv 0.12.3`）
- 关键不变量：
  1. 候选全部收归独立命名空间：`runtime/candidates/<id>/venv`、`runtime/candidates/<id>/repo`、`runtime/candidates/<id>/installer/AUTO-MAS-Setup.exe`；
  2. `backup.executor = "runtime_startup"`、`verifiedAtStop = "created_quiescent"`、`sqliteSnapshotSelfContained = true`、`sqliteSnapshotMethod = "quiescent_wal_checkpoint_truncate"`、`watermarkIntervalProven = true`；
  3. **真实 Windows 交接因果链**：
     `oldBackend.exitedAt`（`02:09:25Z`）< `installer.launchedAt`（`02:09:30Z`）< `installer.completedAt`（`02:10:01Z`）< `owner.startedAt`（`02:10:02Z`）<= `installer.exitedAt`（`02:10:03Z`），且 `owner.startedAt`（`02:10:02Z`）< `oldBackend.quiescentVerifiedAt`（`02:10:05Z`）< `backup.completedAt`（`02:10:12Z`）；
  4. 仅在通过严格结算门禁后，才推进权威 `initializedVersion` / `lastSuccessfulAppVersion` 至 `v5.10.0-beta.1`。

```mermaid
sequenceDiagram
    participant E1 as 旧 Electron (v5.9.0)
    participant R as AUTO-MAS-Runtime
    participant I as Windows 安装程序
    participant E2 as 新版 Electron (v5.10.0-beta.1)
    participant P2 as 新 Python 后端

    E1->>R: 1. stopping_backend：保存 originAppVersion 与独立候选，关闭旧后端
    R-->>E1: 确认旧后端退出，记录 oldBackend.exitedAt (02:09:25Z)
    E1->>I: 2. installer_handoff：先落盘 spawning 意图(grace=30s) -> 拉起安装器 (02:09:30Z) -> 补记 launched+PID 后释放锁退出
    I->>I: 持 installer.lock 覆盖安装，保留六类根目录及 backup/，写 installer-receipt.json (completedAt=02:10:01Z) 并释放锁
    I->>E2: 以 nowait 拉起新版 Electron (owner.startedAt=02:10:02Z，安装器 exitedAt=02:10:03Z)
    E2->>R: 3. verifying_handoff：核验 installer-receipt、取 operation.lock、按阶段族 B 核验 5 项旧环境，记录 quiescentVerifiedAt (02:10:05Z)
    E2->>R: 4. backing_up：停稳态 WAL 合并快照并备份三目录 (completedAt=02:10:12Z, watermarkIntervalProven=true, created_quiescent)
    E2->>R: 5. swapping：核对候选/锁/备份后原子换入候选 venv 与 repo，覆写 attemptSeq=1 回执
    R->>P2: 6. starting_backend / migrating_and_loading：启动新版后端并验证严格结算门禁
    E2->>R: 7. settling / completed：业务就绪后推进 initializedVersion / lastSuccessfulAppVersion=v5.10.0-beta.1 并清理归档
```

| 步骤 | `stage` | 主导方 | 样例时间 / 关键状态 | 说明 |
| --- | --- | --- | --- | --- |
| 1 | `stopping_backend` | `electron_and_runtime` | **`oldBackend.exitedAt = 02:09:25Z`** | 旧 Electron（`v5.9.0`）保存 `originAppVersion` 与独立候选，关闭旧后端并确认退出 |
| 2 | `installer_handoff` | `electron_and_installer` | **`launchedAt = 02:09:30Z` → `completedAt = 02:10:01Z` → `exitedAt = 02:10:03Z`** | 先写 `installer-handoff.json`（含 `installerIdentity` 与 `graceWindowSeconds = 30`）再释放锁退出；安装器持 `installer.lock` 覆盖、写 `installer-receipt.json`、释放锁后以 `nowait` 拉起新版 Electron |
| 3 | `verifying_handoff` | `electron_and_runtime` | `owner.startedAt = 02:10:02Z`，**`quiescentVerifiedAt = 02:10:05Z`** | 新版 Electron（`v5.10.0-beta.1`）核验 `installer-receipt.json` 并获取 `operation.lock`，按阶段族 B 核对 5 项旧环境基线，Runtime 复核停稳态 |
| 4 | `backing_up` | `runtime_startup` | **`backup.completedAt = 02:10:12Z`**，`watermarkIntervalProven = true` | 停稳态执行 WAL 合并自包含快照并备份三目录，记 `created_quiescent` |
| 5 | `swapping` | `runtime` | `attemptSeq = 1` | 复核候选摘要、原生锁哈希与备份清单均通过后原子换入 `venv` 与 `repo`，覆写 `runtime-receipt.json` |
| 6 | `migrating_and_loading` | `python` | `sdkVersion = 5.10.0b1` | 新版后端启动，加载必需插件、执行配置迁移并满足严格结算门禁 |
| 7 | `completed` | `electron_and_runtime` | `lastSuccessfulAppVersion = v5.10.0-beta.1` | 业务就绪后才推进权威 `initializedVersion` 与 `lastSuccessfulAppVersion`，清理旧副本并归档 |

### 5.4 双还原执行者与四类失败恢复数据读取顺序

数据还原支持两个明确分工的执行者，均单文件原子覆写 `restore-receipt.json`：

- **`runtime_quiescent`（Runtime 执行）**：用于无后端场景、`full_upgrade` 失败进入无后端修复页前的数据还原，亦为停稳态普通批次回滚及「换入后疑似写脏中断」的推荐默认路径。
- **`python_pre_config`（Python 执行）**：当通过 `AUTO_MAS_RESTORE_MANIFEST` 注入给重启后的 Python 后端执行时，还原入口**必须钉死在 `main.py:304`（`from app.core import Config`）、日志/Sentry 读取 `setting.yaml`（`main.py:327`）以及任何 SQLite 打开动作之前**。

| 失败场景 | 恢复目标与硬约束 | 强制 6 步执行与数据读取顺序 |
| --- | --- | --- |
| **1. 普通插件批次失败或疑似写脏中断**（`online_plugin_batch`，对照 `failedSwapRollbackReadOrder` 与 `crashWhileStartingBackendAfterMigrationWrite`） | 换回旧环境并完整恢复同批数据；设置 `backup.restoreRequiredBeforeConfigLoad = true`，结局记 `recoveryResult = "restored_previous"` | 1. `stop_failed_backend_and_confirm_job_empty`<br>2. `swap_previous_runtime_environment_back`<br>3. `verify_backup_archive_and_sqlite_snapshot_self_contained`（校验归档哈希与 `sqliteSnapshotSelfContained == true`）<br>4. `restore_same_batch_config_data_history_before_config_import_or_db_open`（在导入 `Config` 或打开 DB 前还原同批三目录，写 `restore-receipt.json`）<br>5. `remove_stale_sqlite_wal_shm_journal_sidecars_after_verified_restore`（仅在还原校验通过后清残留 `-wal` / `-shm` / `-journal`）<br>6. `start_restored_backend_and_verify_business_ready` |
| **2. 同 SDK 热更新失败**（`same_sdk_hot_update`） | 恢复旧源码提交、匹配旧环境与同批数据，并**记录跳过本次失败的 `targetSourceCommit`** 防止循环热更 | 同上 1 → 成对换回旧源码与匹配旧环境 → 3（校验自包含快照）→ 4（配置导入前还原三目录）→ 5（验证后清 SQLite 旁车）→ 持久化跳过失败提交 → 6（重启旧后端并复验业务就绪） |
| **3. 整包 / 跨 SDK 升级失败**（`full_upgrade`，对照 `startup-handoff-success.json#restoreReadOrder`） | **保留新版主程序与新 SDK，严禁降级主程序**；不推进 `initializedVersion` / `lastSuccessfulAppVersion`；若迁移已写盘或无未写入证明则由 `runtime_quiescent` 还原同批数据（`recoveryResult = "kept_new_sdk_restored_data"`）后进无后端修复页 | 1. `stop_failed_backend_and_confirm_job_empty`<br>2. `keep_new_app_and_new_sdk_without_downgrade`<br>3. `verify_backup_archive_and_sqlite_snapshot_self_contained`<br>4. `runtime_quiescent_restore_same_batch_config_data_history_if_migration_wrote`<br>5. `remove_stale_sqlite_wal_shm_journal_sidecars_after_verified_restore`<br>6. `open_backend_free_repair_page_for_new_sdk_resolve` |
| **4. 撤包场景（`revokedPackages` / `excludedVersions`）** | **严禁以已被撤回的旧包版本恢复或回退**；`incomplete` 时保留 `既往 ∪ 新确认` 排除集合 | 若回退目标或当前环境命中已确认撤包，中止回退到被撤旧包，转入带 `excludedVersions`（`!=` 约束）重解或进入无后端修复页 |

---

## 6. 重启辨认规则与按阶段定位应重试点（C27）

每次 Electron 启动（含常规重启、崩溃重启、安装器拉起）在放行后端启动或运行任何清理器前，必须严格按以下 5 步守卫顺序执行判定：

### 6.1 五步强制判定守卫（与 Runtime C27 逐条对齐）

1. **支持版本集合 `{1}` 与畸形记录判定（最优先，失败关闭且零删改）**
   - 检查 `schemaVersion ∈ {1}` 且 `handoffProtocol ∈ {1}`（严格正整数）。只要任一字段缺失、非整数、`<= 0` 或 `> 1`（对照 `unknownSchemaVersionOnly` 与 `unknownHandoffProtocolOnly`），立即分类 `unknown_handoff_protocol`、`action = "fail_closed_preserve_all"`、`retryStage = null`。
   - 版本均在 `{1}` 内但缺少必填核心字段（如 `kind`/`stage`/`operationId`，对照 `malformedKnownVersionRecord`），立即分类 `malformed_operation_record`、`action = "fail_closed_preserve_all"`、`retryStage = null`。
   - **零删改红线**：两种分类下 `mutateOrDeleteRecord = false`、`mutateOrDeleteCandidate = false`，并阻断 `recoverUpdateMaterials()` 与 `cleanup`。

2. **锁优先接管（Lock-First Takeover）、安装器空窗检查与所有者身份分类**
   - 先尝试以非阻塞排他方式获取并**持续持有** `operation.lock`（获取失败则无条件拒绝接管）。
   - 取得 `operation.lock` 后立即重读 `active.json`、`installer-handoff.json`、`installer.lock` 与 `installerIdentity` 进程状态：若安装器仍持锁、仍存活或处于 `graceWindowSeconds` 宽限期内且无退出/回执确认，立即阻断并发重试、取消或后端启动（有界等待或退出）。
   - 确认无在途安装后，再读取 `processHandoff.owner` 的 PID 与进程启动时间做身份分类：`owner_exited`、`pid_reused`（`ownerPidActualStartedAt > owner.startedAt`，对照 `interruptedAtVerifyingHandoff`），或 `lock_identity_inconsistent`（失败关闭）。

3. **权威降级阻断**
   - 将当前运行主程序版本 `currentAppVersion` **仅与 Electron 维护的权威业务就绪版本 `<data-root>/config/frontend_config.json` 中的 `initializedVersion` 比对**（对照 `downgradeBlockedRecord`：`v5.9.0 < v5.10.0-beta.1`）。
   - **严禁误用 Runtime 状态**：Runtime 的 `runtime-state/environment.json` 中 `lastSuccessful` 只反映运行环境准备成功，**不代表业务配置迁移与插件就绪**，不得作为降级阻断的权威数据源。

4. **前置回执与磁盘事实归并（Pre-Routing Reconciliation）**
   - 按第 3.3 节事实优先级（磁盘真实身份 > 匹配 `(operationId, attemptSeq)` 的单文件回执 > `pendingIntent` / `stage`）剔除陈旧回执并推导 `effectiveStage`（对照 `crashAfterSwapBeforeReceipt`、`staleRuntimeReceiptRejected`、`matchingRuntimeReceiptAdvancesActive`）。

5. **分阶段族身份 / 基线核验与换入后统一未写入证明守卫**
   - **阶段族 A（`pre_swap_same_app`：换入前且未走安装器）**：核对 6 项 `currentBaseline` 与 `record.baseline`；任一漂移（对照 `baselineDriftedRecord`）→ 退回 `solving` 并强制重新确认；若处于 `verifying_handoff` 且在线备份区间证明断裂（对照 `onlineBackupMutatedBeforeWatermark`），强制停稳重备（`rebacked_up`）。
   - **阶段族 B（`full_upgrade_installed_pre_swap`：`full_upgrade` 已安装主程序、尚未换入）**：
     - 若 `currentAppVersion == target.appVersion`：核验 `installer-receipt.json`（或按第 3.4 节核验安装完整性补记回执，对照 `installerOverwrittenWithoutReceipt`）+ 仅比对换入前旧环境的 **5 项指纹** → 推进 `verifying_handoff`（对照 `fullUpgradeInstalledBeforeSwap`）；
     - 若 `currentAppVersion == baseline.appVersion`：停留在 `installer_handoff`；
     - 若两者皆不匹配：失效旧候选并保留 `originAppVersion` 重解。
   - **阶段族 C（`post_swap`：已越过换入临界区）**：**严禁执行换入前 6 项基线漂移检查**；改为核对 `currentPostSwapIdentity` 与磁盘身份（对照 `fullUpgradeSwappedBeforeSettle`）。
   - **换入后统一未写入证明守卫（同时覆盖 `starting_backend` 与 `migrating_and_loading`）**：
     - 因为 `main.py:489` 进入 `Config.init_config()` 不会等待 Electron 先将 `active.json.stage` 落盘为 `migrating_and_loading`，**`starting_backend` 与 `migrating_and_loading` 必须共用完全相同的重启守卫**：
     - 只要新环境已经换入且新后端可能已启动，业务就绪前的任何中断都必须默认假设 `config/`、`data/`、`history/` 可能已被部分迁移，**除非存在可验证的未写入证明（verifiable non-write proof）**——即停稳新后端后实测 `currentQuiescentWatermark == backup.writeWatermark`，或 Runtime 明确证明后端进程在进入 `Config.init_config()` 之前即拉起失败。
     - **具备可验证未写入证明 + 仍有瞬时重试预算**：允许安全重试 `starting_backend`。
     - **不具备可验证未写入证明**（对照 `cases.crashWhileStartingBackendAfterMigrationWrite`：即便 `stage == "starting_backend"` 且尚未记录任何失败，但 `currentQuiescentWatermark != backup.writeWatermark`、`nonWriteProven = false`）：**严禁盲目直接重启（`allowDirectRestart = false`）**；必须先停止实例、核验 `sqliteSnapshotSelfContained == true` 并由停稳态（`runtime_quiescent`）还原同批三目录后再执行回滚（`full_upgrade` 则保留新 SDK 进入无后端修复页）。

### 6.2 按阶段定位应重试点路由表（全 17 阶段）

| `effectiveStage` | 应定位的 `retryStage` / 动作 | 取消是否保持现网不变 | 说明 |
| --- | --- | --- | --- |
| `initialized` | `metadata_checking`（或按操作类型进 `solving`） | 是 | 尚未产出锁与候选，从头推进 |
| `metadata_checking` | `metadata_checking` | 是 | 重新核验 T02 `catalog` / `yanks`；保留 `既往 ∪ 新确认` 排除集 |
| `solving` | `solving` | 是 | 重新执行受管 `uv` 联合求解；若已判 `unsolvable`，展示冲突并由用户调整后重解 |
| `preview_ready` | `preview_ready` → `awaiting_confirmation` | 是 | 复核 `native.uv.lock` 摘要与基线有效后重新呈现预览；漂移或缺失退回 `solving` |
| `awaiting_confirmation` | `awaiting_confirmation` | 是 | 复核 `native.uv.lock` 摘要有效后重新展示确认页；缺失或漂移退回 `solving` |
| `draining_and_preparing` | `draining_and_preparing`（候选已完好则进 `verifying_handoff`） | 是 | 校验 `runtime/candidates/<id>/` 完整性；不完整时清理半成品并按 `native.uv.lock` 重备 |
| `backing_up` | 核查 `backup-manifest.json`、自包含归档与 `watermarkIntervalProven`：未完成、失效或区间证明断裂则重走停稳态 `backing_up`（`runtime_startup`） | 是 | 仅在归档通过 `testzip()`、`sqliteSnapshotSelfContained == true` 且 `watermarkIntervalProven == true` 时放行 |
| `stopping_backend` | `stopping_backend` → `verifying_handoff` | 是 | 复核旧后端根进程与 Job 清空并释放 `backend` 锁，随即进入停稳态复核 |
| `installer_handoff` | 阶段族 B：`currentAppVersion == target.appVersion` 且 `installer-receipt.json` 有效（或经完整性校验补记回执）→ `verifying_handoff`；仍在旧版 → `installer_handoff` | 是（尚未换入环境） | 对照 `fullUpgradeInstalledBeforeSwap` 与 `installerOverwrittenWithoutReceipt` |
| `waiting_restart_handoff` | `verifying_handoff` | 是 | 阶段族 A 基线一致进 `verifying_handoff`；漂移（`baselineDriftedRecord`）退回 `solving` 并重新确认 |
| `verifying_handoff` | `verifying_handoff`（若在线备份 `watermarkIntervalProven == false` 则强制回 `backing_up` 停稳重备为 `rebacked_up`） | 是（`preserveExistingEnvironmentOnCancel = true`） | 对照 `interruptedAtVerifyingHandoff` 与 `onlineBackupMutatedBeforeWatermark` |
| `swapping` | 旧环境仍在位 → `verifying_handoff`；新环境已完整换入 → `starting_backend`；半态/损坏 → `rolling_back` | 依换入点恢复旧环境 | 由前置归并按磁盘真实身份与单文件匹配 `attemptSeq` 回执判定，严禁重复换入 |
| `starting_backend` | **执行统一换入后未写入证明守卫**：有可验证未写入证明且未耗尽重试 → 重试 `starting_backend`；无未写入证明（如 `crashWhileStartingBackendAfterMigrationWrite`）或已失败/耗尽重试 → 禁直接重启，停稳还原三目录并进入 `rolling_back`（`full_upgrade` 进无后端修复页） | 否（已换入） | `main.py:489` 启动即可能写迁移，与 `migrating_and_loading` 同守卫 |
| `migrating_and_loading` | **与 `starting_backend` 共用统一未写入证明守卫**：仅在有可验证未写入证明时允许重试 `starting_backend`；无未写入证明或已报迁移失败（如 `failedSwapRollbackReadOrder`）→ 必须先验自包含快照、停稳还原同批三目录后进 `rolling_back`（`full_upgrade` 保留新 SDK 进无后端修复页） | 否（已换入） | 严禁对半迁移配置盲目重复迁移 |
| `settling` | `settling` → `completed` | 已业务就绪 | 阶段族 C 幂等补全权威 `initializedVersion` / `lastSuccessfulAppVersion` 推进、旧副本清理与 `history/` 归档（对照 `fullUpgradeSwappedBeforeSettle`） |
| `rolling_back` | `rolling_back` | 恢复至回滚目标 | 幂等继续完成旧环境换回、验证自包含快照后还原同批三目录与清 SQLite 旁车，直至旧版业务就绪或进入修复页 |
| `completed` | `null`（仅补做归档收口） | 已完成 | 若崩溃发生在移除 `active.json` 前，确认 `history/<operationId>.json` 完整并清理活跃指针 |

---

## 7. 共享样例清单与下游任务接入对照（C28）

### 7.1 共享样例清单（`docs/fixtures/operation-handoff/`）

本目录共包含 **1 份总清单（`manifest.json`）+ 6 份共享样例**，与 `AUTO-MAS-Runtime/testdata/handoff/` 保持字节级同源（由 `.gitattributes` 锁定 `*.lock -text -eol` 与 `*.json text eol=lf`），受 [`tests/core/test_operation_handoff_fixtures.py`](../tests/core/test_operation_handoff_fixtures.py) 自动化守护：

| 文件 | 来源属性 | 关键契约不变量 |
| --- | --- | --- |
| [`manifest.json`](./fixtures/operation-handoff/manifest.json) | 跨仓一致性清单 | 锁定 `fixtureCount = 6` 及全部 6 份共享样例的精确 `sizeBytes` 与裸 `sha256` |
| [`native.uv.lock`](./fixtures/operation-handoff/native.uv.lock) | 真实联合求解溯源锁（提交 `4a023c1c7a7df7bede6b724f87e07ee3d2c3199e`，Runtime 固定 **`uv 0.12.3 --no-config`**，CPython `3.12.13`） | 固定 **`161900`** 字节，裸 SHA-256 `1159e07a4b766779f9a9e12f857428aea72497216e7387e1e227af547e72e2a6`；基于提交 `4a023c1c...` 真实 40 项宿主依赖（`hostPyprojectSha256 = c7237778cc5e79171a106cf6e8adf1a051b94a4b4d4d8c651e0b84333f026c38`）+ `auto-mas-core==5.10.0b1` + 真实已发布插件 `auto-mas-maa-adapter==0.1.4`（wheel SHA-256 `d11bb61c50b9a120bcc67b90f6873a38125f37a18d7c19d7e4b93b3fc85e3500`，size `348043`）联合求解得到 **109** 个解析包与 **42** 项根依赖（经 Runtime 真实 `uv.PlanLock` Windows x64 / CPython `3.12.13` 规划出 **`102` 项 / `146,206,200` 字节**），可完整复算 `baseline`/`candidate` 摘要 |
| [`online-batch-success.json`](./fixtures/operation-handoff/online-batch-success.json) | 真实提交溯源（`traceable_commit`） | 路径 A 成功：`v5.10.0-beta.1`/`5.10.0b1`、`uv 0.12.3`、`changeGateOwnerId`、`sqlite_online_backup` + `preBackupWatermark == postBackupWatermark == writeWatermark` + `watermarkIntervalProven = true`、`backup.completedAt (02:01:10Z) < oldBackend.exitedAt (02:01:14Z)`、`verifiedAtStop = "reused"`、6 步配置前还原顺序 |
| [`startup-handoff-success.json`](./fixtures/operation-handoff/startup-handoff-success.json) | 真实提交溯源（`traceable_commit`） | 路径 B 成功：`runtime/candidates/<id>/{venv,repo,installer}/` 隔离路径、`handoffPath`/`lockPath`/`graceWindowSeconds = 30`、`quiescent_wal_checkpoint_truncate` + `watermarkIntervalProven = true`、`oldBackend.exitedAt (02:09:25Z) < installer.launchedAt (02:09:30Z) < installer.completedAt (02:10:01Z) < owner.startedAt (02:10:02Z) <= installer.exitedAt (02:10:03Z)` 且 `owner.startedAt < quiescentVerifiedAt (02:10:05Z) < backup.completedAt (02:10:12Z)` |
| [`unsolvable.json`](./fixtures/operation-handoff/unsolvable.json) | 合成故障样例（`synthetic_fault`） | `t02CatalogStatus = "ok"`、`t02YanksStatus = "ok"`、`lock = null`、`candidate = null`、`outcome = "unsolvable"`、`retryable = false`、全部 `sourceAttempts[].queryIncomplete = false`、`confirmedUninstalls = []`、`missingPackages` 与 `conflicts` 非空 |
| [`query-incomplete.json`](./fixtures/operation-handoff/query-incomplete.json) | 合成故障样例（`synthetic_fault`） | `t02QueryCommand = "yanks"`、`t02QueryStatus = "incomplete"`、`lock = null`、`candidate = null`、`outcome = "query_incomplete"`、`retryable = true`、同时含 `retainedFromPriorSnapshot = true` 与 `false` 条目且 `excludedVersions` 等于二者精确并集 |
| [`interrupted-handoff.json`](./fixtures/operation-handoff/interrupted-handoff.json) | 重启接管与异常恢复 **19** 用例套件 | 覆盖 `interruptedAtVerifyingHandoff`、`unknownSchemaVersionOnly`、`unknownHandoffProtocolOnly`、`malformedKnownVersionRecord`、`downgradeBlockedRecord`、`baselineDriftedRecord`、`fullUpgradeInstalledBeforeSwap`、`installerOverwrittenWithoutReceipt`、`crashAfterInstallerSpawnBeforeIdentityWrite`、`fullUpgradeSwappedBeforeSettle`、`crashAfterSwapBeforeReceipt`、`staleRuntimeReceiptRejected`、`matchingRuntimeReceiptAdvancesActive`、`crashWhileStartingBackendAfterMigrationWrite`、`onlineBackupMutatedBeforeWatermark`、`failedSwapRollbackReadOrder`、`catalogReleaseManifestMissing`、`yankedCompleteUnsolvable`、`uvExitOneArtifactReadFailed`（连同 4 份单场景共 **23** 个全局唯一 ULID） |

### 7.2 下游任务接入对照（`#2435` 子任务全集）

| 任务编号 | 对应 Runtime / PR | 责任范围与本契约消费边界 |
| --- | --- | --- |
| **T01 (`#2436`)** | Runtime `T15.1` | 本契约文档、跨仓同源 `manifest.json` + 6 份共享样例（真实 `uv 0.12.3` 联合锁）与契约校验测试（C23–C28） |
| **T02 (`#2437`)** | 实施 PR `#2428` | 按目标版本分命令查询 `catalog` 与 `yanks`（消费第 4.4 节分命令映射表、`RELEASE_MANIFEST_MISSING` 与 `excludedVersions` 并集规则；不设独立替换包命令） |
| **T03 (`#2438`)** | 实施 PR `#2459` | 停接单、在途任务排空与退出原因（消费第 4.3 节 `ChangeGate` `ownerId`、Electron 持令牌受控 `POST /api/core/close` 鉴权、`AUTO_MAS_START_REASON` 与 `AUTO_MAS_TIMED_RESUME_FROM`） |
| **T04 (`#2439`)** | — | 合规检查与发行 wheel 追踪（对齐第 1.3 节精确 `auto-mas-core==<SDK>` 与 PEP 440 口径） |
| **T05 (`#2440`)** | — | 旧配置、插件面板与消息转接对照样本（为迁移与业务就绪验证提供回归样本） |
| **T06 (`#2441`)** | — | 在线后端与启动修复等价求解输入（Python：消费 C23/C24 `onlineSolverInput` 与 `solver-input.json` 等价语义） |
| **T07 (`#2442`)** | Runtime `T15.2` | Runtime 联合求解与独立候选校验（消费 C24/C25 `jointPluginSolve`、`uv 0.12.3` 原样锁、对实际候选锁选中 wheel 核验发行源/SHA-256/精确 `auto-mas-core==<SDK>` `Requires-Dist`、`evidence.json`、`runtime/candidates/<id>/` 隔离空间与 `AcquireStaging`） |
| **T08 (`#2443`)** | Runtime `T15.3` | 候选换入、三目录备份与按场景恢复（消费 C25/C26 `isolatedCandidateSwap`、`quiescentBackupVerify`、单文件 `runtime-receipt.json`、WAL 合并自包含快照、`watermarkIntervalProven` 拒绝复用、跨语言 `writeWatermark`、`runtime_quiescent` 还原与 `canonicalSupervisionEnvironmentKey` 4 变量白名单） |
| **T09 (`#2444`)** | — | 插件中心、升级预检和启动修复共用冲突报告（Electron + 前端：消费 C24/C25 `failureEvidence` 与 T02 分命令区分） |
| **T10 (`#2445`)** | — | Electron 启动检查与跨进程更新接管（消费 C24/C27 不可继承 `operation.lock`、锁空窗与无回执覆盖接管、启动清理保护、五步守卫、前置归并、分阶段族基线、换入后统一未写入证明守卫与 17 阶段路由） |
| **T11 (`#2446`)** | — | 插件加载与配置迁移完成后上报业务就绪（Python：消费 C25/C26 严格结算门禁、`businessReadyStage`、`python_pre_config` 在 `main.py:304` 前还原、`/api/core/health` 扩展字段） |
| **T12 (`#2447`)** | Runtime `T15.4` | 目标版本预置锁与发行安装器接入（消费 C24/C25 `installer.lock`、`installer-handoff.json`/`installer-receipt.json`、`AppMutex`、`[Run] nowait` 与六类根目录及 `backup/` 保留保证） |
| **T13 (`#2448`)** | — | 关闭前准备整包升级并交接给安装程序（消费 C26 路径 B 真实因果链与 `startup-handoff-success.json`） |
| **T14 (`#2449`)** | Runtime `T15.5` | 按实际暂存提交准备同 SDK 热更（消费 C24/C25 `commitPinnedStaging`、`runtime/candidates/<id>/repo/` 与失败提交跳过规则） |
| **T15 (`#2450`)** | — | 插件中心批量变更、受控重启与恢复（消费 C26 路径 A `online-batch-success.json`、连续 `writeFreezeBarrier`、`onlineBatchBackup` 与 6 步配置前还原回滚） |
| **T16 (`#2451`) / T17 (`#2452`) / T18 (`#2453`)** | Runtime `T15.5` | 真实 wheel 验收、四路径跨仓联调、启用新架构与旧入口退出（以 `manifest.json` + 6 份共享样例驱动端到端回归与故障注入门禁） |
