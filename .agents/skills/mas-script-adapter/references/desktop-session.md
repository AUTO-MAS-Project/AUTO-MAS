# 专项执行会话

- [ScriptTypeDecl](../../../../app/plugin/base/script.py) 只需声明正常执行模式。非主桌面由宿主检查自动代理、插件状态和客户端绑定。专项复用同一业务执行流程。
- 普通托管启动读取 `execution_session.target`，队列项的 `Info.ExecutionSession` 为 `inherit` 时继承托管默认值，否则使用该项指定的会话。临时启动选择只作用于本轮。`DesktopSession.Targets` 和队列级 `Info.ExecutionSession` 用于旧配置迁移。`DesktopSession.StartOnOpen` 记录打开分身时一并启动的项目。见 [任务受理](../../../../app/core/task_manager.py)。
- 下载需求由 `prefetch_check` 声明，实际准备使用 L3 或 L4 的 `prepare()`。宿主内部管理租约、投影和设备，插件只使用本轮授权的配置和公共服务。参见[最小专项](../../../../examples/minimal_adapter.py)。
- 非主会话由宿主编排子执行器。使用 SDK 的 `ProcessRunner` / `ProcessManager` 启动并标记进程归属，在收尾等待终止。分身与主会话可能共享安装目录和原生配置，复用互斥与恢复逻辑。
- 复用 `tests/core/test_execution_session.py`、`tests/core/test_task_tree_dispatch.py` 和 `tests/platform/test_desktop_session_process_scope.py`。实机检查进程会话 ID，以及停止后本任务进程退出且主会话同名进程仍在。
