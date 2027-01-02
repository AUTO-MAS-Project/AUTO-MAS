---
name: mas-host-config-api
description: "Use for changes to host configuration schemas, persistence or migrations, plugin discovery and lifecycle, online batch backups and recovery, shared HTTP/WebSocket contracts, or MCP tool registration. Skip ordinary backend logic, calls to existing APIs, adapter-private declarations, dispatch semantics, and community protocols."
---

# 宿主配置与 API

## 配置与兼容

- 配置字段在 `ConfigEntry` / `ConfigGroup` 单点声明，集合使用 `collection(...)`，跨集合引用使用 `ref(...)`。校验器保持无外部副作用。
- 托管、账号与计划配置的分组、字段统一使用小写 snake_case，如 `info.name`、`info.path`、`data.last_proxy_date`。同一含义复用基类字段，不再用虚拟字段转接大小写。当前迁移范围为宿主、MAA 与 SRC，其余专项另行推进；传输字段和上游私有格式仍沿用所属协议。
- 同一 PR 迁完私有调用点。数据结构与持久化迁移按 [版本迁移规范](../../../docs/config/version-migration.md) 在 `app/migrations/versions/` 严格单链追加，禁止往 `app/migrations/legacy/` 添加新逻辑。已发布 API 和存量专项入口各自定义兼容窗口、消费者与退出条件。
- 热写用整字段赋值或公开集合操作。关联修改在短事务内由同一 Task 暂存和提交，子 Task 不继承事务。持锁方在 finally 解锁。事务外 `flush()` 确认落盘，导出读取稳定内存值。详见 [配置框架](references/config-framework.md)。

## 插件登记、变更与恢复

- 从 `app/core/plugin/required.py` 和 `app/core/plugin/solver_input.py` 核对必需项、配置引用和已装下限。停用但已安装的发行包仍参与求解。缺少核心、必装项、配置所需插件或其必要依赖时阻止配置激活。区分包缺失与实现导入失败。
- 可选插件缺包时，保留 UID、启用意图、配置和资源，标记 `code_drift = package_removed`，跳过加载与启用。禁止通过版本补装、其他包依赖或重启自动补回。原登记拒绝启用、重载和卸载。仅允许用户从市场明确补装同一插件 ID、同一发行包的兼容版本，复用原登记。
- 对照 [在线批次](../../../app/core/plugin/batch_lifecycle.py) 和 [插件管理器](../../../app/core/plugin/manager.py)。uv 判定包依赖，旧实例的服务依赖决定拆卸顺序。共享下游只处理一次，明确卸载优先。按目标锁和实际对象核对清理授权，数量相同但对象或内容变化也须重新确认。
- 暂停调用前和排空后各检查一次配置锁、后台任务及 `teardown_blockers()`，保留内部清理所需的服务。核对共享环境读者，冻结写入并刷盘，按协商范围完整备份 `config/`、`data/` 后才执行（Runtime 未声明 `operation.two_dir_backup.v1` 时还包括 `history/`）。当前清理清单核对关联配置和专属配置文件，宿主不提供目录外文件的通用回滚。按时序图扩展目录外清理时，先复制并核验受控专属资源，无法保护则拒绝清理。
- 卸载项和自身升级项分别在原实例上通过 `pre_unload()` 和 `pre_reload()`，再从下游到上游逐项执行。卸载用 `UNLOAD` 停用，在保留的原实例调用 `on_unload()`，成功后移除登记。没有实例就跳过实例钩子。自身升级的运行实例先执行 `on_reload()` 再停用，仅受上游影响者只暂停。首项失败即停止，分别保留原错误和清理错误。
- 重载停用成功后，在 `pending_context` 保存操作编号及 `RELOAD` 或 `RELOAD_CASCADE`。新后端只在验证同批时使用，按依赖恢复启用并重建登记，成功后清空。新装、补装、整包升级及热更按启用意图使用 `NORMAL`。不因依赖关系隐式启用用户已停用的插件。
- 退出仅对剩余启用实例调用 `on_teardown()`。末次刷盘另存执行后清单，分别核验原备份与停机后的实际数据。**拆卸开始后禁止用执行后的数据覆盖原备份**。拆卸开始后、提交前发生故障，即使尚未换包，也须确认进程退出并恢复同批数据后才读配置。参见[启动与在线批次时序图](https://github.com/AUTO-MAS-Project/AUTO-MAS/issues/2435)。

## HTTP、WebSocket 与工具插件

- `app/api/` 放薄路由、端点私有模型和异常转换。共享契约放 `app/models/schema.py`。保留响应模型和信封，WebSocket 使用 `id` / `type` / `data`。对外错误过滤敏感值和堆栈。
- 通过 `app/config/wire.py` 的 `ConfigInput[T]`、`StrictConfigInput[T]`、`ConfigPayload[T]` 或 `config_contract()` 派生配置契约。局部更新用 `model_dump(exclude_unset=True)`，区分省略、显式 null 与脱敏占位，保留可见性和业务锁。
- 仅 `ToolPlugin` 可绑定 `tools` 页面。工具页用 `ToolDecl` 独立声明 `ToolEntry`，按 `Config.ToolConfig[uid]` 或 `self.instances()` 访问。`config_class` 只管插件设置。`ui.tag` 读取缓存，通过现有配置 WS 刷新。工具实例的启停、回滚、锁与重载须同时覆盖声明式和自定义页面。
- 只迁移 `Replay.VideoStorageLimitMiB` 到 `History.VideoStorageLimitMiB`。录制连接、认证和保留原件由工具插件管理，不读取旧凭据。插件对外部本机程序的根路径连接可用 `auto_mas_core.local_socket.connect_local`，与前端通信走 `ws_relay`。
- `@plugin_route` 网关隐藏于 OpenAPI。已启用插件的 `BasePlugin.api_router` 动态挂到 FastAPI，允许进入 schema 的路由及已启用插件配置声明可出现在实时 OpenAPI。
- 宿主契约变更时在 `frontend/` 执行 `vp run openapi`。生成器从当前源码离线导出宿主路由和配置基类，使用现有后端开发环境，无需启动服务。实时 `/openapi.json` 包含已启用插件的契约，仅供运行时使用。插件私有 HTTP 契约随插件交付。

## 后端归属

- `app/config/` 负责框架机制，`app/core/config/` 负责应用启动、写入、备份与升级。`app/services/` 集中跨平台业务，`app/utils/` 只接收参数，不依赖其他应用层。主路径由 Config 提供。
- 模型和社区工具新增代码保持独立于宿主编排。现有插件模型、模拟器删除触发器和社区工具的 core 导入属于兼容债。任务模型订阅紧跟模型定义，导入时避免初始化宿主。
- 在线程池派发前完成延迟导入，避免并发冷导入。独立且需要提交配置的任务在事务结束后启动。
