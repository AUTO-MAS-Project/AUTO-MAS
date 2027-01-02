# T05 · MaaEnd 旧档基线

[旧档](legacy-maaend/)使用合成数据。UID 共用前缀 `6f2b1f31-9a44-4d13-8b9e-19f7d2c3a10`。托管 1 包含账号 3，账号引用计划 2（资源任务 `T-Creds`）。队列 5 按顺序包含项 6、7，分别引用托管 1 和通用托管 4。

## 历史样本

Windows x64、Python 3.12.13、宿主源码 `12b115602d11153abf569b484a6ad8bc9a477393`。源码 SDK 元数据为 `5.10.0b1`，开发态求解值为 `5.10.0b2`。MaaEnd 标签 `v1.0.0.dev1` 的发行 wheel 声明 `auto-mas-core==5.10.0b2`，已核对 PyPI 与发布归档摘要。[标签与构建](https://github.com/AUTO-MAS-Project/AUTO-MAS-MaaEnd-Adapter/actions/runs/47867026157)

| wheel | SHA-256 |
| --- | --- |
| [auto-mas-maaend-adapter 1.0.0.dev1](https://pypi.org/project/auto-mas-maaend-adapter/1.0.0.dev1/#files) | `9b8d0a17c1a210812e345927488da183535924d4c8ca35d3cc9f4fd9210245e3` |
| [auto-mas-maafw-interface 0.3.0](https://pypi.org/project/auto-mas-maafw-interface/0.3.0/#files) | `1e09e6fa6753acb7678e2ae1cdaa76eb73ce619afa791e7d1087b4cec4febcb5` |

## 在当前宿主复现

在仓库根目录用匹配锁文件的 Python 执行。从当前 SDK 的配套批次取出三个 wheel，将 MaaEnd 适配器、MaaFW 接口库和通用脚本适配器的路径依次赋给 `$adapter`、`$interface` 和 `$control`。第三个包提供旧档中的对照托管，两次启动都保留它。

```powershell
Get-FileHash $adapter, $interface, $control -Algorithm SHA256
python docs/testing/t05/check_maaend_lifecycle.py $adapter $interface $control
```

脚本为缺包和已装包各建一份临时旧档。初始盘面只有三份配置和仅记录 `v2.2` 的 `data/data.db`。

| 开发态入口 | 当前结果 |
| --- | --- |
| 仅安装对照托管插件，缺少 MaaEnd | 迁移中止，数据库仍为 `v2.2`，三份原 YAML 逐字节相同。启动已产生配置备份和辅助文件。 |
| 从独立旧档启动，加载已安装的 wheel | 迁至 `v2.5`，上列 UID、计划内容、队列顺序和引用均保留。 |
| 主动停用，再启用 | 停用清除托管 1、账号 3 和计划 2，队列项 6 的引用变为 `-`。重新启用沿用插件 UID，清除的配置未自动恢复。三份旧档保存在 `backup/migrations/legacy-maaend-plugin/`。 |

迁至 `v2.5` 后非主动缺包、撤包或加载失败时的结算与引用保护见 [T11](../t11/README.md)。在线批次和升级回退需要补齐业务数据与 `history/`，按父任务正式时序验收。[环境变更规范](../../plugin/environment-changes.md) · [T11](https://github.com/AUTO-MAS-Project/AUTO-MAS/issues/2446) · [T16](https://github.com/AUTO-MAS-Project/AUTO-MAS/issues/2451)

## 面板与消息实测

- 托管面板把运行超时从 10 改为 47 分钟，切到旧计划，再从托管卡片重开并刷新，两次均读到 47。模拟保存成功但不写盘时，重开读到 10。此记录用于对照开发态界面。
- 用迁移后样本直达 `/scripts/<托管 1>/users/<账号 3>/edit/plugin/MaaEnd`，地址保持在账号页，账号配置与插件编辑接口均返回 HTTP 200，实际挂载 `data-plugin-page="user"`。
- 过期保存返回 `stale_config`。宿主主连接在线投递 `plugin.message`，离线发送返回 `False`，重连只收到新消息。MaaEnd 自身的任务提示走 `TASK_NOTICE`。[保存回归](../../../frontend/src/plugin-panel/runtime/PluginUiMount.test.ts) · [消息转接回归](../../../tests/core/test_plugin_ws_relay.py)
- 此版游戏更新通过私有 HTTP 轮询，约每 1.5 秒读取，失败后约 3 秒重试。重连可回读同一后端进程中的任务，重启会丢失进度快照。此项来自 wheel 检查。候选影子检查静态为 `FAIL`、动态为 `NOT_RUN`，实际游戏更新及正式发行验收留给 T16。
