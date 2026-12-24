# 适配器仓库索引

| 场景 | 维护入口 |
| --- | --- |
| 新建仓库、最小插件声明 | [组织模板](https://github.com/AUTO-MAS-Project/AUTO-MAS-Plugin-Template)、[主仓示例](../../../../examples/script-adapter-template/) |
| MAA、SRC、绝区零 | [MAA](https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-maa)、[SRC](https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-src)、[ZZZ-OD](https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-zzzod) |
| BetterGI、奇想盒、BAAH | [BetterGI](https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-bettergi)、[Whimbox](https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-whimbox)、[BAAH](https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-baah) |
| OK 系列 | [OK-WW](https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-okww)、[OK-NTE](https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-oknte)、[OK-AP](https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-okap) |
| 星铁专项 | [SRA](https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-sra)、[M7A](https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-m7a) |
| MaaFramework 专项 | [通用 MFW](https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-maafw)、[MaaEnd](https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-maaend)、[M9A](https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-m9a)、[MSS](https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-mss) |
| MaaFramework 共享库 | [AUTO-MAS-MaaFW](https://github.com/AUTO-MAS-Project/AUTO-MAS-MaaFW) |

组织内新建插件仓库使用 `auto-mas-plugin-<类别>-<名称>`。类别为 `game`、`script`、`tool` 或 `suite`，名称由小写字母和数字组成，单词间用单个连字符。基础设施沿用固定仓库名。发行包名和插件 ID 从项目元数据读取，不能从仓库名推导。

_例如，MAA 的仓库名为 `auto-mas-plugin-script-maa`，发行包名为 `auto-mas-maa-adapter`，插件 ID 为 `maa_adapter`。_

按目标插件版本核对其源码和测试。宿主协议联调使用 [插件测试与发布指南](../../../../docs/plugin/testing-and-release.md)。
