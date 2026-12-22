<!-- auto-mas:i18n
{"display_name_i18n":{"zh-CN":"M9A / MaaEnd（PlayCover）","en-US":"M9A / MaaEnd (PlayCover)","ja-JP":"M9A / MaaEnd (PlayCover)"},"description_i18n":{"zh-CN":"调度 macOS 本机 M9A 任务和 MaaEnd 实例","en-US":"Schedule native M9A tasks and MaaEnd instances","ja-JP":"macOS の M9A タスクと MaaEnd インスタンスを実行"},"tags_i18n":{"zh-CN":["PlayCover"],"en-US":["PlayCover"],"ja-JP":["PlayCover"]}}
-->
# M9A / MaaEnd（PlayCover）

在插件中心启用该插件，新建 **MaaPlayCover** 托管，选择 M9A 或 MaaEnd 并保存，然后在账号内选择要运行的任务或实例。勾选「仅校验配置」可先确认选择能在本机找到。保存后可以立即运行或加入队列。

M9A 使用带 `interface.json` 和 `M9A` 可执行文件的 macOS PiCLI 发行目录。在 M9A 中完成 PlayCover 首次配置，选择资源、连接地址与客户端标识，打开游戏并进入所选任务要求的页面。账号可以沿用 PiCLI 保存的整组任务，也可以选择当前资源和控制器下的一项任务。选择已配置的任务会保留其参数，其他任务使用原项目默认参数。

MaaEnd 使用官方 macOS 应用。运行目录留空会查找 `/Applications/MaaEnd.app`，也可以指定应用包或包内 `Contents/MacOS` 目录。在 MaaEnd 中保存 PlayCover 实例后，即可从账号编辑器选择。

MaaEnd 的游戏启动预任务会使用实例中选择的 PlayCover 应用路径。当前上游启动预任务校验国服的 Bundle ID。其他服可先在 PlayCover 中打开游戏，在所选实例中关闭该启动预任务；可运行的任务由所用 MaaEnd 资源决定。[上游启动预任务](https://github.com/MaaEnd/MaaEnd/blob/v2/agent/go-service/pretask/launchgameplaycover/launchgameplaycover.go)

M9A 或 MaaEnd 执行失败时，可按失败消息中的路径打开当前账号最近一次本地诊断，查看原生输出和运行日志尾部。

托管页的「在访达中打开配置目录」会打开对应游戏的原生配置。M9A 使用发行目录下的 `config/maa_pi_config.json`，MaaEnd 使用用户资料中的 `~/Library/Application Support/MXU/config/mxu-MaaEnd.json`。账号下拉框列出当前 M9A 控制器和资源支持的任务，或 MaaEnd 中名称明确且保存了本机 PlayCover 地址的实例。
