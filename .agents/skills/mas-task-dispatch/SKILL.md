---
name: mas-task-dispatch
description: "Use for changes to task acceptance, runtime trees, L1–L4 scheduling, queue triggers, update drains and timer resumption, TaskBase cancellation or finalization, and desktop dispatch. Skip ordinary async calls, plan registration, and adapter-owned subprocesses."
---

# 任务派发与生命周期

- 公开模式为 `AUTO_PROXY`、`SCRIPT_CONFIG`、`SCRIPT_VIEW`。要求树校验后创建独立运行根 `TaskItem → TaskScriptItem → TaskUserItem → LogRecord`。WS 共用运行树，日志正文走独立增量通道。
- L1 用短事务建树并提交触发时间。建树或受理事务失败时不记时。提交后发布 `TASK_CREATED` 或启动执行器失败会清理运行索引，已提交时间保留。手动触发不写队列时间，timer 到期直接提交任务。
- L2 持托管非级联 X 锁交 L3，L3 持账号级联 X 锁交 L4。每次等待重试前确认对象仍存在，取锁后复核身份。L4 使用既有票据，所属层收完子层再释放自己的锁。共享 `default` 由托管锁保护。
- L1 固定本轮清单，启用状态与剩余天数在 L3 锁内热读。旧 manager 只在 L2 兼容分叉，保持唯一锁所有者，标明兼容入口与退出条件。
- 子执行层使用 `await self.spawn(child)` 在同一 Task 执行。已启动任务通过 `await task.stop()` 等待唯一收尾，等待超时不能证明停止。应用独立后台任务归 `BackgroundTaskManager`。
- `main_task` 与受保护的 `final_task` 各在自己的 Task 提交各自暂存。收尾只写变动字段，失败时也释放本层锁。`on_crash` 记录原失败并保护自身不抛新异常。

## 更新期间的任务处理

- 插件预览和同 SDK 热更准备期间继续接单。在线批次或整包升级确认后，由 `app/core/change_drain.py` 绑定原实例、持有者和租约，暂停接单并记下定时任务恢复起点。先复核授权和基线，再按选择等待或停止任务。候选准备可以并行，超时不能当作收尾完成。
- 执行决定前取消或准备失败时，等待两边及在途备份请求结束。核对原实例、持有者和租约，确认安全并收到恢复接单回执才报告已恢复。已开始拆卸时走[同批恢复](../mas-host-config-api/SKILL.md#插件登记变更与恢复)，禁止直接解除限制。
- 在线批次、批次回退和受控整包升级沿用原操作编号、`update_restart` 与定时任务恢复起点。普通退出、重启及热更按实际原因处理。业务就绪后仍须等待放行。按 `app/core/timer.py` 的规则处理积压，更新重启不重跑开机队列或已停止的任务。回执丢失先查原实例，确认仍在等待才重试。

要求树、资源锁与电源倒计时见 [调度框架](references/scheduler-framework.md)。从 `app/core/task_manager.py`、`app/task/lifecycle.py` 追踪实际入口，复用 `tests/core/test_task_tree_dispatch.py` 验证派发。

## 分身历史写入

L4 启动至收尾期间绑定 `history_user_uid`，在同一协程复位。主进程按运行 UID 校验账号租约，重建脚本名、用户名并排除文件附件。提前的资源失败仍由原有资源失败入口记账。分身内装配工具服务时没有工具页实例，插件应先用 `is_worker()` 判断本机资源是否适用。
