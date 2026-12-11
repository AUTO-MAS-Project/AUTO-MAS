# T11 · 缺包旧档、批次回退与实包验证

沿用 [T05 旧档](../t05/legacy-maaend/)与同一组发行 wheel（摘要见 [T05](../t05/README.md#固定样本与复现)），验证[业务就绪的失败阶段](../../plugin/environment-changes.md#业务就绪的失败阶段)在缺包、撤包、加载失败下的结算，补包后旧档引用仍可定位，并在开发态与发行态 SDK 下走真实后端核对健康响应。

## 复现

Windows x64、Python 3.12.13，在仓库根目录用匹配宿主锁文件的 Python 执行，`uv` 需在 PATH 中。这个 Python 自身不能装有 MaaEnd 适配包或 `auto-mas-maafw-interface`：宿主在普通启动下按 `sys.path`、在受管启动下按 `site.getsitepackages()` 发现插件，共享 venv 里已有的包会盖过临时旧档里的撤包和补包。脚本启动前另起一个同解释器、同环境变量的进程，读出子进程实际会搜索的目录（`sys.path`、`site-packages`、用户 site），发现被测包就以非零退出并列出位置；缺包的 CI 用例也做同样的检查。遇到时请换用不含这些包的 venv，或先从该环境卸载。

排除规则：仓库的测试插件目录 `.test-plugins`（由 `scripts/prepare_test_plugins.py` 生成，CI 也会准备，其中含 MaaEnd 候选包）不算宿主环境。

- `tests/conftest.py` 把它插进 pytest 进程的 `sys.path`，所以前置检查不看 pytest 进程自己的 `sys.path`，只看子进程的搜索目录。
- 子进程启动时从 `sys.path` 剔除这个目录，即使它经 `PYTHONPATH` 带进来，被测包也只能来自临时旧档的插件目录。
- 目录清单在脚本的 `TEST_PLUGIN_DIRS`；以后 conftest 再注入别的插件目录，要一并加进去。

```powershell
Get-FileHash $adapter, $interface -Algorithm SHA256
python docs/testing/t11/check_legacy_restore.py $adapter $interface
```

脚本分普通启动和受管启动（`AUTO_MAS_OPERATION_ID`，插件放在受管 venv 布局的目录）各建一份临时旧档。初始盘面只有三份配置和仅记录 `v2.2` 的 `data/data.db`，每一步都在独立进程里走 `Config.check_data` + `Plugin.initialize`。

| 步骤 | 普通启动 | 受管启动 |
| --- | --- | --- |
| v2.2 旧档、MaaEnd 不在环境 | `plugin_load` / `BUSINESS_PLUGIN_LOAD_FAILED`：仍尝试进程内补装，装不上时没有缺包清单 | `plugin_load` / `BUSINESS_REQUIRED_PLUGIN_MISSING`，列出 `maaend_adapter`（`not_installed`），未调用安装 |
| 补包后从同一旧档启动 | 就绪，迁至 `v2.3` | 同左 |
| 迁移后撤掉适配包 | `plugin_load` / `BUSINESS_REQUIRED_PLUGIN_MISSING`（`not_installed`） | 同左 |
| 包在但导入失败 | `plugin_load` / `BUSINESS_REQUIRED_PLUGIN_MISSING`（`load_failed`，`errorType` 为 `PluginPrecheckError`，不带异常正文） | 同左 |
| 重装 | 就绪 | 同左 |

每次失败后，三份配置都与失败前的内容逐字节相同，数据库版本也不变。补包或重装后，下面这些引用仍然保留：

- 托管 1 的账号 3 引用计划 2；
- 计划 2 的资源任务为 `T-Creds`；
- 队列 5 按顺序包含项 6、7，分别引用托管 1 和通用托管 4。

2026-12-08 在 `codex/t11-legacy-restore` 上用 MaaEnd `1.0.0.dev1` 实测两种模式全部通过。合入 upstream/dev `e9a55e83b`（含 #2319、#2557）后，`1.0.0.dev1` 与新宿主不兼容（导入时报 `PydanticUserError`），12 月 8 日的结果不再适用。

2026-12-11 改用 `scripts/prepare_test_plugins.py` 按 `tests/requirements-plugins.txt` 构建的候选 wheel 重跑（合入 upstream/dev `a7696728a` 之后）：

| wheel | 来源提交 | SHA-256（本机构建） |
| --- | --- | --- |
| `auto_mas_maaend_adapter-0.1.2-py3-none-any.whl` | AUTO-MAS-Project/AUTO-MAS-MaaEnd-Adapter `ad3062917b6b75f4dbb0657d778ccaac3961ee85` | `75fa698fe092202954598e773f955e2bbb86df71192b906fbaaeb5b8d7568ea8` |
| `auto_mas_maafw_interface-0.3.1-py3-none-any.whl` | AUTO-MAS-Project/AUTO-MAS-MaaFW `0a3ce836a7c2191c083986e1399dca42b19064ad`（`packages/auto-mas-maafw-interface`） | `1b260e36bac739c8af0d4ade4a45ccaf85046c5f33ba2f5aa7cbc6fc6d1ef2d0` |

两种模式下五步全部通过，补包与重装后上面三条引用都在。wheel 是本机从源码构建的，SHA-256 只用于核对这次运行用的是同一份文件，换台机器重新构建时可能不同。

```powershell
python scripts/prepare_test_plugins.py --candidate-wheel-dir $dir
python docs/testing/t11/check_legacy_restore.py $dir/auto_mas_maaend_adapter-0.1.2-py3-none-any.whl $dir/auto_mas_maafw_interface-0.3.1-py3-none-any.whl
```

不需要 wheel 的部分由 [`tests/core/test_legacy_restore.py`](../../../tests/core/test_legacy_restore.py) 在 CI 覆盖：

- 两种模式下的缺包旧档，另各跑一遍「测试插件目录经 `PYTHONPATH` 带进子进程」，确认 CI 准备好 `.test-plugins` 后缺包仍然成立；
- 普通批次回退：本批要求的插件缺失时，验证启动按 `plugin_load` 失败；随后模拟失败批次写过盘，再带恢复清单经真实 `main.main()` 重启。用例断言首次导入 `Config` 之前三目录已换回同批备份，失败批次的要求不再核对，换回的旧环境照常就绪。

## 开发态与发行态 SDK

2026-12-11 核对的 SDK 情况（合入 upstream/dev `a7696728a` 之后）：

| | 开发态 | 发行态 |
| --- | --- | --- |
| 来源 | 源码 `plugins/auto_mas_core`，`AUTO_MAS_ENV=development` | 同一份源码，`AUTO_MAS_ENV=production` |
| 宿主有效 SDK 版本（`effective_core_version`） | `5.10.0b2.dev2` | `5.10.0b2.dev2`（#2557 起两种模式相同） |
| `auto-mas-core` 元数据 | `5.10.0b2.dev2` | `5.10.0b2.dev2` |

2026-12-10 时开发态为 `v5.10.0-beta.2`、发行态为 `v5.10.0-beta.1`，元数据都是 `5.10.0b1`；那一版矩阵的结果见下方「历史结果」。`auto-mas-core` 不在 PyPI 上，SDK 只随宿主分发。

本矩阵用两组 MaaEnd wheel：

| 用途 | wheel | 来源 | 对宿主 SDK 的要求 |
| --- | --- | --- | --- |
| 正例 | `auto_mas_maaend_adapter-0.1.2`，配 `auto_mas_maafw_interface-0.3.1` | `tests/requirements-plugins.txt` 锁定的候选版本，由 `scripts/prepare_test_plugins.py` 从 AUTO-MAS-Project/AUTO-MAS-MaaEnd-Adapter `ad3062917b6b75f4dbb0657d778ccaac3961ee85`、AUTO-MAS-Project/AUTO-MAS-MaaFW `0a3ce836a7c2191c083986e1399dca42b19064ad` 构建；本机 SHA-256 分别为 `75fa698fe092202954598e773f955e2bbb86df71192b906fbaaeb5b8d7568ea8`、`1b260e36bac739c8af0d4ade4a45ccaf85046c5f33ba2f5aa7cbc6fc6d1ef2d0` | `>=5.10.0b2,<6` |
| 反例（应被拒绝） | `auto_mas_maaend_adapter-1.0.0.dev1`，配 `auto_mas_maafw_interface-0.3.0` | PyPI 发行 wheel，摘要见 [T05](../t05/README.md#固定样本与复现) | `==5.10.0b2` |

按 PEP 440，`5.10.0b2.dev2` 低于 `5.10.0b2`，两组 wheel 对宿主 SDK 的要求都不满足。发行态在导入前做发行环境核验，所以正例在发行态也会被拒；开发态不做这项核验，正例可以正常启动。宿主升到 `5.10.0b2` 之后，正例应能在发行态通过，届时按下面的清单更新预期。反例在开发态还有第二个问题：插件里未加类型注解的 `ui_native_session` 会被 #2319 之后的配置模型当成字段，导入时报 `PydanticUserError`。

两项与合规相关的机制在这里要分开看：

- 开发态本地插件的合规隔离门禁由 `AUTO_MAS_PLUGIN_DEV_COMPLIANCE` 控制（`app/plugin/runtime/dev_selection.py`），只在开发态生效。#2558 起默认开启，脚本没有设置它，按默认开启运行。
- 发行态旧共享环境在导入插件前核对发行元数据与依赖闭包（`_verify_installed_environment`），这项核验没有开关，发行态下的拒绝来自它。
- 当前基线已没有 `AUTO_MAS_PLUGIN_MARKET_COMPLIANCE` 开关。

```powershell
python scripts/prepare_test_plugins.py --candidate-wheel-dir $dir
python docs/testing/t11/check_sdk_matrix.py $dir/auto_mas_maaend_adapter-0.1.2-py3-none-any.whl $dir/auto_mas_maafw_interface-0.3.1-py3-none-any.whl $rejectedAdapter $rejectedInterface
```

前置条件与上面的旧档脚本相同，启动前做同样的检查（四个 wheel 一起查）。脚本对每种 SDK 各建若干份 T05 旧档并装好 wheel，在独立进程里跑真实 `main.main()`。服务器换成直接进入应用 lifespan，经 ASGI 读 `/api/core/health`，不监听端口；插件环境同步换成空操作。

启动与健康断言放在 [`tests/support/business_startup.py`](../../../tests/support/business_startup.py)，与下面的 CI 用例共用。手动矩阵每次启动最多等 240 秒结算，子进程另留 60 秒退出余量。超时先结束子进程的全部后代再结束子进程，并判为启动异常；脚本遇到启动异常只输出一行结论（附子进程 stderr 末尾）并以非零退出。

验收范围是实包在开发态与发行态 SDK 下的 Python 业务就绪契约（经健康接口读取），不是 Electron / Runtime 整包的端到端验证。

预期按固定的宿主版本与 wheel 约束事先声明，不按实际结果选分支。脚本里的常量：

- `HOST_CORE`：宿主有效 SDK 版本，每次首次启动都核对；
- `COMPATIBLE_WHEEL`、`REJECTED_WHEEL`：正例和反例的发行名与版本，传入的 wheel 不符时脚本直接报错；
- `FIRST_START`：每组 wheel 在每种 SDK 下 v2.2 旧档首次启动的阶段、错误码，以及原因链里必须出现的异常类型或文字。

实际结果与声明不符时脚本失败，失败信息点名要更新的常量。

「适配包导入失败」场景往适配包注入一条 `ImportError`。消息里带假路径和假密钥，用 `repr` 写入源码，避免 Windows 路径里的 `\U` 被当成转义而先报语法错误。脚本在子进程里记下启动加载失败的原因链，先确认失败确实由这条 `ImportError` 触发，再断言缺包列表 `missingPlugins` 不含这些值。健康响应的其他字段不做硬断言：带出探针值或临时目录的字段只记录下来，跑完后输出（见发现 2）。

开发态的正例场景都从首次启动迁移后的旧档复制。发行态下正例在首次启动就被拒，因此改用开发态迁出的 `v2.3` 旧档再以发行态启动一次：

| 场景 | 开发态 | 发行态 |
| --- | --- | --- |
| 反例 `1.0.0.dev1`：v2.2 旧档首次启动 | `plugin_load` / `BUSINESS_REQUIRED_PLUGIN_MISSING`，`maaend_adapter`（`load_failed`，`errorType` 为 `PluginPrecheckError`），原因链里有 `PydanticUserError`；三份配置与数据库版本 `v2.2` 不变 | 同左，原因链为发行环境核验失败 |
| 正例 `0.1.2`：v2.2 旧档首次启动 | 就绪，MaaEnd `0.1.2` 已启用，迁至 `v2.3` | 同反例：`load_failed`，原因链为发行环境核验失败，配置与 `v2.2` 不变 |
| 正例：迁移后的 `v2.3` 旧档再启动 | 就绪，`businessFailure` 为空 | `plugin_load` / `BUSINESS_REQUIRED_PLUGIN_MISSING`，`maaend_adapter`（`load_failed`），原因链为发行环境核验失败 |
| 正例：适配包导入失败 | `plugin_load` / `BUSINESS_REQUIRED_PLUGIN_MISSING`，`maaend_adapter`（`load_failed`），`errorType` 为 `PluginPrecheckError`；原因链里是注入的 `ImportError`，缺包列表不含假路径和假密钥 | 不适用：插件已在首次启动被拒 |
| 正例：`scripts.yaml` 损坏 | `config_migration` / `BUSINESS_MIGRATION_FAILED` | 见 CI 用例 |
| 正例：历史库路径被目录占住 | `business_start` / `BUSINESS_START_FAILED` | 见 CI 用例 |

每次启动的健康响应都低于 64 KiB，且登记了 `businessReadinessStages: 1`。缺包项不带导入错误正文，也不带本地路径（硬断言只覆盖 `missingPlugins`）。2026-12-11 在 `codex/t11-real-package`（合入 upstream/dev `a7696728a` 与 #2491、#2529 的最新提交之后）实测，两种 SDK 的结果都与上表一致；开发态配置损坏一项照旧记下 `backgroundError` 与 `businessFailure.message` 带出了本地路径（见发现 2）。

### 宿主版本变化时需要同步更新的位置

宿主 SDK 版本、版本下限或配套 wheel 变化时，按下面的清单逐项核对：

1. `check_sdk_matrix.py`：`HOST_CORE`；正例换版本时改 `COMPATIBLE_WHEEL` 和它上方注释里的来源提交；`FIRST_START` 里四组预期（宿主升到 `5.10.0b2` 后，正例在发行态应改为就绪）。
2. 本文件：上面的 SDK 情况表、wheel 表（版本、来源提交、SHA-256）、场景表和结果行；旧档脚本一节的 wheel 表和结果行。
3. `tests/requirements-plugins.txt` 与 `scripts/prepare_test_plugins.py` 的 `_CANDIDATE_SOURCES`：属于 dev 维护的锁定，正例跟着它走，这里不单独改。
4. `check_legacy_restore.py` 不写死版本；它的缺包用例只依赖排除规则（`TEST_PLUGIN_DIRS`），conftest 再注入新的插件目录时要一并加入。
5. T11 的 pytest 用例不写死 SDK 或 MAA 下限：版本下限按 `_minimum_version` 读取，宿主版本由 `tests/support/business_startup.py` 实时读出。

### 历史结果

- 2026-12-10，在合入 #2528 后的 `codex/t11-real-package` 上用 MaaEnd `1.0.0.dev1` 实测全部通过：当时开发态宿主为 `5.10.0b2`，正好满足 `==5.10.0b2`，首次启动就绪；发行态宿主为 `5.10.0b1`，被核验拒绝，只得到 `BUSINESS_PLUGIN_LOAD_FAILED`，没有缺包清单。
- 2026-12-11 合入 upstream/dev `e9a55e83b` 后，宿主变为 `5.10.0b2.dev2`，`1.0.0.dev1` 在两种模式下都被拒，旧矩阵按设计在宿主版本核对处失败。本版改为正例、反例分开声明。

不依赖 MaaEnd 的三种情况（就绪、`scripts.yaml` 损坏、历史库不可用）由 [`tests/core/test_business_readiness_lifespan.py`](../../../tests/core/test_business_readiness_lifespan.py) 在 CI 覆盖。它用只含通用托管的 `v2.3` 配置，开发态与发行态各跑一遍，结算与上表开发态一列相同。本机一次启动约 6 秒，用例只等 60 秒结算，卡住时不会长时间占用 CI。

### 发现

1. 发行态下，旧共享环境里与宿主 SDK 不兼容的插件在加载前就会被拒：#2528 起，宿主在导入前核对已安装插件的发行元数据与依赖闭包。这项核验与开发态的 `AUTO_MAS_PLUGIN_DEV_COMPLIANCE` 门禁无关。2026-12-10 时 MaaEnd `1.0.0.dev1`（`==5.10.0b2`）因宿主为 `5.10.0b1` 被拒；现在宿主为 `5.10.0b2.dev2`，连 dev 锁定的候选 `0.1.2`（`>=5.10.0b2,<6`）也满足不了，发行态没有能正常启动的 MaaEnd wheel，要等宿主升到 `5.10.0b2`。
   - 迁移后的旧档经必需插件核对，报 `BUSINESS_REQUIRED_PLUGIN_MISSING`，缺包清单里是 `load_failed`。
   - v2.2 旧档首次启动走旧档升级的接手路径。2026-12-10 实测时加载异常原样上抛，只得到 `BUSINESS_PLUGIN_LOAD_FAILED`，没有缺包清单。#2491 的 `5ce28928c` 起，接手路径上已装好的必需插件加载或启用失败，同样按 `load_failed` / `not_enabled` 进缺包清单；2026-12-11 实测发行态首次启动报 `BUSINESS_REQUIRED_PLUGIN_MISSING`，`maaend_adapter`（`load_failed`），原因链为发行环境核验失败。普通启动进程内装包本身失败时仍没有清单（见文末）。
   - 受管 venv 不做这项核对，兼容性由 Runtime 求解保证。
2. 配置损坏时，`backgroundError`（dev 既有，最多 300 字原文）与 `businessFailure.message` 都会带出 YAML 解析错误里的本地路径。缺包项已只带异常类型名，但这两个摘要字段仍可能回显异常正文。

## 待维护者确认后的调整

当前做法是：缺必需插件的旧档整体启动失败，交无后端修复页补包后重启。如果改为「集合内保留占位、其余业务继续启动」，要调整：

- 上表「缺包」「撤包」「加载失败」三行和对应用例改为断言启动就绪，缺包项改由占位或警告呈现；
- 另行断言占位托管不可运行，引用它的账号、计划、队列项仍可定位，补包后占位自动接回；
- 配置框架需支持未登记类型的占位（与 #2319 重叠），`BUSINESS_REQUIRED_PLUGIN_MISSING` 改为只用于 core 与本批要求。

批次回退的验证与此选择无关。

普通启动下进程内补装失败时没有缺包清单。若要修复页在非受管启动下也能列出缺包，需要把安装失败也结算为 `BUSINESS_REQUIRED_PLUGIN_MISSING`，这会改变 [T05 脚本](../t05/check_maaend_lifecycle.py)当前对 `OSError` 的断言。
