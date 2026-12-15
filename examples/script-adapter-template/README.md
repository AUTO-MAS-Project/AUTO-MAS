# AUTO-MAS 专项适配器模板

1. 将本目录的 `pyproject.toml`、`README.md` 和 `src/` 复制到宿主仓库的 `plugins/example_adapter/`。
2. 启动开发宿主，在插件中心启用 `example_adapter`，然后新建 `Example` 类型的托管和账号。
3. 在计划页新建 `ExamplePlanConfig` 类型的计划，回到账号编辑页关联该计划并保存。

`plugin.py` 通过 `ScriptTypeDecl` 注册托管、账号、计划和执行器。示例提供「查看脚本」模式，执行器记录「跳过」，可以用空游戏绑定试跑。

| 能力 | 示例 |
| --- | --- |
| 宿主默认外壳 | 托管自动挂载游戏绑定，账号自动挂载 Webhook 管理块，不再在配置类声明 `ui_blocks`。 |
| 声明式表单 | 托管通过 `ui()` 和 `select(option_source="presets")` 声明预设选择，账号通过 `ref(...)` 按类型关联计划。 |
| 计划表格 | 同一个 `ConfigTableColumn` 用于两个分组，`_table_key` 将它们归入同一张表，`_table_transpose` 切换表格行列。 |
| 插件路由 | `@plugin_route("/options/presets")` 为声明式下拉框提供选项。 |

本模板默认走零前端代码的纯声明式渲染。需要自定义页面时，按[插件前端架构](../../docs/plugin/frontend-architecture.md)添加 `ui/manifest.json`（`panelApi: 2` 原生 Vue 模块）并在 `pyproject.toml` 的 `package-data` 补充 `"ui/*"`, `"ui/**/*"`；宿主协议与联调方式见[插件开发文档](../../docs/plugin-development.md)。
