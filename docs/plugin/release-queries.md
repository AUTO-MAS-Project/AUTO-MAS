# 发行插件查询

发行构建用目标标签的 `res/version-plugins.json` 制作随包副本。桌面端优先读取数据站字典。启动预检、接管和恢复时，Electron 直接按原升级区间选取补装节点，并按已装插件和候选锁中的确切版本向 PyPI 查询撤包状态。任一查询未完成时，保留已确认的排除项并进入修复页。整个过程不运行旧版或目标版本的 Python 入口。

以下 Python 命令供构建校验和独立诊断使用。命令将一个 JSON 对象写到标准输出，`status=ok` 时退出码为 0。复现时从同一操作记录读取原始目标、升级起点及已确认的排除项，分别传给 `--target`、`--origin` 和 `--excluded`。

## 预置插件和跨版本补装

```powershell
python -m app.plugin.release_query catalog --target $target --origin $installed
```

目标和起点均使用发行标签。新装省略 `--origin`，读取完整的 `presets`。升级按原始起点之后、直至目标版本的顺序返回 `migrations` 的全部适用节点。节点中的 ID 对应同份表中的插件，是本次升级的必装约束。`adapters[].configTypes` 对应托管和计划类型，SRA 和 M7A 分别对应 `SRAConfig` 和 `M7AConfig`。`companions` 包含 Mod AVD、鹰角启动器和配套工具。鹰角启动器只随升级节点补装，首装仍使用原有四个适配器。每项的 `packageName` 和 `minVersion` 提供发行包名和可选的版本下限。

桌面端每次启动和整包预检都查询[数据站全版本字典](https://data.auto-mas.top/api/v1/files/auto-mas/Client/version-plugins/download)。仅使用已发布的适用节点，跳过未来节点和 `pending`。同版本只补装成功初始化后追加的要求。连接失败、超时或服务端暂不可用时读取随包副本。副本未覆盖目标版本、元数据损坏或撤包查询未完成时阻断求解。显式指定 `--manifest` 用于构建校验，配合 `--fallback` 时先查数据站。旧参数 `--prefer` 不改变字典来源。

维护者将新迁移涉及的插件 ID 加入 `pending`。准备发版时，`scripts/changelog.py release` 将其归入实际发行标签，更新 `targetVersion`，保留全部历史节点。以后查询更新的版本仍能跨过这些节点。

## Windows 发行预置验证（T12）

在已完成发行版本同步的目标提交上，使用与发行工作流相同的已签名主程序和随包 Runtime 验证。先在隔离的打包目录下放好 `AUTO-MAS.exe` 和 `resources/auto-mas-runtime.exe`，再运行下列命令。命令不会发布制品。

~~~powershell
uv run --no-sync python scripts/build_release_preset.py --app frontend/dist/win-unpacked --version $versionTag
~~~

发行前一次性固定支持进程身份查询和已有暂存复核的 Runtime 版本及配套 Setup 提交。发行工作流在签名后、封包前依次执行本地发行表查询、空数据根求解输入构造、Runtime 求解、预置包撤包查询、候选准备与摘要重验。任何一步失败都停止打包。开发提交、未绑定目标的清单和不支持候选校验的 Runtime 不能出具该组合的验收证据。

`resources/preset/` 交付发行表、求解输入和 `release.json`。安装器和桌面端核对清单列出的文件摘要。原生锁和尝试证据留在构建验证目录，首装时 Electron 使用随包宿主约束和数据站预置要求，由 Runtime 在本机求解，无需独立预检程序。`environment ensure` 提供固定版本的 uv，候选命令按精确 Python 版本经受管镜像准备解释器。确认后才暂存待换入的源码和候选。

已有安装启动时并发查询数据站字典和现役环境中的插件撤包状态。首装只在生成候选锁后查询确切版本。重装时如仅保留插件登记和用户数据，按原升级区间重建并保留已装版本下限，停用的插件也计入。若源码仍在，须先由 Runtime 确认与目标发行提交一致。无法核实登记时保留现场并提示恢复备份。

运行中由业务后端提供本轮已装插件、配置引用和求解输入。桌面端按这些实际版本检查撤包，锁定版本须再次复查，任一查询失败都保留已有排除项。热更先核对 Runtime 暂存的提交、SDK 和直接依赖，再使用同一份源码的项目声明和锁文件。重试通过 `workspace stage --verify-existing` 复核已有暂存。确认后暂存目录丢失时，重新暂存同一提交并要求再次核对方案。

单独排查时可用 `snapshot --target <版本> --registry <注册表>` 并发取得 `catalog` 和 `yanks`。原升级起点通过 `--origin` 传入。两项均为 `ok` 时返回 `ok` 并退出 0，否则退出 1，优先返回清单的非 `ok` 状态，清单成功时返回撤包状态。

- T13 在排空、刷盘和确认退出后，以 `/OPERATION_ID=<ULID>` 交接。Rust 安装器复核同一目录的待接管记录、安装包和用户锁，保留操作记录及候选。直接运行不认领用户候选。等待旧进程退出后复读已装版本并复核严格升版。同目标未完成安装可续装。拒绝时将原因记录在安装目录的 `.auto-mas-install-<操作号或 manual>.json`，保留交接记录。
- 安装器提交文件前核验主程序、Runtime 和预置文件的摘要。版本变化时，桌面端复核安装版本、发行清单和预置文件。Runtime 可能在首次初始化完成前自行更新，重试时不再拿随包摘要校验可执行文件。
- 直接安装缺少有效交接记录，或用户候选、用户锁与实际目标不匹配时，在确认旧进程已退出、目录尚未换入、候选归属明确后，清理旧候选并归档原记录，按上次成功版本到实际版本的区间重新准备。无法核实的现场保留并进入修复。首次启动省略起点。预置清单或随包文件损坏、版本降级、操作协议无法识别时仍阻止启动。
- 打包托管模式统一走 T10，源码开发沿用原有入口。启动时先阻断版本回退，按实际安装版本与上次成功版本核对原升级区间，按实际源码提交核对热更。只有环境、插件和撤包检查通过才复用，用户候选还须经 `RuntimeClient.verifyCandidate` 重验。业务就绪后才记录成功版本。缺少必要发行材料时阻止换入并提示修复。
- 在 `frontend` 下运行 `yarn vp test run electron/services/startupHandoff.test.ts src/app/initialization/`，用临时安装目录验证分流、重试、换入中断和业务失败恢复。测试替代了 Runtime、发行查询和后端进程，实包仍需单独验收。
- 在 [AUTO-MAS-Setup](https://github.com/AUTO-MAS-Project/AUTO-MAS-Setup) 的打包固定提交上运行 `cargo test --locked`，使用真实打包器和安装器入口文件在临时目录验证样例载荷。正式验收还需记录实际目标提交、主程序与 Runtime 版本、平台、SDK、锁和 wheel 摘要，并验证签名安装包与实际接管。

## 撤包

```powershell
python -m app.plugin.release_query yanks --registry config/plugin_registry.yaml
python -m app.plugin.release_query yanks --registry config/plugin_registry.yaml --excluded $excludedJson
python -m app.plugin.release_query yanks --package $lockedPackage --excluded $excludedJson
```

首次安装或旧版升级时，尚未创建注册表表示没有登记的已装插件；已有文件损坏返回 `invalid_registry`。已从磁盘删除的记录跳过，已停用的现装插件仍检查。候选锁或回退环境可重复传入 `--package 包名==版本`。插件中心可同时传入 `--registry` 和 `--package`，一次检查已经安装和本次请求安装的版本。用 `--excluded` 传入操作记录内的排除字典。Python 调用方也可向 `query_package_yanks` 传入包名和版本集合。可在子命令前传入 `--proxy URL`，或配置 HTTPS_PROXY。

发行源由 Runtime 自动选择，用户无需设置。只有 Runtime 读写安装根下的 `runtime-state/pypi-source.json`，记录测速、冷却和制品下载结果。查询成功不会改变下载首选源。Electron 忽略旧偏好，后端启动时清理 `data/` 下遗留的 `pypi-source.json` 和 `pypi-source.lock`，避免它们进入操作备份。

- Electron 通过 `version` 确认 `mirrorResolve` 能力，按可执行文件路径、修改时间和大小缓存能力。通过 `mirror resolve --kind package-index` 获取 `metadataOrder`，同一目录的并发查询共用一次调用，各自遵守取消信号和剩余期限。共享查询最多运行 5 秒，最后一个等待者退出时会提前停止。仅在同一启动检查点内复用成功的源规划，最多 5 秒，遇到冷却到期或程序替换会提前失效。Runtime 版本过旧、缺失或查询失败时使用与独立后端一致的只读兜底顺序，依次为官方、阿里云、清华、腾讯云、中科大、华为云。
- 后端、`yanks` 和 `snapshot` 的撤包查询按 `AUTO_MAS_MIRROR_PACKAGE_INDEX` 中分号分隔的顺序访问 HTTPS 上游，跳过回环中继。未注入时使用只读兜底列表。环境变量为空串或桌面端收到空顺序时不发起索引请求，有待查版本时返回 `incomplete` 和 `no_source`。
- 市场仍先读数据站。全量刷新和按包名补查共用当前代理下的退避顺序。连接失败、连接超时和读取超时都直接换源，60 秒内将故障源排在其他源之后。总索引超时后不在同一源补查已知包。总索引返回 HTTP 错误或格式异常时仍可单查，官方源使用单包 JSON 接口。退避只保存在当前后端进程，所有源都失败时保留原目录。
- 构建预置和严格发行验收沿用各自的显式选源与官方默认值。

依赖求解只在索引缺版本、当前可见版本均无法满足要求或远端不可用时换源。明确的约束冲突立即停止。只取得与索引版本集合有关的无解且另有源超时时，不据此移除插件。

桌面端按 `metadataOrder` 逐源查询，同一源内不同包并发，同一包的多个版本共用一次 Simple 请求。单源最多 3 秒，整轮网络预算从取得顺序后开始计算，最多 10 秒，在剩余来源间分配。受管启动自动重试时，读取本地登记、选源和联网共用启动重试的剩余窗口。

同一启动检查点重试时只查尚未确认的版本，已确认撤包的版本继续排除。某版本遇到临时网络故障或可重试的 HTTP 错误后，其他镜像缺版本不会覆盖该错误。只有所有未查清项都属于临时故障，且启动重试窗口仍有剩余时，才会自动重试。清单和撤包查询同时失败时合并两边的错误，换入、回退或新一轮检查时重新核验。

只对未查清的版本换源。全部源均未查清或用尽预算时返回 `incomplete`，保留本次已确认的排除项，启动进入修复重试，在线预检不打断当前业务。独立查询的 HTTP 异常响应在 `attempts` 条目中附带整数 `httpStatus`，404 的原因为 `not_found`，其他异常响应为 `http_error`。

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
