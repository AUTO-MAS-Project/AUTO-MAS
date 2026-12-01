# AUTO-MAS 专项适配器模板

1. 将本目录的 `pyproject.toml`、`README.md` 和 `src/` 复制到宿主仓库的 `plugins/example_adapter/`。
2. 启动开发宿主，在插件中心启用 `example_adapter`，然后新建 `Example` 类型的托管和账号。
3. 在计划页新建 `ExamplePlanConfig` 类型的计划，回到账号编辑页关联该计划并保存。

`plugin.py` 通过 `ScriptTypeDecl` 注册托管、账号、计划和执行器。示例提供「查看脚本」模式，执行器记录「跳过」，可以用空游戏绑定试跑。

| 能力 | 示例 |
| --- | --- |
| L1 `HostBlock` | 托管复用宿主游戏绑定，账号声明宿主 Webhook 管理块。 |
| L2 `DeclarativeBlock` | 托管通过 `ui()` 和 `select(option_source="presets")` 声明预设选择，账号通过 `ref(...)` 按类型关联计划。 |
| L3 `PluginBlock` | 账号的 `custom_card` 通过清单挂载。面板用 `panel.saveConfig(..., 'draft')` 暂存预设，由宿主保存。面板不可用时，同一分组由宿主表单编辑。 |
| 计划 | 同一个 `ConfigTableColumn` 用于两个分组，`_table_key` 将它们归入同一张表，`_table_transpose` 切换表格行列。 |
| 插件路由 | L2 下拉框和 L3 面板共用 `@plugin_route("/options/presets")`。面板调用 `panel.request('GET', '/options/presets')`，宿主补全插件路径。 |

当前宿主的通用账号详情会省略 Webhook 集合，账号页因此隐藏该块。宿主 Webhook API 仍可读写示例账号的集合。

面板可直接随 Python 包交付。需要引入 Vue 或 Vite 时，参考本地 `plugins/zzzod_adapter/frontend/vite.config.ts`，它把独立脚本和相对资源构建到插件包的 `ui/`。宿主协议与联调方式见[插件开发文档](../../docs/plugin-development.md)。
