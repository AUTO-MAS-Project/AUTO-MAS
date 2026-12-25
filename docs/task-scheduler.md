# 任务调度架构概览

本文说明 AUTO-MAS 调度系统的核心分层、运行模式与源码归属。完整的代理与开发约束见 [scheduler-framework.md](../.agents/skills/mas-task-dispatch/references/scheduler-framework.md)。

## 公开任务模式

调度入口当前只开放三种创建模式（`TaskMode`）：

- `AUTO_PROXY`：自动代理执行
- `SCRIPT_CONFIG`：打开脚本原生配置界面
- `SCRIPT_VIEW`：只读查看历史配置备份

> 定时/循环属于队列触发器（`app/core/timer.py`）；专项独立维护操作走 `app/api/scripts/operations.py`，均不属于公开 `TaskMode`。

## 四级执行骨架（L1–L4）

```text
L1  TaskManager.start(mode, tasks, trigger=...)
    校验要求树 → 构建唯一运行树 → 登记并广播 task.created
    └─ L2 ScriptExpander
       按托管快照顺序派发，持有托管配置锁并按声明选择执行会话
       └─ L3 UserExpander（包括内置 General）：消费冻结账号清单，逐账号持锁派发
          └─ L4 ModeWorker：执行具体模式并完成单账号收尾
```

- `TaskBase`（`app/task/lifecycle.py`）是 L2 / L3 / L4 共用的生命周期基类，提供统一的执行、中止与收尾契约；L1（`TaskManager`）负责管理任务树，不继承 `TaskBase`。

## 通用托管兼容性

内置 General 使用与插件相同的执行声明。受理后新增的账号留到下次运行，已删除或替换的账号会在原位置记录异常。通用脚本仍通过原编辑页配置，自动代理可从队列项或临时启动入口选择桌面分身。跨 Windows 用户的文件访问尚未验证，暂不开放本地多用户会话。

首次加载旧通用托管前，宿主在 `config/legacy-general-plugin/` 保留原托管索引。账号与 Webhook 集合分别从 `UserData`、`Notify_CustomWebhooks` 迁到 `users`、`custom_webhooks`，账号顺序、标识和计划引用保持不变。回退旧版前先保留当前配置，再按需从备份恢复原索引。

已经由 #2588 迁移到主桌面的队列项会保留现值。如需改用分身，请重新选择执行会话。配置编辑、只读查看、模拟器和 URL 启动仅支持主桌面。启用游戏后，分身准入早于本轮账号筛选，会检查托管及全部账号的显式绑定，包括禁用或未选中的账号。任一绑定为模拟器、目标已删除或缺少客户端设备，都会阻止使用分身。设备订阅仍在 L2，早于 L3 的脚本路径校验。

客户端和模拟器模式下，账号选择 `@parent` 时继承托管设备，选择 `-` 时只运行脚本。原生来源自动代理正常结束时保留配置，即使游戏任务未达成。硬超时、异常或取消会恢复运行前的原生配置，期间写入的登录状态或进度可能丢失。

General 随宿主发布，无需启用或卸载。后续若改由独立发行包提供，需移除内置类型映射与 `_builtin_adapter`，由插件注册记录和调用门接管。旧 `TaskExecuteBase` 仍供通知生命周期与游戏更新使用。

## 关键模块归属

| 模块 | 职责 |
| --- | --- |
| `app/api/dispatch.py` | 创建、停止、查询任务与重连快照的 HTTP 入口 |
| `app/api/queue.py` | 队列、定时与循环触发配置的读写入口 |
| `app/core/task_manager.py` | L1 调度中心、要求树建树、运行索引与全局 `TaskManager` |
| `app/core/timer.py` | 启动、定时、循环队列的到期判定与任务提交 |
| `app/core/power.py` | 任务结束后的电源动作意图与倒计时管理 |
| `app/core/background_tasks.py` | 后台任务组、并发限额与应用退出收尾 |
| `app/models/task.py` | 任务模式、运行节点、订阅与日志游标模型 |
| `app/models/schema.py` | 要求节点、任务树投影及 HTTP / WebSocket 公共契约 |
| `app/task/script_expander.py` | L2 托管展开与执行会话派发 |
| `app/task/user_expander.py` | L3 托管执行骨架 |
| `app/task/mode_worker.py` | L4 三种模式的抽象执行骨架 |
| `app/task/general/adapter.py` | 通用托管的配置、执行、恢复池和分身能力声明 |
| `frontend/src/platform/tasks/useTaskApi.ts` | 前端任务提交、停止与错误转译 |
| `frontend/src/platform/tasks/useTaskRuntimeState.ts` | HTTP 快照与 WebSocket 增量运行态缓存 |
| `frontend/src/modules/scheduler/` | 调度台界面、实时日志与恢复入口 |
