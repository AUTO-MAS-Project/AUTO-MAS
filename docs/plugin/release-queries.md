# 发行插件查询

安装器、发行 CI 和桌面端可以读取目标标签的 `res/version-plugins.json`。需要选择跨版本节点或核对撤包时，在宿主 Python 环境运行以下命令即可，业务后端可以关闭。以下命令均将一个 JSON 对象写到标准输出，`status=ok` 时退出码为 0。重启或重试时，调用方从同一操作记录读取原始目标、升级起点及已确认的排除项，分别传给 `--target`、`--origin` 和 `--excluded`。

## 预置插件和跨版本补装

```powershell
python -m app.plugin.release_query catalog --target $target --origin $installed
```

目标和起点均使用发行标签。新装省略 `--origin`，读取完整的 `presets`。升级按原始起点之后、直至目标版本的顺序返回 `migrations` 的全部适用节点。节点中的 ID 对应同份表中的插件，是本次升级的必装约束。`adapters[].configTypes` 对应托管和计划类型，`companions` 包含旧设备用到的 Mod AVD 及 HSR 引擎。每项的 `packageName` 和 `minVersion` 提供发行包名和可选的版本下限。

查询并发读取 GitHub 和 CNB 的同一目标标签，采用首份通过校验的清单。可用 `--prefer github` 或 `--prefer cnb` 优先查询设置中的来源，失败后切换到另一来源。仅构建或离线校验可单独指定 `--manifest <本地文件>`。兼容参数 `--fallback` 强制从发行源查询。首装和跨版本接管在每次启动和重试时直接查询发行源，查询失败不使用旧缓存。所有来源均返回 404 或本地文件不存在时返回 `missing`。网络失败、文件损坏或表内目标标签不符时返回 `incomplete`。失败结果中的 `reason` 用于展示原因，`attempts` 逐源返回地址、原因及适用的 HTTP 状态码。两种结果都保留 `originVersion` 和 `targetVersion`。

维护者将新迁移涉及的插件 ID 加入 `pending`。准备发版时，`scripts/changelog.py release` 将其归入实际发行标签，更新 `targetVersion`，保留全部历史节点。以后查询更新的版本仍能跨过这些节点。

## Windows 发行预置验证（T12）

在已完成发行版本同步的目标提交上，使用与发行工作流相同的已签名主程序和随包 Runtime 验证。先在隔离的打包目录下放好 `AUTO-MAS.exe` 和 `resources/auto-mas-runtime.exe`，再运行下列命令。命令不会发布制品。

~~~powershell
uv run --no-sync --with pyinstaller==6.16.0 python scripts/build_release_preset.py --app frontend/dist/win-unpacked --version $versionTag
~~~

发行工作流的 `include_verified_preset` 默认关闭，待随包 Runtime 提供 T07 且配套 wheel 可取得后选用。开启时签名后、封包前依次执行本地发行表查询、空数据根求解输入构造、Runtime 求解、预置包撤包查询、候选准备与摘要重验。任何一步失败都停止打包。开发提交、未绑定目标的清单和不支持候选校验的 Runtime 不能出具该组合的验收证据。

`resources/preset/` 交付 `startup_preflight/startup_preflight.exe` 及其目录依赖、发行表、求解输入和 `release.json`。安装器和桌面端核对清单列出的文件摘要。原生锁和尝试证据留在构建验证目录，用户端每轮按本机要求求解。`environment ensure` 提供固定版本的 uv，候选命令按精确 Python 版本经受管镜像准备解释器。确认后才暂存待换入的源码和候选。

首装和跨版本接管通过一次 `snapshot --target <版本> --registry <注册表>` 并发取得 `catalog` 和 `yanks`。原升级起点通过 `--origin` 传入。两项均为 `ok` 时外层返回 `ok` 并退出 0。否则退出 1，优先返回清单的非 `ok` 状态，清单成功时返回撤包状态。调用方分别检查两个子结果，查询失败也合并已确认的排除项。无现装插件时不发起已安装包索引请求。已初始化的同版启动跳过静态补装表查询，每次仍核验撤包。新锁的插件版本须再次复查。

- T13 在排空、刷盘和确认退出后，以 `/OPERATION_ID=<ULID>` 交接。Rust 安装器复核同一目录的待接管记录、安装包和用户锁，保留操作记录及候选。直接运行不认领用户候选。等待旧进程退出后复读已装版本并复核严格升版。同目标未完成安装可续装。拒绝时将原因记录在安装目录的 `.auto-mas-install-<操作号或 manual>.json`，保留交接记录。
- 安装器提交文件前核验主程序、Runtime 和预置文件的摘要。版本变化时，桌面端复核安装版本、发行清单和预置文件。Runtime 可能在首次初始化完成前自行更新，重试时不再拿随包摘要校验可执行文件。
- 直接安装缺少有效交接记录，或用户候选、用户锁与实际目标不匹配时，保留原记录，按上次成功版本到实际版本的区间重新准备。首次启动省略起点。预置清单或随包文件损坏、版本降级、操作协议无法识别时仍阻止启动。
- 带校验预置、已有受管插件环境或存在交接记录的受管安装走 T10。启动时先阻断版本回退，按实际安装版本与上次成功版本核对原升级区间，按实际源码提交核对热更。只有环境、插件和撤包检查通过才复用，用户候选还须经 `RuntimeClient.verifyCandidate` 重验。业务就绪后才记录成功版本。未启用预置且没有受管插件或交接记录的旧包沿用原路径。
- 在 `frontend` 下运行 `yarn vp test run electron/services/startupHandoff.test.ts src/views/Initialization/`，用临时安装目录验证分流、重试、换入中断和业务失败恢复。测试替代了 Runtime、发行查询和后端进程，实包仍需单独验收。
- 在 [AUTO-MAS-Setup](https://github.com/AUTO-MAS-Project/AUTO-MAS-Setup) 的打包固定提交上运行 `cargo test --locked`，使用真实打包器和安装器入口文件在临时目录验证样例载荷。正式验收还需记录实际目标提交、主程序与 Runtime 版本、平台、SDK、锁和 wheel 摘要，并验证签名安装包与实际接管。

## 撤包

```powershell
python -m app.plugin.release_query yanks --registry config/plugin_registry.yaml
python -m app.plugin.release_query yanks --registry config/plugin_registry.yaml --excluded $excludedJson
python -m app.plugin.release_query yanks --package $lockedPackage --excluded $excludedJson
```

首次安装或旧版升级时，尚未创建注册表表示没有登记的已装插件；已有文件损坏返回 `invalid_registry`。已从磁盘删除的记录跳过，已停用的现装插件仍检查。候选锁或回退环境可重复传入 `--package 包名==版本`。插件中心可同时传入 `--registry` 和 `--package`，一次检查已经安装和本次请求安装的版本。用 `--excluded` 传入操作记录内的排除字典。Python 调用方也可向 `query_package_yanks` 传入包名和版本集合。撤包状态以 PyPI 官方 Simple 索引为准，每个包最多等待 10 秒，整批网络查询最多 60 秒。瞬时断连、读取失败、超时及 502/503/504 在单包预算内短暂退避后重试一次；可在子命令前传入 `--proxy URL`，或配置 HTTPS_PROXY。官方索引不可达、响应不完整或缺少对应版本时返回 `incomplete`，保留本次操作已确认的排除项供重试使用。HTTP 异常响应的 `attempts` 条目附带整数 `httpStatus`，404 的原因为 `not_found`，其他异常响应为 `http_error`。

| 状态 | 调用方如何使用 |
| --- | --- |
| `ok` | 本次已检查的每个版本均可用，本次操作的排除项仍随结果返回。 |
| `yanked` | 当前环境含有已确认撤回的版本。将 `excludedVersions` 中每个包的每个版本作为 `!=` 约束传给求解器。 |
| `incomplete` | 注册表无效、发行源未查明或整批超时。保留已取得的排除项，阻止依赖本次查询的启动或恢复，可重试。 |

在同一索引中，目标版本的 wheel 和源码分发文件全部带有 `data-yanked` 才确认撤回。`packages` 保存本次逐包查询结果。`excludedVersions` 合并同一操作历次确认撤回的包和版本，重新求解和恢复都须使用。新操作重新查询发行源。

当 CLI 返回 `reason=invalid_input` 时，调用方应提示核对目标版本、升级起点和本次操作记录，修正后再查询。

## 撤包后如何交给 T07

T02 把已确认撤回的版本保存在 `excludedVersions` 中。T06 将这些排除项与实际目标 SDK、宿主约束、预置和补装要求合并，作为求解输入。重试和恢复使用同一操作记录中的排除项。

T07 负责用 uv 联合求解并暂存候选环境。替换包的发行源、文件名和 SHA-256 应取自本次求解得到的锁，SDK 依赖应取自锁定 wheel 的 `Requires-Dist`。快速迭代期内，维护范围内的插件须精确匹配目标 SDK。接入时应用实际发布的 wheel 跑通一次撤包替换，留下旧版本排除项、锁定制品及 SDK 核验结果。[T06 求解输入](https://github.com/AUTO-MAS-Project/AUTO-MAS/issues/2441) · [T07 候选环境](https://github.com/AUTO-MAS-Project/AUTO-MAS/issues/2442)
