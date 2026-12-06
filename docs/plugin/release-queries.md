# 发行插件查询

安装器、发行 CI 和桌面端可以读取目标标签的 `res/version-plugins.json`。需要选择跨版本节点或核对撤包时，在宿主 Python 环境运行以下命令即可，业务后端可以关闭。两个命令都将一个 JSON 对象写到标准输出，`status=ok` 时退出码为 0。调用方将结果存入本次操作目录，重启后用 `--previous` 传回同一操作的结果。

## 预置插件和跨版本补装

```powershell
python -m app.plugin.release_query catalog --target $target --origin $installed
python -m app.plugin.release_query catalog --target $target --previous $previousPlan
```

目标和起点均使用发行标签。新装省略 `--origin`，读取四项 `presets`。升级按原始起点之后、直至目标版本的顺序返回 `migrations` 的全部适用节点。节点中的 ID 对应同份表中的插件，供预检结合存量配置和用户装卸意图选择。`adapters[].configTypes` 对应托管和计划类型，`companions` 包含旧设备用到的 Mod AVD 及 HSR 引擎。每项的 `packageName` 和 `minVersion` 提供发行包名和可选的版本下限。

查询优先读取 GitHub 目标标签，失败后从 CNB 的同一标签重查。安装包可以传 `--manifest <本地文件>` 离线使用随包发行的表。所有来源均返回 404 或本地文件不存在时返回 `missing`。网络失败、文件损坏或表内目标标签不符时返回 `incomplete`。两种结果都保留 `originVersion` 和 `targetVersion`。

维护者将新迁移涉及的插件 ID 加入 `pending`。准备发版时，`scripts/changelog.py release` 将其归入实际发行标签，更新 `targetVersion`，保留全部历史节点。以后查询更新的版本仍能跨过这些节点。

## 撤包

```powershell
python -m app.plugin.release_query yanks --registry config/plugin_registry.yaml
python -m app.plugin.release_query yanks --registry config/plugin_registry.yaml --previous $previousCheck
```

查询范围为注册表内现装的发行插件，包含已停用的插件。按阿里云、清华、中科大、PyPI 的顺序读取 Simple 索引。每源最多等待 10 秒，整批网络查询最多 60 秒。首个能识别确切包名和版本的索引给出当次结论。索引无对应文件时继续换源。

| 状态 | 调用方如何使用 |
| --- | --- |
| `ok` | 本次已检查的每个版本均可用，本次操作的排除项仍随结果返回。 |
| `yanked` | 当前环境含有已确认撤回的版本。将 `excludedVersions` 中每个包的每个版本作为 `!=` 约束传给求解器。 |
| `incomplete` | 注册表无效、发行源未查明或整批超时。保留已取得的排除项，阻止依赖本次查询的启动或恢复，可重试。 |

在同一索引中，目标版本的 wheel 和源码分发文件全部带有 `data-yanked` 才确认撤回。`packages` 保存本次逐包查询结果。`excludedVersions` 合并同一操作历次确认撤回的包和版本，重新求解和恢复都须使用。新操作重新查询发行源。
