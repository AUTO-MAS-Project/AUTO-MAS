# 本地多用户 RDP 原生来源

`yomori/` 来自 [AITNR/Yomori](https://github.com/AITNR/Yomori/tree/3692b91e7c11bbd820f4e37271714eeea76f6f43/winui3) 的提交 `3692b91e7c11bbd820f4e37271714eeea76f6f43`。该目录包含 `Yomori.RdpNative`、FreeRDP overlay 及其补丁、vcpkg 锁和运行时校验脚本。保留源文件声明。Yomori 代码采用 GPL-3.0，AUTO-MAS 的组合代码采用 AGPL-3.0，按各自条款提供对应源码。

运行时包含 FreeRDP 和 WinPR（Apache-2.0）、FFmpeg、cJSON、OpenSSL、zlib。配套版本见 `native-deps.lock.json` 与生成的 `ycn_rdp.capabilities.json`。第三方许可文本见 `licenses/`。RDP Wrapper 由用户确认后获取，使用独立的上游安装器。它的许可及源码见 [sebaxakerhtc/rdpwrap](https://github.com/sebaxakerhtc/rdpwrap)。
