# 插件环境变更、启动与恢复

本设计覆盖生产桌面端的首次及已有安装启动、插件批量装卸、整包升级和同 SDK 热更。各路径按发行组合验收后启用。当前 Python 后端已有[联合预检](../../app/plugin/uv/precheck.py)、[候选接管](../../app/plugin/uv/environment.py)和[导入前检查](../../app/core/plugin/manager.py)，Electron 已有[后端监督与业务就绪检查](../../frontend/electron/services/backendService.ts)。下文规定跨进程交接和失败恢复的目标行为。源码开发继续使用现有热重载。实现进度、直接前置和分项验收见[父任务 #2435](https://github.com/AUTO-MAS-Project/AUTO-MAS/issues/2435)。

## 职责与操作记录

| 参与方 | 负责的决定与结果 |
| --- | --- |
| Electron 主进程 | 识别启动来源，接管或创建操作，安排预检、确认、停启与恢复。插件中心、升级页和无后端修复页（业务后端不可用时仍能打开）共用诊断解析，按操作编号展示最终结果。 |
| Python 后端 | 在线提供求解输入与插件条目，确认后停止接单并处理在途任务。在线备份前排空写入并刷盘，备份覆盖 `config`、`data`、`history`。新实例负责加载必需插件、迁移配置并通过现有信号上报业务就绪。 |
| Runtime | 运行 uv，保留逐源原始证据，校验并暂存候选与所需源码。确认旧实例退出、换入、启动或回退。启动接管时负责停稳后的备份。 |
| 发行源与安装程序 | 发行源提供目标版本的预置清单、跨版本补装字典、撤包状态及制品。整包安装程序复核进程退出和版本，安装后保留用户数据与交接记录。 |

从预检到恢复共用一个操作编号。操作记录包含：

- 操作类型、原升级起点、目标主程序版本或暂存源码提交，以及实际 SDK。
- 带摘要的原生 uv 锁、发行源、当前环境基线、候选及备份标识。
- 最后完成的阶段和接管所需的能力信息。

重启后的 Electron 主进程对照实际安装验证交接记录。目标、发行源、环境基线或字节摘要变化时须重新核验。求解基线变化时重新求解，并在换入前重新预览和确认。有效记录里已经确认且仍与求解基线一致的方案可以直接接管。旧记录或未知能力应给出可诊断的结果。中断重试从已核实的阶段继续，保留原升级区间。记录格式与能力协商见[交接接口 #2436](https://github.com/AUTO-MAS-Project/AUTO-MAS/issues/2436)。

**求解输入。** 在线由业务后端提供，启动修复时用本地只读入口构造等价输入，不加载业务插件。两者都取目标发行版本或实际暂存提交的 SDK、Python、平台和宿主依赖约束，纳入已安装的发行插件（含停用项及已装版本下限）、适用的预置与补装要求、已确认撤回的版本，以及用户明确同意的卸载项。整批联合求解。每个发行源独立暂存，按获选源的锁与 wheel 摘要准备候选，复核安装内容及目标源码。

**诊断。** 查询未完成时展示网络、镜像或元数据失败的阶段，允许重试或退出。只有证据表明完整要求无解时才报告依赖冲突，列出缺少配套包的插件、依赖者及可能受影响的数据。用户改选卸载项后重新求解，保留 SDK、补装和撤包约束。查询失败不能清除已确认的撤包结论。

## 在线插件批次

一次提交包含全部安装、升级和卸载项。预览期间当前环境继续服务。只有用户看过包变更、数据影响和在途任务并确认，后端才停止接单。候选准备与任务收尾并行，同一时间只允许一批正式应用。

```mermaid
sequenceDiagram
    actor U as 用户
    participant UI as 插件中心
    participant E as Electron 主进程
    participant B as Python 后端
    participant R as Runtime
    U->>UI: 选择安装、升级或卸载项
    UI->>E: 提交整批要求
    E->>B: 获取输入、插件条目与操作编号
    B-->>E: 返回目标和完整要求
    E->>R: 联合求解
    R-->>E: 原生锁或逐源证据
    break 无解或查询未完成
        E-->>UI: 显示冲突或查询失败，保留当前环境
    end
    E-->>UI: 展示包、数据及在途任务
    U->>UI: 确认本批，选择等待或停止
    UI->>E: 提交确认与在途任务处理选择
    E->>B: 立即停止接单
    par 按选择处理任务
        B-->>E: 在途任务已收尾
    and 准备候选
        E->>R: 按锁暂存并校验
        R-->>E: 候选校验结果
    end
    break 换入前取消或候选准备失败
        E->>B: 恢复接单
        E-->>UI: 返回当前环境
    end
    E->>B: 排空写入并刷盘，备份 config、data、history
    B-->>E: 返回同批备份结果
    break 刷盘或备份失败
        alt 旧后端仍可安全提供服务
            E->>B: 恢复接单
            E-->>UI: 报告失败，继续使用当前环境
        else 无法确认旧后端可以安全接单
            E-->>U: 保持停止接单，打开无后端修复页
        end
    end
    E->>R: 关停旧后端并确认退出
    R->>B: 请求关停并等待完成刷盘
    R-->>E: 返回退出结果
    break 退出未确认
        E-->>U: 显示失败阶段，打开无后端修复页
    end
    R->>R: 核对候选及备份是否覆盖最后一次写入
    opt 备份失效或无法核实
        R->>R: 停稳后重新备份并校验
    end
    break 候选或备份核验失败
        E-->>U: 显示失败阶段，打开无后端修复页
    end
    E->>R: 正式换入
    R->>B: 启动新环境
    alt 必需插件、配置和业务均就绪
        B-->>E: 业务就绪
        E->>R: 结算操作并清理保留的旧环境
        E-->>UI: 完成本批
    else 启动失败
        E->>R: 停止失败实例并确认退出
        R->>R: 核验原环境未命中撤包，换回旧环境并停稳还原同批备份
        R-->>E: 返回环境和数据恢复结果
        opt 恢复成功且根据还原后的注册表复查撤包通过
            E->>R: 启动旧环境
            R->>B: 使用已还原的数据启动旧后端
            B-->>E: 返回业务就绪结果
        end
        E-->>U: 显示恢复结果，恢复失败则进入无后端修复页
    end
```

旧后端排空写入并刷盘后完成三个目录同一时点的备份。若此时失败，且旧后端仍可安全提供服务，则恢复接单。否则保持停止接单，进入无后端修复页。Runtime 确认旧进程退出后，只有备份覆盖最后一次写入才能复用。退出期间又有写入，或无法证明备份有效时，在停稳状态重新备份。退出、备份或候选任一项无法核实，都要在换入前停下。受控重启要记录退出原因，避免重复运行开机队列，并按现行调度规则处理积压的定时触发。

## 启动接管与更新

首次启动按目标版本取完整预置清单。已有安装先比较当前版本和上次成功初始化版本，低于后者时显示两者并阻断启动。整包交接须匹配实际安装的目标版本，热更交接须匹配宿主版本和实际暂存提交。直接运行安装程序且无有效记录时，下次 Electron 从上次成功版本到当前安装版本补齐各版本节点。每次启动预检都检查撤包状态。所需元数据缺失或撤包查询未完成时，进入无后端修复页。

```mermaid
sequenceDiagram
    actor U as 用户
    participant E as 本次 Electron
    participant B as Python 后端
    participant R as Runtime
    participant I as 安装程序
    participant N as 下次 Electron
    participant D as 发行源
    alt 整包升级
        E->>D: 查询更高目标版本和跨版本补装元数据
        D-->>E: 返回发行信息与适用清单
        break 查询失败或无可用的更高版本
            E-->>U: 显示结果，继续当前运行
        end
        E->>B: 读取已装项，合并目标版本的 SDK 和跨版本补装要求
        E->>R: 联合预检高于当前版本的目标
        R-->>E: 返回锁或失败证据
        break 预检失败
            E-->>U: 显示原因，继续当前运行
        end
        E-->>U: 展示最终变更、数据影响与在途任务
        break 用户拒绝
            U-->>E: 拒绝升级方案
            E-->>U: 继续当前运行
        end
        U->>E: 确认方案，选择等待或停止任务
        E->>B: 立即停止接单，按选择收尾
        par 下载并核验安装包
            E->>D: 下载目标安装包
            D-->>E: 返回安装包，Electron 校验
        and 准备候选
            E->>R: 按锁暂存并校验候选
            R-->>E: 返回候选校验结果
        end
        break 安装包或候选准备失败，或用户取消
            E->>B: 恢复接单
            E-->>U: 保留当前环境
        end
        E->>E: 准备成功后保存原起点、目标和操作编号
        B-->>E: 在途任务已处理
        E->>R: 请求关停旧后端
        R->>B: 关停并等待完成刷盘
        R-->>E: 返回退出结果
        break 退出未确认
            E-->>U: 显示失败阶段，打开无后端修复页
        end
        E->>I: 交接安装包及操作编号，本次 Electron 退出
        I->>I: 复核旧进程已退出且目标仍高于已装版本
        break 安装条件不满足
            I-->>U: 报告原因，保留用户数据与交接记录
        end
        I->>I: 安装新版，保留用户数据与交接记录
        I->>N: 安装成功后启动新版
    else 同 SDK 热更
        E->>R: 暂存目标后端源码，读取实际提交和 SDK
        break SDK 变化
            E-->>U: 提示使用整包升级，继续当前运行
        end
        E->>B: 取得已装插件及依赖要求
        E->>R: 为实际提交求解，按锁准备配套候选
        break 求解或准备失败
            E-->>U: 报告失败阶段，当前业务继续
        end
        E->>E: 校验成功后保存目标提交和交接记录，当前业务继续
        U->>E: 稍后退出或重启
        E->>R: 请求正常关停旧后端
        R->>B: 关停并等待完成刷盘
        R-->>E: 返回退出结果
        break 退出未确认
            E-->>U: 显示失败阶段，打开无后端修复页
        end
    end
    Note over N,R: 以下也适用于普通启动、首次启动和直接安装后的接管
    N->>N: 核对当前版本、上次成功初始化版本及交接记录
    break 当前版本低于上次成功初始化版本
        N-->>U: 显示两个版本和无后端修复页入口，终止本轮启动
    end
    N->>D: 查询适用的预置清单、补装元数据和撤包状态
    D-->>N: 返回元数据与撤包状态
    break 元数据或撤包查询未完成
        N-->>U: 在无后端修复页显示原因，可重试或退出
    end
    alt 环境和源码已满足全部要求
        N->>R: 复用已核验的环境
    else 需要换入
        N->>R: 按本轮完整输入重解，再复核同锁的交接候选
        break 查询未完成或依赖无解
            N-->>U: 重试、明确选择卸载项后重算，或退出
        end
        opt 完整方案尚未确认或锁、基线、数据影响等发生变化
            N-->>U: 预览最终变更和数据影响
            U->>N: 确认最新方案
            break 用户取消
                N-->>U: 保留原环境和修复记录，清理未应用候选
            end
        end
        N->>R: 准备或复核候选及所需源码
        break 候选或源码准备失败
            N-->>U: 保留原环境，可重试或退出
        end
        R->>R: 确认旧后端已退出，备份已有环境及 config、data、history
        break 退出或备份核验失败
            N-->>U: 打开无后端修复页，显示失败阶段
        end
        N->>R: 正式换入候选，热更同时换入暂存源码
        R-->>N: 返回换入结果
        break 换入失败
            N->>R: 按操作类型恢复
            N-->>U: 显示恢复结果或打开无后端修复页
        end
    end
    R->>B: 用已就绪的环境和源码启动
    B->>B: 加载必需插件、迁移配置并启动业务
    alt 业务就绪
        B-->>N: 业务就绪
        N->>N: 记录成功初始化版本并结算操作
        N->>R: 清理保留的旧环境与源码
        R-->>N: 返回清理结果，未完成则保留完成记录待重试
        N-->>U: 进入应用
    else 启动失败
        B-->>N: 上报失败阶段
        N->>R: 停止失败实例，按操作类型恢复
        R-->>N: 返回恢复结果
        N-->>U: 显示恢复结果或打开无后端修复页
    end
```

整包升级与热更都在本次运行内预检并准备。整包下载或候选准备失败、用户中途取消时，恢复接单，当前应用继续运行。热更以**实际暂存提交**为准。SDK 变化应提示整包升级。准备失败保留当前运行，只有校验通过才宣布可在下次启动生效。普通退出只需完成业务收尾和刷盘，由 Runtime 确认退出，已有热更记录留待下次启动。

## 恢复与业务就绪

必需插件通过导入前检查并完成加载、配置兼容升级和业务启动后，Python 才报告业务就绪。Electron 收到该信号再提交成功初始化版本、结算同一操作并通知 Runtime 清理旧环境和源码。监听端口、服务进程存活、准备完成都只是中间状态。

缺包旧档须保留原 UID、账号、计划与队列引用，以便重新启用后恢复。

### 业务就绪的失败阶段

插件预检、合规检查和插件版本不兼容不得阻断宿主启动或重载，规则见 [插件预检不阻断宿主](host-maintenance.md#插件预检不阻断宿主)。下列缺包结算是当前实现，不是这条规则的目标写法。

必需插件包括 `auto_mas_core`、存量托管与计划表引用类型对应的专项插件（按本版本发行清单的 `minVersion` 带版本下限）、以及 `games.yaml` 中的游戏和 `plugin_tools.yaml` 中的工具所需的插件。工具配置类型按注册表的 `info.config_types.tool` 匹配。正常停用或卸载后，只有注册表登记、没有对应工具配置的插件不计入必需插件。游戏配置类名优先匹配注册表的 `info.config_types.game`，旧档缺少相应登记时才查历史映射。插件停用后仍检查已有引用。旧档迁移只自动补装已知的官方包，不根据注册表下载第三方包。按托管路径推断的 HSR 引擎不接手托管类型，不算必需插件，受管启动缺了只记警告。core 与配置引用的插件须已安装、版本满足、加载并启用；存量配置要的专项低于迁移期版本下限时同样列入缺包清单（`version_mismatch`），不在导入前笼统失败。配置要求的插件如果是发现时自动登记进注册表、还没接手成功的（注册表记录带 `auto_registered`，例如注册表缺了这一条的旧档补包后重启，或上次补到低于下限的旧包失败、换合规包后再启动），没有用户的停用意图，核对前按旧档接手的方式加载并启用；这个标记随注册表持久保存，启用成功或用户在插件中心停用后清除，用户停用过的仍报 `disabled`。旧版本读到这个键时按未知字段忽略。

Python 启动期不读 `solver-input.json`，不按在线批次的求解输入判断业务能否就绪。本批新装、尚未写进配置的插件导入失败时不拦就绪，由插件中心显示 `fault_load`。换入后安装环境的启动端核验（是否需要、由谁核验、交接什么结果）作为后续问题交给 T15（#2450）评估，核验方和交接结果先定清楚再落代码。任一必需插件不满足时，缺包的旧档整体启动失败，不保留占位继续启动，交修复页处理。Python 在配置激活前中止启动：从 v2.2、v2.3、v2.4 启动时配置文件与数据版本保持不变；从 v1.x 启动时聚合 JSON 可能已改写，原件留在 `legacy-json` 备份，数据版本不推进，下次从检查点继续。存量配置读不了时跳过配置来源的核对，损坏在配置激活时按 `config_migration` 暴露。

只有本版本发行清单登记了托管类型的专项和官方映射里的游戏类型会按缺插件报告。第三方插件提供的托管或游戏类型缺插件时，仍在配置激活处失败，归 `config_migration`，没有缺包清单。受管启动（`AUTO_MAS_OPERATION_ID` 或受管 venv）只核对，不在业务进程内安装或补装插件。首次启动的预置插件由 Runtime 批次装进受管 venv，Python 只负责加载并启用已装好的预置插件，缺的按警告跳过。旧档由插件接手时，已装好的必需专项在加载或启用这一步失败，同样按 `load_failed` / `not_enabled` 进缺包清单；普通启动在进程内补装失败（装包出错、装好后要重启才能生效或装后仍未登记）时按 `not_installed` / `version_mismatch` 并入同一份清单，`errorType` 为原异常类型名，不丢掉已核对出的其他插件；新版本已装好、要重启才生效时，摘要末尾保留「新版本已准备好，重启后生效」。

后台初始化失败时，健康响应在 `businessStatus = failed` 和原有 `backgroundError` 之外给出 `businessFailure`，静态能力清单与健康响应的 `capabilities` 声明 `businessReadinessStages: 1`：

| `stage` | 覆盖范围 | `code` |
| --- | --- | --- |
| `plugin_load` | 插件环境准备、发现、加载与启用，旧档升级补装，必需插件核对（插件准备里的触发器与下载中心初始化除外） | `BUSINESS_PLUGIN_LOAD_FAILED`；缺必需插件时为 `BUSINESS_REQUIRED_PLUGIN_MISSING` |
| `config_migration` | 数据版本检查、配置迁移、激活与落盘，以及专项迁移结算 | `BUSINESS_MIGRATION_FAILED` |
| `business_start` | 触发器与下载中心初始化，配置就绪后的系统设置（开机自启、防休眠等）、历史库、录像清理、主业务定时器等后续步骤 | `BUSINESS_START_FAILED` |

`missingPackages` 的键与 T01 `failureEvidence.missingPackages[]` 对齐，每项含 `packageName`、`pluginId`、`installedVersion`、`reason`（`not_installed`、`version_mismatch`、`load_failed`、`not_enabled`、`disabled`）与 `errorType`（加载或启用失败时的异常类型名，如 `ImportError`；不含异常正文，原文只写入日志）。同一插件被多处要求时只列一项（保留先核对出的那项），最多 16 项。各字段均有长度上限，整个 `businessFailure` 不超过 16 KiB，`backgroundError` 与 `message` 同样截断到 300 字，健康响应整体低于 Runtime 的 64 KiB 上限。Electron 把 `businessFailure` 写入 `active.json` 的 `failureEvidence`（`failedStage = verifying_boot`）归 T15（#2450）。

```json
{
  "businessStatus": "failed",
  "backgroundError": "缺少必需插件：maa_adapter",
  "businessFailure": {
    "stage": "plugin_load",
    "code": "BUSINESS_REQUIRED_PLUGIN_MISSING",
    "message": "缺少必需插件：maa_adapter",
    "missingPackages": [
      {
        "packageName": "auto-mas-maa-adapter",
        "pluginId": "maa_adapter",
        "installedVersion": null,
        "reason": "not_installed",
        "errorType": null
      }
    ]
  }
}
```

缺包旧档、迁移后撤包、加载失败的复现见 [T11](../testing/t11/README.md)。

| 失败场景 | 恢复边界 |
| --- | --- |
| 退出、备份或目录换入中断 | 核对操作阶段、目录实际归属和同批备份。停住业务，从可确认的步骤重试或按下列策略恢复。 |
| 普通插件批次 | Runtime 停止失败实例并确认退出。确认原环境未命中已知撤包后，成套换回旧插件环境与换入前同一时点的 `config/`、`data/`、`history/` 备份。Electron 收到 `dataRestored=true` 后按还原后的注册表复查撤包，通过后才启动旧后端并重新验证业务就绪。恢复失败或无法确认旧版本可用时进入无后端修复页。 |
| 热更 | 停止失败实例，恢复旧源码、匹配的插件环境及同批数据。复查撤包，记录并跳过失败提交，恢复成功也提示回退原因。 |
| 整包升级 | 停止失败实例，保留新版主程序和 SDK。停稳比对三个目录，含插件加载阶段在内的任何写入导致内容变化时还原换入前备份，在无后端修复页为新版 SDK 重解或由用户选择卸载。 |
| 涉及已撤回插件 | 优先于热更和普通回退。禁止换回已撤回版本，保留现役，仅在三目录内容变化时还原同批数据。部分换入后新旧版本都已撤回时隔离两边，不启动后端，允许重新求解。没有替代包时阻断启动，允许明确卸载或等待新版本。 |
| 全新安装、未变更包的常规启动，或恢复后仍失败 | 保留失败阶段与诊断，进入无后端修复页，按实际情况提供重试、从有效备份恢复或导出日志。放弃准备或退出修复流程时清理未应用的候选并保留修复记录。 |

## 操作备份与接管接口

Python 在静态能力清单与健康响应的 `capabilities` 中声明 `operationOnlineBackup: 1`。Electron 使用桌面控制令牌调用 `POST /api/core/change-drain/backup`，传入同一实例的 `instanceId`、`operationId` 和 `ownerId = operation:<operationId>`。成功响应包含 `backup` 与 `sourceDigest`。仅在失败响应明确给出 `detail.canSafelyResume = true` 且后端确认解除封口后，Electron 才恢复当前环境。

Runtime 通过 `operation.handoff.v1` 声明以下子命令。`baseline-digest` 只读输出当前受管环境摘要；其余子命令共享 `--app-root`、`--data-root` 和 `--operation-id`，读取 Electron 保存的检查点，通过协议 v1 的单个 `result.details` 返回本次结果。

| `operation` 子命令 | 编排消费的结果 |
| --- | --- |
| `baseline-digest` | 只读核验受管解释器与已安装发行版元数据，返回 `environmentDigest` |
| `verify-takeover` | 确认旧进程退出。处于 `swapping` 时核对备份、撤包及目录，返回 `venvState`、`sourceState` 和 `nextStep`（`replan` 或 `resume_swap`） |
| `backup-quiescent` | 返回复用、停稳重备、新建或首次安装豁免后的同批 `backup` |
| `swap` | 返回 `nextStage = verifying_boot` 与保留目录。结果丢失时使用同一操作号重入 |
| `recover` | 返回 `recoveryResult`。普通批次与热更换回旧环境时必须返回 `dataRestored=true`。热更另返回 `skippedCommit` |
| `discard-candidate` | 仅清除尚未换入的本次候选，包括 venv、repo、tools |
| `latest-backup` | 查询最近校验有效的历史操作备份，无可用备份则省略 `backup` |
| `restore-backup` | 重新核验用户确认的编号、摘要和归档，停稳恢复并返回 `dataRestored` |
| `settle` | 返回 `cleanupPending`。占用解除后重新执行即可完成清理 |

Python 在线使用 SQLite Backup API 将数据库快照写入 ZIP。为与停稳态逐字节比对，分别在快照前后遍历三目录并读取物理文件（包括 SQLite 侧文件）。两次清单相同时，按 UTF-8 相对路径升序拼接目录行 `path/\n` 和文件行 `path\0hex\n`，其中 `hex` 为文件内容 SHA-256 的小写十六进制。三根和空目录均有目录行。整个清单的 `sha256:<hex>` 写入 ZIP 注释，由归档摘要一并保护。清单发生变化时注释为空，强制停稳重备。停稳重备保留原在线批次的 `completedAt`，并用 `verifiedAtStop = rebacked_up` 标明结果。

`candidate.candidateDigest` 沿用 T07 候选准备和验证计算的摘要。Runtime 换入与接管时复用同一套验证，旧环境身份用 `operation baseline-digest` 只读取得 `baseline.environmentDigest`。它核对受管解释器与已安装发行版的 METADATA 和 RECORD，生成的 Python 字节码不影响摘要。热更还需匹配源码提交与受跟踪文件。候选 venv 根中的 `auto-mas-managed-plugins.marker` 随环境原子换入或回退，Python 以此区分 T07 插件环境与旧 M5 venv。普通批次与热更由 Runtime 在 Python 重启前还原。后端只读取同编号的操作阶段和环境标记，按原环境选择插件发现范围。受管启动用 `AUTO_MAS_DATA_ROOT` 将 Python 的工作目录设置为用户数据根。

## 发行验收

- 主程序更新目标按 SemVer 比较。插件和 `auto-mas-core` 的版本排序及依赖匹配遵循 PEP 440。
- 快速迭代期，为每个受支持的 SDK 开发修订或发行版本单独验证配套 wheel。`Requires-Dist` 精确锁定实际验证的 SDK。
- 一般开发沿用当前 SDK。导出、宿主服务、生命周期、配置语义或专项归属变化时，合入 `dev` 前验证宿主行为。合入后由 [SDK 版本工作流](sdk-version-ci.md) 分配 `.devM`，插件维护者按实际 SDK 版本发布配套预发布包，再验证发行源可下载、已装版本可升级。切换到发行 SDK 时复验预置、迁移所需插件和旧档。
- 旧 SDK 仍在维护时，为新锁定目标提升插件主版本，旧线在原主版本内修复。撤包前为受影响且仍受支持的每条版本线验证可升级的替代包。
- 静态 SDK 版本声明、协议号退场和全市场准入各有独立的落地范围。

[版本演进规则](https://doc.auto-mas.top/developer/getting-start/develop#版本演进规则) · [快速迭代期规则](https://doc.auto-mas.top/developer/getting-start/develop#快速迭代期的单独规则)

用同一组可追溯的发行件在 Windows 隔离数据目录联调四条路径。逐例记录暖启动耗时、最后完成的阶段、三个目录的恢复结果和恢复后的业务就绪。wheel 来源、旧档样本及跨平台检查见[发行件与旧档验收](testing-and-release.md#25-发行件与旧档验收)。发布时列明已通过联调的宿主、插件及平台组合，覆盖对应用户路径后再移除旧入口。[实包联调 #2452](https://github.com/AUTO-MAS-Project/AUTO-MAS/issues/2452) · [分批启用 #2453](https://github.com/AUTO-MAS-Project/AUTO-MAS/issues/2453)


T08 提供在线备份、停稳备份、换入、恢复和清理的执行入口。调用方在备份与换入之间更新操作记录。启动分流由 T10 接入，插件批次和任务排空编排由 T15 接入。
