# 发行件验收与实测记录

本目录承接 [#2451](https://github.com/AUTO-MAS-Project/AUTO-MAS/issues/2451)（T16）：按开发修订和发行 SDK 分别验收真实配套 wheel，并留下可复核的实测记录。规则与相邻任务见 [发行件与旧档验收](../testing-and-release.md#25-发行件与旧档验收)、[发行验收](../environment-changes.md#发行验收) 和 [#2435](https://github.com/AUTO-MAS-Project/AUTO-MAS/issues/2435)。

## 三个阶段

| 阶段 | 时机 | 验收内容 | 入口 |
| --- | --- | --- | --- |
| A 合入前 | 宿主 PR / 合并后 | 用测试构建的 wheel 验证契约、安装、升级和失败回滚；不要求新 SDK 的真实配套包已上架 | `scripts/prepare_test_plugins.py` + `pytest tests/plugin_acceptance`；`plugin-acceptance.yml`（`wheel_source=artifact`） |
| B 开发修订 | SDK 契约变更合入 `dev` 且 CI 写入最终 `.devN` 后 | 从实际发行源下载配套预发布 wheel，核对 SDK 兼容范围、T04 证据摘要并实测从已装版本升级；缺包或缺证据记「待验收」 | `scripts/plugin_release_acceptance.py`；`plugin-acceptance.yml`（`stage=candidate, wheel_source=release`） |
| C 准备发版 | 发版前 | 用实际发行宿主和兼容目标 SDK 的真实 wheel 启动应用，复验预置插件、迁移所需插件、旧档升级，以及面板保存回读、任务排序、账号引用、宿主消息 | 发行宿主人工实测并写入支持表 C1；`plugin-acceptance.yml`（`stage=release, wheel_source=release`）只作 C2 源码宿主前置回归 |

开发修订的通过记录只适用于对应开发版本，不能当作发行 SDK 验收；C2 通过也不等于 C1 完成。

## 验收命令

阶段 B 与 C2 源码宿主前置：

```powershell
# 本轮目录必须为空；报告与逐包支持表写到独立文件。--expected-digests 可重复传文件或目录
uv run --no-sync python scripts/plugin_release_acceptance.py `
  --host-root . --stage candidate `
  --download-dir acceptance-wheels --report acceptance-report.json `
  --markdown acceptance-support.md `
  --expected-digests acceptance-evidence
# 只验收子集或第三方样本（可重复或逗号分隔；未在清单中的名称按第三方插件处理，
# 须声明 auto-mas-plugin 与唯一 auto-mas-id 并声明兼容目标 SDK 的依赖）
uv run --no-sync python scripts/plugin_release_acceptance.py --package auto-mas-maa-adapter,third-party-plugin
```

未传 `--upgrade-baseline` 时自动取比候选旧且有当前平台兼容 wheel 的最高版本作为已装基线；没有任何旧版本的首版新插件记 `upgrade=not_applicable / new_package`，不阻塞严格模式。显式传入 `--upgrade-baseline` 时允许指向已撤回版本，用于验证撤包替代升级，并在报告 `upgradeInfo.baselineYanked` 记录。

验收通过后，再用本轮制品跑离线安装、集成测试与插件 E2E（子集验收传 `--packages`）：

```powershell
uv run --no-sync python scripts/prepare_test_plugins.py --wheel-dir acceptance-wheels
uv run --no-sync python -m pytest tests/plugin_acceptance -q
```

`--download-dir` 只接收已通过验收（`passed`）的 wheel；待验收与失败制品不会写入。未指定 `--host-sha` 时取宿主检出 `HEAD`，传入 `--sdk` 时必须与宿主实际 SDK 一致。`--stage release` 要求宿主 `res/version.json` 的发行版本映射后与实际 SDK 一致且不含 `.devN`。

`.github/workflows/plugin-acceptance.yml` 的发行源模式固定主仓与受维护宿主提交：输入 `host_sha`、`wheel_source=release`、`stage=candidate|release`、可选的 `packages`（逗号分隔子集/第三方样本）、`evidence_manifest`（JSON 数组，每项 `{repository?, run_id?, artifact|pattern}`，用于收集分布在各配套插件仓的 T04 报告；跨仓条目需要 `secrets.EVIDENCE_TOKEN`）、同仓快捷写法 `expected_digest_artifact`（逗号分隔，每项为精确名或 Go `filepath.Match` 通配 `*`/`?`/`[...]`；含通配字符的项走 `--pattern`，其余走 `--name`）与 `expected_digest_run_id`（留空取本次运行），以及可选 `upgrade_baseline`（逗号分隔，仅需指定撤包替代基线时使用）。`workflow_dispatch` 手动触发时证据 artifact 来自另一次运行，使用 `expected_digest_artifact` 或 `evidence_manifest` 中省略 `run_id` 的条目时才需填写 `expected_digest_run_id`；仅传各条目自带 `run_id` 的 `evidence_manifest` 时不要求。`workflow_call` 留空即读取调用方本次运行。

非严格模式下存在待验收包时，对已就绪的子集求解并在通过时交付其 wheel，同时跳过后备的整批集成测试与插件 E2E；工作流在 `stage=release` 时进入严格模式（存在待验收即失败），本地 CLI 可另传 `--require-complete` 对 `stage=candidate` 开启同样口径。发行版本与 `.devN` 校验统一由 CLI `--stage release` 完成。

自动选源时，每轮只从一个源收集和验收制品。基线缺失、远端下载失败或无解仅由当前索引可见版本造成时，依次尝试下一个源。明确的约束冲突、撤包或摘要不符直接结算，不跨源拼装制品。

若有源列出制品但下载失败、其余源尚未同步，报告将该包列为待验收，在 `downloadFailures` 中保留失败来源及可用的 HTTP 状态码，支持表同步标注。非严格模式可退出 0，严格模式仍失败。只有下载故障、没有缺包证据时仍按失败处理。

## 状态口径

| 状态 | 含义 | 退出码 |
| --- | --- | --- |
| `passed`（通过） | 从发行源下载、身份及证据摘要一致、SDK 满足声明、升级实测通过、整批依赖可解 | 0 |
| `pending`（待验收） | 未发布、无当前平台 wheel、无兼容目标 SDK 的 wheel、历史扫描超过上限、缺证据或证据仅含其他平台、证据非严格档或当前阶段未 PASS、升级基线不可用、子集依赖无解（`subset_dependency_unresolved`）等 | 非严格 0；严格非零 |
| `failed`（失败） | 身份或元数据无效、SDK 不符、证据冲突或摘要不一致、升级替换失败或版本未升高、整批依赖无解 | 非零 |
| 输入错误 | 参数、宿主、清单、证据输入无效（如宿主/SDK/平台与证据不符、报告含 FAIL 或 `tool_error`/`blocked`） | 2 |
| 依赖求解工具错误 | uv 不可用、索引或缓存异常等非明确无解故障；已就绪的单包行降为 `pending / dependencies_not_run` 并保留子结果 | 非零 |

证据只接受 T04 `plugin-compliance.json` 的 `provenance[]`（实际受检制品），不把 `skipped_wheels[]` 或验收自身输出当作通过证据；同一平台优先级出现摘要冲突记 `evidence_conflict`。有效证据须同时满足：当前平台、`host_commit` 与宿主一致、`host_core_version` 等于实际 SDK、`blocked=false`、`tool_error=false`、`enforcement_mode=enforce-strict`、`stage_status.static/install` 为 `PASS`、`runtime` 不为 `FAIL/tool_error`，且 `artifact_coverage[path]` 非空并至少一项 `PASS`：`RUNTIME_RULES` 允许 `PASS/NOT_RUN/NOT_VERIFIED/NOT_APPLICABLE/SKIPPED_DEFERRED_PHASE`（社区候选跳过动态检查、纯原生共享库），其余静态规则允许 `PASS/NOT_APPLICABLE/NOT_RUN/SKIPPED_DEFERRED_PHASE`，出现 `FAIL/tool_error/NOT_VERIFIED` 记覆盖不全。`--expected-digests` 传目录时按报告归类而不中断整批：其它平台跳过，旧宿主/旧 SDK 报告记对应包 `evidence_stale`，当前平台失败报告记 `evidence_check_failed`，`shadow`/非严格档记 `evidence_not_strict`，缺失阶段记 `evidence_incomplete`，覆盖不全记 `evidence_coverage_incomplete`，损坏或非 T04 文件记入 `skippedReports`；显式传入单个文件时上述问题直接报输入错误（退出码 2）。发行源查询失败记 `failed / query_failed`，不复用旧缓存。空配套清单或含用户名密码的 `--source` 按输入错误拒绝。

有证据时只验收证据指定的文件名与摘要；没有证据时按当前平台 `sys_tags()` 优先级从新到旧选择第一个 `Requires-Dist` 声明兼容目标 SDK 的 wheel，先校验 SDK 依赖再校验插件身份，历史旧版不会误报 `metadata_invalid`；最多扫描 `MAX_HISTORY_SCANS`（10）个版本，超出记 `history_scan_exhausted`。

升级实测从同一发行源下载基线 wheel，在临时目标目录离线铺入基线旧 wheel（`uv pip install --no-deps --offline`）再以 `--upgrade` 替换为候选并回读版本与 `Requires-Dist`；不套用新版宿主的 `constraints.txt`，也不把求解用的纯元数据合成 wheel 交给 `uv pip install`，历史基线的 SDK 区间依赖与新版宿主差异不会误杀，共享求解目录只写入目标 SDK 的 core 合成 wheel。仅当候选通过 T04 证据匹配时，才复用宿主解释器环境并仅向隔离目录安装候选新增的非宿主依赖（不含 `auto-mas-core` 与宿主 `uv.lock` 锁定依赖，按传递依赖逐层展开，模块名经参数传递，不拼进代码）做一次隔离进程导入冒烟；缺证据的候选与第三方未审查包只做替换与元数据核对，不导入执行。依赖兼容性统一由整批求解按宿主锁定约束校验。uv 不可用/超时记 `upgrade_tool_error`（非零退出），基线下载失败记 `baseline_download_failed`；非宿主依赖无解记 `upgrade_import_failed`，直接 URL 依赖不按索引名解析而记 `upgrade_import_url_dependency`。该步骤证明 wheel 替换、依赖声明与导入成功，不覆盖旧档迁移；旧档迁移沿用 T05/T11 样本脚本。

对已就绪子集（证据与升级均通过）执行整批依赖求解，复用宿主 `uv.lock` 锁定依赖元数据与合成 `auto-mas-core` wheel，`uv pip compile --only-binary :all:`。求解通过时子集记 `passed` 并交付 wheel；完整清单明确无解记 `failed / dependency_unresolved`；非完整批次明确无解时，只有当已就绪 wheel 声明了受维护清单中尚未就绪且不在宿主锁定依赖中的包（`resolution.missingDependencies`，即缺席维护包/共享库所致）才保持 `pending / subset_dependency_unresolved`，其余（含普通 PyPI 第三方依赖或清单外名称）仍记 `failed / dependency_unresolved` 并非零退出；其余非零退出记 `tool_error`。

版本演进规则：旧 SDK 仍受支持时，切换精确目标的配套包提升插件主版本，旧线在原主版本内继续维护；撤回旧包前，为每条仍受支持的 SDK 线验证替代包。

## 样本与发版前复核

- 样本覆盖官方插件、第三方插件和存在旧档迁移的插件。旧档沿用 [T05 旧档](../../testing/t05/README.md) 与 [T11 缺包旧档](../../testing/t11/README.md)。
- 每个受维护插件为每个受支持的开发修订和发行 SDK 分别验证并发布配套包；清单见 [packages.toml](../../../tests/plugin_acceptance/packages.toml)。
- C1 发行宿主需人工复核：启动、预置插件与迁移插件启用（来源 `installed`）、旧配置升级后 UID/账号/计划引用与队列顺序、面板保存回读与过期保存 `stale_config`、任务与排序、账号引用、宿主消息在线投递与离线失败。现有对应入口：`scripts/prepare_test_plugins.py`、`tests/plugin_acceptance`、`vp run e2e:plugins:check`、`docs/testing/t11/check_legacy_restore.py`、`tests/plugin_acceptance/test_adapter_upgrade.py`、`frontend/src/plugin-panel/runtime/PluginUiMount.test.ts`、`tests/core/test_plugin_ws_relay.py`。

实测结果见 [support-table.md](support-table.md)。未执行或配套包尚未发布时保留「待验收」，发布后用同一入口重跑并更新。
