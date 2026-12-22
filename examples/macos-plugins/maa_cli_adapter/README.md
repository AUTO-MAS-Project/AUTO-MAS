<!-- auto-mas:i18n
{"display_name_i18n":{"zh-CN":"MAA（maa-cli）","en-US":"MAA (maa-cli)","ja-JP":"MAA (maa-cli)"},"description_i18n":{"zh-CN":"在 macOS 调度明日方舟 PlayCover 任务","en-US":"Schedule Arknights PlayCover tasks on macOS","ja-JP":"macOS でアークナイツの PlayCover タスクを実行"},"tags_i18n":{"zh-CN":["明日方舟"],"en-US":["Arknights"],"ja-JP":["アークナイツ"]}}
-->
# MAA（maa-cli）

在 Mac 上安装带 MaaCore 和资源的 maa-cli，在 PlayCover 中为明日方舟打开 MaaTools。到 AUTO-MAS 的插件中心启用 **MAA（maa-cli）**，新建 **MaaCli** 托管并添加账号。默认使用 `127.0.0.1:1717` 连接国服，运行 `award` 启动游戏并领取奖励。勾选账号里的「仅校验配置」可先验证配置和 MaaCore 加载。

已有 maa-cli 配置时，在托管中选择包含 `tasks` 和 `profiles` 的配置目录，然后在账号下拉框中选择任务和连接配置。保留同一目录里的资源和基建文件可继续使用原有相对路径。点「在访达中打开配置目录」可编辑这些文件。目录留空时，首次点击会为该托管复制一份可编辑的 PlayCover 预设，后续选择和运行均使用这份副本。不同账号需要切换游戏登录时，应在各自的 maa-cli 任务中配置对应的启动参数。保存后可从托管页运行或加入队列。
