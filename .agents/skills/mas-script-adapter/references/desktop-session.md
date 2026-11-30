# 专项桌面分身

- `ScriptTypeDecl.desktop_session_check` 同步只读地判断 `AUTO_PROXY` 能力，返回可用或具体限制。缺少声明时仍支持主会话。宿主接纳与持锁执行前各复核一次。
- 单托管独立启动看 `DesktopSession.Targets`，队列看本队列启动位置。「打开分身并启动任务」使用 `DesktopSession.StartOnOpen`。旧 `Run.ExecutionSession` 仅作升级读入，分身暂不可用时保留意图和错误原因。
- Python 编排仍在宿主。使用 SDK 的 `ProcessRunner` / `ProcessManager` 启动并标记归属，持有 manager 并在收尾等待 kill。分身与主会话可能共享安装目录和原生配置，复用互斥与恢复逻辑。
- 复用 `tests/core/test_task_tree_dispatch.py` 和 `tests/platform/test_desktop_session_process_scope.py`。实机检查进程会话 ID，以及停止后本任务进程退出且主会话同名进程仍在。
