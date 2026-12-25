# RDP Wrapper Library

DLL 源文件及导出定义来自 `stascorp/rdpwrap` 提交 `a5c64a43319e4e375b391ad42c41504bcb349b4a` 的 `src-x86-x64-Fusix/`，许可证为 Apache-2.0。`stdafx.h` 调整了 Windows SDK 头文件的结构体对齐，`Export.def` 更新了模块名以匹配实际 DLL。其余 DLL 源文件保留上游原始字节。 [上游源码](https://github.com/stascorp/rdpwrap/tree/a5c64a43319e4e375b391ad42c41504bcb349b4a/src-x86-x64-Fusix) · [上游许可证](https://github.com/stascorp/rdpwrap/blob/a5c64a43319e4e375b391ad42c41504bcb349b4a/LICENSE)

随包的 `rdpwrap.ini` 来自 `sebaxakerhtc/rdpwrap.ini` 提交 `314105a95bd2458c05863952414b9ba0661a7dc1`，文件标记为 `Updated=2026-11-16`。文件按上游原始字节引入，保留作者标记和 CRLF 换行。该提交的根目录未找到独立许可证文件。 [INI 来源](https://github.com/sebaxakerhtc/rdpwrap.ini/tree/314105a95bd2458c05863952414b9ba0661a7dc1)

Yomori 的 GitHub Actions 构建 x64 DLL，检查 PE 架构和依赖，并把组件及哈希放入安装版、绿色版的 `rdp-wrapper/`。当随包 INI 和本机配置均缺少当前系统构建时，Yomori 可按需同步 INI 或接受用户提供的配置。 [源码集成计划书](../../../docs/RDP%20Wrapper%20源码集成计划书.md)
