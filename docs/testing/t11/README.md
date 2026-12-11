# T11 · 缺包旧档与批次回退

沿用 [T05 旧档](../t05/legacy-maaend/)与同一组发行 wheel（摘要见 [T05](../t05/README.md#固定样本与复现)），验证[业务就绪的失败阶段](../../plugin/environment-changes.md#业务就绪的失败阶段)在缺包、撤包、加载失败下的结算，以及补包后旧档引用仍可定位。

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

## 待维护者确认后的调整

当前做法是：缺必需插件的旧档整体启动失败，交无后端修复页补包后重启。如果改为「集合内保留占位、其余业务继续启动」，要调整：

- 上表「缺包」「撤包」「加载失败」三行和对应用例改为断言启动就绪，缺包项改由占位或警告呈现；
- 另行断言占位托管不可运行，引用它的账号、计划、队列项仍可定位，补包后占位自动接回；
- 配置框架需支持未登记类型的占位（与 #2319 重叠），`BUSINESS_REQUIRED_PLUGIN_MISSING` 改为只用于 core 与本批要求。

批次回退的验证与此选择无关。

普通启动下进程内补装失败时没有缺包清单。若要修复页在非受管启动下也能列出缺包，需要把安装失败也结算为 `BUSINESS_REQUIRED_PLUGIN_MISSING`，这会改变 [T05 脚本](../t05/check_maaend_lifecycle.py)当前对 `OSError` 的断言。
