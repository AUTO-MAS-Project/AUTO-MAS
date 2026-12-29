# AUTO-MAS 跨进程操作记录、原生锁与交接契约（T01）

> **权威状态**：本文档对应父任务 `#2435`（`AUTO-MAS 重构：插件环境变更、启动、升级与失败恢复`）及子任务 `#2436`（`T01 · 定稿操作记录、原生锁和跨进程交接接口`），与 Runtime 仓权威补充契约 `doc/契约补充-v1-增补3.md`（C23–C28）及双仓同源样例 `docs/fixtures/operation-handoff/` ↔ `AUTO-MAS-Runtime/testdata/handoff/` 保持 1:1 一致。
>
> **精简边界**：T01 仅冻结四方共享的**公共契约、目录/权限边界、重启辨认规则与共享样例**；不在 T01 提前锁死尚未落地的内部函数名、底层 OS 锁绑定实现、全盘水印哈希公式或 SQLite 引擎实现细节，这些交由 T06–T15 结合各端实码落地。

---

## 1. 目标、目录根与四方职责边界（C23）

### 1.1 `<app-root>` 与 `<data-root>` 边界

对齐 Electron `frontend/electron/services/runtime/launchConfig.ts`：

- **`<app-root>`（Runtime 托管根）**：存放受管运行时、候选环境、旧副本及操作状态（`runtime/`、`runtime-state/`、`repo/`）。
- **`<data-root>`（用户数据根）**：存放用户业务配置、数据、历史、备份与开发/运行插件（`config/`、`data/`、`history/`、`backup/`、`plugins/`）。
- **生产部署中 `<app-root>` 与 `<data-root>` 相同**；开发态允许分离。跨进程操作记录与锁始终落在 `<app-root>/runtime-state/operations/`，用户业务数据与三目录备份归档始终落在 `<data-root>`（包括 Electron 的 `<data-root>/config/frontend_config.json`）。

### 1.2 四方职责与数据读写权限矩阵

| 参与方 | 核心职责 | 明确不负责 |
| --- | --- | --- |
| **Electron 主进程** | 唯一主控编排与 `active.json` 唯一写者；启动降级与交接检查；调用 T02 发行查询（`catalog` / `yanks`）；呈现影响预览与离线修复页；发送带令牌的受控关闭；交接安装程序；业务就绪后推进成功版本与结算归档 | 不直接执行 `uv` 求解；不绕过 Runtime 强杀后端进程树 |
| **AUTO-MAS-Runtime（纯 Go）** | 本机环境与受管 `uv` 联合求解（原样输出 `native.uv.lock` 与 `uv` 尝试证据 `evidence.json`）；准备/校验/换入/回退独立候选环境与暂存源码；停启与监督后端；确认旧后端退出后执行停稳复核、兜底备份及停稳态归档还原 | 不代理业务 HTTP/WS；不解读插件业务语义或市场规则；不替用户决定卸载；**不内嵌 SQLite 引擎**；不调用业务 Python 执行 T02 |
| **Python 后端** | 提供在线求解输入与插件要求；用户确认后通过 `ChangeGate` 停接单并处理在途任务；在线批次排空后刷盘并备份同批三目录；启动后加载必需插件、执行配置迁移并上报业务就绪/失败阶段 | 不写 `active.json`；不抢占跨进程操作锁；不执行环境换入 |
| **Windows 安装程序** | 校验目标版本严格高于已装版本并确认旧进程退出；覆盖安装时保留用户数据、操作记录和候选目录；完成后拉起新版 Electron（直接运行无记录时同样保留数据并拉起新版） | 不修改或删除 `runtime-state/operations/` 与 `runtime/candidates/`；不决定业务回滚 |

| 路径 | Electron | Runtime | Python | 安装程序 | 归属根与不变量 |
| --- | --- | --- | --- | --- | --- |
| `<app-root>/runtime-state/operations/active.json` | **W（唯一主写）** | R | R（可选） | R / **禁删改** | 活跃操作记录；运行中预检失败展示后归档移除，仅启动受阻保留 `needs_repair` |
| `<app-root>/runtime-state/operations/operation.lock` | **L（主控独占）** | R / 协同检测 | 不持有 | R / **禁删** | 同 `<app-root>` 互斥、进程退出/崩溃由 OS 自动释放 |
| `<app-root>/runtime-state/operations/skipped-commits.json` | **W（唯一写者）** | R（热更跳过检查） | 只读诊断 | **禁删改** | 同 SDK 热更失败后持久化需跳过的 40 位提交列表，防循环热更 |
| `<app-root>/runtime-state/operations/<id>/solver-input.json` | **W（按需落盘）** | R | 提供在线输入 | **禁删改** | 联合求解输入快照（在线 HTTP 与启动离线构造等价） |
| `<app-root>/runtime-state/operations/<id>/native.uv.lock` | R（核对哈希） | **W（唯一写者）** | R | **禁删改** | 受管 `uv` 原始锁逐字节原样保留，不得原地修改 |
| `<app-root>/runtime-state/operations/<id>/evidence.json` | R（展示/诊断） | **W（唯一写者）** | R | **禁删改** | 仅记录 Runtime 执行 `uv` 联合求解的逐源原始尝试证据；Electron 调用 T02 的轻量元数据/撤包失败直接记入 `active.json.failureEvidence`（`evidencePath = null`） |
| `<app-root>/runtime-state/operations/history/<id>.json` | **W（结案归档）** | R | 只读诊断 | **禁删改** | 终态归档记录，保留可追溯操作号 |
| `<app-root>/runtime/candidates/<id>/{venv,repo,installer}/` | 写 `installer/` 暂存包 | **W**（`venv/`、`repo/`） | 只读诊断 | **禁删改** | 独立隔离候选空间，不与旧 `repo.update-*` / `.frontend-updates/*` 碰撞 |
| `<app-root>/runtime/previous/<id>/{venv,repo}/` | R | **W（换入前保留）** | 只读诊断 | **禁删改** | 换入前保留的旧环境与旧源码副本，仅在业务就绪结算后清理 |
| `<data-root>/backup/AUTO-MAS-op-<id>.zip` | R（核对摘要） | W*（停稳兜底）/ R（停稳复核与还原） | W*（在线批次） | **禁删改** | 同批 `config/`、`data/`、`history/` 三目录归档 |

### 1.3 版本与兼容口径

- **主程序版本（`appVersion`）**：采用仓库发行标签 `vX.Y.Z` / `vX.Y.Z-beta.N`（权威已成功版本仅取 `<data-root>/config/frontend_config.json` 的 `initializedVersion`）。
- **SDK 版本（`sdkVersion`）**：取目标版本或实际暂存提交的 `auto-mas-core` PEP 440 版本（如 `5.10.0b1`，快速迭代期兼容 `.devN`）；维护范围内插件在快速迭代期须精确锁定 `auto-mas-core==<SDK>`，联合求解包含已停用的已装插件并保留已装版本下限。
- **目标源码提交（`targetSourceCommit`）**：固定 40 位小写十六进制 Git SHA。

---

## 2. 统一操作编号、精简目录布局与 `active.json` 契约（C24）

### 2.1 操作编号（`operationId`）

- 统一使用 **26 位大写 Crockford Base32 ULID**（字符集 `0123456789ABCDEFGHJKMNPQRSTVWXYZ`，排除 `I/L/O/U`，首字符 `<= '7'`）。
- 同一批变更从求解、预览、确认、交接到就绪或恢复全程共用同一 `operationId`。

### 2.2 `<operationId>/` 目录布局（精简）

本链路为单机、单主控（Electron）串行编排，Runtime 每次命令经 NDJSON `result` 同步返回终态，崩溃恢复以磁盘真实环境/源码摘要与 `active.json` 裁决，**不引入写前日志（`attemptSeq`/`pendingIntent`）或多角色回执文件**：

```text
<app-root>/
├── runtime/
│   ├── candidates/<operationId>/{venv,repo,installer}/   # 独立候选空间
│   └── previous/<operationId>/{venv,repo}/               # 换入前保留的旧环境/旧源码副本
└── runtime-state/
    ├── {backend,mutation,update,environment}.json        # Runtime 既有严格 schema（不改动）
    └── operations/
        ├── operation.lock                                # 跨进程操作互斥锁
        ├── active.json                                   # 活跃操作记录（Electron 唯一主写）
        ├── skipped-commits.json                          # 同 SDK 热更失败跳过提交列表
        ├── <operationId>/
        │   ├── trace.ndjson                              # Electron 追加的状态迁移和写者身份
        │   ├── solver-input.json                         # 按需：联合求解输入
        │   ├── native.uv.lock                            # 原样保留的原生 uv 锁
        │   └── evidence.json                             # Runtime uv 求解原始尝试证据
        ├── history/<operationId>.json                    # 结案归档
        ├── history/<operationId>.aborted.json            # 未换入且现役环境完好的中断原件
        └── quarantine/<uuid>.json                        # 用户确认隔离的异常原件
```

### 2.3 `active.json` 核心字段

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `schemaVersion` / `handoffProtocol` | `int` | 均为 `1`；重启识别未知版本时失败关闭、零删改现场 |
| `operationId` | `string` | 26 位规范 ULID |
| `kind` | `enum(5)` | `first_run` \| `existing_install_repair` \| `full_upgrade` \| `same_sdk_hot_update` \| `online_plugin_batch` |
| `stage` | `enum(8)` | 崩溃恢复粗粒度检查点：`preparing` → `draining_and_preparing` → `backing_up` → `handoff_pending` → `swapping` → `verifying_boot` → `rolling_back` / `completed` |
| `status` | `enum(6)` | `in_progress` \| `waiting_handoff` \| `ready` \| `needs_repair` \| `rolled_back` \| `cancelled`（`cancelled` 同时涵盖用户主动取消及不阻塞下次启动的运行中预检终止） |
| `writer` | `string` | 固定 `"electron"` |
| `provenance` | `object?` | 首次写入的 `initiator`、`writerPid`、`writerStartedAt`、`writerAppVersion`、`bootSessionId`、`parentPid`、`parentProcessName`。旧记录接管时补齐，无法核实的父进程名为 `null` |
| `createdAt` / `updatedAt` | `RFC3339` | UTC 时间戳 |
| `target` | `object` | `appVersion`、`originAppVersion`、`lastSuccessfulAppVersion`、`sdkVersion`、`pythonVersion`、`core`、`targetSourceCommit`、`sourceChannel` |
| `baseline` | `object` | 6 项基线指纹：`appVersion`、`sdkVersion`、`sourceCommit`、`environmentDigest`、`installedPluginsDigest`、`revocationSnapshotDigest`、`capturedAt` |
| `lock` | `object \| null` | `{ path, sha256(裸64hex), sizeBytes, uvVersion, preservedVerbatim: true, generatedAt }`；无解/未完成为 `null` |
| `candidate` | `object \| null` | `{ venvDir, pluginPins?, stagedSourceDir, installerPath, installerSha256, updateManifestSha256?, candidateDigest, verifiedAt }` |
| `preservedPrevious` | `object \| null` | `{ venvDir, sourceDir, capturedAt }`；换入前保留的旧环境与旧源码副本，就绪结算后清理 |
| `userDecisions` | `object` | `{ inFlightTaskPolicy ("wait"\|"stop"\|null), confirmedUninstalls (默认 []), confirmedAt, confirmedPlan? }` |
| `backup` | `object` | `{ executor ("python_online"\|"runtime_startup"\|"none"), backupId, archivePath, archiveSha256, directories: ["config","data","history"], completedAt, verifiedAtStop ("pending"\|"reused"\|"rebacked_up"\|"created_quiescent"\|"not_needed"), restoreRequiredBeforeConfigLoad }` |
| `processHandoff` | `object` | `{ changeGateOwnerId, owner: { pid, startedAt, executable }, oldBackend: { pid, startedAt, exitReason ("normal"\|"restart"\|"update_restart"), timedResumeFrom, exitedAt } \| null }` |
| `failureEvidence` | `object` | `{ outcome, failedStage, code, retryable, persistAsActiveNeedsRepair?, evidencePath, t02CatalogStatus?, t02YanksStatus?, t02QueryCommand?, t02QueryStatus?, sourceAttempts[], missingPackages[], conflicts[], revokedPackages[], excludedVersions, recoveryResult, swapState?, dataRestored?, backup? }` |

`failureEvidence.choices` 记录本轮插件及可选范围。在线批次可按授权正式卸载，启动修复只允许临时移出可选包。`previousParked` 表示原环境隔离在同编号 previous 目录，现役环境尚未发布。修复时 `replacedRevoked` 标记此次替换涉及撤包，`retainedOperations` 仅列出应在成功后清理的前序编号。历史恢复用 `restoreBackupID` 与 `restoreBackupSHA256` 绑定已确认的归档，恢复后重新核验安装和数据版本。

- **侧车分离不变量**：`native.uv.lock` 逐字节保留 `uv` 原始输出；`target`、`baseline`、`candidate` 与 `preservedPrevious` 均记录在 `active.json` 侧车，绝不写入锁文件。
- **哈希格式**：`lock.sha256` 用裸 64 位小写 hex；其余摘要字段（`baseline.*Digest`、`candidate.*`、`backup.archiveSha256`）用 `"sha256:<64位小写hex>"`。

### 2.4 原生锁语义与安装程序精简契约

1. **两层互斥锁语义（不绑定具体 OS 绑定库）**：
   - **Runtime 受管互斥锁（`backend` / `mutation` 含 `AcquireStaging`）**：在线候选准备与运行中后端并行，换入/回退临界区前必须确认旧后端退出且 `backend` 锁空闲。
   - **跨进程操作锁（`<app-root>/runtime-state/operations/operation.lock`）**：保证同一 `<app-root>` 任意时刻至多一个编排实例写 `active.json`，须满足**同根目录互斥、子进程不继承、进程退出或崩溃由操作系统自动释放**；具体跨端落盘原语由 T10 与 Runtime 协同实现（T01 不强制 Electron 引入 Win32 原生绑定，也不依赖现网 Electron 未创建的 `AppMutex`）。
2. **安装程序三条精简契约（含覆盖期互斥、完成校验与直接运行路径）**：
   - **版本、退出与覆盖期互斥**：校验安装目标版本严格高于当前已装版本、确认旧主程序与旧后端已退出后再覆盖文件；**覆盖应用文件期间须与 Electron 启动接管互斥**（具体互斥原语由 T10 / T12 协同落地，不在 T01 绑定 Win32 API 或多回执文件），避免旧 Electron 退出释放 `operation.lock` 后用户在覆盖中途再次打开应用触发抢跑。
   - **目录保留保证**：覆盖安装时保留 `<data-root>` 用户数据（`config/`、`data/`、`history/`、`plugins/`、`backup/`）以及 `<app-root>` 操作记录（`runtime-state/operations/`）和独立候选目录（`runtime/candidates/<operationId>/`）。
   - **覆盖完成后接管与完整性前置门禁**：
     - 仅当**确认安装已完成（无活跃安装/覆盖互斥已释放）且目标安装关键文件完整齐全**（新版主程序、随包 Runtime 与版本清单均匹配 `target.appVersion`）时，新版 Electron 才允许接管 `kind == "full_upgrade"` 的 `active.json` 进入 `preparing` 重新求解并复核确认（**无需安装器写额外多份回执**）；
     - 若新版入口已可启动但安装仍在覆盖中或因中断导致目标文件不完整（对照 `cases.installerIncompleteBlocksTakeover`），**严禁进入备份/换入或启动后端**，只能有界等待（覆盖中）或进入修复页（不完整）；
     - **直接运行安装器路径（无 `active.json` / 无交接参数）**：用户直接双击安装器覆盖至更高版本后，新版 Electron 检测到无活跃交接记录且 `currentAppVersion > initializedVersion`，按 `initializedVersion → currentAppVersion` 区间通过 T02 `catalog` 补装并求解。

---

### 2.5 独立更新器与写前门禁

Runtime 声明 `operation.installGuard.v1` 时，`operation lease` 先取 `.auto-mas-install.lock` 共享锁，确认没有 `.auto-mas-installing`，再非阻塞取得 `operation.lock` 独占锁。Electron 在租约内写入操作记录，每次迁移先向 `trace.ndjson` 追加本次写者和拟写阶段，再将临时文件刷盘、同目录原子替换 `active.json`。租约失效立即停止写入。追踪文件只用于归因，不能证明换入成功。

存在 `.auto-mas-version` 且目标发行版带有 `AUTO-MAS-Update-Manifest-<tag>-x64.json` 时，Electron 以官方资产摘要核对清单原文。通过下载中心维护 `updater/auto-mas-updater.exe`，核对独立发布的大小、SHA-256、Authenticode 和产品版本，满足 `minUpdaterVersion` 后才可交接。空闲时在同目录原子换入，保留 `.bak`。打包安装版日常查更未发现新主程序时也可独立维护更新器。缺少安装版本标记、没有安装互斥能力的旧安装和无 OTA 清单的历史发行版仍走完整安装器。已有独立更新器时，若 Runtime 未声明安装锁能力则停止写入并提示修复。

过渡期固定的 Runtime `v0.1.33` 只发行完整安装器和便携包，不附带常驻更新器。先在 Setup 发布签名的 `v0.1.1`，再将随包 Runtime 升级到声明 `operationInstallGuard` 的版本，发行工作流就会生成 OTA 清单和载荷。清单记录随包更新器的版本、大小和 SHA-256。即使无法访问 GitHub，已验签且与该清单完全匹配的本地更新器仍可通过 CNB 交接。Mirror 酱纯载荷使用单独的 `MIRRORCHYAN_OTA_RID` 和 `MIRRORCHYAN_OTA_UPLOAD_TOKEN`，需成对配置。

`candidate.installerSha256` 绑定本地可执行文件，`candidate.updateManifestSha256` 绑定 OTA 清单原始字节。交接只传 `/UPDATE /DIR=<app-root> /TARGET=<tag> /OPERATION_ID=<id> /SILENT`。Mirror 酱查更不带 CDK，下载凭据由更新器按需从配置中读取。更新器只读交接记录，独占安装锁期间 Electron 不得写入。

## 3. 阶段全集、能力声明原则与 T02 / T03 对接（C25）

### 3.1 冻结枚举全集

- **`kind`（5 项）**：`first_run`、`existing_install_repair`、`full_upgrade`、`same_sdk_hot_update`、`online_plugin_batch`。
- **`stage`（8 项粗粒度检查点）**：
  1. `preparing`：元数据/撤包核验、联合求解、预览确认；
  2. `draining_and_preparing`：在线停接单排空与独立候选并行准备；
  3. `backing_up`：同批三目录备份与旧环境保留准备；
  4. `handoff_pending`：关停旧后端、等待下次启动（热更）或交接安装程序；
  5. `swapping`：确认旧后端退出、候选与备份有效后原子换入（热更同步换入匹配源码）；
  6. `verifying_boot`：启动新后端、加载必需插件、执行配置迁移并验证业务就绪；
  7. `rolling_back`：换入后启动失败时的停机回退与同批数据恢复；
  8. `completed`：业务就绪结算、清理 `preservedPrevious` 与候选并归档。
- **`status`（6 项）**：`in_progress`、`waiting_handoff`、`ready`、`needs_repair`、`rolled_back`、`cancelled`。
- **`failureEvidence.outcome`（7 项）**：`none`、`unsolvable`、`query_incomplete`、`prepare_failed`、`swap_failed`、`startup_failed`、`cancelled`。
- **`failureEvidence.recoveryResult`（5 项）**：`not_needed`、`restored_previous`、`retained_new_sdk_restored_data`、`retained_current`、`repair_required`。
- **`first_run` 豁免**：首次安装无旧环境与旧业务数据，进入 `swapping` 时豁免「已有同批备份」前提（`backup.executor = "none"`、`verifiedAtStop = "not_needed"`）。

### 3.2 能力声明位置与降级原则

- **声明位置**：Runtime 沿用协议 v1 的 `hello.capabilities` / `version` 特性列表；Python 沿用静态文件 `res/runtime-capabilities.json`（启动前/无后端阶段可读）与运行时 `/api/core/health`；Electron 依据双方声明决定可用路径。具体 capability 键名由 T06–T15 按实际落地逐步登记，协议版本保持 `1`。
- **缺失能力处理**：缺少本次操作所需的求解、交接或换入能力时，保留现有环境并提示升级。在线插件批次还需旧后端支持暂停接单、备份和逐项执行，Runtime 支持 `operation.lifecycle.v1`。缺少任一必需能力时阻止应用，禁止跳过旧实例的生命周期直接换包。

### 3.3 对接已合入 T03（`#2438` / PR `#2459`）

- **受控关闭契约（路径 A 与路径 B 统一）**：凡已封口 `ChangeGate`（`ownerId = "operation:<operationId>"`）并需要 `update_restart` 语义的受控重启（无论在线插件批次还是整包升级），均由 Electron 携带控制令牌（`X-Mas-Desktop-Session`）向 Python 发送 `POST /api/core/close {"reason":"update_restart"}`，随后通过 Runtime `stdin shutdown` 确认进程树退出与刷盘。
- **启动交接环境变量**：
  - `AUTO_MAS_OPERATION_ID`：当前 26 位 ULID；
  - `AUTO_MAS_START_REASON`：严格限定为 T03 `app/core/lifecycle.py` 已冻结的 3 项枚举 **`"normal" | "restart" | "update_restart"`**（严禁注入未定义字面量导致启动校验失败）；
  - `AUTO_MAS_TIMED_RESUME_FROM`：带时区的 UTC RFC 3339 基准时间（供 T03 补算停接单窗口）；
  - 恢复旧后端时沿用同一操作编号。数据由 Runtime 先行还原，后端不接收恢复清单。
- **业务就绪结算红线**：仅在 Python 业务启动、必需插件加载与配置迁移全部完成后上报业务就绪，Electron 才允许推进 `initializedVersion`、`lastSuccessfulAppVersion` 并清理 `preservedPrevious`。

### 3.4 对接已合入 T02（`#2437` / PR `#2428`）与退出码分离

T02（`python -m app.plugin.release_query`）提供 `catalog`、`yanks` 及并发执行两项查询的 `snapshot`。没有独立的替换包查询命令。

| T02 子命令 | JSON `status` | CLI 退出码 | 交接与求解处置 |
| --- | --- | --- | --- |
| **`catalog`** | `ok` | `0` | 发行清单（`presets` 与跨版本 `migrations`）完整，继续撤包核验与求解 |
| **`catalog`** | `missing` | `1` | 发行清单缺失：阻断路径，记 `outcome = "query_incomplete"`、`code = "RELEASE_MANIFEST_MISSING"`、`retryable = true`（严禁归为 `unsolvable`） |
| **`catalog`** | `incomplete` | `1` | 上游查询未完整（含网络错、文件损坏或 `invalid_input`）：记 `outcome = "query_incomplete"`、`retryable = true` |
| **`yanks`** | `ok` | `0` | 撤包查询**完整**且无命中，保留既有 `excludedVersions` 继续求解 |
| **`yanks`** | `yanked` | `1` | **完整查询下的有效撤包事实**：合并 `既往 ∪ 本轮新确认` 至 `excludedVersions` 作为 `!=` 排除约束（新候选与回退目标同受门禁）；带入排除约束求解仍无可行解时判定为确定 **`outcome = "unsolvable"`**（`retryable = false`，对照 `unsolvable.json`） |
| **`yanks`** | `incomplete` | `1` | 注册表损坏或所有可用源均未查清：强制保留 `既往 ∪ 本轮新确认` 至 `excludedVersions`（对照 `query-incomplete.json`），阻断求解/启动/恢复，记 `outcome = "query_incomplete"`、`retryable = true` |
| **`snapshot`** | `ok` | `0` | 仅当 `catalog` 和 `yanks` 均为 `ok` |
| **`snapshot`** | `missing` / `incomplete` / `yanked` | `1` | 优先返回清单的非 `ok` 状态，否则返回撤包状态。分别处理两个子结果，保留已确认的排除项。 |

- **T02 → T06 → T07 核验分工**：T02 交付清单与撤包排除项；T06 汇总求解输入；T07（Runtime）在 `uv` 联合求解完成后，直接核验候选锁 `native.uv.lock` 实际选中 wheel 的发行源、文件名、SHA-256 与精确 `auto-mas-core==<SDK>` 依赖。
- **退出码严格分离（`sourceAttempts[].tool`）**：
  - `tool = "t02_cli"`：按 `release_query.py` 实码，仅 `t02JsonStatus == "ok"` 退 `0`，`yanked`/`missing`/`incomplete` 均退 `1`，调用方按 `t02JsonStatus` 分支。
  - `tool = "uv"`（固定 `uv 0.12.3`）：`0` 表示成功；**单源已由求解诊断证明无解且该源 `queryIncomplete == false`时退出码应为 `1`（`Failure`），但绝不得只看到 `1` 就反推无解**——`uv` 读取发行物或元数据失败同样退 `1`，该源须标 `queryIncomplete = true`（对照 `cases.uvExitOneArtifactReadFailed`）；`2`（`Error`）表示工具错误，同样禁判无解。
  - PyPI 操作共用 [发行源顺序](plugin/release-queries.md#撤包)，逐源求解，得到有效锁或明确依赖冲突后停止。源缺包、缺版本或查询未完成时继续尝试。所有源均缺版本时采纳首个缺版本提示。只有缺版本提示且有源未查清时按 `query_incomplete` 处理。不改变清单、撤包核验和连带移除授权要求。
- **运行中预检失败与启动期 `needs_repair` 边界**：运行中发起的升级预检或在线插件求解失败（`unsolvable` / `query_incomplete`）在界面展示原因后应归档或移除 `active.json`（`persistAsActiveNeedsRepair = false`），用户继续使用当前应用，**不阻塞下次启动**；仅启动接管或恢复受阻时保留 `status = "needs_repair"` 活跃记录。

---

## 4. 两条端到端路径演练、备份边界与恢复读取顺序（C26）

### 4.1 备份分工与现网 `UpgradeBackup` 衔接

按 `#2878` 目录重构结论，操作备份的目标范围从三目录收窄为 **`["config", "data"]` 两目录**，不再包含 `history/`；同时通过目录归属重整取代维护排除表：

- **`<data-root>` 目标分层（与 `<app-root>/runtime/` 严格隔离）**：
  - **纳入操作备份**：`config/`（用户配置、插件配置、注册表，以及经 `NCryptProtectSecret` `LOCAL=user` 保护后收归 `config/setting.yaml` 的 `desktop-session` / `local-rdp` 账号凭据）、`data/`（`data.db`、`history.db` 及各脚本 `ConfigFile` / `Plans` 数据）。
  - **不纳入操作备份**：
    - `cache/`：`maafw_runtime_pool`、`maafw_agent_venvs`、`mfw`、`maafw_blobs`、`maafw_update_cache`、`replays`、`history-capture`、`downloads`（含 `GameApk`）、`hpatchz`、`fluxdown/bin`、插件市场缓存、uv 解析缓存、`script_update`；
    - `state/`：`upgrade-backup-state.json`、`taskboard_state.json`、`desktop-session/pending_reboot_resolved.json`、`maafw_resolution_journal`、`maafw_notifications/delivery.sqlite3`、`fluxdown/{server,local}`；
    - `backup/`（操作备份、升级备份、`GeneralBackups`、`migrations/` 旧档）、`history/`（运行附件日志/截图/录像）、`debug/`、`temp/`（含脚本 `Temp`、`fluxdown/install_tmp`、`_removal_staging`）。
  - **一次性迁移**：通过主仓 `app/core/config/upgrade.py` 的 `.config-migration-v2.json`（`MIGRATION_RECORD`）新增迁移步骤一次性完成存量路径与凭据迁移，并收口各处 `Path.cwd()` 直拼路径到 `Config` 统一属性。迁入 `setting.yaml` 的 `LOCAL=user` 密文凭据跨机器/跨用户还原无法解密时须显式报错提示重新录入，不得静默回退。
  - **两目录语义说明**：`data/history.db` 保留在 `data/` 随操作备份回滚（确保索引库结构可回退）；`history/` 不再回滚，回滚期间新产生的附件孤儿文件或已被 prune 的旧附件缺失属可接受的非致命状态。
- **跨仓协商、旧包兼容与样例同步**：
  - 实施两目录备份时，Runtime 在 `hello.capabilities` 宣告 `operation.two_dir_backup.v1` 后，主仓与 Runtime 统一切换为 `directories: ["config", "data"]`（新备份不再包含或扫描 `history/`，也无需维护排除表或恢复期排除保留逻辑）；未宣告该能力时保持原 `["config", "data", "history"]` 契约口径。
  - 升级前生成的旧版三目录 ZIP（`directories: ["config", "data", "history"]`）在 `Restore` 时继续兼容校验与恢复。
  - 双仓共享样例（`docs/fixtures/operation-handoff/` ↔ `testdata/handoff/`）在代码实现 PR 中原子更新，避免契约先改导致既有测试失配。
- **容量预检与轮换**：Runtime 声明 `operation.rotation.v1` 时，在线变更在 `backing_up` 请求 `operation prune-backups`，保留最近两份可用历史恢复点以及活动、修复和引用中的备份。写包预留完整恢复与临时快照空间，恢复按 ZIP 展开体积检查。容量不足返回 `INSUFFICIENT_DISK_SPACE`，只有在线备份明确在拆卸前拒绝时才允许解封接单。

- **纯 Go Runtime 零 SQLite 引擎绑定**：T01 只冻结三目录备份的公共接口字段（`executor`、`completedAt`、`verifiedAtStop`、`archivePath`/`archiveSha256`、`restoreRequiredBeforeConfigLoad`）与停稳复核语义（「确认在线备份覆盖旧后端最后一次写入则 `reused`，否则在停稳状态重备 `rebacked_up`」）；具体如何做停稳复核及处理业务数据目录内 SQLite WAL 快照，交由 T08 结合主仓与纯 Go Runtime 实码验证定型，**契约不强制纯 Go Runtime 内嵌 SQLite 引擎，也不在 T01 提前写死跨语言字节水印公式**。
- **与现网 `UpgradeBackup` 衔接**：操作级归档（`<data-root>/backup/AUTO-MAS-op-<operationId>.zip`）与现网 `app/core/config/upgrade_backup.py`（`UpgradeBackup`）分阶段过渡——T08/T11 实施期间以 `active.json` 协调避免同一升级重复备份，T18 启用新架构后由新链路承接并退场旧入口。

### 4.2 路径 A：在线插件批次（`online-batch-success.json`）

> **在线生命周期（`operation.lifecycle.v1`）** 参见[逐项操作与整批恢复](plugin/environment-changes.md#在线插件批次)。以下记录描述现有 v1 交接。旧实例执行卸载或重载前须固定原始回滚备份，停稳核验另用执行后清单，不能以 `rebacked_up` 覆盖执行前数据。逐项回执单独保存，宿主和 Runtime 的恢复范围仅限 `config/`、`data/`、`history/`。其余资源由插件通过生命周期回调管理。

- **备份执行者**：`backup.executor = "python_online"`（仍在运行的旧后端在排空后刷盘并备份 `config/`、`data/`、`history/`）。
- **关键双时点**：**`backup.completedAt` (`2026-12-07T02:01:10Z`) `<` `oldBackend.exitedAt` (`2026-12-07T02:01:14Z`)**；停稳后 Runtime 核对确认备份有效（`verifiedAtStop = "reused"`，只有未执行生命周期变更且没有受保护外部资源的旧流程才可停稳重备为 `"rebacked_up"`）。
- **普通在线批次失败** Runtime 停止失败实例并确认退出。Electron 确认拟恢复的旧包撤包查询完整且安全后，由 Runtime 保留或换回旧环境，恢复拆卸前同批 `config/`、`data/`、`history/` 备份。Electron 收到 `dataRestored=true` 后按还原后的注册表复查撤包，通过后才启动旧后端并重新验证业务就绪。恢复失败或无法确认旧版本可用时进入无后端修复页。
- **同 SDK 热更失败** Electron 记录并跳过失败提交。确认停稳且旧包安全后，由 Runtime 换回匹配的源码和环境并还原同批数据。Electron 收到 `dataRestored=true` 后复查撤包，确认旧版本可用后启动旧后端。

### 4.3 路径 B：启动接管 / 整包升级（`startup-handoff-success.json`）

- **备份执行者**：`backup.executor = "runtime_startup"`（新版 Electron 接管后，由 Runtime 在确认旧后端彻底退出后执行停稳备份，`verifiedAtStop = "created_quiescent"`）。
- **关键双时点**：**`oldBackend.exitedAt` (`2026-12-07T02:09:25Z`) `<` `owner.startedAt` (`2026-12-07T02:10:02Z`) `<` `backup.completedAt` (`2026-12-07T02:10:12Z`)**。
- **整包升级失败恢复与数据读取顺序（严格对齐 `#2435` 流程图 1 与故障处置表）**：
  1. Runtime 停止启动失败的新后端实例并确认进程退出；
  2. 保留新版主程序与新 SDK（严禁降级主程序）；
  3. 在打开无后端修复页之前由 **Runtime** 在停稳态校验并解压同批归档（纯 Go 解压覆盖，不内嵌 SQLite 引擎）还原 `config/`、`data/`、`history/` 三个数据目录；
  4. 打开无后端修复页，按新 SDK 重新求解兼容插件组合或供用户临时移出可选插件或导出日志。

---

### T10 启动接管与恢复

- Electron 以独立的 `operation lease` 子进程持有同根 `operation.lock`。收到 `state.details.locked=true` 才可接管，关闭标准输入或进程退出即释放。磁盘文件存在本身不能说明锁被持有。
- 首装与跨版本接管查询预置和补装清单，同版暖启动只复查撤包和实际基线。换入前重解，在线批次按原批次锁接管。确认页展示包差异及数据影响，输入、基线与锁未变时复核候选，暂存路径不参与语义指纹。正式准备时仍强制校验源码提交与 SDK。同 SDK 热更没有新增契约拦截。
- 查询、求解和备份等可重试失败保留候选。用户退出启动时，`discard-candidate` 只清理换入前同编号候选，包含在线批次。正常退出保留待接管热更。换入中断时先核对现场，通常只续做原方案。若新旧环境均已撤包，Runtime 隔离两者并返回 `previousParked=true`、`nextStage=preparing`，允许在无后端修复页临时移出可选包后重新求解。
- 撤包优先于普通回退。整包升级、命中撤包或旧包撤回状态未查明时，禁止换回旧包。进入[保留现有环境的恢复分支](https://github.com/AUTO-MAS-Project/AUTO-MAS-Runtime/blob/616ddd1c4e21bde693a6e585ab436bf12dfefaf6/internal/handoff/repair.go#L20-L41)后，Runtime 校验同批归档并完整还原三个目录，校验失败转入修复。返回 `retained_current` 或 `retained_new_sdk_restored_data` 及 `dataRestored`。仅业务成功的 `completed/ready` 操作可清理承接的旧副本。
- 无旧环境的启动失败可用 latest-backup 按完成时间从新到旧查询首个校验通过的归档，用户指定该编号后 restore-backup 在停稳状态重新校验并恢复。业务就绪后先写成功版本和完成记录，等待 settle 返回或保留重试记录，再放行业务。强制停止或终态缺失不证明正常退出。安装器等旧进程退出后复读安装版本，版本检查失败写独立回执，成功安装清理同编号回执。桌面端成功启动后消费匹配当前版本和操作编号或手工安装的失败回执并提示用户。
- 暖启动的 `operation baseline-digest` 可先发 `workspace.check` 状态事件，`details.workspace` 与本地源码检查结果一致。收到后可并行查询撤包，仍须等待完整摘要成功。旧 Runtime 未提供该事件时单独执行 `workspace check`。
- 换入失败后按实际保留、隔离或还原的环境读取 T06 本地插件快照，更新修复页插件及版本。只回显仍可选的已确认临时移出项，重新预检提交完整选择，空数组表示清空。换入现场未核清时只允许重试原方案。退出修复与关闭窗口均等待启动清理。
- `candidate solve` 和 `candidate prepare` 持有暂存锁，按目标版本准备 Python。带 `item` 的下载事件提供字节进度，求解的逐源尝试计数不作为字节展示。内置索引按 C17 暂存根声明、`core/pyproject.toml` 和改写后的锁副本，原生锁及其证据保持不变。求解缓存按索引地址隔离，项目和虚拟环境仍按次清理。
- 在线批次只有锁时，`candidate verify --lock-only` 复核输入、证据与原生锁，返回 `lockVerified` 与 `wheels`，不声明环境已验证。先查锁定插件撤包，再准备候选和备份。
- `operation swap` 可随核验结果返回现役口径的 `environmentDigest`。业务就绪后将操作号和成功环境一起原子写入前端配置。若写入后仍处于 `verifying_boot`，核对相同操作、版本及源码后续做结案。

### T14 运行中准备同 SDK 热更（2026-12-18）

- 跟随 `dev` 的 alpha 安装不做同 SDK 热更：`dev` 上 SDK 契约变化频繁，且合入到版本回写之间存在同号窗口。
- 应用运行时 `workspace check --remote` 发现同分支新提交，Electron 在交接锁下写入 `same_sdk_hot_update`。先以 `preparing` 落盘，再用 `workspace stage --operation-id --release-commit` 钉住该提交，经 `planCandidate` 核对 SDK、求解并准备候选。成功后停在 `handoff_pending` / `waiting_handoff`。
- `processHandoff.oldBackend` 记录受监督的 Python 后端进程及其系统创建时间，不使用 Runtime 监督进程或就绪时刻；复用记录时刷新为当前进程。准备阶段不写 `exitReason`，准备后用户正常关机再开机仍执行开机自动任务。
- 运行中不弹窗，候选照常准备。求解结果与现役相比有任何包变化（含宿主间接依赖）或卸载项时清除 `confirmedAt`，下次启动展示完整方案；确认后锁与输入未变即复核并复用此候选。
- SDK 版本与现役不同返回不可重试的 `SDK_VERSION_MISMATCH`，标题栏提示需要整包升级，重新检查时同时刷新整包版本。同一提交只缓存这一种拒绝；求解无解可能因用户调整插件或上游补包而解开，每次检查都重新求解。热更约定 Python 版本不变，由发布分支规则保证，不另行比较。
- 求解无解或查询未完成时随拒绝结果带回结构化冲突报告，标题栏用共用冲突面板只读展示冲突插件、依赖者与缺包，并提供重新检查；卸载冲突插件在插件中心完成。
- 受管模式的运行中后端更新只走同 SDK 热更，旧接口的「同分支有新提交」不再提供点击更新入口，避免绕过 alpha 禁热更与失败提交跳过。
- 运行中失败一律按 `completed` / `cancelled` 结案，由 `settle` 清理候选后归档。先核对已就绪记录再查 `skipped-commits.json`，名单中的提交不再准备。
- 已有就绪记录时不追远端新提交：Runtime 只能清理当前记录的候选，先作废可用候选再验证新提交可能两头落空。新提交在换入后的下一轮检查准备。
- 下次启动时，只有本轮从 `preparing` / `handoff_pending` 接管、在换入前发现 SDK 不匹配或用户拒绝方案、且未隔离旧环境（无 `previousParked` / `replacedRevoked`）的热更才放弃并按现役环境重新启动。放弃后清理未完成时保留 `completed` 记录并提示重试。启动接管时查询未完成、求解无解、候选准备失败，或换入、撤包隔离、旧后端退出或备份核验失败，均保留操作记录并进入修复页。

## 5. 启动辨认守卫与确定性阶段路由（C27）

### 5.1 启动守卫顺序（降级阻断最前置）

对齐 `#2435` 流程图 1，Electron 启动时**先于常规临时目录清理**，严格按以下顺序判定：

1. **最前置降级阻断（独立于 `active.json` 解析）**：读取 `<data-root>/config/frontend_config.json` 的权威 `initializedVersion`；只要 `currentAppVersion < initializedVersion`，**无论磁盘是否存在 `active.json` 或其 `schemaVersion` 是否未知**，立即阻断启动、展示版本与修复入口、零删改现网环境（对照 `cases.downgradeBlocked`）。
2. **协议版本与记录完整性核验**。取得写租约后核对 `schemaVersion == 1` 且 `handoffProtocol == 1`。未知协议原样保留并阻断（对照 `cases.unknownProtocol`）。记录损坏或矛盾时，只有与上次成功版本、源码提交和现役环境摘要一致，且无换入或生命周期操作证据，才提供来源和轨迹、脱敏诊断包与确认隔离选项。默认停止启动并保留现场。
3. **旧操作与主进程身份辨认**：获取 `operation.lock` 后，若 `active.json` 记录的 `owner` PID 不存在或进程启动时间不匹配（PID 复用），辨认为上次中断遗留操作并接管（对照 `cases.interruptedHandoffResume`）。
4. **分阶段核对基线与磁盘真实身份**：
   - **换入前同主程序版本**：核对 6 项 `baseline` 指纹；若已装插件/环境/撤包基线漂移，废止旧候选并退回 `preparing` 重算与重新确认（对照 `cases.baselineDrifted`）。
   - **整包已覆盖、未换入**：若 `kind == "full_upgrade"` 且 `currentAppVersion == target.appVersion`，**必须先确认安装已完成（与覆盖期互斥已释放）且目标安装文件完整齐全**，再核对换入前 5 项旧环境基线匹配 `baseline`，按本轮输入重解、确认并复验候选后才推进至 `backing_up`（对照 `cases.fullUpgradeInstalledTakeover`）；若安装仍在进行或目标安装不完整，只能等待或进入修复页，**严禁备份、换入或启动后端**（对照 `cases.installerIncompleteBlocksTakeover`）。
   - **换入中/换入后**：以磁盘真实环境与源码摘要对比 `candidate` / `preservedPrevious` 裁决已切入或未切入，避免误判为基线漂移。
5. **无活跃记录且版本升高（直接运行安装器路径）**：若无 `active.json` 且 `currentAppVersion > initializedVersion`，按 `initializedVersion → currentAppVersion` 区间发起补装与求解。

出现未换入的误填初始化记录、未提交修复或尚未安装的整包交接时，先核实现役版本、源码和环境摘要。仅当原环境完好、无正在执行的更新器、无换入或生命周期操作证据时，才经 Runtime 清理未用候选，原样归档至 `history/<id>.aborted.json`，继续正常启动检查。已换入、存在旧副本或合法待接管的批次走原有恢复流程。

### 5.2 8 阶段确定性重试路由表

| 中断时 `stage` | 应定位/重试阶段 | 重试策略与安全边界 |
| --- | --- | --- |
| `preparing` | `preparing` | 重新执行 T02 查询与联合求解；保留已确认 `excludedVersions`；原环境零改动 |
| `draining_and_preparing` | `preparing` / `draining_and_preparing` | 在线批次按已确认的锁核验，启动更新接管重新查询和求解 |
| `backing_up` | `preparing` / `backing_up` | 更新接管先重解并复核确认，再核验退出和停稳备份 |
| `handoff_pending` | `preparing` | 核实实际安装和原始区间，重解后仅复用匹配同一锁且核验通过的材料 |
| `swapping` | `preparing` / `swapping` / `verifying_boot` | 核对环境、源码、同批备份和排除项。未移动可重算，部分移动仅续做原方案，已完成则核实发布状态 |
| `verifying_boot` | `rolling_back` / 修复重检 | 无旧环境时保留诊断，可确认还原历史备份。有旧环境时按撤包、整包、普通恢复分流 |
| `rolling_back` | `rolling_back` / 新修复操作 | 普通恢复成套回退。撤包替换或整包保留现役，完整恢复同批三个数据目录，保留原副本至业务就绪 |
| `completed` | 清理归档 | 幂等完成 `preservedPrevious`/候选清理并将 `active.json` 归档至 `history/` |

---

## 6. 共享样例清单与下游任务接入（C28）

### 6.1 共享样例（`docs/fixtures/operation-handoff/` ↔ `AUTO-MAS-Runtime/testdata/handoff/`）

由 `.gitattributes` 锁定 `*.lock -text -eol` 与 `*.json text eol=lf`，双仓逐字节一致并由 [`tests/core/test_operation_handoff_fixtures.py`](../tests/core/test_operation_handoff_fixtures.py) 守护：

| 文件 | 覆盖场景与关键契约不变量 |
| --- | --- |
| [`manifest.json`](./fixtures/operation-handoff/manifest.json) | 锁定 `fixtureCount = 6` 及 6 份样例的精确 `sizeBytes` 与裸 `sha256` |
| [`native.uv.lock`](./fixtures/operation-handoff/native.uv.lock) | Runtime 固定 **`uv 0.12.3 --no-config`**（CPython `3.12.13`）对最小虚拟宿主 + `auto-mas-core==5.10.0b1` + 真实已发布插件 `auto-mas-maa-adapter==0.1.4` 求解产出的精简原生锁（`1248` 字节，3 包），经 Runtime `uv.PlanLock()` 真实解析 |
| [`online-batch-success.json`](./fixtures/operation-handoff/online-batch-success.json) | 路径 A 成功：`python_online`、`backup.completedAt < oldBackend.exitedAt`、`reused`、`preservedPrevious`、`update_restart`、停稳还原后查询撤包 |
| [`startup-handoff-success.json`](./fixtures/operation-handoff/startup-handoff-success.json) | 路径 B 成功：`runtime_startup`、`oldBackend.exitedAt < owner.startedAt < backup.completedAt`、`created_quiescent`、`preservedPrevious`、`update_restart`、整包失败无后端修复恢复序 |
| [`unsolvable.json`](./fixtures/operation-handoff/unsolvable.json) | 运行中预检无解：`t02CatalogStatus = "ok"`、`t02YanksStatus = "yanked"`（`t02_cli` 退 `1`）+ `uv` 退 `1` 确定无解、`confirmedUninstalls = []`、`persistAsActiveNeedsRepair = false` |
| [`query-incomplete.json`](./fixtures/operation-handoff/query-incomplete.json) | 启动期 T02 `yanks` 未完成：`evidencePath = null`（Electron 写）、`t02_cli` 退 `1` + `queryIncomplete = true`、`excludedVersions` 保留既往 ∪ 本轮新确认并集、`persistAsActiveNeedsRepair = true` |
| [`interrupted-handoff.json`](./fixtures/operation-handoff/interrupted-handoff.json) | 8 个代表性中断与边界用例：`downgradeBlocked`、`unknownProtocol`、`baselineDrifted`、`interruptedHandoffResume`、`fullUpgradeInstalledTakeover`、`installerIncompleteBlocksTakeover`、`failedSwapRollback`、`uvExitOneArtifactReadFailed`（连同 4 份单场景共 12 个全局唯一 ULID） |

### 6.2 下游任务接入边界（`#2435`）

- **T02 (`#2437` / PR `#2428`)**：`catalog` 与 `yanks` 发行查询（第 3.4 节）。
- **T03 (`#2438` / PR `#2459`)**：`ChangeGate`、带令牌 `update_restart` 关闭与 3 项启动原因枚举（第 3.3 节）。
- **T06 (`#2441`)**：构造在线与启动修复等价的求解输入。
- **T07 (`#2442` / Runtime `T15.2`)**：受管 `uv` 联合求解、原样 `native.uv.lock`、`evidence.json`、独立候选准备及实际锁定 wheel 核验（Runtime `candidate.solve.v1` 能力与 `candidate solve/prepare/verify` 命令，Electron `RuntimeClient` 薄封装提交 `solver-input.json` 并消费结果）。
- **T08 (`#2443` / Runtime `T15.3`)**：候选换入、`preservedPrevious` 旧副本保留、停稳复核与兜底备份（结合实码定型 SQLite 处理，纯 Go 不强绑引擎）、按场景恢复。
- **T09 (`#2444`)**：离线可用冲突报告（区分无解、查询未完成与运行中预检失败）。
- **T10 (`#2445`)**：Electron 启动五步守卫（降级最前置）、跨进程操作锁与接管路由。
- **T11 (`#2446`)**：识别已还原环境的插件发现范围、插件加载、配置迁移与业务就绪上报。
- **T12 (`#2447` / Runtime `T15.4`) / T13 (`#2448`) / T14 (`#2449` / Runtime `T15.5`) / T15 (`#2450`)**：预置锁与安装器三条精简契约、整包交接、同 SDK 热更（`skipped-commits.json`）、在线插件批量变更及四路径联调验收（T16–T18）。
