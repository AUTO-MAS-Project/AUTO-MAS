---
name: mas-host-config-api
description: "Use for changes to host configuration schemas, persistence or migrations, shared HTTP/WebSocket contracts, or MCP tool registration. Skip ordinary backend logic, calls to existing APIs, adapter-private declarations, dispatch semantics, and community protocols."
---

# 宿主配置与 API

## 配置与兼容

- 配置字段在 `ConfigEntry` / `ConfigGroup` 单点声明，集合使用 `collection(...)`，跨集合引用使用 `ref(...)`。校验器保持无外部副作用。
- 托管、账号与计划配置的分组、字段统一使用小写 snake_case，如 `info.name`、`info.path`、`data.last_proxy_date`。同一含义复用基类字段，不再用虚拟字段转接大小写。当前迁移范围为宿主、MAA 与 SRC，其余专项另行推进；传输字段和上游私有格式仍沿用所属协议。
- 同一 PR 迁完私有调用点。通过字段 `legacy(...)` 或启动升级兼容已持久化旧输入，正常写入使用当前结构。已发布 API 和存量专项入口各自定义兼容窗口、消费者与退出条件。
- 热写用整字段赋值或公开集合操作。关联修改在短事务内由同一 Task 暂存和提交，子 Task 不继承事务。持锁方在 finally 解锁。事务外 `flush()` 确认落盘，导出读取稳定内存值。详见 [配置框架](references/config-framework.md)。

## 插件环境变更（目标设计）

- 在线和无业务后端的启动修复须构造等价求解输入，包含实际目标 SDK、已装插件（含停用项）、预置补装、撤包排除和用户明确卸载项；查询未完成不能当作无解。见 [职责与操作记录](../../../docs/plugin/environment-changes.md#职责与操作记录)。
- 在线批次由旧后端排空写入并刷盘，完成 `config`、`data`、`history` 同批备份后交 Runtime 停稳；须核验末次写入已覆盖，否则停稳后重新备份。普通批次恢复须在 Python 读取配置前还原同批数据；必需插件加载、配置迁移和业务启动均成功后才报告业务就绪。见 [在线插件批次](../../../docs/plugin/environment-changes.md#在线插件批次) 和 [恢复与业务就绪](../../../docs/plugin/environment-changes.md#恢复与业务就绪)。

## HTTP、WebSocket 与工具插件

- `app/api/` 放薄路由、端点私有模型和异常转换。共享契约放 `app/models/schema.py`。保留响应模型和信封，WebSocket 使用 `id` / `type` / `data`。对外错误过滤敏感值和堆栈。
- 通过 `app/config/wire.py` 的 `ConfigInput[T]`、`StrictConfigInput[T]`、`ConfigPayload[T]` 或 `config_contract()` 派生配置契约。局部更新用 `model_dump(exclude_unset=True)`，区分省略、显式 null 与脱敏占位，保留可见性和业务锁。
- 仅 `ToolPlugin` 可绑定 `tools` 页面。工具页用 `ToolDecl` 独立声明 `ToolEntry`，按 `Config.ToolConfig[uid]` 或 `self.instances()` 访问。`config_class` 只管插件设置。`ui.tag` 读取缓存，通过现有配置 WS 刷新。工具实例的启停、回滚、锁与重载须同时覆盖声明式和自定义页面。
- 只迁移 `Replay.VideoStorageLimitMiB` 到 `History.VideoStorageLimitMiB`。录制连接、认证和保留原件由工具插件管理，不读取旧凭据。插件对外部本机程序的根路径连接可用 `auto_mas_core.local_socket.connect_local`，与前端通信走 `ws_relay`。
- `@plugin_route` 网关隐藏于 OpenAPI。已启用插件的 `BasePlugin.api_router` 动态挂到 FastAPI，允许进入 schema 的路由及已启用插件配置声明可出现在实时 OpenAPI。
- 宿主契约变更时在 `frontend/` 执行 `yarn openapi`。生成器从当前源码离线导出宿主路由和配置基类，使用现有后端开发环境，无需启动服务。实时 `/openapi.json` 包含已启用插件的契约，仅供运行时使用。插件私有 HTTP 契约随插件交付。

## 后端归属

- `app/config/` 负责框架机制，`app/core/config/` 负责应用启动、写入、备份与升级。`app/services/` 集中跨平台业务，`app/utils/` 只接收参数，不依赖其他应用层。主路径由 Config 提供。
- 模型和社区工具新增代码保持独立于宿主编排。现有插件模型、模拟器删除触发器和社区工具的 core 导入属于兼容债。任务模型订阅紧跟模型定义，导入时避免初始化宿主。
- 在线程池派发前完成延迟导入，避免并发冷导入。独立且需要提交配置的任务在事务结束后启动。
