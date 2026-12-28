# 配套 wheel 验收支持表

逐项登记实际执行过的记录。只有 `plugin_release_acceptance.py` 输出 `passed`（证据摘要匹配、SDK 兼容性、升级实测和整批依赖均通过）才在结果填「通过」；缺包、缺证据或缺升级基线时保持「待验收」。各阶段分开记录，口径见 [README.md](README.md)。

## A 合入前（测试构建 wheel）

宿主 PR / 合并后测试构建 wheel 验证契约、安装、升级和失败回滚；不要求真实配套包已上架。

| 宿主提交 | 平台 | 实际 SDK | 批次 | wheel 版本 | SHA-256 | 结果 |
| --- | --- | --- | --- | --- | --- | --- |
| `dbe0b1dde` | Windows x64 | `5.10.0b2.dev5` | 全部受维护包（26 个） | - | - | 待验收：本机没有当前 SDK 的测试构建 wheel 批次，未执行离线安装与 `tests/plugin_acceptance` |

## B 开发修订（源码宿主 + 实际发行源配套预发布包）

`scripts/plugin_release_acceptance.py --stage candidate`（自动选择未撤回的旧版本基线，在临时目标目录离线铺入旧 wheel 后以 `--upgrade` 替换为候选；依赖兼容性由整批求解按宿主锁定约束校验）；本次在 `2026-12-18` 用宿主 `2a49b6fff6fc3532524ba18c463a9ac5c4d44f2e`、Windows x64、SDK `5.10.0b2.dev5`、`https://pypi.org/simple/` 只读运行，逐包记录如下（由 `--markdown` 生成）：26 个包均「待验收」，其中 16 个没有精确 `auto-mas-core==5.10.0b2.dev5` 的兼容 wheel，1 个历史扫描超过 10 个版本（`maa_adapter`），1 个尚未发布，8 个有兼容 wheel 且升级实测通过、但缺当前宿主提交的严格 T04 证据。第三方样本位见下表末尾，尚无实测记录。

> 测量范围注记：本段由验收脚本提交 `2a49b6fff` 生成。该版本对命中候选一律执行导入冒烟（当时的升级安装为 `--no-deps --offline` 单 wheel 覆盖）；当前入口仅在候选命中 T04 证据时才执行导入冒烟并补装非宿主依赖，缺证据候选只做替换与元数据核对，不导入执行。因此本段 8 行 `missing` 证据的「升级实测通过」结论仅反映 wheel 替换与元数据核对，不包含导入验证；发版前须用当前代码重跑并按新输出刷新本段。

| 宿主提交 | 平台 | 实际 SDK | 插件名 | wheel 版本 | SHA-256 | 证据 | 升级 | 结果与原因 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `2a49b6fff6` | 3.12.13-windows-amd64 | 5.10.0b2.dev5 | baah_adapter | - | - | not_run | not_run | pending / no_sdk_compatible_wheel |
| `2a49b6fff6` | 3.12.13-windows-amd64 | 5.10.0b2.dev5 | bettergi_adapter | - | - | not_run | not_run | pending / no_sdk_compatible_wheel |
| `2a49b6fff6` | 3.12.13-windows-amd64 | 5.10.0b2.dev5 | general_emulator_adapter | 1.0.0b3 | 169e5c88d0c9d5fa10f26321503e2a458034de688257a6fc7d0254cea60611bd | missing | passed | pending / awaiting_evidence |
| `2a49b6fff6` | 3.12.13-windows-amd64 | 5.10.0b2.dev5 | hsr_adapter | - | - | not_run | not_run | pending / no_sdk_compatible_wheel |
| `2a49b6fff6` | 3.12.13-windows-amd64 | 5.10.0b2.dev5 | hsr_m7a | - | - | not_run | not_run | pending / no_sdk_compatible_wheel |
| `2a49b6fff6` | 3.12.13-windows-amd64 | 5.10.0b2.dev5 | hsr_sra | - | - | not_run | not_run | pending / no_sdk_compatible_wheel |
| `2a49b6fff6` | 3.12.13-windows-amd64 | 5.10.0b2.dev5 | ldplayer_adapter | 1.0.0b3 | 11b9c6cf1ee716bc294c2ea708d441c056017d9547e1b8292f1f43a7a523e6e9 | missing | passed | pending / awaiting_evidence |
| `2a49b6fff6` | 3.12.13-windows-amd64 | 5.10.0b2.dev5 | m9a_adapter | - | - | not_run | not_run | pending / no_sdk_compatible_wheel |
| `2a49b6fff6` | 3.12.13-windows-amd64 | 5.10.0b2.dev5 | maa_adapter | - | - | not_run | not_run | pending / history_scan_exhausted |
| `2a49b6fff6` | 3.12.13-windows-amd64 | 5.10.0b2.dev5 | maaend_adapter | - | - | not_run | not_run | pending / no_sdk_compatible_wheel |
| `2a49b6fff6` | 3.12.13-windows-amd64 | 5.10.0b2.dev5 | maafw_adapter | - | - | not_run | not_run | pending / no_sdk_compatible_wheel |
| `2a49b6fff6` | 3.12.13-windows-amd64 | 5.10.0b2.dev5 | maafw_agent_env | - | - | not_run | not_run | pending / no_sdk_compatible_wheel |
| `2a49b6fff6` | 3.12.13-windows-amd64 | 5.10.0b2.dev5 | maafw_project_update | - | - | not_run | not_run | pending / no_sdk_compatible_wheel |
| `2a49b6fff6` | 3.12.13-windows-amd64 | 5.10.0b2.dev5 | maafw_runner | - | - | not_run | not_run | pending / no_sdk_compatible_wheel |
| `2a49b6fff6` | 3.12.13-windows-amd64 | 5.10.0b2.dev5 | mod_avd_adapter | 1.0.0b4 | 6501186f47e560282f0a157421be115c667929aef8c49b762b54567c1417e051 | missing | passed | pending / awaiting_evidence |
| `2a49b6fff6` | 3.12.13-windows-amd64 | 5.10.0b2.dev5 | mss_adapter | - | - | not_run | not_run | pending / no_sdk_compatible_wheel |
| `2a49b6fff6` | 3.12.13-windows-amd64 | 5.10.0b2.dev5 | mumu_adapter | 1.0.0b3 | 622ff5e4d57b598d1a82555fac56b2876e1e41ed64a03e8b6729cdaa631aaae8 | missing | passed | pending / awaiting_evidence |
| `2a49b6fff6` | 3.12.13-windows-amd64 | 5.10.0b2.dev5 | oknte_adapter | - | - | not_run | not_run | pending / no_sdk_compatible_wheel |
| `2a49b6fff6` | 3.12.13-windows-amd64 | 5.10.0b2.dev5 | okww_adapter | - | - | not_run | not_run | pending / no_sdk_compatible_wheel |
| `2a49b6fff6` | 3.12.13-windows-amd64 | 5.10.0b2.dev5 | src_adapter | - | - | not_run | not_run | pending / no_sdk_compatible_wheel |
| `2a49b6fff6` | 3.12.13-windows-amd64 | 5.10.0b2.dev5 | whimbox_adapter | - | - | not_run | not_run | pending / no_sdk_compatible_wheel |
| `2a49b6fff6` | 3.12.13-windows-amd64 | 5.10.0b2.dev5 | win_process_adapter | 1.0.0b3 | dd2053ed8d2d20e55e2b49f17aefdb068474c63705a1550bdb0b5cb2cb7cfa60 | missing | passed | pending / awaiting_evidence |
| `2a49b6fff6` | 3.12.13-windows-amd64 | 5.10.0b2.dev5 | zzzod_adapter | - | - | not_run | not_run | pending / not_published |
| `2a49b6fff6` | 3.12.13-windows-amd64 | 5.10.0b2.dev5 | auto-mas-maafw-adapter-kit | 0.3.1 | 4557fee0f32df65ee111446388a8a3c45eccae54fbfd4a49463a94e42993e4a7 | missing | not_applicable | pending / awaiting_evidence |
| `2a49b6fff6` | 3.12.13-windows-amd64 | 5.10.0b2.dev5 | auto-mas-maafw-interface | 0.3.1 | 8ae2724a2ac700f0b258205444cca596e022d5b316355e5bf5efb7f99ab26e1b | missing | not_applicable | pending / awaiting_evidence |
| `2a49b6fff6` | 3.12.13-windows-amd64 | 5.10.0b2.dev5 | auto-mas-maafw-native | 0.3.0 | 44a91f81369efea9265ad690320cab377e5e22b37654c34aa791ab404f0b42be | missing | not_applicable | pending / awaiting_evidence |
| 待验收 | - | - | 第三方插件样本 | - | - | - | - | 待验收：以 `--package <发行名>` 验收，须声明 `auto-mas-plugin` 与 `auto-mas-id` 并声明兼容目标 SDK 的版本要求 |

## C 准备发版

### C1 发行宿主 + 实际配套 wheel（正式发行验收）

必须启动实际发行宿主（发行安装包/发行版应用）加载精确配套的真实 wheel，覆盖预置插件、迁移所需插件、旧配置升级，以及面板保存回读、任务和排序、账号引用与宿主消息。工作流前置回归不能替代本表。

| 发行宿主版本 | 安装包/制品摘要 | 平台 | 实际 SDK | 插件名 | wheel 版本 | SHA-256 | 复核项 | 结果 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| - | - | - | - | 预置与迁移所需插件 | - | - | 启动、旧档升级、面板回读、任务排序、账号引用、宿主消息 | 待验收 |

### C2 源码宿主前置检查（不替代 C1）

`plugin-acceptance.yml` 的 `stage=release, wheel_source=release`（要求完整验收）仅作发行前源码宿主前置回归。

| 宿主提交 | 平台 | 实际 SDK | 插件名 | wheel 版本 | SHA-256 | 证据摘要 | 升级实测 | 结果 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| - | - | - | 全部受维护包 | - | - | - | - | 待验收 |
