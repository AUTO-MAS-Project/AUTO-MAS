# 本地 RDP 预览客户端来源

AUTO-MAS 自有预览宿主 `host.cpp` 按本仓库的 AGPL-3.0 许可发布。Windows x64 客户端使用 [Yomori-core/rdp-runtime 的固定发行包及对应源码](https://github.com/Yomori-core/rdp-runtime/releases/tag/v0.1.0-rc.2)；构建时只编译宿主，不再从本仓库编译 FreeRDP 或 Yomori 原生桥接。发行包、校验工具和 ABI 锁均由 `native/local-rdp/rdp-runtime.lock.json` 固定。

桥接代码对应 [AITNR/Yomori f25b298](https://github.com/AITNR/Yomori/tree/f25b29810bbb0a1f63aba0550e485e8d408ffe1e)，沿用 GPL-3.0。分发目录保留原包中的 `licenses/`（含 Yomori、FreeRDP/WinPR、FFmpeg、cJSON、OpenSSL、zlib 许可）、`build-origin.json`、`native-deps.lock.json` 以及 `ycn_rdp.capabilities.json`。开发头文件和导入库仅用于链接客户端。

RDP Wrapper 的许可及源码见 [sebaxakerhtc/rdpwrap](https://github.com/sebaxakerhtc/rdpwrap)，不在上述客户端发行包内。

分发时，AUTO-MAS 通过 `native/local-rdp/package-bundle.py` 将预览客户端（`local-rdp/`）与自构建的 RDP Wrapper（`rdp-wrapper/`）合并打包为独立组件包，版本号固定在 `res/local-rdp-version.txt`，由 `.github/workflows/build-local-rdp.yml` 发布至 `data.auto-mas.top`（`auto-mas/Resource/local-rdp`），主程序安装包不再随包携带，用户切换至「本地多用户」时按需下载。
