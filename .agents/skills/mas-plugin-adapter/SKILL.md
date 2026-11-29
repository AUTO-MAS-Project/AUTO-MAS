---
name: mas-plugin-adapter
description: >-
  Develop, migrate, or maintain external pluginized AUTO-MAS script adapters
  using auto_mas_core: pyproject metadata, PLUGIN entry, ScriptAdapterPlugin,
  ScriptTypeDecl, ScriptEntry/UserEntry/PlanEntry, UserExpander, @plugin_route,
  dynamic api_router, plugin lifecycle/reload, local debugging, and delivery.
---

# MAS Plugin Adapter

外置专项适配器与独立插件的后端开发规范。涉及黑箱边界与上游接入判据时联动 `mas-script-specialized-adapter`；涉及三层积木界面与 iframe 面板时联动 `mas-plugin-ui`；涉及配置事务/锁/信号时联动 `mas-data-model`。完整协议见 [docs/plugin/backend.md](../../../docs/plugin/backend.md) 与 [docs/plugin/testing-and-release.md](../../../docs/plugin/testing-and-release.md)，可复制起点见 [examples/script-adapter-template/](../../../examples/script-adapter-template/)。

## 归属判断

- **新增或外迁专项**：一律做成独立插件包，通过 `ScriptAdapterPlugin` + `ScriptTypeDecl` 动态注册，**禁止**往宿主 `CLASS_BOOK`、`PLAN_BOOK` 或 `app/task/` 新增专项代码。
- **存量内置专项维护**：仅 `General`、`Okww`、`OkNte`、`HSR`、`BAAH`（以及内置计划 `UniversalPlanConfig`、`OkwwPlanConfig`、`OkNtePlanConfig`）仍在宿主内，按对应旧路径维护。

## 包元数据与入口红线

1. **`pyproject.toml` 契约**：`keywords` 必须含 `auto-mas-plugin` 与唯一合法的 `auto-mas-id:<id>`（共用库用 `auto-mas-library`）；声明 `auto-mas-core` 依赖；打包规则必须纳入 `i18n/*.json` 与 `ui/*`（含构建子目录）。
2. **顶层导出**：包顶层 `__init__.py` 导出 `PLUGIN` 类（继承 `BasePlugin` 或 `ScriptAdapterPlugin`）与模块级 `PLUGIN_API_VERSION = "6"`（与宿主 `app/plugin/types.py::PLUGIN_API_VERSION` 匹配）。
3. **SDK 边界**：配置基类（`ScriptEntry`、`UserEntry`、`PlanEntry`、`PluginConfig`）、配置框架工具（`ConfigGroup`、`ConfigTableColumn`、`ref` 等来自 `auto_mas_core.host.config`）与执行基类（`UserExpander`、`ModeWorker`、`AutoProxyWorker`、`ScriptConfigWorker`、`ScriptViewWorker`）一律经 `auto_mas_core` 导入，不直接耦合宿主内部私有模块。

## 专项声明、配置与计划

- **`ScriptTypeDecl` 单点声明**：在 `ScriptAdapterPlugin.decl` 声明 `script_type`、`user_type`、`expander_class`、可选 `plan_type`、`restore_pools`、游戏绑定、桌面分身与维护能力。
  - 配置还原走 `ScriptTypeDecl.restore_pools`（由宿主 `Plugin.use_script_restore_pools` 接管），不再往 `Config.restore_service()` 堆 `elif`。
- **计划接入**：插件计划继承 `PlanEntry` 并挂到 `ScriptTypeDecl.plan_type`，账号侧通过 `ref(...)` 绑定；宿主 `add_plan` 按插件计划类名查找，`del_plan` 由 `ref` 信号处理引用清理与锁，无需改动 `PLAN_BOOK`。
- **动态启停与重载**：插件可能被运行时启用、重载或停用，不得在模块导入期触发宿主初始化或持有无法释放的全局资源。

## 私有 HTTP 与 OpenAPI 边界

| 方式 | 适用场景 | OpenAPI / 前端调用 |
| --- | --- | --- |
| `@plugin_route(...)` | 插件私有面板接口、动态下拉 `/options/*` | 走网关 `/api/plugin/<id>/...`（`include_in_schema=False`），面板通过 `panel.request(method, path, body?)` 调用，**不运行 `yarn openapi`** |
| `BasePlugin.api_router` | 需要动态挂载到 FastAPI 的类型化路由或兼容旧路径 | 由 `HttpRegistry` 随插件启停挂载/卸载；是否进入实时 OpenAPI 由路由自身声明决定，同样不写入宿主静态生成客户端 |

- **写端点必须自检**：面板桥接在锁定态仍允许转发 `GET` 和 `POST`，**插件自有写端点必须自行校验授权、目标资源归属与配置锁**。

## 验收与防漂移

1. **本地源码覆盖**：将插件仓放在 `plugins/<dir>/`（源码优先覆盖同 ID 发行包），在插件中心启用验证。
2. **双基线联调**：
   - 修改宿主插件协议或 `plugins/auto_mas_core/` 时，除主仓锁定 wheel 回归（`tests/requirements-plugins.txt`）外，必须跑通本地 `plugins/src_adapter`（无构建面板基准）与 `plugins/zzzod_adapter`（Vite 产物 + 复杂私有 HTTP 基准），并记录主仓与插件 commit SHA。
3. **交付前检查**：检查 wheel 产物是否完整包含 `i18n/*.json`、`ui/manifest.json` 及前端静态产物，核对 `CHANGELOG.md`（`## [版本] - 日期`）与公开链接。
