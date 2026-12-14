# T11 · 缺包旧档

沿用 [T05 旧档](../t05/legacy-maaend/)，验证[业务就绪的失败阶段](../../plugin/environment-changes.md#业务就绪的失败阶段)在缺包、撤包、加载失败下的结算，以及补包后旧档引用仍可定位。缺必需插件的旧档整体启动失败，盘上原配置与数据版本不变，交修复页处理。

## 复现

Windows x64、Python 3.12.13，在仓库根目录用匹配宿主锁文件的 Python 执行，`uv` 需在 PATH 中。这个 Python 自身不能装有 MaaEnd 适配包或 `auto-mas-maafw-interface`：普通启动按 `sys.path` 发现插件，宿主环境里已有的包会盖过临时旧档里的撤包和补包。两个 wheel 用 `tests/requirements-plugins.txt` 锁定的候选版本，由 `scripts/prepare_test_plugins.py` 构建。

```powershell
python scripts/prepare_test_plugins.py --candidate-wheel-dir $dir
python docs/testing/t11/check_legacy_restore.py $dir/auto_mas_maaend_adapter-0.1.2-py3-none-any.whl $dir/auto_mas_maafw_interface-0.3.1-py3-none-any.whl
```

脚本在开发态分普通启动和受管启动（`AUTO_MAS_OPERATION_ID`，插件放在受管 venv 布局的临时目录，只发现这个目录）各建一份临时旧档。初始盘面只有三份配置和仅记录 `v2.2` 的 `data/data.db`，每一步都在独立进程里走 `Config.check_data` + `Plugin.initialize`，并核对下表的结果。

| 步骤 | 普通启动 | 受管启动 |
| --- | --- | --- |
| v2.2 旧档、MaaEnd 不在环境 | `plugin_load` / `BUSINESS_REQUIRED_PLUGIN_MISSING`，`maaend_adapter`（`not_installed`）：仍尝试进程内补装，装不上时列出缺的专项 | 同左，不在进程内装包 |
| 补包后从同一旧档启动 | 就绪，迁至 `v2.3` | 同左 |
| 迁移后撤掉适配包 | `plugin_load` / `BUSINESS_REQUIRED_PLUGIN_MISSING`（`not_installed`） | 同左 |
| 包在但导入失败 | `plugin_load` / `BUSINESS_REQUIRED_PLUGIN_MISSING`（`load_failed`） | 同左 |
| 撤包重装 | 就绪 | 同左 |
| 撤包并从注册表删掉记录后补包 | 就绪，按存量配置要求启用 | 同左 |

每次失败后三份配置都与失败前逐字节相同，数据版本不变。

## CI 覆盖

不需要 wheel 的部分由下列用例覆盖，子进程启动桩统一在 [`tests/support/business_startup.py`](../../../tests/support/business_startup.py)：

- [`test_business_readiness_startup.py`](../../../tests/core/test_business_readiness_startup.py)：上表的缺包旧档、撤包与注册表无记录补包（用 `.test-plugins` 里的同一份包，补包后还核对托管、账号、计划与队列的引用），接手时加载失败，已配置游戏缺适配器，受管首次启动启用预置插件，用户停用的必需插件照报 `disabled`，低于迁移期下限报 `version_mismatch`，先补到低于下限的旧包失败、正常退出后换合规包重启照常接手（用户对那条记录点过停用时仍报 `disabled`）；
- [`test_business_readiness_lifespan.py`](../../../tests/core/test_business_readiness_lifespan.py)：经真实 `main.main()` 与健康接口结算三个阶段，发行态就绪冒烟；普通批次的候选配置引用了环境里没有的专项、验证启动失败后，回退启动在读配置前已换回同批备份。
