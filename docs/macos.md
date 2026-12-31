# Apple Silicon 源码运行

在已准备好前端依赖的检出中执行以下命令。

```sh
cd frontend
node scripts/dev.cjs
```

开发前端使用 5173，后端默认使用 36164。关闭应用或在启动终端按 Ctrl+C 会一起退出。开发数据写入当前工作树。请勿将开发端口指向正式版的 36163。

- 主检出有实体 `.venv` 时沿用 Runtime。显式指定 `AUTO_MAS_RUNTIME_EXE` 或 `AUTO_MAS_BACKEND_REPO` 同样沿用原有入口。
- 链接工作树没有实体 `.venv` 时，启动器校验并复用主检出的 Python 3.12 解释器，也可用 `UV_PROJECT_ENVIRONMENT` 指定已准备好的环境目录。启动器不会同步共享环境。此路径使用开发后端直连，不用于验证发行包更新、安装器或回滚。
- macOS 系统通知使用系统的 osascript，是否显示取决于系统通知权限和专注模式。源码模式不注册登录项，不负责定时唤醒。自动托管期间阻止空闲睡眠。

通用脚本支持 Python、Shell、Zsh 及具备执行权限的程序。选择可执行脚本时保留其声明的解释器。应用退出不会按共享解释器路径批量终止其他程序。

本次仅验证源码工作树。T06/T07 仍不接受 darwin-arm64 目标，在线插件批次、Runtime 监督重启及打包分发不在支持范围内。

## 旧开发档案

Intel Mac 使用 `yarn backend` 和 `yarn dev:frontend`。Apple Silicon 使用 `dev.cjs` 前也要确认其选中的解释器具备旧档案所需的发行插件。旧 `plugins/pypi/site-packages` 已退出发现范围。关闭开发端，按[独立源码环境的旧插件迁移](./developer-backend.md#独立源码环境的旧插件迁移)先列出清单，再用兼容当前平台的 wheel 准备环境。

链接工作树若复用主检出的解释器，可在主检出运行脚本并用 `--data-root` 指向工作树。两个检出的 SDK 和依赖须兼容。若需隔离，先准备独立的 `UV_PROJECT_ENVIRONMENT`，迁移和启动时都指向它。复用安装版的 `AUTO_MAS_BACKEND_REPO` 入口请在专用测试包内正常准备插件。

## PlayCover 过渡示例

这两个适配器仅用于本地联调，不随宿主自动加载。正式分发前需迁至外置插件仓库。示例依赖 auto-mas-core 5.10.0b2.dev6，升级宿主 SDK 后需重新验证。关闭开发端，在仓库根目录确认 plugins 下没有同名目录，再一起复制共享库和适配器，重新启动开发端。

```sh
cp -R examples/macos-plugins/maa_{mac_common,cli_adapter,playcover_adapter} plugins/
```


在 PlayCover 对应游戏设置启用 MaaTools，核对端口。在插件中心手动启用所需插件，再创建托管和账号，先使用「仅校验配置」检查路径。插件不会代装游戏或运行器。

- [MaaCli](../examples/macos-plugins/maa_cli_adapter/README.md) 调用 maa-cli 运行明日方舟任务。
- [MaaPlayCover](../examples/macos-plugins/maa_playcover_adapter/README.md) 使用 M9A 或 MaaEnd 原生运行器。

### 上游兼容边界

- maa-cli 使用原生任务文件和命令行入口。当前依赖标准输出的 Summary 和 40 个短横线分隔符，输出变化可能导致无法确认结果。上游提供稳定的逐任务 JSON 或可靠退出码后移除此解析。
- MaaEnd 仅在隔离目录中调整 MXU 实例的启动预任务、控制器、设备地址和计划字段。上游字段或国服默认路径变化可能导致启动失败或选错实例，升级后需复核临时配置与任务回执。上游提供指定实例、设备和单次运行的公开入口后移除这些改写。
- 旧 PiCLI 的成功回执仅含 entry 和可选的 reason，只有这种格式允许省略完成原因。带任务编号的成功回执必须明确标记 completed。最低支持版本统一提供编号和终态后，移除旧格式兼容。
- M9A 的 PiCLI 依赖发行目录布局。独立工作目录用链接复用资源，锁和原子替换防止并发切换版本，取消时等待文件操作结束。升级后若资源不可读或回执缺失，先检查链接和日志格式。迁出时重新评估这些措施，上游支持独立配置与日志目录后移除挂载逻辑。
- 原生运行日志可能含账号信息，请勿直接上传。宿主备份没有针对示例工作目录的特殊排除规则。
