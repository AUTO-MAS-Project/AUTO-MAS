# AUTO-MAS 本地多用户 RDP 首期接入计划书

2026-12-09 · 待评审

- AUTO-MAS 基线为 `AITNR/AUTO-MAS` 的 `dev`，提交 `9de89ce323334917b572b0f936b0580d1e338a1b`。
- Yomori 参考基线为 `3692b91e7c11bbd820f4e37271714eeea76f6f43`，原生依赖以该提交的 `winui3/native-deps/native-deps.lock.json` 为准。

## 1. 首期交付

在 Windows 版 **设置 → 功能设置** 增加「本地多用户」卡片。用户可检测 RDP 环境、显式执行 RDP 解锁、扫描本机 Windows 账户、添加通道用户，以及在 AUTO-MAS 内通过 **FreeRDP** 打开并操作通道桌面。连接默认使用从 Yomori 移植的自动硬解策略。与现有「桌面分身」保持运行互斥。

首期以两条本机账户通道同时连接、预览和手动操作为验收场景。通道级任务派发、Rust 代理、OCR、高级多画面编排、独立卸载和手动还原入口留到后续；解锁流程本身包含失败回滚和事务记录。

## 2. 功能与源码对应

| 首期功能 | Yomori 已有实现 | AUTO-MAS 落点 |
| --- | --- | --- |
| RDP 检测 | `RdpReadOnlyDetector.Detect()`、`RdpUnlockSnapshot` | 后台只读检测，卡片展示 Wrapper、TermService、RDP 监听、系统版本及 INI 覆盖结果 |
| RDP 解锁 | `RdpUnlockService.UnlockAsync()`、`RdpReleaseResolver`、`RdpToolDownloader`、`RdpSystemIntegrity`、`RdpTransactionStore` | 复用现有本机提权模式，显式确认后启动单次操作，回传步骤、失败原因和复检结果 |
| 扫描通道用户 | `LocalUserDirectory.Scan()`、`ChannelsPage.xaml.cs` 的 `ReloadLocalUsers()` | 「扫描本机账户」，用 Windows 账户 API 枚举及分类，返回可选账户和不可用原因 |
| 添加通道用户 | `ChannelsPage.xaml.cs` 的 `OnCreate()`、`CreateLocalUserFlowAsync()`，以及 `LocalUserAccountService`、`RdpChannel`、`RdpCredentialStore` | 「添加通道用户」，选择已有本地账户或显式新建账户，再保存通道与凭据 |
| FreeRDP 内嵌与硬解 | `Yomori.RdpNative`、`RdpNativeInterop`、`RdpEmbeddedClient`、`RdpD3DRenderer`、`RdpView.xaml.cs` | 直接移植 Yomori 原生 FreeRDP 和硬解管线。Electron 负责窗口、输入与状态，Windows 原生宿主负责 GPU 画面呈现 |

## 3. 设置页与用户流程

- 在 [`TabFunction.vue`](../frontend/src/views/setting/TabFunction.vue#L163) 的桌面分身区域增加「会话模式」和「本地多用户」卡片。「桌面分身」「本地多用户」二选一。旧配置缺少模式字段时按「桌面分身」解释，原分身账户、偏好和任务配置继续可用。
- 卡片提供「重新检测」「一键解锁」「扫描本机账户」「添加通道用户」。通道行显示账户、连接状态和「连接／断开」，连接后打开应用内预览。环境或凭据有问题时显示具体原因，保留重试入口。
- 扫描仅查询本机。按 SID 标识账户，展示启用状态、当前登录用户和远程桌面组成员情况，过滤系统内置、服务身份、已禁用和当前主控账户。已有通道按 SID 去重。区分扫描失败、没有可选账户和已有账户缺少远程登录权限。
- 添加已有账户时，选择扫描结果并录入连接凭据。显式新建时，校验用户名和密码后以管理员授权创建标准用户，按需授权加入「远程桌面用户」组。现有账户的组授权也单独确认。账户已创建但加组或保存失败时，展示实际结果，允许重新扫描并补选该账户。
- 会话模式和通道配置保存在 Runtime 数据根的 `config/local-rdp.json`，供 Electron 和 Python 一起判定。文件保存通道 ID、账户 SID 和名称。密码使用 AUTO-MAS 独立命名空间的 Windows 凭据管理器，由受限的本机 IPC 传递。

## 4. 检测、解锁与互斥

### RDP 检测与解锁

读取系统版本、组件、服务与监听状态，把「已安装」「当前版本支持」「可以连接」分别显示。检测和扫描可重复执行，无提权提示。点击解锁后展示预计影响，包括可能重启 TermService 和断开现有远程会话。用户确认后，通过现有 [`repair.py`](../app/utils/windows/desktop_session/repair.py) 所示的本机提权方式运行限定操作。

沿用 Yomori 的来源及完整性校验、注册表和文件快照、服务状态记录、复检与失败补偿。安装和回滚工具使用 Yomori 已记录 SHA-256 的 RDP Wrapper `v1.8.9.9` 附件。用 AUTO-MAS 独立目录保存事务；外部已有组件按检测结果复用或提示，避免重复安装。取消授权时保持原状态。部分修改后的失败须区分回滚成功与待恢复，并显示事务记录。服务操作前再次核对实际 Windows 会话。解锁完成后刷新四项检测状态，最终可用性以实际连接验证。

### 桌面分身与本地多用户互斥

| 当前状态 | 允许的行为 |
| --- | --- |
| 当前模式空闲 | 可切换。后端保存单值模式成功后再更新界面 |
| 正在连接、断开、解锁或修复，或仍有占用的受管会话 | 继续完成当前操作，接收断开请求和只读查询。状态确认空闲后才能切换 |
| 放弃切换、保存失败或运行状态未知 | 显示上次成功保存的模式。重新核对原生宿主和 Windows 会话，确认后恢复连接受理 |
| Wrapper 与分身所需原生 `termsrv.dll` 环境冲突 | 分身卡片解释冲突，连接和修复入口依据现有环境检查拦截。处理组件冲突后重新检测。模式切换只保存设置 |

在 Electron 主进程的 [`desktopSessionHandlers.ts`](../frontend/electron/ipc/desktopSessionHandlers.ts#L507) 和 Python 分身实际启动入口复核模式。现有分身任务触发同样服从互斥，明确指定分身的任务在分身不可用时返回原因。沿用原有主桌面调度。新增多用户连接和 Windows 写入使用同一跨进程互斥判定，避免两个实例交错通过。每个 RDP 通道单独记录连接状态，断开或退出时回收连接和渲染资源。窗口关闭后仍存在的 Windows 会话以重新探测结果为准。

## 5. FreeRDP 内嵌与硬解移植

### 直接复用原生代码

1. 从同一 Yomori 提交移植 `winui3/src/Yomori.RdpNative` 中的 `ycn_rdp.c/.h`、`ycn_avc444_gpu.cpp`、`avc444.hlsl` 和关联构建文件。同步 `native-deps` 的 vcpkg 锁、FreeRDP **3.32.0** overlay 与补丁、FFmpeg **9.0.2** 组件及 `WITH_FFMPEG_HWACCEL`、`WITH_GFX_H264` 等选项。保留 C ABI 版本和能力探测，防止 DLL 混装导致硬解能力不可用。
2. 复用 `RdpEmbeddedClient`、`RdpNativeInterop` 的调用次序和状态语义。Windows 原生宿主由 Electron 以普通权限启动，绑定受信任预览窗口的 HWND，调用原生连接、输入、画面和断开接口。窗口通信参考现有分身的 `getNativeWindowHandle()` 和窗口位置同步。适配 Windows 原生子窗口、DPI、尺寸、焦点与键鼠输入。
3. Yomori 的 AVC444 GPU presenter 已输出 DXGI composition swap chain。AUTO-MAS 使用 DirectComposition 将它挂到预览子窗口，复用 D3D11 直显代码和着色器。普通 BGRA 帧沿用 Yomori D3D11 上传思路作为显示路径。每通道独立持有解码器和渲染资源，释放顺序在断开、窗口关闭和设备重建时一致。

### 连接与硬解判定

- 首期只接受本机环回目标，沿用 Yomori 常规 RDP 本机环回语义。每通道绑定一个本地账户，连接时复核账户和实际 Windows 会话。认证失败、取消、超时与断开可重试。两条通道的画面、键鼠输入及断开应相互独立。
- 默认沿用 Yomori 的 GFX 自动硬解策略。根据实际协商的 H.264 编码和后端选择使用 DXVA2 或 D3D11VA。具备对应原生能力且协商到 AVC444／AVC444v2 时，尝试 Yomori 的 D3D11VA 全色度重建和 GPU 直显。硬解或直显不可用时，保持 FreeRDP 连接，按其兼容路径显示，记录实际回退原因。
- 诊断记录实际协商 codec、后端、硬解与软解成功帧数、`avc444_direct` 呈现和回退计数。以动态画面时的计数增量判定硬解和直显。若服务器只协商到非 AVC 编码，记录该环境的连接结果，另外在能协商 AVC 的机器上完成硬解验证。
- 云端构建把 `ycn_rdp.dll`、FreeRDP／WinPR、FFmpeg 和依赖 DLL 作为同一套 Windows x64 运行时装入 Electron 包，复用 `verify_runtime_dlls.cmake` 的依赖闭包和硬解构建检查。随包记录锁版本、源码提交、第三方许可及应提供的对应源码。验证已安装版本也可加载配套 DLL。

## 6. 实施顺序与验收

| 批次 | 实施 | 验收 |
| --- | --- | --- |
| 1 | 功能设置入口、模式互斥、RDP 检测、账户扫描与添加 | 旧配置仍能打开分身。扫描可识别已有、禁用及当前账户。新建和复用两种入口可把用户加入通道，取消和失败有正确回报 |
| 2 | 移植 FreeRDP 原生依赖、内嵌窗口及硬解呈现。先使用已就绪的 RDP 测试环境 | 实测两个账户同时连接和独立操作。覆盖键鼠、DPI、缩放、重连和窗口关闭。在支持硬解的环境观察成功帧计数，并验证不支持时的回退 |
| 3 | 移植解锁事务，与检测和互斥联动，产出候选包 | 在 Windows 测试 VM 验证已安装复用、全新解锁、UAC 取消、服务或复检失败、补偿恢复。实测解锁后从 AUTO-MAS 成功发起 FreeRDP 连接 |

- 互斥回归覆盖不同窗口并发点击、操作中切换、账号凭据失败、进程重启、分身自身的连接、修复及任务触发。尝试从 IPC 和后端入口直接发起被禁用模式的操作，确认一致拦截。
- 使用 AUTO-MAS GitHub Actions 完成 Python、前端、原生 Windows x64 验证和安装包构建。每次独立归档制品，记录提交、运行号、SHA-256、测试系统与 GPU/驱动。分别记录打包、双通道真机、硬解与直显结果。

2026-12-10 实施工作树位于 `feat/local-multi-user-rdp`。Windows 命令协议已验证只读检测、账户扫描及跨进程互斥。安装包构建、解锁事务、账户创建及双通道硬解的真机结果待验收。
