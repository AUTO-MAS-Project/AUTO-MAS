# 专项桌面分身

- 分身资格读取实际账号绑定的游戏实例，仅 `info.concurrent_execution` 为 `False` 时可进入分身。受理前按本轮账号筛选是否需要连接，持锁执行时重新判定。绑定或字段读取失败时使用主桌面，实际错误交后续检查器处理。
- `ScriptTypeDecl.desktop_session_check` 与 `desktop_session` 保留旧插件声明兼容。新适配器沿用宿主的游戏实例判断，子执行器权限跟随宿主。
- 单托管独立启动看 `DesktopSession.Targets`，队列看本队列启动位置。「打开分身并启动任务」使用 `DesktopSession.StartOnOpen`。旧 `Run.ExecutionSession` 仅作升级读入，分身暂不可用时保留意图和错误原因。
- Python 编排仍在宿主。使用 SDK 的 `ProcessRunner` / `ProcessManager` 启动并标记归属，持有 manager 并在收尾等待 kill。分身与主会话可能共享安装目录和原生配置，复用互斥与恢复逻辑。
- 复用 `tests/core/test_task_tree_dispatch.py` 和 `tests/platform/test_desktop_session_process_scope.py`。实机检查进程会话 ID，以及停止后本任务进程退出且主会话同名进程仍在。
