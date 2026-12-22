# T11 · 缺包旧档

沿用 [T05 旧档](../t05/legacy-maaend/)，验证[业务就绪的失败阶段](../../plugin/environment-changes.md#业务就绪的失败阶段)在缺包、撤包、加载失败下的结算，以及补包后旧档引用仍可定位。缺必需插件的旧档整体启动失败，盘上原配置与数据版本不变，交修复页处理。

## 复现

Windows x64、Python 3.12.13，在仓库根目录用匹配宿主锁文件的 Python 执行，`uv` 需在 PATH 中。这个 Python 自身不能装有 MaaEnd 适配包或 `auto-mas-maafw-interface`：普通启动按 `sys.path` 发现插件，宿主环境里已有的包会盖过临时旧档里的撤包和补包。从与宿主 SDK 匹配的配套批次取得 `auto-mas-maaend-adapter` 与 `auto-mas-maafw-interface` 两个 wheel，按文件路径传给脚本。

```powershell
python docs/testing/t11/check_legacy_restore.py $dir/auto_mas_maaend_adapter-0.1.2-py3-none-any.whl $dir/auto_mas_maafw_interface-0.3.1-py3-none-any.whl
```

脚本在开发态分普通启动和受管启动（`AUTO_MAS_OPERATION_ID`，插件放在受管 venv 布局的临时目录，只发现这个目录）各建一份临时旧档。初始盘面只有三份配置和仅记录 `v2.2` 的 `data/data.db`，每一步都在独立进程里走 `Config.check_data` + `Plugin.initialize`，并核对下表的结果。

| 步骤 | 普通启动 | 受管启动 |
| --- | --- | --- |
| v2.2 旧档、MaaEnd 不在环境 | `plugin_load` / `BUSINESS_REQUIRED_PLUGIN_MISSING`，`maaend_adapter`（`not_installed`）：仍尝试进程内补装，装不上时列出缺的专项 | 同左，不在进程内装包 |
| 补包后从同一旧档启动 | 就绪，迁至 `v2.4` | 同左 |
| 迁移后撤掉适配包 | `plugin_load` / `BUSINESS_REQUIRED_PLUGIN_MISSING`（`not_installed`） | 同左 |
| 包在但导入失败 | `plugin_load` / `BUSINESS_REQUIRED_PLUGIN_MISSING`（`load_failed`） | 同左 |
| 撤包重装 | 就绪 | 同左 |
| 撤包并从注册表删掉记录后补包 | 就绪，按存量配置要求启用 | 同左 |

每次失败后三份配置都与失败前逐字节相同，数据版本不变。
