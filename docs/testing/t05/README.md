# T05 MaaEnd 旧配置、面板与宿主消息基线

样本供 T11 验证配置迁移和恢复，供 T16 对照发行 wheel。样本中的托管、账号、计划和队列均为合成数据，测试在 Windows x64、Python 3.12.13 下执行。

[T05 #2440](https://github.com/AUTO-MAS-Project/AUTO-MAS/issues/2440) · [父任务 #2435](https://github.com/AUTO-MAS-Project/AUTO-MAS/issues/2435) · [T11 #2446](https://github.com/AUTO-MAS-Project/AUTO-MAS/issues/2446) · [T16 #2451](https://github.com/AUTO-MAS-Project/AUTO-MAS/issues/2451)

## 固定版本

| 项目 | 基线 |
| --- | --- |
| 宿主源码 | `12b115602d11153abf569b484a6ad8bc9a477393`，主程序标记 `v5.10.0-beta.1` |
| 开发环境 SDK | 该提交的 `effective_core_version()` 默认推算为 `5.10.0b2`。源码 SDK 包元数据仍声明 `5.10.0b1` |
| MaaEnd 插件 | `auto-mas-maaend-adapter==1.0.0.dev1`，标签 `v1.0.0.dev1`，提交 `b87881c738e9e02920fd7057e590cdedf5c6c386` |
| 插件 wheel | `auto_mas_maaend_adapter-1.0.0.dev1-py3-none-any.whl`，SHA-256 `9b8d0a17c1a210812e345927488da183535924d4c8ca35d3cc9f4fd9210245e3` |
| 接口依赖 wheel | `auto_mas_maafw_interface-0.3.0-py3-none-any.whl`，SHA-256 `1e09e6fa6753acb7678e2ae1cdaa76eb73ce619afa791e7d1087b4cec4febcb5` |

从 PyPI 回读后核对了 ZIP 中的 `METADATA`。`Requires-Dist` 精确声明 `auto-mas-core==5.10.0b2`。构建流程归档和 PyPI 下载的 SHA-256 一致。`1.0.0.dev1` 高于 `0.1.1`，为后续配套保留 `0.x` 版本线。本记录的宿主验收范围是源码开发环境。 [插件标签](https://github.com/AUTO-MAS-Project/AUTO-MAS-MaaEnd-Adapter/tree/v1.0.0.dev1) · [构建与发布](https://github.com/AUTO-MAS-Project/AUTO-MAS-MaaEnd-Adapter/actions/runs/47867026157) · [MaaEnd wheel](https://pypi.org/project/auto-mas-maaend-adapter/1.0.0.dev1/#files) · [接口依赖 wheel](https://pypi.org/project/auto-mas-maafw-interface/0.3.0/#files)

## 旧档当前结果

数据版本为 `v2.2`。下表 UID 共用前缀 `6f2b1f31-9a44-4d13-8b9e-19f7d2c3a10`，完整值见 [样本](legacy-maaend/)。

| 条目 | UID 末位 | 原始引用 |
| --- | --- | --- |
| MaaEnd 托管 | `1` | 包含账号 `3` |
| MaaEnd 计划 | `2` | 资源任务为 `T-Creds` |
| MaaEnd 账号 | `3` | `Info.SanityMode` 引用计划 `2` |
| 通用托管 | `4` | 对照项 |
| 队列 | `5` | 按顺序包含队列项 `6`、`7` |
| MaaEnd 队列项 | `6` | `Info.ScriptId` 引用托管 `1` |
| 通用队列项 | `7` | `Info.ScriptId` 引用托管 `4` |

| 步骤 | 实测当前结果 |
| --- | --- |
| 缺包 | 模拟安装边界报告 wheel 不可用，迁移中止。数据版本保持 `v2.2`，三份配置逐字节保留 |
| 提供 wheel 后启动 | 真实宿主发现并加载 wheel，迁移至 `v2.3`。表中 UID、账号的计划引用及队列顺序和引用均保持，计划内容回读为 `T-Creds` |
| 显式停用 | MaaEnd 托管、内嵌账号和计划从内存及磁盘移除。队列及两个队列项的 UID 保持，MaaEnd 队列项的托管引用变为 `-`，通用项保持原引用 |
| 重新启用 | 使用原插件注册 UID。MaaEnd 托管、账号、计划和队列引用未自动恢复。`config/legacy-maaend-plugin/` 中的三份备份与旧档逐字节一致 |

## 对照父任务时序

| 时序节点 | T05 的对照数据和使用时点 |
| --- | --- |
| 启动或升级接管前检查旧数据与候选 | 用 `v2.2` 样本记录原 UID、字段和队列顺序。缺包探针保留迁移未完成时的原始字节，两个 wheel 的摘要用于核对候选来源。启动接管应在确认旧后端退出后备份数据 |
| 就绪环境启动 Python，加载插件、迁移配置，再报告业务就绪 | 正常源码启动的浏览器测试等待 `businessStatus=ready`，再打开原托管、计划和更新后的配置。生命周期脚本另外检查迁移后内存及磁盘上的引用 |
| 在线批次换入后启动失败并恢复 | 复用原 UID、队列顺序和磁盘内容作为对照。父时序要求旧后端排空后刷盘备份 `config`、`data`、`history`，停稳后复核末次写入，再换入候选。恢复进程在读取业务配置前还原同批备份，随后复核业务就绪和这些引用 |
| 整包升级或同 SDK 热更失败 | 同样以原样本校验数据。整包升级保留新版主程序和 SDK，按阶段还原数据后重新求解。同 SDK 热更同时还原旧源码、匹配环境和数据，并记录失败提交 |

本次实测停用与重新启用使用源码开发态的现有插件入口。`legacy-maaend-plugin/` 是配置迁移备份。三目录及环境的批次备份、受控重启、换入和回退由 T11、T16、T17 按各自验收范围复用样本。 [启动、关闭和更新交接](https://github.com/AUTO-MAS-Project/AUTO-MAS/issues/2435#启动关闭和更新交接) · [在线插件批次](https://github.com/AUTO-MAS-Project/AUTO-MAS/issues/2435#在线插件批次)

## v2 面板和消息

- 托管 v2 原生面板将运行超时保存为 `47` 分钟。确认写入成功并等宿主完成回读后，从侧栏切换到同一旧档的计划原生面板。通过托管卡片重新打开编辑器和重新载入页面后均读到 `47`。浏览器记录到组件 prop 警告。
- 同一旧账号直达通用 MaaEnd 账号编辑路由时，页面显示托管编辑器，账号原生面板未挂载。账号 UID 和计划引用在磁盘上仍保留。复现路径为 `/scripts/<托管 UID>/users/<账号 UID>/edit/plugin/MaaEnd`。
- 防过期保存用宿主现有 `PluginUiMount.test.ts` 验证。等待配置回读期间被新配置取代的保存返回 `stale_config`。
- 使用 MaaEnd 标识，通过宿主 SDK `PluginWsRelay` 和真实 `/api/core/ws` 路由发送合成消息。在线收到标准 `Plugin/plugin.message`，断开时发送返回 `False`，重新连接后收到新消息，断开期间的消息未补发。宿主前端用 `systemNotices.test.ts` 核对消费契约，后端用 `test_plugin_ws_relay.py` 核对消息形状和校验规则。
- 此版 MaaEnd 的任务提示经 `Publisher` 发送 `TASK_NOTICE`，统计走宿主通知服务。该 wheel 没有 `plugin.message` 发送入口。
- MaaEnd 的游戏更新进度依赖私有 HTTP 接口轮询，运行期间约每 1.5 秒回读，失败后约 3 秒重试。页面重连后可向仍保留同一任务的后端重新回读。接口从进程内任务记录取进度及日志，后端重启后没有可恢复的更新快照。结果来自对发布 wheel 的检查，样本没有启动游戏或执行更新。

## 复现

在固定宿主的开发工作树根目录执行，使用与该宿主 `uv.lock` 匹配的现有 Python 3.12 和前端依赖。以下 PowerShell 命令用 `$python` 指向已核验的解释器，用 `$adapter` 和 `$interface` 指向上表两个 wheel 的绝对路径。脚本会核对两个文件的 SHA-256 及 MaaEnd 的 SDK 依赖。

```powershell
& $python docs/testing/t05/check_maaend_lifecycle.py --wheel $adapter --dependency-wheel $interface
& $python docs/testing/t05/check_maaend_message.py
```

生命周期脚本为同一份样本创建临时数据根，只替换外部插件安装与依赖求解边界。宿主执行真实配置迁移、wheel 加载与启停。面板复现使用正常开发后端启动路径和独立端口 `36244`、`53244`，每次创建并打印新的临时数据根。报告与截图位于 `frontend/test-results/browser/`。

```powershell
pwsh -NoProfile -File docs/testing/t05/run_maaend_panel.ps1 -Python $python -Wheel $adapter -DependencyWheel $interface
$testTemp = Join-Path ([IO.Path]::GetTempPath()) ('automas-t05-pytest-' + [guid]::NewGuid().ToString('N'))
& $python -m pytest tests/core/test_plugin_ws_relay.py --basetemp $testTemp -q
yarn --cwd frontend test src/host/PluginUiMount.test.ts src/services/systemNotices.test.ts
```

旧档生命周期脚本与宿主消息转接探针通过。浏览器用例用四份独立临时档案通过，包含一次使用上面的 PowerShell 入口。负例将保存替换为成功响应但不写盘，重新打开时读到旧值 `10` 并触发断言。宿主前端单测 20 项、后端消息转接单测 10 项通过。

在宿主开发环境下对发布 wheel 执行官方候选影子检查，静态结果 `FAIL`、动态结果 `NOT_RUN`，主要发现包括旧式 WS 兼容导入、运行时边界和面板元数据。开发包标签工作流完成构建、元数据校验及 PyPI 上传。正式发行和严格合规验收由相关任务按其门禁执行。
