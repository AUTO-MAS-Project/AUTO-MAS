# 发行插件查询

安装器、发行 CI 和桌面端可以读取目标标签的 `res/version-plugins.json`。需要选择跨版本节点或核对撤包时，在宿主 Python 环境运行以下命令即可，业务后端可以关闭。以下命令均将一个 JSON 对象写到标准输出，`status=ok` 时退出码为 0。重启或重试时，调用方从同一操作记录读取原始目标、升级起点及已确认的排除项，分别传给 `--target`、`--origin` 和 `--excluded`。

## 预置插件和跨版本补装

```powershell
python -m app.plugin.release_query catalog --target $target --origin $installed
```

目标和起点均使用发行标签。新装省略 `--origin`，读取四项 `presets`。升级按原始起点之后、直至目标版本的顺序返回 `migrations` 的全部适用节点。节点中的 ID 对应同份表中的插件，供预检结合存量配置和用户装卸意图选择。`adapters[].configTypes` 对应托管和计划类型，`companions` 包含旧设备用到的 Mod AVD 及 HSR 引擎。每项的 `packageName` 和 `minVersion` 提供发行包名和可选的版本下限。

查询并发读取 GitHub 和 CNB 的同一目标标签，采用首份通过校验的清单。安装包可以传 `--manifest <本地文件>` 离线使用随包发行的表。所有来源均返回 404 或本地文件不存在时返回 `missing`。网络失败、文件损坏或表内目标标签不符时返回 `incomplete`。失败结果中的 `reason` 用于展示原因，`attempts` 逐源返回地址、原因及适用的 HTTP 状态码。两种结果都保留 `originVersion` 和 `targetVersion`。

维护者将新迁移涉及的插件 ID 加入 `pending`。准备发版时，`scripts/changelog.py release` 将其归入实际发行标签，更新 `targetVersion`，保留全部历史节点。以后查询更新的版本仍能跨过这些节点。

## 撤包

```powershell
python -m app.plugin.release_query yanks --registry config/plugin_registry.yaml
python -m app.plugin.release_query yanks --registry config/plugin_registry.yaml --excluded $excludedJson
python -m app.plugin.release_query yanks --package $lockedPackage --excluded $excludedJson
```

首次安装或旧版升级时，尚未创建注册表表示没有登记的已装插件；已有文件损坏返回 `invalid_registry`。已从磁盘删除的记录跳过，已停用的现装插件仍检查。候选锁或回退环境可重复传入 `--package 包名==版本`，用 `--excluded` 传入操作记录内的排除字典。Python 调用方也可向 `query_package_yanks` 传入包名和版本集合。撤包状态以 PyPI 官方 Simple 索引为准，每个包最多等待 10 秒，整批网络查询最多 60 秒。瞬时断连、读取失败、超时及 502/503/504 在单包预算内短暂退避后重试一次；可在子命令前传入 `--proxy URL`，或配置 HTTPS_PROXY。官方索引不可达、响应不完整或缺少对应版本时返回 `incomplete`，保留本次操作已确认的排除项供重试使用。HTTP 异常响应的 `attempts` 条目附带整数 `httpStatus`，404 的原因为 `not_found`，其他异常响应为 `http_error`。

| 状态 | 调用方如何使用 |
| --- | --- |
| `ok` | 本次已检查的每个版本均可用，本次操作的排除项仍随结果返回。 |
| `yanked` | 当前环境含有已确认撤回的版本。将 `excludedVersions` 中每个包的每个版本作为 `!=` 约束传给求解器。 |
| `incomplete` | 注册表无效、发行源未查明或整批超时。保留已取得的排除项，阻止依赖本次查询的启动或恢复，可重试。 |

在同一索引中，目标版本的 wheel 和源码分发文件全部带有 `data-yanked` 才确认撤回。`packages` 保存本次逐包查询结果。`excludedVersions` 合并同一操作历次确认撤回的包和版本，重新求解和恢复都须使用。新操作重新查询发行源。

## 替换包的 SDK 与发行源

```powershell
python -m app.plugin.release_query replacement --wheel $wheelFilename --sdk $targetSdk
```

按快速迭代期维护范围内插件的精确锁定规则，可独立核验拟采用的 wheel，输入完整文件名，以及从目标发行版或实际暂存源码取得的 `auto-mas-core` 版本。查询从 PyPI 的对应版本记录定位该文件，校验整份 wheel 的 SHA-256，读取其中的 `Requires-Dist`。目标 SDK 与 wheel 无条件精确锁定的 SDK 相符时返回 `ok`。记录中的 `source`、`url`、`sha256`、`targetSdkVersion` 和 `sdkRequirements` 可随操作保存并复核；精确锁定时还返回 `sdkVersion`。

已撤回的文件返回 `yanked`。SDK 不匹配或缺少无条件精确锁定时返回 `incompatible`，并保留查到的依赖声明。查询超时、文件缺失、摘要或元数据错误时返回 `incomplete`，调用方可用原参数重试。只有查询成功、且包版本不在本次操作的 `excludedVersions` 中时，才能使用这份替换包证据。

此命令提供 T02 的发行来源与 SDK 追溯证据。启动和在线插件批次使用 T07 的候选锁校验，无需在求解前遍历、下载候选 wheel。

当 CLI 返回 `reason=invalid_input` 时，调用方应提示核对目标版本、升级起点和本次操作记录，修正后再查询。启动和安装器接入精确 SDK 核验前，需用已发布且精确锁定目标 SDK 的实际 wheel 完成替换验证。
