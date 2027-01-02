# 一个自动代理插件，三个执行位置

宿主决定在哪里执行。插件决定如何准备托管、处理账号和保存结果。支持自动代理的普通插件需要 **零个执行会话专用钩子**。

[最小示例](../../examples/minimal_adapter.py)导出 `PLUGIN`，声明托管类型、账号类型和展开器，并将模式限定为 `AUTO_PROXY`。L3 的 `build_worker()` 用当前账号和设备构造 L4。L4 的 `main_logic()` 读取账号名、提交结果并标记完成。代码只导入 `auto_mas_core`，不读取执行位置，也不定义跨进程字段规则。

## 可选的会话限制与查询

默认让同一套业务逻辑在所有执行位置运行。只有外部程序确实无法在某类会话中工作时，才在脚本类型上声明限制。例如，以下声明会禁用所有本地多用户通道。

```python
from auto_mas_core import ScriptTypeDecl, current_execution_session

decl = ScriptTypeDecl(
    script_type=DemoScript,
    user_type=DemoUser,
    expander_class=DemoExpander,
    unsupported_execution_sessions=("local_user",),
)
```

字段默认值为 `None`，空元组也不增加限制。元组只接受 `child_session` 和 `local_user`，不能排除主桌面、指定单个通道或传入回调。宿主先检查环境、设备和执行模式，再核对声明。被排除的位置在前端显示为不可选，已有配置不会被改写。临时分身任务仍需用户明确确认才可将不支持的项目改派到主桌面。

在 L3 或 L4 中调用 `current_execution_session()` 可读取实际位置。返回值为 `main`、`child_session` 或 `local_user`。回退到主桌面后返回 `main`，不包含通道 ID。托管执行上下文之外调用会抛出 `RuntimeError`，包括插件加载和预下载检查。**不推荐按会话对业务流程做特判**，请仅在诊断或无法避免的环境适配中使用该查询。

## 接口对照

对照范围是脚本适配器的自动代理任务。上游 dev 取 `f7d244055`，R7 取合入该上游版本后的 `abb14e7b1`。增删列以上一版本为基准。

| 项目 | 上游 dev | R7 | R8 |
| --- | --- | --- | --- |
| 插件声明 | `PLUGIN`、`script_type_key`、`ScriptTypeDecl(script_type, user_type, expander_class)`，模式包含 `AUTO_PROXY` | 相同，宿主按模式和设备判断准入 | 可选静态声明 `unsupported_execution_sessions` |
| 必须实现 | L3 `build_worker`、L4 `main_logic`。非主桌面还需 `execution_session_check` 通过 | 仅上述两个普通入口 | 仅上述两个普通入口 |
| 普通可选钩子及声明 | L3、L4 各自的 `check`、`prepare`、`finish`，按需声明 `prefetch_check` | 相同 | 相同 |
| 额外可选入口 | `execution_session_prepare`、`execution_session_used_slots`，子执行器还会查找 `on_stop_requested` | `prepare_auto_proxy`、`shared_slots`，子执行器仍查找 `on_stop_requested` | 无 |
| 删除的专用机制 | 对照基线 | 删除三项 `execution_session_*` 声明、`execution_session_reason` 和检查上下文、原因及探测类型 | 删除 R7 两项声明、`used_slots` 属性和对应通信、隐式停止回调。停止向 L3 挂载账号和设备回调 |
| SDK 公共能力 | 已有配置、下载、设备、进程、日志、历史和通知等服务 | 新增上述两项声明，保留 `used_slots` | 新增只读查询 `current_execution_session()`。SDK 不再导出 `is_worker` 和 `ExecutionSessionSpec`。只读预览仍供预览工具使用 |
| 宿主内部接口 | 会话管理、握手、运行树、远端执行和配置桥 | 宿主准入、共用展开器工厂、任务运行时和传输层 | 沿用 R7。由运行上下文管理账号、成组账号及设备租约。对象引用、执行器身份、消息编解码、RPC 和退出确认均由宿主处理 |

## 调度与权限

1. 宿主根据托管默认值、队列覆盖或临时选择确定目标。主桌面在本进程运行。另两个目标由宿主取得会话租约、复核设备、启动执行器并装配服务。两条路径都通过 `build_expander` 构造相同类型的 L3。
2. 托管锁内复核预下载需求。插件只在 `prefetch_check` 返回下载请求，在 L3 或 L4 的 `prepare()` 消费资源。宿主不会在派发前执行插件安装逻辑。
3. 插件使用当前授权对象的配置 API。宿主负责限制可见范围、检查账号票据、提交配置和撤销租约。共享资源应按实际占用互斥或分配独立路径，不能从当前可见账号推断其他账号的占用。上游已有的配置方法标记 `host_operation` 没有扩展，示例和调度流程都不要求插件注册宿主操作。
4. 停止时宿主执行进程停止检查并取消任务。已进入的生命周期通过普通 `finish()` 收尾。旧声明不提供兼容转发，使用旧接口的插件需要随 SDK 更新。

## 可重复验证

在已准备的宿主开发环境运行下列命令。

```powershell
uv run --no-sync python -m pytest tests/core/test_execution_session.py -k "ordinary_adapter or rejects_session_callbacks or group_lock_rolls" -q
```

[调度测试](../../tests/core/test_execution_session.py)在隔离环境登记同一份示例，分别将托管默认位置设为 `main`、`child_session` 和 `local_user:a`，另测分身配置因本机模式变化回退到主桌面。每次都用同一个选择条件调用 `TaskManager.start()`，由宿主受理并构建运行树。测试检查目标与实际启动记录一致、账号结果写回、托管及账号完成、锁释放。主桌面不启动子进程，另两个目标各启动一个真实 Python 执行器并检查退出码。另有反向用例验证旧声明会被拒绝，持有整组账号租约也无法调用已移除的槽位查询。

测试用本地提供方代替 Windows 登录和桌面创建，验证范围到宿主派发、进程通信和插件执行为止。真实桌面隔离、账号登录、游戏窗口及发行插件包需单独验收。

[同一示例的测试子类](../../tests/support/ordinary_lifecycle.py)还会把实际调用顺序和带别名的字段值写回托管配置。三个目标使用相同的动态字典及账号输入，逐一断言 L3 检查、准备、构造 L4，L4 检查、准备、执行、收尾，最后 L3 收尾。每个入口恰好出现一次。
