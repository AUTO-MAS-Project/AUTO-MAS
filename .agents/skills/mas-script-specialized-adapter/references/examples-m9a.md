# 案例：M9A（外置 MaaFW 特调插件）

M9A 已从旧独立专项演进为 **MaaFW 通用引擎的外置特调插件**（独立插件仓 `m9a_adapter`，与 `maafw_adapter`、`mss_adapter` 同属 MaaFW 家族）。宿主不再保留 `app/task/M9A/` 或 `frontend/src/views/m9a/` 静态页面。

- 运行、更新、通知、周期任务复用 MaaFW 引擎与插件三层积木界面，特调能力通过插件扩展点注入，配置迁移保持对既有 `M9AConfig` 的兼容。
- 配置备份恢复走 MaaFW 家族的 `restore_pools` 声明（见 [config-restore.md](config-restore.md)）。
- 新接入的 `interface.json` 项目（含外置 GUI 是 MFAAvalonia 的）先用通用 `MaaFW` 插件；所有 MaaFW 项目都该有的做进引擎，只属于某个项目的才评估是否新建特调插件，定线判据见 [script-frontend-architectures.md](script-frontend-architectures.md)。
