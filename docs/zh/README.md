<h1 align="center">AUTO-MAS</h1>
<p align="center">
  多脚本多配置统一管理与自动化软件<br><br>
  <img alt="软件图标" src="https://auto-mas.top/favicon.ico">
</p>

---

<p align="center">
  <a href="https://github.com/AUTO-MAS-Project/AUTO-MAS/stargazers"><img alt="GitHub Stars" src="https://img.shields.io/github/stars/AUTO-MAS-Project/AUTO-MAS?style=flat-square"></a>
  <a href="https://github.com/AUTO-MAS-Project/AUTO-MAS/network"><img alt="GitHub Forks" src="https://img.shields.io/github/forks/AUTO-MAS-Project/AUTO-MAS?style=flat-square"></a>
  <a href="https://github.com/AUTO-MAS-Project/AUTO-MAS/releases/latest"><img alt="GitHub Downloads" src="https://img.shields.io/github/downloads/AUTO-MAS-Project/AUTO-MAS/total?style=flat-square"></a>
  <a href="https://github.com/AUTO-MAS-Project/AUTO-MAS/issues"><img alt="GitHub Issues" src="https://img.shields.io/github/issues/AUTO-MAS-Project/AUTO-MAS?style=flat-square"></a>
  <a href="https://github.com/AUTO-MAS-Project/AUTO-MAS/graphs/contributors"><img alt="GitHub Contributors" src="https://img.shields.io/github/contributors/AUTO-MAS-Project/AUTO-MAS?style=flat-square"></a>
  <a href="https://github.com/AUTO-MAS-Project/AUTO-MAS/blob/main/LICENSE"><img alt="GitHub License" src="https://img.shields.io/github/license/AUTO-MAS-Project/AUTO-MAS?style=flat-square"></a>
  <a href="https://deepwiki.com/AUTO-MAS-Project/AUTO-MAS"><img alt="DeepWiki" src="https://deepwiki.com/badge.svg"></a>
  <a href="https://mirrorchyan.com/zh/projects?rid=AUTO-MAS&source=auto_mas-readme"><img alt="mirrorc" src="https://img.shields.io/badge/Mirror%E9%85%B1-%239af3f6?logo=countingworkspro&logoColor=4f46e5"></a>
</p>

<p align="center">
  简体中文 |
  <a href="../../README.md">English</a>
</p>

## 软件介绍

### 性质

本软件是自动化脚本类软件的管理工具，通过托管统一管理多个自动化脚本及其账号配置、设计自动化任务流、监看脚本日志，提高自动化代理效率与稳定性。

- **集中管理**：一站式管理多个托管及其账号配置，和凌乱的散装脚本窗口说再见！
- **无人值守**：监看脚本日志并自动处理报错，再也不用为代理任务卡死时自己不在电脑旁烦恼啦！
- **配置灵活**：通过调度队列组合多个托管，自由实现您能想到的所有调度需求！
- **代理记录**：记录所有代理记录与日志片段，定位问题更快更准更方便！

### 原理

本软件可以存储多个脚本的多个配置，并通过以下流程实现代理功能：

1. **配置：** 根据对应账号的配置信息，生成配置文件并将其导入对应脚本。
2. **监测：** 在脚本开始代理后，持续读取脚本日志以判断其运行状态。当软件认定脚本出现异常时，通过重启脚本使之仍能继续完成任务。
3. **循环：** 重复上述步骤，使脚本依次完成各个账号的自动代理任务。

## 重要声明

本开发团队承诺，不会主动修改游戏本体与相关配置文件。本项目使用AGPL开源，相关细则如下：

- **作者：** AUTO-MAS 项目作者为 AUTO-MAS Team，AUTO-MAS Team 的所有权利均授权给 [DLmaster (@DLmaster361)](https://github.com/DLmaster361)，仅该被授权人能代表 AUTO-MAS Team 行使全部权利。
- **使用：** AUTO-MAS 使用者可以按自己的意愿自由使用本软件。依据AGPL，对于由此可能产生的损失，AUTO-MAS Team 不负任何责任。
- **分发：** AUTO-MAS 允许任何人自由分发本软件，包括进行商业活动牟利。若为直接分发本软件，必须遵循 AGPL 向接收者提供本软件项目地址、完整的软件源码与 AGPL 协议原文（件）；若为修改软件后进行分发，必须遵循 AGPL 向接收者提供本软件项目地址、修改前的完整软件源码副本与 AGPL 协议原文（件），违反者可能会被追究法律责任。使用本项目进行商业活动的，必须自行建立客户社群，自行向客户提供售后服务，不得将客户引导到由 AUTO-MAS 项目组维护运营的官方社群。利用开源社群资源牟利的，将被列入黑名单并进行公示。
- **传播：** AUTO-MAS 原则上允许传播者自由传播本软件，但无论在何种传播过程中，不得删除原有版权声明，不得隐瞒 AUTO-MAS Team 的存在。由于软件性质，AUTO-MAS Team 不希望发现任何人在游戏官方媒体（包括官方媒体账号与官方社区等）或游戏相关内容（包括同好群、线下活动与游戏内容讨论等）下提及 AUTO-MAS 或相关自动化软件，希望各位理解。
- **衍生：** AUTO-MAS 允许任何人对软件本体或软件部分代码进行二次开发或利用。但依据AGPL，相关成果再次分发时也必须使用AGPL或兼容的协议开源。
- **图像与美术资源：** 本软件图像、图标、插画及其他美术资源**不适用**代码开源许可。完整权属清单、再分发义务、第三方合规模板与商业授权联系方式，见 [图像与美术资源许可协议](https://doc.auto-mas.top/disclosure/assets-license)。该协议构成发行物的不可分割组成部分，再分发或单独使用相关资源时不得剥离。

以上细则是本项目对AGPL的相关补充与强调。未提及的以 AGPL 为准；就图像与美术资源而言，以在线协议为准；其余条款发生冲突的以本细则为准。如有不清楚的部分，请发 Issues 询问。若发生纠纷，相关内容也没有在 Issues 上提及的，AUTO-MAS Team 拥有最终解释权。

## 使用方法

访问 AUTO-MAS 官方文档站以获取使用指南和更多项目相关信息

- [AUTO-MAS 官方文档站](https://doc.auto-mas.top)

## 参与贡献

如需参与项目开发或提交贡献，请先阅读快速起步与开发指南：

- [主仓快速起步（`CONTRIBUTING.md`）](../../CONTRIBUTING.md)
- [开发文档索引（`docs/README.md`）](../README.md)
- [开发与贡献指南](https://doc.auto-mas.top/developer/)

## 代码签名策略

免费代码签名由 [SignPath.io](https://signpath.io/) 提供，证书由 [SignPath Foundation](https://signpath.org/) 提供。

- 审批人: [DLmaster (@DLmaster361)](https://github.com/DLmaster361)

## 隐私政策

为更好地提供服务，AUTO-MAS 将自动收集以下信息：

- 软件版本号
- 运行时错误信息
- 性能追踪信息
- 使用统计包括各类脚本的运行次数与结果、运行的公开 MaaFramework 项目（仅限其 README 收录的项目，其余记为「其他」）和每日活跃计数，不含设备标识。若当天（UTC）尚无统计事件收到成功响应，桌面端会报告仍在运行，包括静置在托盘的情况。
- 启动硬件概况：只上传区间，含 CPU 与显卡型号档位、核心数、内存与显卡容量档位、工作盘类型与总线、已用空间比例和可用空间档位，以及 CPU、显卡占用和磁盘读写延迟区间。原始实测值、设备标识与本机绝对路径只留在本机。

AUTO-MAS 尊重并保护用户隐私。错误与性能信息在客户端完成脱敏后发送至 Sentry SaaS（美国区域）；功能使用统计发送至自建服务 telemetry.auto-mas.top，后端另通过 Sentry 计数脚本与任务运行、每日活跃和整包升级备份结果。不会发送用户身份、Cookie、请求头、请求体、URL 查询参数、局部变量或本机绝对路径。匿名遥测默认开启，可在「设置 -> 功能设置」中关闭；关闭后前后端均不再发送遥测数据。

---

# 关于

## 特别鸣谢

- [AoXuan (@ClozyA)](https://github.com/ClozyA)：捐赠 AUTO-MAS 下载站服务器数月。
- <a href="https://www.packyapi.ai/register?aff=zKkA"><img alt="PackyCode" src="https://www.packyapi.ai/logo-full.svg" height="28" align="absmiddle"></a>：赞助开发者 AI API 额度。PackyCode 是一家稳定、高效的 API 中转服务商，提供 Claude Code、Codex、Gemini 等多种中转服务，具备自动故障转移、智能路由和无限并发等功能。[免费注册 PackyCode](https://www.packyapi.ai/register?aff=zKkA)

## 贡献者

感谢以下贡献者对本项目做出的贡献

<a href="https://github.com/AUTO-MAS-Project/AUTO-MAS/graphs/contributors">

  <img src="https://contrib.rocks/image?repo=AUTO-MAS-Project/AUTO-MAS" />

</a>

![Repobeats 统计](https://repobeats.axiom.co/api/embed/faac2ed458f7eebe0b7f31432224514d50367152.svg "Repobeats analytics image")

## Star History

<a href="https://www.star-history.com/?repos=AUTO-MAS-Project%2FAUTO-MAS&type=date&legend=top-left">

 <picture>
   <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=AUTO-MAS-Project/AUTO-MAS&type=date&theme=dark&legend=top-left&sealed_token=tzZpfkoUQl3n13ptQrCOpskCv49TRKf6ChW1P2gpvDLfKXtjjy853wsRzl7qsI3J3ryH6456XHLUG15UveDTCcgKmop9fdLrxjOG4pFgeRdH5HR_SYbHSd24ZhBEfVKHPEMwtZkSOW7-i1CUKC8aWLxiW1I97KfvHgU4-PlMTZcqPw9CTBUfQhpB9iS0" />
   <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=AUTO-MAS-Project/AUTO-MAS&type=date&legend=top-left&sealed_token=tzZpfkoUQl3n13ptQrCOpskCv49TRKf6ChW1P2gpvDLfKXtjjy853wsRzl7qsI3J3ryH6456XHLUG15UveDTCcgKmop9fdLrxjOG4pFgeRdH5HR_SYbHSd24ZhBEfVKHPEMwtZkSOW7-i1CUKC8aWLxiW1I97KfvHgU4-PlMTZcqPw9CTBUfQhpB9iS0" />
   <img alt="Star History Chart" src="https://api.star-history.com/chart?repos=AUTO-MAS-Project/AUTO-MAS&type=date&legend=top-left&sealed_token=tzZpfkoUQl3n13ptQrCOpskCv49TRKf6ChW1P2gpvDLfKXtjjy853wsRzl7qsI3J3ryH6456XHLUG15UveDTCcgKmop9fdLrxjOG4pFgeRdH5HR_SYbHSd24ZhBEfVKHPEMwtZkSOW7-i1CUKC8aWLxiW1I97KfvHgU4-PlMTZcqPw9CTBUfQhpB9iS0" />
 </picture>

</a>

## 官方社区

欢迎加入 AUTO-MAS 项目组官方社群！

- QQ 交流群：[957750551](https://qm.qq.com/q/bd9fISNoME)
- QQ 开发者交流群：[1094208135](https://qm.qq.com/q/MJYbfjwScM)
- Telegram：[@AUTO_MAS_top](https://t.me/AUTO_MAS_top)
