# T17 Windows 隔离联调

对应 [#2452](https://github.com/AUTO-MAS-Project/AUTO-MAS/issues/2452) 和 [#2435 两张时序图](https://github.com/AUTO-MAS-Project/AUTO-MAS/issues/2435)。本次验证开发 SDK 和跨进程交接，正式发行前仍需用发布制品复验。

## 环境与边界

Windows x64，Python 3.12.13，uv 0.12.3，SDK `5.10.0b2.dev6`。主程序使用合入插件发现改动前的 T17 工作区（代码见 `7ebb09035e`），Runtime 基于 `def96d8`，Setup 基于 `b78822f`，均为本地构建。下表的源码提交属于隔离发行样本。目标版本标识模拟 beta.2，桌面仍可能显示源码版本 beta.1。Setup 实际解包和启动，限定安装目录并关闭系统注册和快捷方式。

远端提交与安装包由隔离驱动提供。真实桌面验证交互，其余场景通过 Electron 生产服务驱动。测试任务使用本地探针，未调用真实游戏账号。故障注入覆盖求解无解、迁移失败和回滚后断网。四条路径使用独立数据目录。

## 操作记录

| 场景 | 操作编号 | 核对结果 |
| --- | --- | --- |
| 新装与暖启动 | `01MACRAVRDHCVC7NF6R7SVTHTK` | 启用四项预置，首启 71.277 秒，暖启动 7.950 秒且未重复求解。耗时是单次样本 |
| beta.1 整包升级 | `01MACRB2C9KXR733KR127FK5EJ` | 旧后端退出后启动 Setup。新进程复核同一候选及锁，未重复准备或确认，22 个插件无加载故障 |
| 同 SDK 热更后正常启动 | `01MACRHFJGQMEQV6CFQE2C9WE3` | 预检查询未完成时展示原因，旧后端继续接单。重新检查成功，正常退出后换入 |
| 同 SDK 热更后主动重启 | `01MACRVJDD5Y15RZW8VVT7KK14` | 注入无解后提示冲突，测试任务仍可执行。重试并以重启参数接管，后端收到 restart |
| 桌面批量预览 | `01MACRQA1WYN69FBZJ7N913XTY` | 保持选择重试沿用原编号。改选卸载后建立新批次，保留其余要求 |
| 混合批次回退 | `01MACS1TN89HV7Q3VF5F3406V1` | 阿里云镜像选中 MAA 1.0.0b3，加载失败，恢复旧环境和数据并在界面提示 |
| 混合批次成功 | `01MACS634Q6E2K56YQK4T9XZYX` | PyPI 选中 MAA 1.0.0b4、SignFlow 0.1.2 和 M9A 0.4.0，移除 ModAVD，后端重新就绪 |
| 恢复后断网 | `01MACRP53XZMCTBXCA7NWPYKH7` | 停止失败后端，恢复 config、data、history 三个目录，原标记均恢复，新增文件均消失。撤包查询中断时保持后端停止，联网后重试回到主页 |
| 旧 SDK 市场首装 | `01MACRMC8DEWQH2X60D57T1BMP` | 模拟 beta.1 市场展示 ModAVD 0.2.1，实际安装 0.1.3。已撤回的 0.1.2 被排除 |
| 旧 SDK 已装升级 | `01MACS6GQTNCWRPNE9HT61E118` | 模拟 beta.1 使用随包补装字典，市场展示 MFW 项目更新 0.5.0。已装 0.3.1 升至 0.3.2，保留停用状态 |

## 复核要点

- 整包及热更均检查操作编号、原生锁 SHA-256、候选摘要和换入顺序。业务就绪后核对初始化版本并清理候选及保留环境。
- 开发期默认镜像已收录 MAA 1.0.0b4，查询其依赖 SignFlow 返回 404。默认预览也选中 b3。镜像同步及切换正式 SDK 后复验，不向宿主写入临时插件依赖。
- 仅在新预检逻辑搭配旧 SDK 的样本中，线上字典对 MFW 项目更新的 0.5.0 下限排除了旧包。已发布的 beta.1 没有此预检入口。这里分别记录过渡期在线字典和随包字典的表现。
- Windows 创建符号链接权限不足，Runtime 的两项符号链接替换用例未执行到清理断言。普通目录与 NTFS 目录联接替换保护已另行通过。

## 联调制品

以下为主路径制品和候选验收所用的 dev6 配套包摘要。旧版对照包不在此表内。

| 制品 | SHA-256 |
| --- | --- |
| `auto-mas-runtime.exe` | `81459238ac046e6cf625f71ca8894ad7a35b1ad6080ce60937ce5400c8316959` |
| `AUTO-MAS-Setup.exe` | `79d1d3227f8f3ae7407c30bb60aefbd030b86c58de1fdc656c24f460d67581a7` |
| `subject.asar` | `0df8189f75960621cfe54e0016f035844e638b681a3f0a559cd2bf3525a208e0` |
| `release.json` | `1e844fedba91de38c2f6f7d63b27ab7ab6beab7b3e1eb30a520f30c2757781e5` |
| 整包原生锁 | `18be980271d17a9f61d71d5747ff8ee93524742d3ee24ec2e3864ec2e37a8d78` |
| 整包候选 | `d8c04961fb8c5debf291c1462f79fa15fcbe7124ea5a3c00875a080d6f694201` |
| 正常启动热更原生锁 | `422f6975b214afe9f07baffc5b18a168979c179ca3e9ce1c8d36abe9e56167ae` |
| 正常启动热更候选 | `a7f50a95d6a53e691e8f96265df1a83a4e28037be24a969c6bad8994e47d895c` |
| 主动重启热更原生锁 | `422f6975b214afe9f07baffc5b18a168979c179ca3e9ce1c8d36abe9e56167ae` |
| 主动重启热更候选 | `c6f2aa32818a4c8ecf80784815401bf15c3a08ec7aa85056aa59327d83cad76c` |
| `auto_mas_baah_adapter-1.0.0b1-py3-none-any.whl` | `3e69d7c2a38d1e951dc3c9157bdbfafc755d95111b05ffa50e80ecf779305c58` |
| `auto_mas_bettergi_adapter-1.0.0b2-py3-none-any.whl` | `0790d1f43c0fb3b043f32420ebbf3319ea505a61e2ea3ffdd5b570ae14de2af5` |
| `auto_mas_general_emulator_adapter-1.0.0b4-py3-none-any.whl` | `a922107e54bd3ce51fe492bf103df951d15813cc2a4e0577a56a70ffa131add0` |
| `auto_mas_hypergryph_launcher-0.1.0b1-py3-none-any.whl` | `ec418735d621092db5ba42ac91c8a507dfc3a0b296dcc5eef978b430d86e0169` |
| `auto_mas_ldplayer_adapter-1.0.0b4-py3-none-any.whl` | `e24e94df25ba1c1cfeda726849c4acfa076fb0f5f079237ead5408abdf82f195` |
| `auto_mas_m7a_adapter-0.1.0-py3-none-any.whl` | `29a959e592077e96eae3cf760b61be33e4a1ae70902cf228c17aad8e288fe751` |
| `auto_mas_m9a_adapter-0.4.0-py3-none-any.whl` | `c4e2d74d075d514c6f67c86f9390cdf70ef88c27b3d4cb2e63480e2c42d97668` |
| `auto_mas_maa_adapter-1.0.0b4-py3-none-any.whl` | `9f9eae4b0a0fd0f6bbfcea27e223fd233066fcd86becca022c67de8c870b6d24` |
| `auto_mas_maaend_adapter-1.0.0b1-py3-none-any.whl` | `05eccbe21c440accdfe0295c975274f1af7143fa55c9ec45a5a73fa6444dacb6` |
| `auto_mas_maafw_adapter-0.4.0-py3-none-any.whl` | `9bb7da2a2b2326e0367ff5dff7a03c699ada1e9bbd27219b71233d2431d249f9` |
| `auto_mas_maafw_interface-0.5.0-py3-none-any.whl` | `fe6c87fcd435114f709939da04cbb2ab5345f23e38c67bb4cd5d634e4251c270` |
| `auto_mas_maafw_project_update-0.5.0-py3-none-any.whl` | `3aac6b58993de9c374409903a6614a8d0bdbcf50a41ac861f9083b7ba4189498` |
| `auto_mas_mcp-0.1.0.dev1-py3-none-any.whl` | `1d8f89eefb0835a6dfe4001e45180661bd2558f16b027c093651c046a4a92bfd` |
| `auto_mas_mod_avd_adapter-1.0.0b5-py3-none-any.whl` | `1cd58e2c021a006f23b3d7f8a3b2df90ccd479631d4c84b0c1ed5f859e05667c` |
| `auto_mas_mss_adapter-0.4.0-py3-none-any.whl` | `6b7e5f8a0760e4b158438097944655eb96fd0c8d6a78d803ae3f9bb012a7c93c` |
| `auto_mas_mumu_adapter-1.0.0b4-py3-none-any.whl` | `65d9f53f657529383b7d4ce48256ddf3cf334c701736c1ec27bcf5453bba1bb2` |
| `auto_mas_obs_replay-0.1.0b4.dev2-py3-none-any.whl` | `67fbee396ed33268d2c44f97d586f3b3fdf34fcff6a9757b444e6132e674adf6` |
| `auto_mas_okap_adapter-0.3.0.dev1-py3-none-any.whl` | `ce93bf1b9d727140bb36b2be1ac2590fd5e87b025771383b22ec50142af8b254` |
| `auto_mas_oknte_adapter-1.0.0b1-py3-none-any.whl` | `f78cfdbe633a566688d567febe54d50b0e036d34b718d32b8e56e468fa7ac075` |
| `auto_mas_okww_adapter-1.0.0b1-py3-none-any.whl` | `24b7edffff112a9992e38474f44199837af69e7186cbdfc34d01a216e58b5cef` |
| `auto_mas_running_overview-0.1.1.dev1-py3-none-any.whl` | `4393c77d9f679a6041907a0ba725d6205ee3dd28fbbe82e5390ef9f642b21abf` |
| `auto_mas_sra_adapter-0.1.0-py3-none-any.whl` | `ad8c3a1b85b019e915d6f3146ad2f3bbd51a3b86fddf5f22e0294da482ceebbe` |
| `auto_mas_src_adapter-1.0.0b2-py3-none-any.whl` | `e5dbea1e87c61e6fd3951d1d24fd65e0c9359b9430483ac4d2cfcc44adf87e74` |
| `auto_mas_virtual_display-0.1.0b4.dev1-py3-none-any.whl` | `098fbc2df645b39ee6566c08e31396e5a7df305f00218157a89ba0ec86dd8cef` |
| `auto_mas_whimbox_adapter-1.0.0b1-py3-none-any.whl` | `62efb5d0f6075ecbc4846fd43e6b28e85f0ac28a9c126869db30ff2ebda967b8` |
| `auto_mas_win_process_adapter-1.0.0b4-py3-none-any.whl` | `45f971b4ea2a0d5ae295ebb74f09f2299d6dee400b4f69918e1b9177aa52fe37` |
| `auto_mas_zzzod_adapter-1.0.0b1-py3-none-any.whl` | `c043b668dbad490e76d553045209ffedd727546b542d73c0d5e75f4ed759e1eb` |
| `signflow-0.1.2-py3-none-any.whl` | `d81a25822d631481814425601df75565a9a87bb35cc6182b480b1d5671854303` |
| `signflow_gacha-0.1.2-py3-none-any.whl` | `430ede625fdabc6c59c05b41542af1132889e21ee715304205909d5df5793b69` |
| `signflow_notes-0.1.2-py3-none-any.whl` | `1bfb679d1be003eb0241872dd3bc6a73955e5de40a911b2bed327f7de5f557b7` |
| `signflow_token-0.1.2-py3-none-any.whl` | `94399f3efc70f30ff037c4bd5c8e654cfe91b189c16465afac5d884563b1c393` |

| 隔离样本 | 源码提交 |
| --- | --- |
| beta.1 | `1b3a70d5216416b9d2eacddf739cbb2f5741711d` |
| beta.2 | `16c8ee3dbd91d68760a132c0850beed66307ed1a` |
| 首次热更 | `a39cc6c32d37de7379e06bd66bdf6771599bcdd6` |
| 再次热更 | `9cddfa7742c8ccd7346773066ecc9fcfdb747fb3` |
