# RDP 解锁与恢复测试

## 自动化覆盖

- 独立组件包 `manifest.json`、组件摘要、PE x64 与系统 DLL 依赖校验，以及开发端标记（`AUTO_MAS_LOCAL_RDP_DEV=1` / `.local-rdp-dev` / `local-rdp/.dev`）防远端覆盖保护。
- 事务记录损坏、多个未完成事务、最终回读失败、步骤失败隔离、缺失本地 `rdp-wrapper` 目录时的卸载/恢复，以及重启续跑。
- 解锁 API 与恢复 API 的宿主互斥，取消请求后实际 Windows 操作仍完成收尾。
- Electron IPC 只接受主窗口发送方，`unlock` 与 `recover` 均带长超时。
- 本地多用户模式与桌面分身互斥，解锁期间禁止切换模式、连接预览或启动桌面分身。

## 云端验证

所有原生与打包验证均在 GitHub Actions 完成，不执行本地编译。主程序安装包与验证包不再随包携带本地 RDP 组件；由独立的 `build-local-rdp.yml` 工作流按 `res/local-rdp-version.txt` 合并打包并发布至 data 站（`auto-mas/Resource/local-rdp`），压缩包内包含：

- `manifest.json`（组件包版本与全量文件 SHA-256 清单）。
- `local-rdp/auto-mas-local-rdp.exe` 及 FreeRDP 运行时。
- `rdp-wrapper/rdpwrap.dll`。
- `rdp-wrapper/rdpwrap.ini`。
- `rdp-wrapper/LICENSE.txt`。
- `rdp-wrapper/manifest.json`。

用户切换至「本地多用户」后按需下载并校验落地到 `resources/local-rdp/` 与 `resources/rdp-wrapper/`（开发态为 `frontend/build-native/`）。如需避免开发版被远端覆盖，可设置环境变量 `AUTO_MAS_LOCAL_RDP_DEV=1`，或在组件目录放置 `.local-rdp-dev` / `local-rdp/.dev` 标记文件。

## 实机复核

1. 以管理员身份启动验证包，进入“设置 → 功能 → 执行会话”，切换至「本地多用户」。
2. 若“RDP 组件”显示未下载或需要更新，先点击“下载组件”或“更新组件”，等待校验并安装完成。
3. 确认当前为本地多用户模式，且没有活动 RDP 会话和待恢复事务。
4. 点击“启用 RDP”，确认后检查 `ServiceDll` 指向 `Program Files\AUTO-MAS RDP Wrapper\<事务编号>\rdpwrap.dll`。
5. 确认 TermService 运行、RDP-Tcp 监听、当前服务进程加载该 DLL，并连接一个通道用户。
6. 注入服务停止或启动失败，确认事务进入 `recovery_required`，重开后能继续恢复，恢复后 `ServiceDll` 回到系统 `termsrv.dll`。
