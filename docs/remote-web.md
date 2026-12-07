# AUTO-MAS 远程网页

远程网页使用主程序现有界面和后端。可在浏览器查看和编辑托管、账号、计划和调度队列，启动和停止任务、查看运行日志与历史。桌面和多个浏览器可同时在线。浏览器通过独立的只读 WebSocket 接收事件，操作仍由现有 HTTP API 执行。

这个入口面向一台机器的一位管理员。拥有访问密钥的人可以管理该实例及其脚本、账号和任务。

**本次交付的是源码模式**：需要从源码运行后端并单独执行 `build:remote` 生成网页资源，发行版安装包不包含远程网页，界面里也没有开关。发行版入口、跨重启恢复和网页端插件装卸等后续随插件环境与发行流程的重构再接入。

## 安全边界

**持有访问密钥等同于拥有运行 AUTO-MAS 的系统用户在本机的执行权限。** 网页可以修改脚本与模拟器路径、队列前后置脚本，并启动任务；AUTO-MAS 通常以管理员权限运行，因此请把访问密钥当作主机管理员密码保管，不要分享，泄露后立即更换并重启后端。

网关在此之上做了以下限制，减少密钥之外的攻击面：

- 只转发远程页面用到的接口分组。OCR 截图与点击、安装器更新、虚拟显示器、整包数据备份导出（包含明文凭据）、诊断包、通用下载等仅桌面使用的接口一律返回 404。
- 网页端插件环境只读：可以查看已装插件、市场目录与可用更新，启用、停用和重载插件；安装、升级、卸载以及安装后的重启交接会被拒绝，网页上也不显示这些按钮，需要在主机桌面上进行。这些操作要重启后端，网页端拿不到交接结果。
- 各插件自己的接口与面板资源（`/api/plugin/<插件 ID>/...`）照常转发，工具页里的插件面板可以正常读写。插件接口能做的事网页也能做，同样在「持有访问密钥即拥有主机执行权限」的范围内，只安装信任的插件。
- 转发给后端的请求不再显示为本机来源，只允许本机调用的接口会拒绝网页请求。
- 网页触发的 Webhook 测试与保存不能指向本机回环或链路本地地址（如 `127.0.0.1`、`localhost`、`169.254.169.254`），避免借后端访问桌面 API 或云主机元数据；局域网地址仍可使用。Webhook 请求不跟随重定向。这项检查只是减少误用：它在发送前解析一次域名，挡不住刻意的 DNS 重绑定；Koishi、邮件等通常连接本机服务的通知渠道也不做限制。
- 连续 5 次输错访问密钥后暂停登录 60 秒，并写入日志。
- 后端未由 AUTO-MAS 运行时托管（例如按下文从源码单独运行）时，网页端不能选择“重启软件”，否则后端退出后无人重新拉起。

## 从源码运行

先按 [AUTO-MAS 开发环境](https://doc.auto-mas.top/developer/getting-start/environment.html) 初始化 Python 与前端工具链。在仓库根目录运行：

```powershell
Push-Location frontend
yarn install --immutable
yarn build:remote
Pop-Location

$env:AUTO_MAS_REMOTE_WEB = '1'
$env:AUTO_MAS_REMOTE_ORIGIN = 'http://127.0.0.1:36165'
$env:AUTO_MAS_REMOTE_KEY = Read-Host '输入 32 至 128 位字母数字访问密钥' -MaskInput
try {
    uv run --locked python main.py
} finally {
    Remove-Item Env:AUTO_MAS_REMOTE_KEY -ErrorAction SilentlyContinue
}
```

打开 [本机远程网页](http://127.0.0.1:36165) 并输入访问密钥。使用密码管理器随机生成密钥。退出登录会撤销会话。

## 后端重启或断开时

远程网页的网关随后端进程一起运行，会话和「最近结束的运行」都只保存在内存里：

- **后端暂时连不上**（主机休眠、网络切换、后端正在重启）：网页提示「主机上的 AUTO-MAS 暂时连不上」并持续重连，不清除会话，也不跳转登录页。
- **会话失效**（会话到期，或后端重启后内存里的会话已清空）：网关对接口返回带 `X-AUTO-MAS-Remote-Session: expired` 的 401，网页回到登录页并说明原因。后端业务接口自己的 401（例如分享站未登录）不带这个头，不会被当成会话失效。
- 重新登录后网页整页重新加载，重新读取当前任务与历史。重启前已结束的运行不再出现在调度中心的补看列表里，到历史记录查看。

启动时可以用 `AUTO_MAS_REMOTE_ASSETS` 指向远程构建产物的绝对目录。监听端口可用 `AUTO_MAS_REMOTE_PORT` 指定，默认 `36165`。使用源码模式时，桌面前端可连接同一后端，避免第二个调度实例同时使用同一套数据目录。

## 跨网络访问

开发版从启用远程网页起，桌面 API 与远程网页都只监听本机。用 [Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve) 或自己管理的 HTTPS 反向代理发布远程网页端口。代理需要完整转发网页、同源 API、Cookie 和 WebSocket。将 `AUTO_MAS_REMOTE_ORIGIN` 设为最终浏览器地址的源，例如 `https://mas.example.net`，填域名和非默认端口即可，省略路径和尾斜杠。通过 HTTPS 入口登录时会话 Cookie 带 `Secure`。

远程网页复用支持后端 API 的业务页面。选择脚本目录或文件时输入主机上的完整路径，文本导出通过浏览器下载。桌宠、原生窗口、安装器更新、Runtime 修复和部分插件专用桌面操作依赖 Electron，需要在主机桌面进行。网页中的外观与语言偏好独立保存在当前浏览器。

## 验证

```powershell
uv run --locked --group dev python -m pytest tests/api/test_remote_web.py -q
Push-Location frontend
yarn typecheck
yarn build:remote
Pop-Location
```
