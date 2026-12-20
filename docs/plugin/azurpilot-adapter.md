# AzurPilot 外置适配器

该适配器把「启动 AzurPilot、选择实例/任务、等待结束并把结构化日志带回 AUTO-MAS」这段手工编排交给 AUTO-MAS。AzurPilot 本身仍是独立安装和配置来源，AUTO-MAS 不复制 AP 仓库或 AP 的 JSON 配置。

## 安装与发现

适配器是独立的 `ScriptAdapterPlugin` 包，源码示例位于
[`examples/azurpilot-adapter`](../../examples/azurpilot-adapter/)。发布时从该目录构建 wheel，安装到 AUTO-MAS 的插件环境：

```powershell
cd examples/azurpilot-adapter
uv build --wheel
uv pip install dist/auto_mas_azurpilot_adapter-*.whl
```

包顶层导出 `PLUGIN = AzurPilotAdapterPlugin`，并声明唯一 ID
`auto-mas-id:azurpilot_adapter`。包内包含 `zh-CN`、`en-US`、`ja-JP` 词表。AUTO-MAS 的源码仓库不会把它放进被忽略的 `plugins/*` 工作区；正式分发应继续作为外置 wheel 管理。

## 配置与生命周期

配置编辑器显示 `Runtime.RootPath`（包含 `gui.py` 的 AP 路径）、WebUI 主机/端口/密钥、按需启动开关和启动超时。账号的 `info.instance` 选择 AP 实例，`info.task` 覆盖默认任务。适配器在一次任务中：

1. 对 `GET /healthz` 探活；需要时通过 AUTO-MAS 的 `ProcessManager` 启动 `uv run python gui.py`。
2. 通过 AP `/api/v1/ws?channel=control` 发送 `instances.list`、`overview.get`、`tasks.run`（无任务名时为 `scheduler.start`）和 `scheduler.stop`。
3. 通过 `/api/v1/ws?channel=data` 发送 `logs.get`，按 AP cursor 增量转发 `{id, level, text}`，不读取或解析 AP CLI stdout/stderr。
4. 把 AP 的 `running`、`stopped`、`error` 映射到 AUTO-MAS 的运行、成功、失败状态；取消和异常都执行受保护的停止/清理。

WebSocket 每次请求均使用版本 1 信封；远程密钥连接会忽略 AP 接受连接时先发送的 `session` 事件，再等待匹配的 `auth.login` 响应。AP 的原有 WebUI、调度器和 JSON 配置不受改写。

## 验证边界

适配器包已通过 AUTO-MAS 锁定环境中的 Ruff、fake-WebSocket 协议回归、插件声明导入和 wheel 安装导入测试。真实 Azur Lane 游戏、设备、OCR 和 AP 运行时需要用户实际安装和设备，不能在仓库 CI 中伪造为已验证。
