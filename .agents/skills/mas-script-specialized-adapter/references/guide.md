# 专项适配 · 补充说明

主文档见 [SKILL.md](../SKILL.md)；架构线判据见 [script-frontend-architectures.md](./script-frontend-architectures.md)；实现规范见 [adapter-code-norms.md](./adapter-code-norms.md)。外置插件开发见 `mas-plugin-adapter`、`mas-plugin-ui` 与 `docs/plugin-development.md`。

## 设计顺序：先定上游边界，再定声明与界面层级

专项适配不再以主仓静态 Vue 表面为中心，而是按「上游能力边界 → 插件声明与配置模型 → 三层积木界面」自上而下打通：

```text
上游执行/配置边界 -> ScriptAdapterPlugin + ScriptTypeDecl (ScriptEntry/UserEntry/PlanEntry/UserExpander)
                       |
                       +-> HostBlock (L1) / DeclarativeBlock (L2) / PluginBlock (L3 + fallback_groups)
                       +-> 宿主通用编辑器 ConfigEditor / ConfigBlockList / PluginUiMount 自动承接
```

字段必须有真实运行时消费者，不应先写空壳声明或无消费面板；插件后端声明与对应 UI 块应在同一交付闭环内打通。

## 交付前最小验收

- [ ] 答出本次改动消除了用户当前哪一步手工操作；若以补缺位立论，缺口属 MAS 领域且上游无任何等效入口
- [ ] 每个新增字段和按钮都有实际运行时消费者，无只存在于配置或界面上的假功能
- [ ] 能力归属已判定（上游领域 / MAS 领域 / 上游私有格式），代码落点与事实来源唯一
- [ ] MAS 领域实现有失败提示、可回退行为、结束清理；上游执行的任务成败取自上游结果面，不静默误报成功
- [ ] 外置插件优先用 L1/L2，确有 L3 卡片时具备 `fallback_groups` 与三语词表；本地跑通对应最小测试与宿主插件回归

## 推荐迭代拆分

| 阶段 | 插件后端 | 插件界面 |
| --- | --- | --- |
| P0 | `ScriptAdapterPlugin` + `ScriptTypeDecl` + `ScriptEntry`/`UserEntry` + `UserExpander` 最小闭环 | L1 `HostBlock` + L2 `DeclarativeBlock` + 三语 `i18n` |
| P1 | `PlanEntry` + `ref(...)` 计划关联 + `restore_pools` 配置恢复 | `ConfigTableColumn` 声明式计划表 + `config_restore` 块 |
| P2 | 私有 `@plugin_route` 选项/动作、桌面分身、体验增强 | 仅对声明式表达不了的局部高交互卡片补 L3 `PluginBlock`（带 `fallback_groups`） |

## 标杆参考

- 零构建原生 L3 面板：`plugins/src_adapter`（独立仓）
- 可选 Vite 构建 + 复杂私有 HTTP：`plugins/zzzod_adapter`（独立仓）
- 最小可复制脚手架：`examples/script-adapter-template/`
