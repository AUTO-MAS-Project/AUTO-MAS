# 本地多用户会话接入

在本目录实现 ExecutionSessionProvider，kind 为 local_user。向 sessions.register 注册一次。
list_targets 返回已绑定通道的稳定引用 local_user:<channel_id> 和显示标签。
conflicts_with 声明与 child_session 互斥，is_active 只读缓存状态，环境探测在线程池运行。

ensure_ready 接收共享拉起取消信号。Manager 为每个调用者单独计时，最后一名等待者离开时才设置该信号。
取消或失败时 Provider 在返回前释放本次创建的资源。就绪结果包含目标、用户 SID、Session ID 和登录代次。
spawn_worker 再次核验身份和登录代次，拒绝在已重新登录的会话内执行旧任务。
管道仅授权宿主和目标用户，核验双方进程身份。源码、解释器和预下载只读，仅当前托管数据目录可写。
WorkerHandle 提供等待和终止能力。断连时回收本地进程树，关闭会话须等待租约排空。

## 生命周期

- Manager 按首次申请区分 task_created 和 manual_opened。Provider 接管已有登录时返回 ReadySession(adopted=True)，其来源优先记为 adopted。
- 任务持有 task_holders，手动连接过程持有 manual_pins。预览挂接成功后保持 preview_attached，脱离后解除。关闭预览只解除附着。
- MAS 接管空闲会话时，若 1 分钟内仍无任务则注销；新受理的任务取消计时。MAS 的最后一个任务收尾且没有后续任务时直接注销，不再等待 1 分钟。只读预览不保活，手动控制不自动注销。
- Provider 的 `request_close(session, mode="logoff", force=False)`（Manager 侧为 `request_close(target, mode="logoff", force=False)`）分开表示关闭方式和风险确认。安全注销遇到未托管进程时返回 CloseResult(False, "close_blocked", unmanaged_processes)，只包含程序名。无法核实时返回 close_unverified。明确确认注销可作用于接管会话。
- 退出和变更排空先封口并停止相关任务，等待租约排空。按当前控制模式收尾：手动控制只断开，MAS 控制注销。回收预览和执行器后才报告关闭成功。
- 等待执行器可取消且可重入。进程树应在执行器握手前纳入宿主管理，宿主异常退出时同步回收。

## 预览最小化与恢复

- 最小化及缩到托盘只发送 `/detach`。原生宿主执行 `D`，解除父子关系后答复 `detached`。Electron 收到与挂载请求匹配的 `detachedRequestId` 后才能复用或销毁载体。超时保留载体，沿用原请求号重试脱离。
- 恢复调用 `/attach`，生成新 requestId，并将已确认脱离的旧请求号作为 resumeFrom。只接受原连接最近一次脱离，旧窗口不得重开会话或挂入同通道的新登录。仅查看已连接通道时传 existingOnly。两种路径均不重置空闲计时。原生宿主用 `A<hwnd>,<pid>\n` 重新挂载。
- 后台继续处理控制管道、RDP 网络、解码、自动帧确认及诊断。暂停本地窗口呈现与输入，恢复有效客户区后刷新最新帧。此约束依赖当前桥接的 use_gfx=1，变更解码或帧确认模式时须重新验收。
