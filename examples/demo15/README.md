# Demo15 宿主编辑器回归示例

`demo15` 用于回归宿主的托管、账号和计划 CRUD、配置框架及 `panelApi: 2` 原生 Vue 整页面板挂载。将本目录复制到 AUTO-MAS 的 `plugins/demo15/`，启动宿主，在插件中心启用 `demo15`。

- 托管向导包含分步编辑、自动定位示例路径、运行配置备份与恢复。区域字段驱动 `@plugin_route("/options/profiles")`，为区域配置下拉框提供选项。
- 账号编辑验证字段显隐、密码掩码和加密保存。托管的访问令牌也走同一机制，原样提交掩码会保留原值。
- 计划用两个 `ConfigTableColumn` 分组声明可转置的表格。`ui/manifest.json` 将 `Demo15PlanConfig` 绑定到 `panelApi: 2` 整页 `plan` 面板，`ui/plan.js` 通过 `globalThis.__AUTO_MAS_HOST__` 导出原生 Vue 组件并调用 `props.panel.saveConfig`，`ui/plan.css` 使用 `@scope (.mas-plugin-root[data-plugin-id='demo15'])` 隔离样式并消费 `--ant-*` 主题变量。

| 对象 | 创建请求 | 详情和保存 |
| --- | --- | --- |
| 托管 | `POST /api/scripts/add`，提交 `{"type":"Demo15"}` | `/api/scripts/get`、`/api/scripts/update` 使用返回的 `scriptId` |
| 账号 | `POST /api/scripts/user/add`，提交 `scriptId` | `/api/scripts/user/get`、`/api/scripts/user/update` 使用 `scriptId` 和 `userId` |
| 计划 | `POST /api/plan/add`，提交 `{"type":"Demo15PlanConfig"}` | `/api/plan/get`、`/api/plan/update` 使用返回的 `planId` |

详情返回顶层 `ui` 和按 ID 索引的 `data`。保存时提交相同的 ID，在 `data` 中填写改动字段，例如 `{"First":{"Count":3}}`。

在宿主仓库根目录运行 `uv run --no-sync pytest -q tests/api/test_generic_declarative_editors.py` 验证公共 API。开发新专项可从[专项适配器模板](../script-adapter-template/)起步，协议和联调方式见[插件开发文档](../../docs/plugin-development.md)。
