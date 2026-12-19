#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team

#   This file is part of AUTO-MAS.

#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of
#   the License, or (at your option) any later version.

#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty of
#   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
#   Affero General Public License for more details.

#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.


import ctypes
import errno
import hashlib
import html
import inspect
import json
import os
import re
import subprocess
import sysconfig
import threading
import time
import uuid
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Callable, Iterator, Literal, TextIO

import maa as maa_package
import numpy as np
from maa.agent_client import AgentClient
from maa.buffer import ImageBuffer
from maa.controller import (
    AdbController,
    Controller,
    ControllerEventSink,
    MaaAdbInputMethodEnum,
    MaaAdbScreencapMethodEnum,
    MaaWin32InputMethodEnum,
    MaaWin32ScreencapMethodEnum,
    Win32Controller,
)
from maa.define import MaaImageBufferHandle, MaaSize
from maa.event_sink import EventSink, NotificationType
from maa.job import Job, JobWithResult
from maa.library import Library
from maa.resource import Resource, ResourceEventSink
from maa.tasker import Tasker, TaskerEventSink
from maa.toolkit import Toolkit
from packaging.version import InvalidVersion, Version

# 运行池里的 binding 版本由项目自己钉，池子没有版本下限：context sink 是 5.x 才有的
# 类，导入失败时退回只用 tasker sink，不能让整个 runner 导入即炸。
try:
    from maa.context import ContextEventSink as _ContextEventSinkBase
except ImportError:  # pragma: no cover - 只有很老的 binding 会走到
    _ContextEventSinkBase = None

from app.task.MaaFW.tools.core.agent_env import (
    project_python_agent_binary_path,
    write_agent_compat_shims,
)
from app.task.MaaFW.tools.core.agent_env.env import AGENT_PROGRAM_MISSING_HINT
from app.task.MaaFW.tools.core.log_redact import mask_home_path
from app.task.MaaFW.tools.core.runner.environment import (
    AGENT_PIP_CONSTRAINT_DIR_ENV,
    _read_runtime_maafw_version,
    agent_maafw_pip_constraint,
    apply_agent_pip_constraint,
    describe_runtime_architecture_mismatch,
    detect_pe_architecture,
    host_architecture,
    host_runtime_rid_dirs,
    project_maafw_runtime_path,
    runtime_missing_dependencies,
    write_agent_pip_constraint,
)
from app.task.MaaFW.tools.core.runtime_pool.host_environment import (
    set_project_pycache_prefix,
    strip_host_python_environment,
)

# 宿主也要用的常量放在不依赖 maa 的 worker_protocol 里（本模块一导入就加载 maa，宿主引不了）
from app.task.MaaFW.tools.core.worker_protocol import (
    AUDIENCE_WORKER_LOG,
    DETAIL_LOG_PREFIX,
    LEVEL_ERROR,
    LEVEL_INFO,
    LEVEL_WARNING,
    SIGNAL_SCREENSHOT_KINDS,
)

# MaaFWRunResult 只在 models 里定义一份：宿主用它 model_validate worker 回传的
# 结果，两边字段一旦分叉，多出来的字段会被 pydantic 静默丢掉（adbReadyTimeout
# 就这么丢过一次，见下方注释）。
try:
    from .loop_guard import (
        WINDOW_ITERATIONS,
        LoopGuardVerdict,
        MaaFWLoopGuard,
        parse_loop_guard_exempt,
    )
    from .models import (
        MaaFWDeviceConfig,
        MaaFWFailureScreenshot,
        MaaFWResourceFailure,
        MaaFWRunResult,
    )
    from .pipeline_override import deep_merge_pipeline_override
    from .run_events import (
        CATEGORY_AGENT_EXITED,
        CATEGORY_GAME_LAUNCH_FAILED,
        CATEGORY_LOOP_GUARD,
        CATEGORY_PROJECT_STOPPED,
        CATEGORY_RUN_TIMEOUT,
        CATEGORY_SCRIPT_STOPPED,
        CATEGORY_SIGNAL,
        CATEGORY_TASK_FAILED,
        CATEGORY_TASK_TIMEOUT,
        CATEGORY_USER_STOPPED,
        OUTCOME_FAILED,
        OUTCOME_LOOP,
        OUTCOME_STOPPED,
        OUTCOME_SUCCEEDED,
        OUTCOME_TIMEOUT,
        STAGE_AGENT,
        STAGE_CONTROLLER,
        STAGE_DEVICE,
        STAGE_RESOURCE,
        STAGE_RUNTIME,
        STAGE_START_GATE,
        MaaFWStageEvent,
        MaaFWTaskEndEvent,
        MaaFWTaskStartEvent,
    )
    from .run_plan import MaaFWRunPlan, MaaFWTaskRunPlan, _lookup_i18n_text
    from .run_signal import (
        CLIENT_UPDATE_REQUIRED,
        SERVER_MAINTENANCE,
        SIGNAL_NOTIFICATION,
        MaaFWSignalSpec,
        match_signal,
        parse_signal_spec,
        signal_enable_override,
    )
except ImportError:
    from loop_guard import (  # type: ignore[no-redef]
        WINDOW_ITERATIONS,
        LoopGuardVerdict,
        MaaFWLoopGuard,
        parse_loop_guard_exempt,
    )
    from models import (  # type: ignore[no-redef]
        MaaFWDeviceConfig,
        MaaFWFailureScreenshot,
        MaaFWResourceFailure,
        MaaFWRunResult,
    )
    from pipeline_override import (  # type: ignore[no-redef]
        deep_merge_pipeline_override,
    )
    from run_events import (  # type: ignore[no-redef]
        CATEGORY_AGENT_EXITED,
        CATEGORY_GAME_LAUNCH_FAILED,
        CATEGORY_LOOP_GUARD,
        CATEGORY_PROJECT_STOPPED,
        CATEGORY_RUN_TIMEOUT,
        CATEGORY_SCRIPT_STOPPED,
        CATEGORY_SIGNAL,
        CATEGORY_TASK_FAILED,
        CATEGORY_TASK_TIMEOUT,
        CATEGORY_USER_STOPPED,
        OUTCOME_FAILED,
        OUTCOME_LOOP,
        OUTCOME_STOPPED,
        OUTCOME_SUCCEEDED,
        OUTCOME_TIMEOUT,
        STAGE_AGENT,
        STAGE_CONTROLLER,
        STAGE_DEVICE,
        STAGE_RESOURCE,
        STAGE_RUNTIME,
        STAGE_START_GATE,
        MaaFWStageEvent,
        MaaFWTaskEndEvent,
        MaaFWTaskStartEvent,
    )
    from run_plan import (  # type: ignore[no-redef]
        MaaFWRunPlan,
        MaaFWTaskRunPlan,
        _lookup_i18n_text,
    )
    from run_signal import (  # type: ignore[no-redef]
        CLIENT_UPDATE_REQUIRED,
        SERVER_MAINTENANCE,
        SIGNAL_NOTIFICATION,
        MaaFWSignalSpec,
        match_signal,
        parse_signal_spec,
        signal_enable_override,
    )

ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")
# AgentServer 拒绝握手时打的原生日志（AgentServer.cpp handle_start_up_request），例：
# Protocol version mismatch client: [req.version=v5.9.2] [req.protocol=7]
#   server: ["v5.14.0"=v5.14.0] [kProtocolVersion=8]
AGENT_PROTOCOL_MISMATCH_MARK = "Protocol version mismatch"
_MISMATCH_CLIENT_VERSION_RE = re.compile(r"req\.version=(v?[0-9][0-9A-Za-z.\-]*)")
_MISMATCH_CLIENT_PROTOCOL_RE = re.compile(r"req\.protocol=(\d+)")
_MISMATCH_SERVER_VERSION_RE = re.compile(
    r"server:\s*\[[^\]]*=(v?[0-9][0-9A-Za-z.\-]*)\]"
)
_MISMATCH_SERVER_PROTOCOL_RE = re.compile(r"kProtocolVersion=(\d+)")
ENCODINGS = ("utf-8", "gbk", "shift_jis", "utf-16")
# pipeline 节点 focus 文案的前缀：这是项目作者写给用户看的进度/解释，不是框架事件。
FOCUS_LOG_PREFIX = "[提示] "
FOCUS_WARNING_MARK = "⚠ "
# 同一任务里 focus 文案的界面上限。循环等待的节点会每秒响一次同一句话
# （Node.Recognition.Failed 按 rate_limit 重试），到点后其余只进 worker.log。
FOCUS_LOG_LIMIT_PER_TASK = 200
# 超限后仍往 worker.log 发的硬上限，防止死循环把 stdout 刷爆。
FOCUS_LOG_HARD_LIMIT_PER_TASK = 2000
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_HTML_BREAK_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
# 带这些样式的标签（MaaEnd 的 <span style="color: red; font-weight: bold;">、
# maabbb 的 <font color="red">、M9A 的 color:crimson）视为项目作者在标警告。
_FOCUS_WARNING_TAG_RE = re.compile(
    r"<[a-z]+\b[^>]*?(?:color\s*[:=]\s*[\"']?\s*(?:red|crimson|orange)\b"
    r"|font-weight\s*:\s*bold)",
    re.IGNORECASE,
)
# MFAA / CFA 的颜色标记 ``[color:red]文案[/color]``（Maa_bbb 前后都写 ``[color:x]``）。
_FOCUS_COLOR_MARKUP_RE = re.compile(r"\[/?color(?::[^\]]*)?\]", re.IGNORECASE)
_FOCUS_WARNING_COLOR_MARKUP_RE = re.compile(
    r"\[color:\s*(?:red|crimson|orange)\s*\]", re.IGNORECASE
)
# 协议「Client 处理流程」第 5 步：用 details_json 里的同名字段替换 ``{name}`` 这类占位。
_FOCUS_PLACEHOLDER_RE = re.compile(r"\{(\w+)\}")
# focus 旧协议（MFAA FocusHandler.Focus）：整串 focus 等价于 start；对象里的
# start / succeeded / failed 按动作阶段打；toast 在动作开始时打（[标题, 内容]）。
_LEGACY_FOCUS_KEYS = {
    "Node.Action.Starting": "start",
    "Node.Action.Succeeded": "succeeded",
    "Node.Action.Failed": "failed",
}
# 界面上每任务只有这一行配置，超过就没人看得完；完整 options 走 DETAIL_LOG_PREFIX
# 那条，宿主拦在界面外、只进 worker.log。
TASK_CONFIG_LOG_UI_LIMIT = 240
TASK_CONFIG_LOG_VALUE_LIMIT = 1200
# 带 DETAIL_LOG_PREFIX（见 worker_protocol）的行只进 *.worker.log：runner 自己的详情行经
# _log_detail 发、事件上直接标 audience=worker_log；经 send_log 只传文案的（agent 环境准备
# 转来的等）由 worker 按这个前缀判。宿主都不转发到界面。
# 这些 controller 动作失败意味着游戏/设备根本没就绪。此时任务失败不该继续
# 往下跑——后面每个任务都会在同一个空场景里空转到各自超时，既浪费十几分钟，
# 又可能把「本轮已做过」的完成态错误写回。直接抛出，交给宿主的重试循环。
FATAL_CONTROLLER_ACTIONS = frozenset({"start_app"})
# MaaFramework 在 `Tasker::post_stop` 内部会跑一个同名的伪任务，任何一方调用
# post_stop 都会产生它。脚本侧（如 MaaEnd 的分辨率闸门）用自定义动作强停时，
# 我们只能从这里知道「这一轮不是自己结束的」。
MAAFW_POST_STOP_ENTRY = "MaaTaskerPostStop"
# pipeline 里的 StopTask 动作（项目自己在节点上写的「到这里就停」）：只停当前任务，不经
# Tasker::post_stop，任务照样以成功结束（6.0.0-beta.3 实测 Tasker.Task.Succeeded、
# reason=cancelled）。节点动作通知（Node.Action.*）的 action_details.action 是动作类型，
# 5.x 与 6.x 都带；通知在任务线程上同步发出，早于 job.wait() 返回。
MAAFW_STOP_TASK_ACTION = "StopTask"
# 被 StopTask 停下、按成功结算的任务在任务日志里的那一行（代替「任务完成」）。
PROJECT_STOPPED_LOG_PREFIX = "任务已被项目停止: "
# 信号节点命中后的说明（界面日志与结果 errorMessage）。证据截图文件名里的 kind 是
# SIGNAL_SCREENSHOT_KINDS（worker_protocol：宿主按它认证据图）。
SIGNAL_MESSAGES = {
    SERVER_MAINTENANCE: "游戏停服维护中",
    CLIENT_UPDATE_REQUIRED: "需要更新游戏客户端",
}
# 对象形状的信号节点识别文本都不中时记一行 worker 日志；[JumpBack] 节点会反复命中，
# 同一段文本只记一次，总数封顶。
SIGNAL_UNMATCHED_LOG_LIMIT = 20
# 回调线程里发起的停止，主线程收尾时最多等它这么久。
SIGNAL_STOP_JOIN_SECONDS = 10.0
# agent 输出读到结尾后等它退出、取退出码的上限（秒）。
AGENT_EXIT_CODE_WAIT_SECONDS = 2.0

_MAAFW_INITIALIZED = False
_MAAFW_INIT_LOCK = threading.Lock()


AGENT_CONNECT_RETRY_INTERVAL = 0.2
# 每次 connect() 的阻塞上限；按总等待预算反复尝试，直到连上、agent 进程退出或用户停止。
AGENT_CONNECT_TIMEOUT_MS = 1000
# 以前固定 30 次 ×（1 s + 0.2 s）≈ 36 s；interface 写的 agent.timeout 比它短时仍按它等。
AGENT_CONNECT_BASELINE_SECONDS = 36.0
# 在 agent.timeout 之上再宽容的秒数：MFAA 的 timeout 是它自己连接的上限，MAS 这边在
# 连接前还要建环境变量、起子进程、等 Python 解释器冷启动（杀软扫描时十几秒很常见），
# 按原值卡死会把作者认为够用的时间吃掉一截。30 s 与 baseline 同一量级，够吸收这段差。
AGENT_CONNECT_GRACE_SECONDS = 30.0
# 不写 agent.timeout 或写 -1 / 0：MFAA / MXU 是进程活着就一直等（MaaGumballs、
# MaaStarResonance 首启要 pip 装依赖，36 s 不够）。MAS 不无限等，封顶 10 分钟。
AGENT_CONNECT_UNBOUNDED_CAP_SECONDS = 600.0
# 超过 baseline 还没连上时，每隔这么久往账号日志报一次还在等。
AGENT_CONNECT_PROGRESS_LOG_SECONDS = 30.0


def agent_connect_budget_seconds(timeout: Any) -> float:
    """按 interface 的 ``agent.timeout``（秒，MFAA / CFA 语义）算连接的总等待预算。

    - 正数 T：``max(T, 36) + 30``；
    - 不写、-1、0 或写法不对：10 分钟上限。
    只用于等 agent 连上；连上之后照旧不设请求超时（``set_timeout(-1)``）。
    """

    if isinstance(timeout, (int, float)) and not isinstance(timeout, bool):
        if timeout > 0:
            return max(float(timeout), AGENT_CONNECT_BASELINE_SECONDS) + (
                AGENT_CONNECT_GRACE_SECONDS
            )
    return AGENT_CONNECT_UNBOUNDED_CAP_SECONDS


# 冷启动的模拟器要等很久：LDPlayer.open() 在 in_android==1 之后只 sleep 3 秒
# 就返回「启动完成」（不传 package_name 时不走那个 30 秒分支），此时 Android
# 里的 adbd 往往还没起来。第一层不受影响——它把等待交给项目外壳自己做了，
# 内置运行这条等待是唯一的缓冲。
#
# 插件带来的 30 次（30 秒）在雷电冷启动上不够用：真机实测 open() 报完成后
# 30 秒仍是 device not found，手动确认设备最终是能出现的。放宽到 3 分钟，
# 与 MAS 模拟器层自身 Info.MaxWaitTime（默认 300 秒）的耐心量级一致；
# 设备真的起不来时也仍然有界。
ADB_READY_RETRY_COUNT = 180
ADB_READY_RETRY_INTERVAL = 1.0
ADB_COMMAND_TIMEOUT = 5
# Agent 自举所需的最小依赖包（pip 发行名）
# pip 健康检测超时（秒）
# pip 安装/修复超时（秒）
MAAFW_FAILURE_EVENT_MESSAGES = {
    "Node.NextList.Failed",
    "Node.PipelineNode.Failed",
    "Node.Action.Failed",
    "Tasker.Task.Failed",
}
MAAFW_FAILURE_SUMMARY_LIMIT = 8
# 任务失败截图的文件名里任务名最多保留多少字符。
FAILURE_SCREENSHOT_NAME_LIMIT = 40
_FAILURE_SCREENSHOT_NAME_RE = re.compile(r"[^\w\u4e00-\u9fff.-]+")
# 失败消息里最多回溯几个节点。再往前是正常走过的路径，列出来只会淹没重点。
FAILURE_NODE_NAME_LIMIT = 3
# 等「最早可下发任务」时刻最多等这么久。时刻是宿主按墙钟算的，两边钟对不上时
# 这条上限保证不会把整轮吊死。
TASK_START_GATE_MAX_SECONDS = 600.0
# 启动画面稳定判定：等第一个任务的这段时间里每秒截一帧，连续这么多秒画面没有变化、
# 且不是黑屏/纯色，就当登录界面已经渲染出来，不必等满上限。阈值按 PrintWindow / ADB
# 截图没有噪声这个前提定：同一画面逐像素差为 0，进度条、加载动画、粒子背景都会超过。
# 像素按 stride 抽样后比较，1280×720 抽成 320×180，一次比较不到 1ms。
STARTUP_SCREEN_SAMPLE_INTERVAL_SECONDS = 1.0
STARTUP_SCREEN_STABLE_SECONDS = 5
STARTUP_SCREEN_SAMPLE_STRIDE = 4
STARTUP_SCREEN_PIXEL_DELTA = 16
STARTUP_SCREEN_CHANGED_PIXELS = 8
STARTUP_SCREEN_BLANK_STD = 6.0
# 「不再变化」对带动态背景的登录界面永远不成立（真机 1 fps 抽样：终末地主界面每秒 3~6%
# 抽样点在动，崩坏三登录页 22~38%），只靠它会退化成等满上限。第二条放行条件：画面
# 连续这么多秒都有内容（不黑屏、不纯色），不管动不动。危险的只是加载阶段的黑屏 /
# 静止画面（MaaEnd 的 SceneManager 见十几秒不变就判环境异常），有内容且在动的画面
# 早交给脚本没事——终末地在窗口出现后 22s、主界面还没出来时下发，首个任务照样成功。
# 20s 覆盖两款游戏 logo / 健康提示 / 加载动画的总时长，再长就是在白等。
STARTUP_SCREEN_CONTENT_SECONDS = 20
# 首个任务前的放行判据（job 的 taskStartGateMode）。screen：上面两条按画面提前放行；
# disk_quiet：画面有内容、且客体读盘速度连续 DISK_QUIET_SAMPLES 次（每秒一次）低于
# DISK_QUIET_READ_BYTES_PER_SECOND 才放行。依据（2026-10-16 ModAVD 逐秒实测，终末地 / 星铁 /
# 1999 冷启动）：加载页和动态标题都一直在动，CPU、出帧也是标题更忙，只有读盘量分得开——
# 加载时持续读盘，到标题后几乎为 0；终末地、1999 各轮都在到标题后 7~15s 放行。读盘安静、
# 但还没到标题的阶段会提前放行（星铁的 logo / 健康提示页、加载页上等网络），交给项目自己识别。
# 没处理着色器编译：游戏的管线缓存缺失时，标题前要编译几分钟（读盘安静、出帧约 0），这里会
# 提前放行；实际用户跑脚本前必然手动登录过，那次已经编完。但做带游戏自更新的风味专项时必须
# 处理：自更新以后可能重新编译，脚本会在没人手动登录的情况下撞上。办法是再加「这 8s 里每秒
# 出帧都 ≥ 5」（编译时每秒最多 2 帧，标题最低约 36 帧）并放宽上限，见 app/task/MaaFW/AGENTS.md。
# 读盘量取 /proc/vmstat 的 pgpgin（累计读入 KB）：adb shell 用户读 /proc/diskstats 和
# /sys/block/*/stat 都被 SELinux 拒绝（API 34 镜像 Enforcing 实测），pgpgin 不需要 root，按 bio
# 计一次、不随 dm 叠层重复计数；同一窗口与整块盘 diskstats 读速对照误差 < 2%。
TASK_START_GATE_SCREEN = "screen"
TASK_START_GATE_DISK_QUIET = "disk_quiet"
DISK_QUIET_READ_BYTES_PER_SECOND = 1024 * 1024
DISK_QUIET_SAMPLES = 8
DISK_QUIET_SAMPLE_INTERVAL_SECONDS = 1.0
DISK_QUIET_SHELL_TIMEOUT_MS = 5000
RUN_TIMEOUT_MESSAGE = "MaaFW 任务运行超时"
# 单个任务超过 Run.TaskTimeLimit：停它、截图、记一条任务失败，后面的任务照常跑；
# 计划里第一个任务超时则结束本轮。
TASK_TIMEOUT_MESSAGE = "MaaFW 单任务超时"
# 单任务时限停掉当前任务后，最多等这么久让 tasker 真正停下再投下一个任务。
# post_stop 一发出，当前任务的 job.wait() 就立即返回，任务本身却要跑完手上那个节点
# （含 post_delay）才结束；这期间投递会被框架以「stopping, ignore new post」拒掉
# （task_id=0）。生产上 M9A 均衡刷停下要 0.1~0.3 秒，按 0.1 秒投递三次超时两次被拒。
TASK_STOP_SETTLE_SECONDS = 60.0
TASK_STOP_SETTLE_POLL_SECONDS = 0.05
# 收尾任务（nonFatalMessage）被我们自己停下（单任务时限、原地打转）之后，最多等这么久
# 看脚本侧是不是也强停了：MaaTaskerPostStop 的通知比 job.wait() 返回晚到（实测约 19ms）。
NONFATAL_SCRIPT_STOP_NOTICE_SECONDS = 0.2
# 原地打转检测（Run.LoopGuard，配置默认开）判定卡死：停这个任务、截图，收尾与
# 单任务超时同一口径。截图 kind 只能是小写字母（见 SIGNAL_SCREENSHOT_KINDS 的说明）。
LOOP_GUARD_MESSAGE = "MaaFW 任务原地打转"
LOOP_GUARD_SCREENSHOT_KIND = "loop"


class MaaFWRunTimeoutError(RuntimeError):
    """到了宿主给的截止时刻，worker 自己停掉了当前任务。"""


class MaaFWTaskError(RuntimeError):
    """保留诊断原文，同时携带给用户看的失败文案。"""

    def __init__(self, message: str, *, user_message: str | None = None) -> None:
        super().__init__(message)
        self.user_message = user_message


class MaaFWResourceLoadError(RuntimeError):
    """资源包没能加载（``kind`` 见 ``MaaFWResourceFailure``）。文案与以前相同（宿主日志、
    ``errorMessage`` 不变），另外带上结构化的种类与目录，随结果交给宿主。"""

    def __init__(self, message: str, *, kind: str, path: str) -> None:
        super().__init__(message)
        self.kind = kind
        self.path = path


@dataclass(frozen=True)
class _TaskFailureSummary:
    event: str
    name: str
    node_name: str
    has_action: bool
    texts: tuple[str, ...]
    focus: str | None
    diagnostic: str
    # 记录时的序号：和 _node_success_seq 比，判断这条失败之后节点有没有又走通过
    seq: int = 0


@dataclass(frozen=True)
class _FailedTask:
    name: str
    diagnostic: str
    reason: str


def decode_bytes(data: bytes) -> str:
    if not data:
        return ""
    for encoding in ENCODINGS:
        try:
            return data.decode(encoding, errors="strict")
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("latin1", errors="replace")


def _should_adb_connect(address: str, attempt: int) -> bool:
    return _is_network_adb_address(address) and (attempt == 0 or (attempt + 1) % 5 == 0)


def _process_exited(pid: int, started_at: float | None = None) -> bool:
    """``pid`` 对应的进程已经退出时返回 True；查不清（无权限等）一律当作还活着，退回原来的等法。

    给了 ``started_at``（进程启动时刻，Unix 秒）时还比对启动时刻：进程号已被系统复用给别的进程，
    同样算原来的进程已退出。"""
    if os.name == "nt":
        synchronize, query_limited = 0x00100000, 0x1000
        wait_object_0, error_invalid_parameter = 0, 87
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
        kernel32.GetProcessTimes.argtypes = (ctypes.c_void_p,) + (
            ctypes.POINTER(ctypes.c_uint64),
        ) * 4
        kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
        handle = kernel32.OpenProcess(synchronize | query_limited, False, int(pid))
        if not handle:
            # 进程号不存在时 OpenProcess 报 ERROR_INVALID_PARAMETER
            return ctypes.get_last_error() == error_invalid_parameter
        try:
            if kernel32.WaitForSingleObject(handle, 0) == wait_object_0:
                return True
            if started_at is None:
                return False
            times = [ctypes.c_uint64() for _ in range(4)]
            if not kernel32.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
                return False
            # FILETIME：自 1601-01-01 起的 100 纳秒数
            created = times[0].value / 10_000_000 - 11_644_473_600
            return abs(created - float(started_at)) > 1.0
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    return False


def _is_network_adb_address(address: str) -> bool:
    host, separator, port = address.rpartition(":")
    return bool(separator and host and port.isdigit())


def _subprocess_detail(result: subprocess.CompletedProcess[str]) -> str:
    stdout = (result.stdout or "").strip()
    stderr = (result.stderr or "").strip()
    if stdout and stderr:
        return f"{stdout}; {stderr}"
    return stderr or stdout or f"exit={result.returncode}"


def _is_adb_connect_success(detail: str) -> bool:
    normalized = detail.lower()
    if not normalized:
        return False
    failed_markers = ("failed", "unable", "cannot", "refused", "timed out")
    return (
        "connected to" in normalized or "already connected" in normalized
    ) and not any(marker in normalized for marker in failed_markers)


def _is_single_method(value: int) -> bool:
    """位掩码是否只选中了一个方法。

    MaaFW 的 ADB controller 收的是候选集合，原生层测速后自己挑一个；只传一个
    位时不存在候选、也不会测速。日志文案据此区分，免得把「只有这一个」说成
    「测速后选中的其中一个」。
    """

    raw = int(value)
    return raw > 0 and raw & (raw - 1) == 0


def _callable_parameters(target: Any) -> set[str]:
    """``target``（类取 ``__init__``）的参数名；取不到签名时返回空集。"""

    try:
        return set(inspect.signature(target).parameters)
    except (TypeError, ValueError):
        return set()


def _positive_int(value: Any) -> int | None:
    """interface 里的 number（可能是浮点、可能是数字字符串）→ 正整数；不合法返回 None。"""

    if isinstance(value, bool) or value is None:
        return None
    try:
        number = round(float(value))
    except (TypeError, ValueError, OverflowError):
        return None
    return number if number > 0 else None


def _positive_int_pair(value: Any) -> tuple[int, int] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return None
    first, second = (_positive_int(item) for item in value)
    if first is None or second is None:
        return None
    return first, second


#: CreateProcess 被应用控制策略（智能应用控制 / WDAC）拒绝时的 Windows 错误码。
_WINDOWS_ERROR_APPLICATION_CONTROL_BLOCKED = 4551


def describe_agent_protocol_mismatch(message: str) -> str:
    """把 AgentServer 的协议不一致日志说成人话；解析不全时原样给出日志正文。"""

    def pick(pattern: re.Pattern[str]) -> str | None:
        match = pattern.search(message)
        return match.group(1) if match else None

    client_version = pick(_MISMATCH_CLIENT_VERSION_RE)
    client_protocol = pick(_MISMATCH_CLIENT_PROTOCOL_RE)
    server_version = pick(_MISMATCH_SERVER_VERSION_RE)
    server_protocol = pick(_MISMATCH_SERVER_PROTOCOL_RE)
    if None in (client_version, client_protocol, server_version, server_protocol):
        index = message.find(AGENT_PROTOCOL_MISMATCH_MARK)
        return f"MaaFramework {message[index:].strip()}"
    return (
        f"MaaFramework 协议版本不一致（MAS 端 {client_version}/协议 {client_protocol}，"
        f"Agent 端 {server_version}/协议 {server_protocol}）"
    )


def _agent_spawn_error_hint(exc: OSError) -> str | None:
    """起 agent 子进程失败时给用户的说明（照 MXU ``agent_spawn_hint_tag``）；其余返回 None。

    原始 OSError 只有一句「系统找不到指定的文件」，用户分不清是项目坏了还是被拦了。
    """

    code = getattr(exc, "winerror", None)
    if code is None and exc.errno == errno.ENOENT:
        code = 2
    if code == 2:
        return f"找不到 Agent 程序文件，{AGENT_PROGRAM_MISSING_HINT}"
    if code == 3:
        return "Agent 程序所在的路径不存在，项目文件可能不完整；请在托管页重新导入项目"
    if code == _WINDOWS_ERROR_APPLICATION_CONTROL_BLOCKED:
        return (
            "Agent 程序被 Windows 的应用控制策略（智能应用控制）拦截；请在"
            "「Windows 安全中心 → 应用和浏览器控制 → 智能应用控制」中关闭该功能后重试"
        )
    return None


def _supported_win32_method(enum_cls: Any, value: int, *, combinable: bool) -> bool:
    """当前加载的绑定库认不认得这个 Win32 截图 / 输入方式取值。

    绑定库与原生库按版本成对（运行池按原生库版本钉 binding），枚举里没有的取值原生层
    同样不认识：例如 5.12.3 没有 AnchoredTouch（1 << 10），原样传下去会建控制器失败或
    行为未定义。截图方式可以是多个位的组合（Background = FramePool | PrintWindow），
    只要每个位都是已知成员即可；输入方式只能选一个。负数是 All 这类全选，交给原生层。
    """

    raw = int(value)
    if raw <= 0:
        return True
    members = [int(member) for member in getattr(enum_cls, "__members__", {}).values()]
    known = [member for member in members if member > 0]
    if not combinable:
        return raw in known
    mask = 0
    for member in known:
        mask |= member
    return raw & ~mask == 0


def _format_enum_methods(enum_cls: Any, value: int) -> str:
    raw_value = int(value)
    members = getattr(enum_cls, "__members__", {})
    for name, member in members.items():
        if int(member) == raw_value:
            return f"{name}({raw_value})"

    names: list[str] = []
    remaining = raw_value
    for name, member in members.items():
        member_value = int(member)
        if member_value == 0:
            continue
        if raw_value & member_value == member_value:
            names.append(name)
            remaining &= ~member_value

    if names and remaining == 0:
        return f"{'|'.join(names)}({raw_value})"
    if names:
        return f"{'|'.join(names)}+{remaining}({raw_value})"
    return str(raw_value)


def _format_latency(seconds: float) -> str:
    return f"{seconds * 1000:.0f} ms"


def _agent_binary_path() -> str:
    """``MaaAgentBinary``（maatouch / minitouch / minicap）的目录：当前解释器的 site-packages 下那份。

    base venv 装了独立包 ``maaagentbinary``，与此前池 venv 里 binding 旁边那份同源
    （同一个包）。用 ``sysconfig`` 取 purelib，不写死 ``Lib/site-packages``。
    """

    return str(Path(sysconfig.get_path("purelib")) / "MaaAgentBinary")


class _NativeRuntimeOpenError(Exception):
    """打开 runner 选中的那份原生库失败（包着 ctypes 的 OSError）。"""

    def __init__(self, cause: OSError) -> None:
        super().__init__(str(cause))
        self.cause = cause


def _ensure_maafw_client_library_mode(runtime_path: Path | None = None) -> None:
    """Keep MaaFW loaded as a client library inside AUTO-MAS."""

    if runtime_path is not None:
        try:
            Library.open(runtime_path, agent_server=False)
            # open 只记路径，DLL 到第一次取 framework 才真加载；在这里加载，失败才认得出
            # 是这份库的问题
            Library.framework()
        except OSError as exc:
            raise _NativeRuntimeOpenError(exc) from exc

    if Library.is_agent_server():
        maa_bin_path = Path(maa_package.__file__).resolve().parent / "bin"
        Library.open(maa_bin_path, agent_server=False)
        if Library.is_agent_server():
            # Library.open() is a no-op after MaaVersion argtypes are initialized.
            Library._is_agent_server = False  # type: ignore[attr-defined]

    # Lock Library.open() into client mode before any accidental maa.agent import.
    Library.version()
    if Library.is_agent_server():
        raise RuntimeError("MaaFW Library is still in AgentServer mode")


def describe_loaded_maafw() -> tuple[str, str]:
    """返回实际加载的 MaaFramework 版本与 Python binding 的版本。

    两者未必相同：原生库来自项目自带目录，binding 来自 runner venv。MaaFW 的
    py binding 与原生库是绑定关系，跨 minor 混用**不会报错**，但行为可能不同，
    真机上表现为「资源能导入、识别却不对」这类只在生产复现的问题。
    """

    try:
        loaded = str(Library.version() or "").strip()
    except Exception:  # pragma: no cover - 取不到就当未知，不能因此挡住运行
        loaded = ""
    try:
        from importlib.metadata import version as _dist_version

        binding = str(_dist_version("maafw") or "").strip()
    except Exception:  # pragma: no cover
        binding = ""
    return loaded, binding


def _agent_runner_maafw_version(plan: Any) -> str | None:
    """agent 的 maafw 要对齐的 runner 版本：本 worker 实际加载的 binding 版本（宿主备 runner
    环境时解析出的同一个，也在 job 的 PI_CLIENT_MAAFW_VERSION 里）。"""

    _loaded, binding_version = describe_loaded_maafw()
    return binding_version or (getattr(plan, "piEnv", None) or {}).get(
        "PI_CLIENT_MAAFW_VERSION"
    )


#: 准备运行环境时会把 maafw 钉住的 agent 解释器种类；其余（原生 agent、用户自己的解释器）不注入约束。
_PIP_CONSTRAINED_AGENT_KINDS = frozenset({"project_python", "isolated_venv"})


def _inject_agent_pip_constraint(
    env: dict[str, str],
    plan: Any,
    agent_plan: Any,
    send_log: Callable[[str], None],
) -> None:
    """给 agent 子进程环境挂上 maafw 的 pip 约束（见 ``agent_maafw_pip_constraint``）。

    只改传进来的 ``env``（agent 子进程与它派生的 pip），worker 自己、准备运行环境的 pip、
    宿主侧的 pretask 都不受影响。约束文件放在宿主经 ``AUTO_MAS_MAAFW_AGENT_CONSTRAINT_DIR``
    指定的 AUTO-MAS 数据目录里，不写进项目视图。任何一步失败都只记日志、照常起 agent。
    """

    constraint_dir = str(os.environ.get(AGENT_PIP_CONSTRAINT_DIR_ENV) or "").strip()
    if not constraint_dir:
        return
    if getattr(agent_plan, "runtimeKind", None) not in _PIP_CONSTRAINED_AGENT_KINDS:
        return
    project_path = Path(plan.path)
    try:
        decision = agent_maafw_pip_constraint(
            project_path, runner_maafw_version=_agent_runner_maafw_version(plan)
        )
    except Exception as exc:  # noqa: BLE001 - 判定失败不挡运行
        send_log(f"[Python环境] 判定 Agent 运行期 pip 约束失败，本次不注入: {exc}")
        return
    if decision.version is None:
        send_log(f"[Python环境] 不给 Agent 注入运行期 pip 约束：{decision.reason}")
        return
    try:
        constraint_file = write_agent_pip_constraint(
            Path(constraint_dir), project_path, decision.version
        )
    except Exception as exc:  # noqa: BLE001 - 写不了只是少一道保险
        send_log(
            mask_home_path(
                f"[Python环境] 写 Agent 运行期 pip 约束文件失败，本次不注入: {exc}"
            )
        )
        return
    applied = apply_agent_pip_constraint(env, constraint_file)
    if applied:
        send_log(
            mask_home_path(
                f"[Python环境] Agent 运行期 pip 约束 maafw=={decision.version}"
                f"（{decision.reason}）：{' / '.join(applied)} → {constraint_file}；"
                "agent 自己 pip 升级 maafw 时会停在这个版本"
            )
        )


def _file_fingerprint(path: Path) -> tuple[int, str] | None:
    try:
        data = path.read_bytes()
    except OSError:
        return None
    return len(data), hashlib.sha256(data).hexdigest()


def _binding_manifest_native_sha256() -> str | None:
    """binding 目录清单里记的官方 wheel ``MaaFramework.dll`` sha256；源码 binding / 读不到为 None。"""

    binding_dir = str(os.environ.get("AUTO_MAS_MAAFW_BINDING_DIR") or "").strip()
    if not binding_dir:
        return None
    try:
        payload = json.loads(
            (Path(binding_dir) / "binding.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return None
    value = payload.get("nativeDllSha256") if isinstance(payload, dict) else None
    return str(value) if value else None


def detect_custom_maafw_build(runtime_path: Path | None) -> bool | None:
    """项目自带的原生库是否与官方发行的那份不是同一个二进制。

    版本号相同不等于二进制相同。按版本钉 binding 只能保证「官方发布的同版本」，
    挡不住项目塞进来一份自己改的构建——它报的版本串照样是 X，版本一致性检查
    看不出任何异常。

    官方那份的 sha256 记在 binding 目录的清单里（下载 wheel 时算的，池里不再保留
    每个版本的 DLL 副本），这里只需哈希一次项目的 DLL 来比，**不需要联网**。源码
    铺出来的 binding 没有官方 DLL 可比，返回 None。

    对 MaaFramework 官方目录里 46 个 Windows 发行包做过全量比对：能确定版本的
    44 个**全部与对应 PyPI wheel 逐字节相同**，无人自带改过的构建。所以这个
    检查平时不会响；它是给「哪天真有人这么干」留的。

    Returns:
        True 表示确实是另一个二进制；False 表示同一份；无法判断时返回 None。
    """

    if runtime_path is None:
        # 没有项目自带的库，用的就是池里官方那份，不存在分歧
        return False
    native_dir = str(os.environ.get("AUTO_MAS_MAAFW_NATIVE_DIR") or "").strip()
    if native_dir:
        try:
            if runtime_path.resolve() == Path(native_dir).resolve():
                return False
        except OSError:
            return None
    official = _binding_manifest_native_sha256()
    if official is None:
        return None
    project_print = _file_fingerprint(runtime_path / "MaaFramework.dll")
    if project_print is None:
        return None
    return project_print[1] != official


def _installed_maafw_version(venv_path: Path) -> str | None:
    """读 venv 里已安装的 maafw 版本，读不出就返回 None。

    走 ``dist-info`` 目录名而不是起解释器去 import：诊断发生在失败路径上，
    不该再多花一次进程启动，也不该因为那个 venv 本身有问题而再抛一个异常。
    """

    roots = [venv_path / "Lib" / "site-packages"]
    roots.extend(sorted(venv_path.glob("lib/python*/site-packages")))
    for root in roots:
        try:
            matches = sorted(root.glob("maafw-*.dist-info"))
        except OSError:
            continue
        for match in matches:
            version = match.name[len("maafw-") : -len(".dist-info")]
            if version:
                return version
    # 没有安装记录、只有 maa/（MAA_bbb v1.13.25 起的自带解释器）：读 maa/bin 那份原生库。
    for root in roots:
        bin_dir = root / "maa" / "bin"
        try:
            if not bin_dir.is_dir():
                continue
        except OSError:
            continue
        return _read_runtime_maafw_version(bin_dir)
    return None


def _normalize_maafw_version(value: str) -> str:
    """把版本串归一到可比较的形式。

    两边的写法本来就不同：原生库报的是语义化版本（``v5.13.0-beta.2``），
    PyPI 包报的是 PEP 440（``5.13.0b2``）。只剥 ``v`` 前缀不够——那样
    同一个预发布版会被判成不一致，真机上就误报过一次。
    """

    raw = value.strip().lstrip("vV")
    try:
        return str(Version(raw))
    except InvalidVersion:
        return raw


def _display_maafw_version(value: str) -> str:
    """展示用：保证恰好一个 ``v`` 前缀，不重不缺。"""

    raw = value.strip()
    return "v" + raw.lstrip("vV") if raw else "未知"


def _assert_binding_origin() -> None:
    """``maa`` 必须来自宿主指定的 binding 目录（``AUTO_MAS_MAAFW_BINDING_DIR``）。

    base venv 里不装 maafw，``import maa`` 应当落到 PYTHONPATH 里的 binding 目录；
    要是落到别处（残留的旧 venv、用户的 site-packages），版本就不是项目钉的那个，
    而这种错平时只表现为「识别不对」。没设这个变量（本地直接跑 runner）不检查。
    """

    expected = str(os.environ.get("AUTO_MAS_MAAFW_BINDING_DIR") or "").strip()
    if not expected:
        return
    actual = Path(maa_package.__file__).resolve()
    if Path(expected).resolve() not in actual.parents:
        raise RuntimeError(
            f"maa 包不是从指定的 binding 目录加载的：实际 {actual}，期望在 {expected} 下"
        )


def agent_env_path_dirs(
    project_path: Path, runtime_path: Path | None = None
) -> list[Path]:
    """agent PATH 前置的项目目录（存在的才用）：runner 用的项目原生库目录、根、``maafw/``、
    ``runtimes/<本机 rid>``、``libs/``、``deps/``。

    ``runtime_path`` 是 runner 实际加载的项目自带原生库（``project_maafw_runtime_path``），
    排最前：项目里并存两份原生库时，agent 按 PATH 找到的必须是 runner 那份，否则协议版本
    可能对不上。rid 按本机架构取（与 ``project_maafw_runtime_path`` 同一套判断），不写死
    win-x64：arm64 机器上带两种架构的发行包，agent 该看到的是 win-arm64。
    """

    dirs = [
        project_path,
        project_path / "maafw",
        *host_runtime_rid_dirs(project_path),
        project_path / "libs",
        project_path / "deps",
    ]
    if runtime_path is None:
        return dirs
    return [runtime_path, *(item for item in dirs if item != runtime_path)]


def _pool_native_runtime_path() -> Path | None:
    """项目没自带 DLL 时，宿主经 ``MAAFW_BINARY_PATH`` / ``AUTO_MAS_MAAFW_NATIVE_DIR`` 给的池内官方原生库目录。"""

    for key in ("MAAFW_BINARY_PATH", "AUTO_MAS_MAAFW_NATIVE_DIR"):
        value = str(os.environ.get(key) or "").strip()
        if value and (Path(value) / "MaaFramework.dll").is_file():
            return Path(value)
    return None


def runner_maafw_runtime_path(project_path: Path | None) -> Path | None:
    """runner 实际加载的原生库目录：项目自带的优先，没有就是运行池给的官方库。"""

    return project_maafw_runtime_path(project_path) or _pool_native_runtime_path()


def _describe_native_load_failure(
    runtime_path: Path, project_path: Path | None, exc: OSError
) -> str:
    """原生库加载失败时说清楚加载的是哪份、缺了什么。

    Windows 的原报错只有「找不到 MaaFramework.dll 或其依赖」，看不出是哪份库、缺哪个依赖；
    问题包也只能靠这一行日志知道 runner 实际选了哪个目录。
    """

    location = str(runtime_path)
    if project_path is not None:
        try:
            location = runtime_path.relative_to(project_path).as_posix() or "."
        except ValueError:
            location = mask_home_path(str(runtime_path))
    version = _read_runtime_maafw_version(runtime_path) or "版本未知"
    missing = runtime_missing_dependencies(runtime_path)
    if missing:
        detail = f"目录里缺少依赖：{'、'.join(missing)}"
    elif missing is None:
        detail = "依赖是否齐全未检查"
    else:
        detail = "依赖文件齐全"
    return (
        f"MaaFramework 原生库加载失败：{location}（{version}），{detail}。原报错：{exc}"
    )


def _same_directory(left: Path, right: Path) -> bool:
    return os.path.normcase(str(left.resolve())) == os.path.normcase(
        str(right.resolve())
    )


def _ensure_maafw_global_init(
    project_path: Path | None = None,
    send_log: Callable[[str], None] | None = None,
) -> None:
    global _MAAFW_INITIALIZED
    if _MAAFW_INITIALIZED:
        return
    with _MAAFW_INIT_LOCK:
        if _MAAFW_INITIALIZED:
            return
        _assert_binding_origin()
        runtime_path = runner_maafw_runtime_path(project_path)
        if runtime_path is None:
            raise RuntimeError(
                "找不到 MaaFramework 原生库：项目目录里没有 MaaFramework.dll，"
                "运行池也没有为这个版本备好官方原生库（MAAFW_BINARY_PATH / "
                "AUTO_MAS_MAAFW_NATIVE_DIR 未设置）"
            )
        # 架构不符时 Library.open 必然失败，但原生层的报错定位不到「装错了包」。
        # 提前判断只是把同一个失败说清楚，不会挡下原本能跑的情况。
        architecture_error = describe_runtime_architecture_mismatch(
            runtime_path, project_path=project_path
        )
        if architecture_error:
            raise RuntimeError(architecture_error)
        try:
            _ensure_maafw_client_library_mode(runtime_path)
        except _NativeRuntimeOpenError as exc:
            raise RuntimeError(
                _describe_native_load_failure(runtime_path, project_path, exc.cause)
            ) from exc.cause
        if send_log is not None:
            loaded, binding = describe_loaded_maafw()
            source = str(runtime_path)
            send_log(
                "MaaFramework 实际加载: "
                f"{_display_maafw_version(loaded)}; 来源={source}"
            )
            versions_differ = (
                loaded
                and binding
                and _normalize_maafw_version(loaded)
                != _normalize_maafw_version(binding)
            )
            if versions_differ:
                # 只警告不拦截：现有项目正是这么跑起来的，贸然拦下会让原本能跑的
                # 直接失败。但必须让人看见——这类不一致不会报错，只会行为不同。
                send_log(
                    "⚠ MaaFramework 版本不一致: 原生库 "
                    f"{_display_maafw_version(loaded)} 与 Python binding "
                    f"{_display_maafw_version(binding)} 不是同一版本。"
                    "MaaFW 的 binding 与原生库"
                    "是绑定关系，跨版本混用不报错但行为可能不同，"
                    "识别异常时请优先怀疑这里"
                )
            elif detect_custom_maafw_build(runtime_path):
                # 版本号相同但二进制不同：项目自带的是改过的构建。按版本钉
                # binding 只保证「官方发布的同版本」，挡不住这种情况，而版本
                # 一致性检查同样看不出来——只有比字节能发现。
                send_log(
                    "MaaFramework 原生库为项目自带的非官方构建（版本同为 "
                    f"{_display_maafw_version(loaded)}，二进制与官方发行版不同）。"
                    "这是项目的选择，MAS 按其自带的库运行"
                )
        user_path = (project_path or Path.cwd()).resolve()
        option_path = user_path / "config" / "maa_option.json"
        option_path.parent.mkdir(parents=True, exist_ok=True)
        option_path.write_text(
            json.dumps(
                {
                    "logging": True,
                    "save_draw": False,
                    "stdout_level": 2,
                    "save_on_error": False,
                    "draw_quality": 85,
                },
                ensure_ascii=False,
                indent=4,
            ),
            encoding="utf-8",
        )
        Toolkit.init_option(str(user_path))
        _MAAFW_INITIALIZED = True


# MaaFWDeviceConfig 统一从 models 导入（见文件头部的 import）。这里原本还有一份同名
# 类，比 models 那份少了 adbReadyTimeout；宿主按 models 那份序列化 job 文件、worker 按
# 这份反序列化，pydantic 默认 extra="ignore" 把该字段静默丢掉，模拟器等待时长设置因此
# 从落地起就没生效过。各方法的默认值不会因此改变：宿主每次都显式写全本 controller 用到
# 的字段，另一类 controller 的字段消费点本来就写成 `... or XxxEnum.Default`。


class MaaFWRunner:
    def __init__(
        self,
        plan: MaaFWRunPlan,
        *,
        send_log: Callable[[str], None] | None = None,
        send_record: Callable[[dict[str, Any]], None] | None = None,
        failure_screenshot_dir: Path | None = None,
        failure_screenshot_prefix: str = "",
        task_start_not_before: float | None = None,
        task_start_gate_mode: str = TASK_START_GATE_SCREEN,
        run_deadline_at: float | None = None,
        task_time_limit_seconds: int = 0,
        task_time_limit_overrides: dict[str, int] | None = None,
        loop_guard_enabled: bool = False,
        send_log_event: Callable[[str, str | None, str], None] | None = None,
    ) -> None:
        self.plan: MaaFWRunPlan = plan
        self.resource: Resource | None = None
        self.tasker: Tasker | None = None
        self.controller: Any | None = None
        self.agent_clients: list[AgentClient] = []
        self.agent_processes: list[subprocess.Popen] = []
        self.agent_output_threads: list[threading.Thread] = []
        # agent 进程 pid -> 输出里读到的握手拒绝原因（读输出的线程写，连接循环读）
        self._agent_handshake_errors: dict[int, str] = {}
        # agent 进程 pid -> 日志里用的名字；运行中判「agent 已退出」时报给用户。
        self._agent_labels: dict[int, str] = {}
        # 运行前项目自带 Python 检查没通过、按「报错照跑」放行的原因（prepare_agent_python_envs 写）
        self._agent_health_warnings: list[str] = []
        self.event_sinks: list[Any] = []
        self.embedded_agent_sys_paths: list[str] = []
        self.send_log: Callable[[str], None] = send_log or (lambda _: None)
        # 结构化运行记录（run_events.py）：阶段与任务起止推给宿主，旁路，发不出去不影响运行。
        self.send_record: Callable[[dict[str, Any]], None] = send_record or (
            lambda _: None
        )
        # 正在记录的任务（计划下标, 任务名）与各收尾分支判定的结局
        # （结局, 类别, 是否计入本轮失败, 判定时刻）；下一个任务开始或本轮结束时发出 task_end。
        self._record_task: tuple[int, str] | None = None
        self._record_outcome: tuple[str, str | None, bool, float] | None = None
        self._initialized: bool = False
        self._python_env_checked: dict[str, bool] = {}
        self._stop_requested: threading.Event = threading.Event()
        self._external_stop_seen: threading.Event = threading.Event()
        self._self_stop_lock: threading.Lock = threading.Lock()
        self._pending_self_stops: int = 0
        self._task_failure_summaries: list[_TaskFailureSummary] = []
        # 节点最近一次走通（Node.*.Succeeded）时的序号；比它早的同节点失败已被恢复
        self._failure_event_seq = 0
        self._node_success_seq: dict[str, int] = {}
        # 当前任务已打出的 focus 文案条数；sink 回调来自框架线程，计数加锁。
        self._focus_log_count: int = 0
        self._focus_lock: threading.Lock = threading.Lock()
        self._failed_controller_actions: set[str] = set()
        self._failed_task_errors: list[_FailedTask] = []
        self._failure_screenshot_dir: Path | None = failure_screenshot_dir
        self._failure_screenshot_prefix: str = failure_screenshot_prefix
        self._failure_screenshots: list[MaaFWFailureScreenshot] = []
        self._task_start_not_before: float | None = task_start_not_before
        # 首个任务前的放行判据：screen 按画面（_wait_task_start_gate），disk_quiet 按画面有内容
        # + 读盘停下来（_wait_task_start_disk_quiet）。宿主决定用哪种，这里不分辨游戏和设备。
        self._task_start_gate_mode: str = task_start_gate_mode
        # 截止时刻到了由定时器线程置位并 post_stop；主线程看到它就截图、按超时收尾。
        # 不复用 _stop_requested：那个表示「用户取消」，取消不截图也不算失败。
        self._run_deadline_at: float | None = run_deadline_at
        self._deadline_hit: threading.Event = threading.Event()
        self._deadline_timer: threading.Timer | None = None
        # 投递任务与超时定时器之间的互斥：定时器在锁内置位并看有没有任务在跑，
        # 主线程在锁内先看标志再投递。没有这把锁，定时器刚看完「没在跑」、主线程
        # 就把任务投出去，那个任务就没人停了。
        self._post_lock: threading.Lock = threading.Lock()
        self._task_in_flight: bool = False
        # 正在投递的任务名，与 _task_in_flight 同进同出；信号判定据此记下命中的是哪个任务。
        self._in_flight_task: str | None = None
        self._deadline_stop_posted: bool = False
        # 单任务时限（秒）。某个任务卡住时只停它、截图，后面的任务照常跑；0 表示不限。
        # 宿主按 Run.TaskTimeLimit / Run.TaskTimeLimitOverrides 换算后随 job 文件下发。
        self._task_time_limit_seconds: int = max(0, int(task_time_limit_seconds or 0))
        self._task_time_limit_overrides: dict[str, int] = {
            str(name): max(0, int(seconds))
            for name, seconds in (task_time_limit_overrides or {}).items()
        }
        self._task_deadline_task: str | None = None
        self._task_deadline_at: float | None = None
        self._task_deadline_limit_seconds: int = 0
        self._task_deadline_hit: threading.Event = threading.Event()
        self._task_deadline_timer: threading.Timer | None = None
        self._task_deadline_stop_posted: bool = False
        # 单任务时限到点后发起停止的定时器线程（它在里面等停止 job）。
        self._task_deadline_stop_thread: threading.Thread | None = None
        self._completed_tasks: list[str] = []
        # 完成的任务里被项目 pipeline 的 StopTask 中途停下的，记的是它在 completedTasks 里的
        # 下标（随结果回传 projectStoppedIndexes）：同一任务可以排多份，只记名字分不清是哪一份。
        self._project_stopped_indexes: list[int] = []
        # 投递中的任务执行过 StopTask 动作时记下那个节点名（回调线程写、主线程在任务回来后取），
        # 持 _signal_lock；每个任务投递前清掉。
        self._project_stop_node: str | None = None
        # 本轮正在处理的任务名（每个任务开始时设）：异常收尾时据此报 failedTask。
        # 没进入任务循环（初始化、启动画面等待失败）时为 None，不把原因挂到某个任务上。
        self._current_task_name: str | None = None
        # 项目声明的信号节点（attach.auto_mas），资源加载后扫描得到：节点名 → 声明。
        # 每个任务下发时强开它们（叠在任务自身与选项覆盖之后）。
        self._signal_specs: dict[str, MaaFWSignalSpec] = {}
        # binding 列不出节点时退回「命中时按节点名查 attach」：不强开，只判定。
        self._signal_lookup_on_hit: bool = False
        self._signal_lookup_cache: dict[str, MaaFWSignalSpec | None] = {}
        self._signal_unmatched_logged: set[tuple[str, tuple[str, ...]]] = set()
        # 回调线程判定到信号后置位（信号, 节点名），并在单独线程里 post_stop；
        # 主线程从 _wait_job 回来先看它，再看超时与脚本侧强停。
        self._signal_lock: threading.Lock = threading.Lock()
        self._signal_hit: tuple[str, str] | None = None
        self._signal_task: str | None = None
        self._signal_stop_thread: threading.Thread | None = None
        # 原地打转检测（Run.LoopGuard）。关闭时不建检测器、不喂事件、不扫豁免。
        # 回调线程持 _loop_guard_lock 喂事件；主线程每个任务投递前持同一把锁 reset()。
        # 判到卡死时记下（任务名, 判定）并在单独线程里 post_stop，主线程收尾。
        self._loop_guard_lock: threading.Lock = threading.Lock()
        self._loop_guard: MaaFWLoopGuard | None = (
            MaaFWLoopGuard(exempt=self._loop_guard_exempt)
            if loop_guard_enabled
            else None
        )
        # 项目在节点上写 "attach": {"auto_mas_loop_guard": false} 声明豁免；资源加载后
        # 与信号节点同一趟扫描收集，binding 列不出节点时退回命中时按名字查（带缓存）。
        self._loop_guard_exempt_nodes: set[str] = set()
        self._loop_guard_lookup_on_hit: bool = False
        self._loop_guard_lookup_cache: dict[str, bool] = {}
        self._loop_guard_hit: tuple[str, LoopGuardVerdict] | None = None
        self._loop_guard_stop_thread: threading.Thread | None = None
        self._loop_guard_error_logged: bool = False
        # 本次运行的实例标识：拼进 interface 声明的固定 agent identifier，防同一项目的
        # 两个脚本并行时抢同一个 socket（见 _run_agent_identifier）。
        self._run_instance_tag: str = uuid.uuid4().hex[:8]
        # 带去向（audience）/ 级别的日志出口，参数是（文案, audience 或 None, level），见
        # worker_protocol。worker 接上它；没接（本地直接构造 runner）时 _log 退回 send_log 只传文案。
        self._send_log_event: Callable[[str, str | None, str], None] | None = (
            send_log_event
        )

    @property
    def failure_screenshots(self) -> list[MaaFWFailureScreenshot]:
        return list(self._failure_screenshots)

    def _log(
        self, message: str, *, audience: str | None = None, level: str = LEVEL_INFO
    ) -> None:
        """发一条标了去向 / 级别的日志（文案照旧）；``audience`` 为 None 时由 worker 按文案规则判。"""

        if self._send_log_event is not None:
            self._send_log_event(message, audience, level)
        else:
            self.send_log(message)

    def _log_detail(self, message: str, *, level: str = LEVEL_INFO) -> None:
        """只进 ``.worker.log`` 的详情行（文案自带 ``DETAIL_LOG_PREFIX``）。"""

        self._log(message, audience=AUDIENCE_WORKER_LOG, level=level)

    def _ensure_initialized(self, device_config: MaaFWDeviceConfig) -> None:
        if self._initialized:
            return

        with self._record_stage(STAGE_RUNTIME):
            _ensure_maafw_global_init(Path(self.plan.path), self.send_log)
        # 先确认设备真的连得上，再去加载原生插件与资源。
        # 这两步对 M9A 这类项目要几秒并会载入 DLL，设备没起来时全是白做的功，
        # 失败还要再逐个拆掉。冷启动的模拟器可能要等几分钟，更不该让它压在
        # 已经初始化了一半的 MaaFramework 上。
        with self._record_stage(STAGE_DEVICE):
            self._preflight_device(device_config)
        with self._record_stage(STAGE_RESOURCE):
            self._load_native_plugins()
            self.resource = Resource()
            self.tasker = Tasker()
            self._install_resource_sink()
            self._load_resources()
            self._scan_signal_nodes()
        with self._record_stage(STAGE_CONTROLLER):
            self._connect_device(device_config)
        with self._record_stage(STAGE_AGENT):
            self._start_agents()
        self._initialized = True

    def _load_native_plugins(self) -> None:
        host = host_architecture()
        for path_info in self.plan.nativePluginPaths:
            plugin_path = Path(path_info.resolved)
            if not path_info.exists:
                raise RuntimeError(
                    f"MaaFW native plugin 路径不存在: {path_info.resolved}"
                )

            # Tasker.load_plugin accepts a library path, not an arbitrary
            # distribution directory.  Some releases (notably M9A) keep
            # static ``.lib`` import libraries beside the actual plugin DLL;
            # passing the whole directory makes MaaFW try to load both the
            # directory and the .lib files as Win32 libraries.  Resolve only
            # loadable DLLs while preserving explicit file entries in a
            # project manifest.
            if path_info.isFile:
                if plugin_path.suffix.casefold() != ".dll":
                    self.send_log(
                        f"MaaFW native plugin 路径未找到可加载 DLL，已跳过: {path_info.resolved}"
                    )
                    continue
                # 清单里显式写的文件是项目方的声明：架构不符不静默跳过，直接说清楚。
                # 文案带「架构，本机是 」，宿主据此不重试（ARCHITECTURE_MISMATCH_MARKERS）。
                architecture = detect_pe_architecture(plugin_path)
                if architecture is not None and architecture != host:
                    raise RuntimeError(
                        f"MaaFW native plugin 是 {architecture} 架构，本机是 {host}，"
                        f"无法加载: {path_info.resolved}（项目清单 nativePluginPaths "
                        "显式声明了这个文件，请换成本机架构的发行包）"
                    )
                self._load_native_plugin(path_info.resolved, architecture, host)
                continue

            candidates = (
                sorted(
                    (item for item in plugin_path.rglob("*.dll") if item.is_file()),
                    key=lambda item: str(item).casefold(),
                )
                if path_info.isDir
                else []
            )
            if not candidates:
                self.send_log(
                    f"MaaFW native plugin 路径未找到可加载 DLL，已跳过: {path_info.resolved}"
                )
                continue

            # 发行包常在 plugins/ 下同时带 win-arm64 与 win-x64，按名字排 arm64 在前；
            # 别的架构的 DLL 必然加载失败，读得出架构且与本机不符的跳过，读不出的照旧尝试。
            loadable: list[tuple[Path, str | None]] = []
            skipped: dict[tuple[Path, str], list[Path]] = {}
            for candidate in candidates:
                architecture = detect_pe_architecture(candidate)
                if architecture is not None and architecture != host:
                    skipped.setdefault((candidate.parent, architecture), []).append(
                        candidate
                    )
                else:
                    loadable.append((candidate, architecture))
            for (directory, architecture), files in skipped.items():
                shown = (
                    self._plugin_display_path(files[0])
                    if len(files) == 1
                    else f"{self._plugin_display_path(directory)}\\ 下 {len(files)} 个 DLL"
                )
                self.send_log(
                    f"已跳过其他架构的原生插件：{shown}（{architecture}，本机 {host}）"
                )
            if not loadable:
                self.send_log(
                    f"MaaFW native plugin 路径下的 DLL 都不是本机（{host}）架构，"
                    f"未找到可加载 DLL，已跳过: {path_info.resolved}"
                )
                continue

            for candidate, architecture in loadable:
                self._load_native_plugin(str(candidate), architecture, host)

    def _load_native_plugin(
        self, plugin: str, architecture: str | None, host: str
    ) -> None:
        if Tasker.load_plugin(plugin) is False:
            described = f"插件架构 {architecture}" if architecture else "插件架构未知"
            raise RuntimeError(
                f"MaaFW native plugin 加载失败: {plugin}（{described}，本机 {host}）"
            )
        self.send_log(f"已加载 MaaFW native plugin: {plugin}")

    def _plugin_display_path(self, path: Path) -> str:
        """插件路径按项目根给相对路径（日志短一些）；不在项目根下就给原路径。"""

        try:
            return str(path.relative_to(Path(self.plan.path)))
        except ValueError:
            return str(path)

    def run(self, device_config: MaaFWDeviceConfig) -> MaaFWRunResult:
        self._stop_requested.clear()
        self._external_stop_seen.clear()
        self._deadline_hit.clear()
        self._deadline_stop_posted = False
        self._task_deadline_hit.clear()
        self._task_deadline_stop_posted = False
        self._task_deadline_stop_thread = None
        self._failure_screenshots = []
        self._completed_tasks = []
        self._project_stopped_indexes = []
        self._current_task_name = None
        with self._signal_lock:
            self._signal_hit = None
            self._signal_task = None
            self._signal_stop_thread = None
            self._project_stop_node = None
        with self._loop_guard_lock:
            self._loop_guard_hit = None
            self._loop_guard_stop_thread = None
        self._start_deadline_timer()
        try:
            self._ensure_initialized(device_config)
            if self._task_start_not_before is not None:
                # 只在宿主给了最早下发时刻（游戏本轮刚起来）时才有这一段
                with self._record_stage(STAGE_START_GATE):
                    self._wait_task_start_gate()
            else:
                self._wait_task_start_gate()
            completed_tasks = self._run_tasks()
            signal_hit = self._signal_hit
            if signal_hit is not None:
                signal, signal_node = signal_hit
                return MaaFWRunResult(
                    success=False,
                    projectName=self.plan.projectName,
                    controllerName=self.plan.controllerName,
                    resourceName=self.plan.resourceName,
                    completedTasks=completed_tasks,
                    projectStoppedIndexes=list(self._project_stopped_indexes),
                    failedTask=self._signal_task,
                    errorMessage=SIGNAL_MESSAGES[signal],
                    failureScreenshots=self.failure_screenshots,
                    signal=signal,
                    signalNode=signal_node,
                )
            if self._failed_task_errors:
                first_failed_task = self._failed_task_errors[0].name
                if len(self._failed_task_errors) == 1:
                    # 只有一个任务失败时不带任务名——宿主侧已经拼上了任务标签，
                    # 再带一次就成了「拜访好友：任务执行失败：VisitFriends: ...」。
                    error_message = self._failed_task_errors[0].diagnostic
                else:
                    error_message = "；".join(
                        f"{failed.name}: {failed.diagnostic}"
                        for failed in self._failed_task_errors[:3]
                    )
                    if len(self._failed_task_errors) > 3:
                        error_message += (
                            f"；另有 {len(self._failed_task_errors) - 3} 个任务失败"
                        )
                return MaaFWRunResult(
                    success=False,
                    projectName=self.plan.projectName,
                    controllerName=self.plan.controllerName,
                    resourceName=self.plan.resourceName,
                    completedTasks=completed_tasks,
                    projectStoppedIndexes=list(self._project_stopped_indexes),
                    failedTask=first_failed_task,
                    errorMessage=error_message,
                    userMessage=self._build_failed_tasks_user_message(),
                    failureScreenshots=self.failure_screenshots,
                )
            return MaaFWRunResult(
                success=True,
                projectName=self.plan.projectName,
                controllerName=self.plan.controllerName,
                resourceName=self.plan.resourceName,
                completedTasks=completed_tasks,
                projectStoppedIndexes=list(self._project_stopped_indexes),
            )
        except Exception as exc:
            self._close_task_record(exc)
            # 用「正在处理的任务」而不是「已完成数」当下标：前面有任务失败后继续过、
            # 或收尾任务被放过时，已完成数会比实际位置少，指到前面的任务上。
            # 初始化阶段失败时还没有任务，为 None。
            failed_task = self._current_task_name
            # 异常原文回显只进 .worker.log：界面上有整理过的失败说明
            self._log(
                f"MaaFW 任务执行失败: {exc}",
                audience=AUDIENCE_WORKER_LOG,
                level=LEVEL_ERROR,
            )
            user_message = exc.user_message if isinstance(exc, MaaFWTaskError) else None
            if user_message:
                # 中止本轮之前已经有任务失败过（失败后继续的那些）：一并点名，
                # 不然报告里只剩最后这一条。
                labels = {
                    task.name: _task_display_name(task) for task in self.plan.tasks
                }
                earlier = [
                    labels.get(item.name, item.name)
                    for item in self._failed_task_errors
                    if item.name != failed_task
                ]
                if earlier:
                    user_message += (
                        f"；此前另有 {len(earlier)} 个任务失败：" + "、".join(earlier)
                    )
            return MaaFWRunResult(
                success=False,
                projectName=self.plan.projectName,
                controllerName=self.plan.controllerName,
                resourceName=self.plan.resourceName,
                completedTasks=self._completed_task_names(),
                projectStoppedIndexes=list(self._project_stopped_indexes),
                failedTask=failed_task,
                errorMessage=str(exc),
                userMessage=user_message,
                failureScreenshots=self.failure_screenshots,
                timedOut=isinstance(exc, MaaFWRunTimeoutError),
                resourceFailure=(
                    MaaFWResourceFailure(kind=exc.kind, path=exc.path)
                    if isinstance(exc, MaaFWResourceLoadError)
                    else None
                ),
            )
        finally:
            self._close_task_record()
            self._cancel_task_deadline_timer()
            self._cancel_deadline_timer()
            self._join_signal_stop()
            self._join_loop_guard_stop()

    def _emit_record(
        self, event: MaaFWStageEvent | MaaFWTaskStartEvent | MaaFWTaskEndEvent
    ) -> None:
        """推一条结构化运行记录事件（旁路：出错只吞掉，不影响运行）。"""

        with suppress(Exception):
            self.send_record(event.model_dump(mode="json"))

    @contextmanager
    def _record_stage(self, stage: str) -> Iterator[None]:
        """包住一个初始化阶段：开始、结束各推一条，异常穿出时记这一步失败。"""

        self._emit_record(MaaFWStageEvent(stage=stage, state="begin", at=time.time()))
        ok = False
        try:
            yield
            ok = True
        finally:
            self._emit_record(
                MaaFWStageEvent(stage=stage, state="end", ok=ok, at=time.time())
            )

    def _record_task_started(self, index: int, task: MaaFWTaskRunPlan) -> None:
        self._close_task_record()
        self._record_task = (index, task.name)
        self._record_outcome = None
        self._emit_record(
            MaaFWTaskStartEvent(
                index=index,
                total=len(self.plan.tasks),
                name=task.name,
                label=_task_display_name(task),
                at=time.time(),
            )
        )

    def _mark_task_outcome(
        self, outcome: str, category: str | None = None, *, counted: bool = True
    ) -> None:
        """当前任务的结局由收尾分支判定后记下；task_end 等任务真正收尾时再发。"""

        if self._record_task is not None:
            self._record_outcome = (outcome, category, counted, time.time())

    def _refine_task_category(self, category: str) -> None:
        """已判定的结局不变，只把类别换成更具体的（游戏没起来、agent 已退出）；
        这两种都会结束本轮，所以一律计入本轮失败。"""

        if self._record_task is None:
            return
        outcome, _, _, at = self._record_outcome or (
            OUTCOME_FAILED,
            None,
            True,
            time.time(),
        )
        self._record_outcome = (outcome, category, True, at)

    def _count_task_outcome(self) -> None:
        """收尾任务停止没生效、从放过升级成结束本轮时：结局、类别和时刻不变，改为计入
        本轮失败。不调的话记录仍写「不计入失败」，尝试类别也会落成泛化的任务失败。"""

        if self._record_task is None or self._record_outcome is None:
            return
        outcome, category, _, at = self._record_outcome
        self._record_outcome = (outcome, category, True, at)

    def _close_task_record(self, error: BaseException | None = None) -> None:
        """发出当前任务的 task_end。收尾分支没判定过的，按穿出的异常归类。"""

        if self._record_task is None:
            return
        index, name = self._record_task
        self._record_task = None
        recorded, self._record_outcome = self._record_outcome, None
        if recorded is None:
            now = time.time()
            if self._stop_requested.is_set():
                recorded = (OUTCOME_STOPPED, CATEGORY_USER_STOPPED, True, now)
            elif isinstance(error, MaaFWRunTimeoutError):
                recorded = (OUTCOME_TIMEOUT, CATEGORY_RUN_TIMEOUT, True, now)
            else:
                recorded = (OUTCOME_FAILED, CATEGORY_TASK_FAILED, True, now)
        outcome, category, counted, at = recorded
        self._emit_record(
            MaaFWTaskEndEvent(
                index=index,
                name=name,
                outcome=outcome,
                category=category,
                counted=counted,
                at=at,
            )
        )

    def _start_deadline_timer(self) -> None:
        """到宿主给的截止时刻就停掉当前任务。

        宿主以前是到点直接 terminate 整个 worker：controller 随进程一起没了，卡在
        哪一屏没人知道，已完成的任务也带不回去。现在由 worker 自己在同一时刻
        post_stop，主线程从 `_wait_job` 里出来后截图、按超时收尾并正常回传结果；
        宿主只在 worker 没能及时停下时才强杀。截止时刻已过时定时器立即触发。
        """

        self._cancel_deadline_timer()
        deadline_at = self._run_deadline_at
        if deadline_at is None:
            return
        timer = threading.Timer(
            max(0.0, deadline_at - time.time()), self._on_run_deadline
        )
        timer.name = "maafw-run-deadline"
        timer.daemon = True
        self._deadline_timer = timer
        timer.start()

    def _cancel_deadline_timer(self) -> None:
        timer = self._deadline_timer
        self._deadline_timer = None
        if timer is not None:
            timer.cancel()

    def _on_run_deadline(self) -> None:
        # 定时器线程里只做两件事：置位、让正在跑的任务停下。截图与收尾都在主线程，
        # 那里 controller 的使用方式和普通任务失败完全一样。
        with self._post_lock:
            # 单任务定时器被截到整轮截止时刻时，两个定时器同一时刻各转来一次；
            # 只认第一次，否则超时日志打两遍、post_stop 也发两次。
            if self._deadline_hit.is_set():
                return
            self._deadline_hit.set()
            in_flight = self._task_in_flight
        if self._stop_requested.is_set():
            return
        if not in_flight:
            self._log(f"{RUN_TIMEOUT_MESSAGE}，不再投递后续任务", level=LEVEL_WARNING)
            return
        self._log(f"{RUN_TIMEOUT_MESSAGE}，正在停止当前任务并截图", level=LEVEL_WARNING)
        self._deadline_stop_posted = True
        try:
            self._post_self_stop()
        except Exception as exc:
            self.send_log(f"超时停止 MaaFW tasker 失败: {exc}")

    def _raise_if_deadline_hit(
        self, task_name: str | None = None, *, only_if_stopped: bool = False
    ) -> None:
        """截止时刻到了就按超时收尾；给了任务名就先截一张当前画面。

        ``only_if_stopped``：任务刚从 ``_wait_job`` 回来时用。定时器若是在它跑完之后
        才触发（没有为它 post_stop），这个任务就是真的做完了，应记完成，超时留到
        下一次投递前再抛；否则一个已完成的任务会被记成「最后停在」并重做。
        """

        if not self._deadline_hit.is_set():
            return
        if only_if_stopped and not self._deadline_stop_posted:
            return
        if task_name is not None:
            self._capture_failure_screenshot(task_name, kind="timeout")
        raise MaaFWRunTimeoutError(RUN_TIMEOUT_MESSAGE)

    def _task_deadline_seconds(self, task: MaaFWTaskRunPlan) -> int:
        """这个任务的单任务时限（秒）：按任务名覆盖优先，0 表示不限。"""

        if task.name in self._task_time_limit_overrides:
            return self._task_time_limit_overrides[task.name]
        return self._task_time_limit_seconds

    def _start_task_deadline_timer(self, task: MaaFWTaskRunPlan) -> None:
        """给刚投递的任务起单任务定时器。

        调用方必须持有 _post_lock：定时器到点要能确定「这个任务正在跑」，投递与
        置位（_set_task_in_flight）必须在同一把锁里，否则卡住的任务没人停。
        """

        self._cancel_task_deadline_timer()
        self._task_deadline_hit.clear()
        self._task_deadline_stop_posted = False
        self._task_deadline_task = task.name
        seconds = self._task_deadline_seconds(task)
        self._task_deadline_limit_seconds = seconds
        self._task_deadline_at = None
        if seconds <= 0:
            return
        deadline_at = time.time() + seconds
        if self._run_deadline_at is not None:
            # 整轮截止更早时按整轮收尾，别让任务级定时器先把停止投出去。
            deadline_at = min(deadline_at, self._run_deadline_at)
        self._task_deadline_at = deadline_at
        timer = threading.Timer(
            max(0.0, deadline_at - time.time()), self._on_task_deadline
        )
        timer.name = "maafw-task-deadline"
        timer.daemon = True
        self._task_deadline_timer = timer
        timer.start()

    def _cancel_task_deadline_timer(self) -> None:
        timer = self._task_deadline_timer
        self._task_deadline_timer = None
        if timer is not None:
            timer.cancel()

    def _on_task_deadline(self) -> None:
        # 与 _on_run_deadline 一样，定时器线程里只置位并让正在跑的任务停下，
        # 截图与收尾都回主线程做。
        if self._run_deadline_at is not None and (
            self._task_deadline_at is None
            or self._run_deadline_at <= self._task_deadline_at
        ):
            self._on_run_deadline()
            return
        with self._post_lock:
            # 上一个任务的定时器可能已触发、正等这把锁：任务名对不上就当场作废，
            # 否则它会把接下来投递的那个任务停掉。
            stale = self._in_flight_task != self._task_deadline_task
            if not self._task_in_flight or stale:
                return
            # 先记线程再置位：主线程看到超时时一定也看得到这个线程，不会在停止
            # 还没发出时就投下一个任务、再被它停掉。
            self._task_deadline_stop_thread = threading.current_thread()
            self._task_deadline_hit.set()
        if self._stop_requested.is_set():
            return
        self._log(
            f"{TASK_TIMEOUT_MESSAGE}，正在停止当前任务并截图", level=LEVEL_WARNING
        )
        self._task_deadline_stop_posted = True
        try:
            self._post_self_stop()
        except Exception as exc:
            self.send_log(f"超时停止 MaaFW tasker 失败: {exc}")

    def _handle_task_deadline(
        self, task: MaaFWTaskRunPlan, index: int
    ) -> Literal["next", "skip_rest"] | None:
        """本任务被单任务时限停掉时收尾。

        返回 None 表示没超时；``"next"`` 让调用方跳到下一个任务；``"skip_rest"`` 让调用方
        结束本轮（不计入失败）。

        计划里的第一个任务超时直接按失败结束本轮：它往往是前置任务（M9A 特调的
        第一个任务是受管的「启动游戏」），前置都没做完，后面的任务没有意义。看的是
        计划位置而不是「还没有任务完成」——第一个任务失败后第二个超时照样继续。

        特调声明的关键任务（``abortRoundMessage``，如 M9A 的切换账号）超时同样结束本轮，
        报它声明的那句话。特调声明的收尾任务（``nonFatalMessage``，如 M9A 的关闭游戏）
        超时只截图、记一行，不计入本轮失败；停下时恰好又被脚本侧强停，就跳过本轮剩余
        任务（``_nonfatal_script_stopped``），同样不计入失败。例外：收尾任务排在中间时
        要先等停止生效才能投下一个任务，等满 ``TASK_STOP_SETTLE_SECONDS`` 仍停不下来
        就不再放过，结束本轮并计入失败；排在队尾时不等。

        其余任务超时记一条任务失败再继续：整轮按普通任务失败结算（不算成功、带超时
        截图进失败通知），宿主照常重试。
        """

        if not self._task_deadline_hit.is_set():
            return None
        self._mark_task_outcome(
            OUTCOME_TIMEOUT, CATEGORY_TASK_TIMEOUT, counted=not task.nonFatalMessage
        )
        self._capture_failure_screenshot(task.name, kind="timeout")
        limit_text = _format_task_limit(self._task_deadline_limit_seconds)
        display_name = _task_display_name(task)
        not_settled = MaaFWTaskError(
            f"{TASK_TIMEOUT_MESSAGE}（限制 {limit_text}），停止后 "
            f"{TASK_STOP_SETTLE_SECONDS:.0f} 秒仍未停下，本轮剩余任务已跳过: "
            f"{display_name}",
            user_message=(
                f"{display_name}：{TASK_TIMEOUT_MESSAGE}（限制 {limit_text}），停止后 "
                f"{TASK_STOP_SETTLE_SECONDS:.0f} 秒仍未停下，本轮剩余任务已跳过"
            ),
        )
        if task.nonFatalMessage:
            self._raise_if_game_launch_failed(
                display_name, f"{TASK_TIMEOUT_MESSAGE}（限制 {limit_text}）"
            )
            # 放过之前同样等停止生效：收尾任务排在中间时下一个任务紧接着投递，
            # tasker 没空闲会被拒（task_id=0）。排在队尾时后面没有要投的，不等，
            # 免得停不下来反把本轮判成失败
            has_next = index + 1 < len(self.plan.tasks)
            if has_next and not self._wait_task_deadline_stop():
                # 停不下来就不再放过、结束本轮，记录跟着计入失败
                self._count_task_outcome()
                raise not_settled
            if has_next and self._nonfatal_script_stopped(
                task, f"{TASK_TIMEOUT_MESSAGE}（限制 {limit_text}）"
            ):
                return "skip_rest"
            # 特调声明的收尾任务：截图、记一行，不算本轮失败
            stopped = "已停止并继续后续任务" if has_next else "已停止"
            self._log(
                f"{TASK_TIMEOUT_MESSAGE}（限制 {limit_text}），{stopped}: "
                f"{display_name}；{task.nonFatalMessage}",
                level=LEVEL_WARNING,
            )
            return "next"
        if index == 0 or task.abortRoundMessage:
            reason = f"{TASK_TIMEOUT_MESSAGE}（限制 {limit_text}）"
            user_reason = f"{task.abortRoundMessage or display_name}：{reason}"
            if task.abortRoundMessage:
                reason = f"{task.abortRoundMessage}：{reason}"
            raise MaaFWTaskError(
                f"{reason}，本轮已结束: {display_name}",
                user_message=f"{user_reason}，{self._round_end_phrase(index)}",
            )
        if not self._wait_task_deadline_stop():
            raise not_settled
        self._failed_task_errors.append(
            _FailedTask(
                name=task.name,
                diagnostic=f"{TASK_TIMEOUT_MESSAGE}（限制 {limit_text}）",
                reason=f"{TASK_TIMEOUT_MESSAGE}（限制 {limit_text}）",
            )
        )
        # 与普通任务失败同一口径：最后一个任务不说「继续后续任务」。
        if index + 1 < len(self.plan.tasks):
            self._log(
                f"{TASK_TIMEOUT_MESSAGE}（限制 {limit_text}），已停止并继续后续任务: "
                f"{display_name}",
                level=LEVEL_WARNING,
            )
        else:
            self._log(
                f"{TASK_TIMEOUT_MESSAGE}（限制 {limit_text}），已停止: {display_name}",
                level=LEVEL_WARNING,
            )
        return "next"

    def _nonfatal_script_stopped(self, task: MaaFWTaskRunPlan, reason: str) -> bool:
        """收尾任务被我们自己停下（单任务时限、原地打转）时，脚本侧是不是也强停了。

        是的话记两行（我们停下的原因、脚本侧强停跳过剩余任务）并返回 True，调用方结束
        本轮、不计入失败——与没超时时被脚本侧强停同一口径。

        只看 ``_external_stop_seen``，不能用 ``_external_stop_active``：它会同步查
        ``tasker.stopping``，而我们自己的 post_stop 同样让它为 true，自停会被当成外停。
        事件标志靠 ``_post_self_stop`` 的记账区分两者：自己发的停止先计数，通知来了抵掉，
        抵不掉的才是脚本侧的。调用前我们自己的那次 post_stop 必须已返回（已计数）。通知
        比 job.wait() 晚到，所以最多等 ``NONFATAL_SCRIPT_STOP_NOTICE_SECONDS``。
        """

        if self._stop_requested.is_set():
            return False
        if not self._external_stop_seen.wait(
            timeout=NONFATAL_SCRIPT_STOP_NOTICE_SECONDS
        ):
            return False
        if self._stop_requested.is_set():
            return False
        display_name = _task_display_name(task)
        self.send_log(f"{reason}，已停止: {display_name}")
        self.send_log(
            f"任务被脚本侧强制停止，本轮剩余任务已跳过: "
            f"{display_name}；{task.nonFatalMessage}"
        )
        return True

    def _wait_task_deadline_stop(self) -> bool:
        """等单任务时限发出的停止真正生效；最多等 ``TASK_STOP_SETTLE_SECONDS``。

        post_stop 一发出，当前任务的 job.wait() 就立即返回，任务本身还在跑完手上那个
        节点，tasker 没空闲前投递一律被拒（task_id=0）。定时器线程在 ``_post_self_stop``
        里等停止 job，那个 job 排在当前任务之后，它返回就是停止生效；之后 tasker 还要
        收个尾才空闲，所以再看一次 ``running``。返回 False 表示等满也没停下。
        等的时候整轮时限到点就直接按整轮超时收尾，不再说「继续后续任务」。
        """

        return self._wait_self_stop_settled(lambda: self._task_deadline_stop_thread)

    def _wait_self_stop_settled(
        self, stop_thread: Callable[[], threading.Thread | None]
    ) -> bool:
        """等我们自己发起的停止（单任务时限、原地打转）真正生效，tasker 空闲下来。

        先等发起停止的线程结束（它在里面等停止 job），再看 ``tasker.running``；最多等
        ``TASK_STOP_SETTLE_SECONDS``，返回 False 表示等满也没停下。
        """

        give_up_at = time.monotonic() + TASK_STOP_SETTLE_SECONDS
        while True:
            self._raise_if_deadline_hit()
            thread = stop_thread()
            busy = thread is not None and thread.is_alive()
            if not busy and self.tasker is not None:
                try:
                    busy = bool(self.tasker.running)
                except Exception:
                    busy = False
            if not busy:
                return True
            if time.monotonic() >= give_up_at:
                return False
            if self._stop_requested.wait(timeout=TASK_STOP_SETTLE_POLL_SECONDS):
                raise RuntimeError("MaaFW 任务已停止")

    def _handle_loop_guard(
        self, task: MaaFWTaskRunPlan, index: int
    ) -> Literal["next", "skip_rest"] | None:
        """本任务被原地打转检测停掉时收尾；返回值同 ``_handle_task_deadline``。

        口径与 ``_handle_task_deadline`` 完全一致：受启动保护的第一个任务或特调声明的关键
        任务（``abortRoundMessage``）结束本轮，收尾任务（``nonFatalMessage``）放过（恰好
        又被脚本侧强停时跳过剩余任务；排在中间且等满仍停不下来时结束本轮并计入失败），
        其余记一条任务失败再继续。必须早于
        ``_external_stop_active``：停止是我们自己 post_stop 的，tasker 的 stopping 会置位，
        晚了就被当成脚本侧强停、跳过本轮剩余任务。
        """

        with self._loop_guard_lock:
            hit = self._loop_guard_hit
            self._loop_guard_hit = None
        if hit is None:
            return None
        self._join_loop_guard_stop()
        _, verdict = hit
        self._mark_task_outcome(
            OUTCOME_LOOP, CATEGORY_LOOP_GUARD, counted=not task.nonFatalMessage
        )
        self._capture_failure_screenshot(task.name, kind=LOOP_GUARD_SCREENSHOT_KIND)
        reason = _format_loop_guard_reason(verdict)
        display_name = _task_display_name(task)
        has_next = index + 1 < len(self.plan.tasks)
        # 与单任务时限同一口径：要接着投下一个任务时先等停止真正生效，tasker 没空闲
        # 会以 task_id=0 拒掉下一个任务，再被当成脚本侧强停跳过本轮剩余任务。
        # 结束本轮或排在队尾时不等。
        not_settled = MaaFWTaskError(
            f"{reason}，停止后 {TASK_STOP_SETTLE_SECONDS:.0f} 秒仍未停下，"
            f"本轮剩余任务已跳过: {display_name}",
            user_message=(
                f"{display_name}：{reason}，停止后 {TASK_STOP_SETTLE_SECONDS:.0f} 秒仍未停下，"
                "本轮剩余任务已跳过"
            ),
        )
        if task.nonFatalMessage:
            self._raise_if_game_launch_failed(display_name, reason)
            if has_next and not self._wait_self_stop_settled(
                lambda: self._loop_guard_stop_thread
            ):
                # 停不下来就不再放过、结束本轮，记录跟着计入失败
                self._count_task_outcome()
                raise not_settled
            if has_next and self._nonfatal_script_stopped(task, reason):
                return "skip_rest"
            # 特调声明的收尾任务：截图、记一行，不算本轮失败
            stopped = "已停止并继续后续任务" if has_next else "已停止"
            self.send_log(
                f"{reason}，{stopped}: {display_name}；{task.nonFatalMessage}"
            )
            return "next"
        if index == 0 or task.abortRoundMessage:
            user_reason = f"{task.abortRoundMessage or display_name}：{reason}"
            if task.abortRoundMessage:
                reason = f"{task.abortRoundMessage}：{reason}"
            raise MaaFWTaskError(
                f"{reason}，本轮已结束: {display_name}",
                user_message=f"{user_reason}，{self._round_end_phrase(index)}",
            )
        if has_next and not self._wait_self_stop_settled(
            lambda: self._loop_guard_stop_thread
        ):
            raise not_settled
        self._failed_task_errors.append(
            _FailedTask(name=task.name, diagnostic=reason, reason=reason)
        )
        if has_next:
            self.send_log(f"{reason}，已停止并继续后续任务: {display_name}")
        else:
            self.send_log(f"{reason}，已停止: {display_name}")
        return "next"

    def _raise_if_game_launch_failed(
        self,
        display_name: str,
        message: str,
        cause: BaseException | None = None,
    ) -> None:
        """这个任务里有致命控制器动作（``start_app``）失败时按「游戏未能启动」结束本轮。

        特调声明的收尾任务（``nonFatalMessage``）的各条放过路径（失败、超时、打转、被脚本侧
        强停）都要先过这一关：游戏都没起来，不能因为放过把本轮判成成功。
        """

        fatal = sorted(self._failed_controller_actions & FATAL_CONTROLLER_ACTIONS)
        if not fatal:
            return
        self._refine_task_category(CATEGORY_GAME_LAUNCH_FAILED)
        error = MaaFWTaskError(
            f"游戏未能启动（{'、'.join(fatal)} 失败），本轮剩余任务已跳过: "
            f"{display_name}: {message}",
            user_message=(
                f"{display_name}：游戏未能启动（{'、'.join(fatal)} 失败），"
                "本轮剩余任务已跳过"
            ),
        )
        if cause is not None:
            raise error from cause
        raise error

    def _exited_agent(self) -> tuple[str, int] | None:
        """运行中退出了的 agent 子进程（名字, 退出码）；都还活着时返回 None。"""

        for process in self.agent_processes:
            try:
                exit_code = process.poll()
            except Exception:
                continue
            if exit_code is not None:
                label = self._agent_labels.get(process.pid, str(process.pid))
                return label, exit_code
        return None

    def _raise_if_agent_exited(
        self, display_name: str, message: str, cause: BaseException | None = None
    ) -> None:
        """任务失败时 agent 子进程已经退出：结束本轮，交给宿主重试。

        连上之后 agent 崩溃（Python 异常退出、Go agent panic、被杀软拦掉），后面用到
        自定义识别 / 动作的节点全部会失败，接着跑只是逐个白等、报一串节点名；宿主重试
        会换新 worker 起新 agent。
        """

        exited = self._exited_agent()
        if exited is None:
            return
        self._refine_task_category(CATEGORY_AGENT_EXITED)
        label, exit_code = exited
        error = MaaFWTaskError(
            f"Agent 进程已退出（{label}, exit={exit_code}），本轮剩余任务已跳过: "
            f"{display_name}: {message}",
            user_message=(
                f"{display_name}：Agent 进程已退出（{label}，退出码 {exit_code}），"
                "本轮剩余任务已跳过"
            ),
        )
        if cause is not None:
            raise error from cause
        raise error

    def _loop_guard_exempt(self, name: str) -> bool:
        """节点是否声明了不做原地打转检测（检测器自己还会按节点名缓存）。"""

        if name in self._loop_guard_exempt_nodes:
            return True
        if not self._loop_guard_lookup_on_hit:
            return False
        if name in self._loop_guard_lookup_cache:
            return self._loop_guard_lookup_cache[name]
        exempt = False
        resource = self.resource
        if resource is not None:
            try:
                exempt = parse_loop_guard_exempt(resource.get_node_data(name))
            except Exception:
                exempt = False
        self._loop_guard_lookup_cache[name] = exempt
        return exempt

    def _on_loop_guard_notification(self, message: str, details: Any) -> None:
        """把节点通知喂给原地打转检测；判到卡死时置位并在单独线程里停掉当前任务。

        与 ``_on_signal_notification`` 同一个做法：这是框架的回调线程，不能在这里等
        post_stop 的 job，截图与收尾留给主线程（``_handle_loop_guard``）。
        """

        guard = self._loop_guard
        if guard is None or not message.startswith(
            ("Node.Recognition.", "Node.PipelineNode.")
        ):
            return
        thread: threading.Thread | None = None
        task_name: str | None = None
        with self._loop_guard_lock:
            verdict = guard.feed(message, details)
            if verdict is None:
                return
            if verdict.kind == "stuck":
                with self._signal_lock:
                    if self._task_in_flight and self._signal_hit is None:
                        task_name = self._in_flight_task
                if (
                    task_name is not None
                    and self._loop_guard_hit is None
                    and not self._stop_requested.is_set()
                    and not self._deadline_hit.is_set()
                    and not self._task_deadline_hit.is_set()
                ):
                    self._loop_guard_hit = (task_name, verdict)
                    thread = threading.Thread(
                        target=self._post_loop_guard_stop,
                        name="maafw-loop-guard-stop",
                        daemon=True,
                    )
                    self._loop_guard_stop_thread = thread
                    # 锁内启动：主线程拿到命中标记时线程一定已经在跑，join 才等得到它。
                    thread.start()
        if verdict.kind == "unsupported":
            self._log_detail(
                f"{DETAIL_LOG_PREFIX}原地打转检测：MaaFramework 通知缺少所需字段"
                f"（{verdict.detail}），本次运行不做检测"
            )
            return
        summary = _format_loop_guard_detail(verdict)
        if verdict.kind == "warn":
            self._log_detail(
                f"{DETAIL_LOG_PREFIX}疑似原地打转：{summary}", level=LEVEL_WARNING
            )
            return
        if thread is None:
            self._log_detail(
                f"{DETAIL_LOG_PREFIX}判定原地打转时没有可停止的任务，已忽略：{summary}"
            )
            return
        self._log_detail(
            f"{DETAIL_LOG_PREFIX}判定原地打转：{summary}", level=LEVEL_WARNING
        )
        self._log(
            f"{_format_loop_guard_reason(verdict)}，正在停止当前任务并截图",
            level=LEVEL_WARNING,
        )

    def _post_loop_guard_stop(self) -> None:
        try:
            self._post_self_stop()
        except Exception as exc:
            self.send_log(f"停止 MaaFW tasker 失败: {exc}")

    def _join_loop_guard_stop(self) -> None:
        thread = self._loop_guard_stop_thread
        if thread is None or thread is threading.current_thread():
            return
        with suppress(RuntimeError):
            thread.join(timeout=SIGNAL_STOP_JOIN_SECONDS)

    def cleanup(self) -> None:
        self._stop_requested.set()
        if self.tasker is not None:
            try:
                _ensure_maafw_client_library_mode()
                if self.tasker.running:
                    self._post_self_stop()
            except Exception as exc:
                self.send_log(f"停止 MaaFW tasker 失败: {exc}")

    def shutdown(self) -> None:
        self._stop_requested.set()
        self._cancel_deadline_timer()
        try:
            _ensure_maafw_client_library_mode()
            self.cleanup()
        finally:
            for agent_client in self.agent_clients:
                try:
                    agent_client.disconnect()
                except Exception as exc:
                    self.send_log(f"断开 AgentClient 失败: {exc}")

            for process in self.agent_processes:
                try:
                    if process.poll() is not None:
                        continue
                    process.terminate()
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    try:
                        process.kill()
                        process.wait(timeout=3)
                    except Exception as exc:
                        self.send_log(f"强制结束 agent 进程失败: {exc}")
                except Exception as exc:
                    self.send_log(f"结束 agent 进程失败: {exc}")

            for process in self.agent_processes:
                stdout = process.stdout
                if stdout is None:
                    continue
                try:
                    stdout.close()
                except Exception:
                    pass

            for thread in self.agent_output_threads:
                try:
                    thread.join(timeout=0.5)
                except RuntimeError:
                    pass

            self.agent_clients.clear()
            self.agent_processes.clear()
            self.agent_output_threads.clear()
            self.event_sinks.clear()
            self.controller = None
            self.resource = None
            self.tasker = None
            self._initialized = False

    def _load_resources(self) -> None:
        for path_info in self.plan.resource.paths:
            self._load_resource_bundle(path_info)
        # PI v2.6.0：hash 只基于 resource.path，必须在加载 attach_resource_path 之前比对
        # （MFAA / MXU / CFA 同口径）。
        self._check_resource_hash()
        for path_info in self.plan.resource.attachedPaths:
            self._load_resource_bundle(path_info)

    def _scan_signal_nodes(self) -> None:
        """资源加载完后找出声明了 ``attach.auto_mas`` 的节点（见 run_signal.py）。

        扫到的节点在每个任务下发时由 ``_task_pipeline_override`` 强开（``auto_mas`` 就是
        项目作者声明「在 MAS 下启用」，项目自带的开关只对其他外壳有效）。回调里只查字典。
        binding 列不出节点（没有 ``node_list``）时不扫、不强开，退回命中时按节点名查
        （结果缓存）；连 ``get_node_data`` 都没有就不识别信号。都只记日志，不影响运行。
        """

        self._signal_specs = {}
        self._signal_lookup_on_hit = False
        self._signal_lookup_cache = {}
        # 原地打转检测的豁免节点（attach.auto_mas_loop_guard: false）同一趟收集，仅开启时。
        collect_exempt = self._loop_guard is not None
        self._loop_guard_exempt_nodes = set()
        self._loop_guard_lookup_on_hit = False
        self._loop_guard_lookup_cache = {}
        resource = self.resource
        get_node_data = getattr(resource, "get_node_data", None)
        if not callable(get_node_data):
            self._log_detail(
                f"{DETAIL_LOG_PREFIX}MaaFW binding 没有 get_node_data，不识别项目声明的"
                "维护 / 更新信号节点"
            )
            return
        started = time.perf_counter()
        try:
            names = list(resource.node_list)
        except Exception as exc:
            self._signal_lookup_on_hit = True
            self._loop_guard_lookup_on_hit = collect_exempt
            self._log_detail(
                f"{DETAIL_LOG_PREFIX}MaaFW binding 列不出节点（{exc}），不强开维护 / "
                "更新信号节点，只在节点命中时按名字判定"
            )
            return
        specs: dict[str, MaaFWSignalSpec] = {}
        exempt: set[str] = set()
        for name in names:
            try:
                data = get_node_data(name)
            except Exception:
                continue
            spec = self._parse_signal_node(name, data)
            if spec is not None:
                specs[name] = spec
            if collect_exempt and parse_loop_guard_exempt(data):
                exempt.add(name)
        self._signal_specs = specs
        self._loop_guard_exempt_nodes = exempt
        elapsed_ms = (time.perf_counter() - started) * 1000
        found = "、".join(sorted(specs)) if specs else "无"
        exempt_text = (
            f"，原地打转检测豁免节点: {'、'.join(sorted(exempt))}" if exempt else ""
        )
        self._log_detail(
            f"{DETAIL_LOG_PREFIX}信号节点扫描：{len(names)} 个节点，用时 "
            f"{elapsed_ms:.0f} ms，信号节点: {found}{exempt_text}"
        )

    def _parse_signal_node(self, name: str, data: Any) -> MaaFWSignalSpec | None:
        spec, warnings = parse_signal_spec(name, data)
        for warning in warnings:
            self.send_log(f"项目信号节点写法有误: {warning}")
        return spec

    def _signal_spec_for(self, name: str) -> MaaFWSignalSpec | None:
        spec = self._signal_specs.get(name)
        if spec is not None or not self._signal_lookup_on_hit:
            return spec
        if name in self._signal_lookup_cache:
            return self._signal_lookup_cache[name]
        spec = None
        resource = self.resource
        if resource is not None:
            try:
                spec = self._parse_signal_node(name, resource.get_node_data(name))
            except Exception:
                spec = None
        self._signal_lookup_cache[name] = spec
        return spec

    def _task_pipeline_override(self, task: MaaFWTaskRunPlan) -> dict[str, Any]:
        """下发给 MaaFW 的覆盖：任务计划里的覆盖，最后叠上强开信号节点。

        项目自带的开关关着时会在覆盖里写 ``{节点: {"enabled": false}}``；强开必须在
        任务自身与全部选项深合并之后再叠，以它为准。没有信号节点时原样返回同一个对象。
        """

        if not self._signal_specs:
            return task.pipelineOverride
        return deep_merge_pipeline_override(
            task.pipelineOverride, signal_enable_override(self._signal_specs)
        )

    def _load_resource_bundle(self, path_info: Any) -> None:
        if not path_info.exists or not path_info.isDir:
            raise MaaFWResourceLoadError(
                f"资源目录不存在: {path_info.resolved}",
                kind="missing",
                path=str(path_info.resolved),
            )
        try:
            self._wait_job(
                self.resource.post_bundle(path_info.resolved),
                failure=f"加载资源失败: {path_info.resolved}",
            )
        except RuntimeError as exc:
            # 资源加载是普通 Job，拿不到失败详情：具体原因只在原生 ERR 行里（原生日志与
            # worker 的 stdout），由宿主按这里给的种类与目录去找。
            raise MaaFWResourceLoadError(
                str(exc), kind="load_failed", path=str(path_info.resolved)
            ) from exc
        self.send_log(f"已加载资源: {path_info.resolved}")

    def _check_resource_hash(self) -> None:
        """interface 声明了 resource.hash 时与 MaaResourceGetHash 比对，不一致只记详情。

        协议要求「应向用户发出警告，但不应阻止继续使用」；大小写不敏感（MFAA 同）。
        但这个 hash 只由文件大小按遍历顺序算出，项目 CI 在打包目录上算、和最终发行包的
        文件集合不同就会对不上（MaaEnd 正式版每次都是，MXU 里同样告警），用户既判断不了
        也做不了什么，所以不一致只进 ``.worker.log``，不上界面与账号日志。
        取不到实际值（老 binding、原生层报错）时不记，免得把环境问题说成资源被改。
        """

        expected = (self.plan.resource.hash or "").strip()
        if not expected:
            return
        try:
            actual = str(self.resource.hash or "").strip()
        except Exception as exc:
            self._log_detail(
                f"{DETAIL_LOG_PREFIX}读取资源 hash 失败，跳过完整性校验: {exc}",
                level=LEVEL_WARNING,
            )
            return
        if not actual or actual.casefold() == expected.casefold():
            return
        label = (self.plan.resource.label or "").strip()
        resource_name = (
            label if label and not label.startswith("$") else self.plan.resource.name
        )
        self._log_detail(
            f"{DETAIL_LOG_PREFIX}资源完整性校验不一致（资源 {resource_name}）：interface 声明 {expected}，"
            f"实际加载得到 {actual}。资源文件可能被改动或更新不完整，建议重新下载或"
            "更新该项目；本次照常运行",
            level=LEVEL_WARNING,
        )

    def _preflight_device(self, device_config: MaaFWDeviceConfig) -> None:
        """在加载插件与资源之前先把设备连通性确认掉。

        只做不依赖 resource/tasker/controller 的检查：类型一致性、ADB 路径解析
        与设备就绪等待。冷启动的模拟器可能要等几分钟，先做这一步就不必为一台
        起不来的设备付出 MaaFramework 初始化与资源加载的代价。
        """

        if device_config.type != self.plan.controllerType:
            raise RuntimeError(
                f"设备类型 {device_config.type} 与 controller {self.plan.controllerType} 不一致"
            )

        if device_config.type != "Adb":
            return

        adb_path_source = "上游配置"
        if not device_config.adbPath:
            adb_path_source = "MaaFW Toolkit 自动发现"
        self._resolve_adb_device(device_config)
        connection_mode = (
            "TCP/IP"
            if _is_network_adb_address(device_config.address or "")
            else "本地/USB serial"
        )
        self.send_log(
            "ADB 连接方式: "
            f"{connection_mode}; 地址={device_config.address}; "
            f"ADB 路径={device_config.adbPath}; 路径来源={adb_path_source}"
        )
        self._wait_adb_device_ready(device_config)

    def _connect_device(self, device_config: MaaFWDeviceConfig) -> None:
        self._log_controller_config(device_config)
        self.controller = self._create_controller(device_config)
        self._apply_screenshot_target(self.controller)
        self._install_controller_sink(self.controller)
        self._wait_job(
            self.controller.post_connection(),
            failure=f"连接控制器失败: {self.plan.controllerName}",
        )
        if not self.tasker.bind(self.resource, self.controller):
            raise RuntimeError("无法绑定 MaaFW resource/controller/tasker")
        self._install_tasker_sink()
        if device_config.type == "Adb":
            screencap_methods = (
                device_config.screencapMethods or MaaAdbScreencapMethodEnum.Default
            )
            input_methods = device_config.inputMethods or MaaAdbInputMethodEnum.Default
            screencap_single = _is_single_method(screencap_methods)
            input_single = _is_single_method(input_methods)
            parts = [
                f"ADB controller 最终连接: controller={self.plan.controllerName}",
                f"地址={device_config.address}",
                f"ADB 路径={device_config.adbPath}",
                ("截图方法=" if screencap_single else "传入截图候选集合=")
                + _format_enum_methods(MaaAdbScreencapMethodEnum, screencap_methods),
                ("输入方法=" if input_single else "传入输入候选集合=")
                + _format_enum_methods(MaaAdbInputMethodEnum, input_methods),
            ]
            # 只有真的传了多个候选才需要提测速——Python binding 不暴露选中项，
            # 得去原生层日志里看。只传一个时没有候选也没有测速，别误导。
            if not (screencap_single and input_single):
                parts.append(
                    "候选集合由原生层测速后择一，MaaFW Python binding 未公开"
                    "选中项，可在本次运行的 MaaFW 框架日志中查看"
                )
            self.send_log("; ".join(parts))
        else:
            self.send_log(f"已连接 controller: {self.plan.controllerName}")
        self._prime_first_screencap()

    def _prime_first_screencap(self) -> None:
        """连上之后、投递任何任务之前先截一张图，顺带把截图耗时告诉用户。

        控制器没截过图时 ``cached_image`` 直接抛 ``Failed to get cached image.``、
        ``resolution`` 返回 (0, 0)。有的项目的 agent 在 tasker sink 里于任务
        Starting 时读这两个值做分辨率检查（M9A v4.10.0 读到 0 就 post_stop），
        不先截一张，第一个任务一开始就被项目自己停掉。MFAAvalonia 连上后也固定先截
        一次（``MaaProcessor.MeasureScreencapPerformanceAsync``）。这是本次连接的第
        一张图：启动画面判定在它之后才开始截，重试轮次是新的 worker、会重新连接再截。
        截不到只记一行，不拦运行——任务管线自己还会截。
        """

        controller = self.controller
        if controller is None:
            return
        started_at = time.perf_counter()
        try:
            job = controller.post_screencap()
            job.wait()
            failed = bool(job.failed)
        except Exception as exc:  # noqa: BLE001 - 预热截图失败不该挡住运行
            self.send_log(f"首张截图失败，继续运行: {exc}")
            return
        elapsed_ms = (time.perf_counter() - started_at) * 1000
        if failed:
            self.send_log(f"首张截图失败（{elapsed_ms:.0f} ms），继续运行")
            return
        try:
            width, height = controller.resolution
        except Exception:  # noqa: BLE001 - 只影响日志里的尺寸
            width, height = 0, 0
        size = f"{width}×{height}" if width > 0 and height > 0 else "分辨率未知"
        self.send_log(f"首张截图完成（{size}，{elapsed_ms:.0f} ms）")

    def _resolve_adb_device(self, device_config: MaaFWDeviceConfig) -> None:
        """Fill a missing ADB path through the active MaaFW Toolkit."""

        if device_config.adbPath:
            return
        if not device_config.address:
            raise RuntimeError("ADB controller 需要设备地址")

        devices = Toolkit.find_adb_devices()
        device = next(
            (
                item
                for item in devices
                if str(getattr(item, "address", "")) == device_config.address
            ),
            None,
        )
        if device is None:
            addresses = [
                str(getattr(item, "address", ""))
                for item in devices
                if str(getattr(item, "address", ""))
            ]
            detail = f"；Toolkit 已发现: {', '.join(addresses)}" if addresses else ""
            raise RuntimeError(
                f"无法按地址发现 ADB 设备: {device_config.address}{detail}"
            )

        adb_path = str(getattr(device, "adb_path", "") or "").strip()
        if not adb_path:
            raise RuntimeError(
                f"MaaFW Toolkit 未返回 ADB 路径: {device_config.address}"
            )
        device_config.adbPath = adb_path
        self.send_log(
            f"已通过 MaaFW Toolkit 发现 ADB: {device_config.address}; 路径={adb_path}"
        )

    def _create_controller(self, device_config: MaaFWDeviceConfig) -> Any:
        if device_config.type == "Adb":
            if not device_config.adbPath or not device_config.address:
                raise RuntimeError("ADB controller 需要 adbPath 和 address")
            # screencapMethods/inputMethods 为 0 (Null) 时回退到 MaaFW 默认值，
            # 确保含 EmulatorExtras 的默认截图/输入集合被启用。
            screencap_methods = (
                device_config.screencapMethods or MaaAdbScreencapMethodEnum.Default
            )
            input_methods = device_config.inputMethods or MaaAdbInputMethodEnum.Default
            # MaaAgentBinary 装在 base venv 里（独立包 maaagentbinary）；binding 目录不再
            # 铺它，AdbController 的默认值 <maa>/../MaaAgentBinary 会落空，必须显式传。
            return AdbController(
                device_config.adbPath,
                device_config.address,
                screencap_methods,
                input_methods,
                device_config.config,
                agent_path=_agent_binary_path(),
            )

        if device_config.type == "Win32":
            if not device_config.hWnd:
                raise RuntimeError("Win32 controller 需要窗口句柄，请先扫描或填写 HWnd")
            # screencapMethod 为 0 (Null) 时回退到 DXGI_DesktopDup，避免控制器无法截图。
            screencap_method = (
                device_config.screencapMethod
                or MaaWin32ScreencapMethodEnum.DXGI_DesktopDup
            )
            mouse_method = device_config.mouseMethod or MaaWin32InputMethodEnum.Seize
            keyboard_method = (
                device_config.keyboardMethod or MaaWin32InputMethodEnum.Seize
            )
            screencap_method = self._fallback_unsupported_win32_method(
                "截图方式",
                MaaWin32ScreencapMethodEnum,
                screencap_method,
                MaaWin32ScreencapMethodEnum.DXGI_DesktopDup,
                combinable=True,
            )
            mouse_method = self._fallback_unsupported_win32_method(
                "鼠标输入方式",
                MaaWin32InputMethodEnum,
                mouse_method,
                MaaWin32InputMethodEnum.Seize,
                combinable=False,
            )
            keyboard_method = self._fallback_unsupported_win32_method(
                "键盘输入方式",
                MaaWin32InputMethodEnum,
                keyboard_method,
                MaaWin32InputMethodEnum.Seize,
                combinable=False,
            )
            return Win32Controller(
                device_config.hWnd,
                screencap_method,
                mouse_method,
                keyboard_method,
            )

        raise RuntimeError(
            "AUTO-MAS MaaFW Direct currently supports only Adb/Win32 "
            f"controllers; use the project UI for {device_config.type}"
        )

    def _apply_screenshot_target(self, controller: Any) -> None:
        """按 interface 的 display_* 设截图目标尺寸（PI：四者互斥）。

        取用顺序 display_raw > display_expand > display_long_side > display_short_side
        （后者默认 720，与原生层默认值相同）。老版本绑定库没有对应方法（例如 5.12 没有
        set_screenshot_target_expand）或原生层拒绝时告警，保持原生层默认的短边 720。
        """

        display = self.plan.controllerDisplay or {}

        def apply(method_name: str, description: str, *args: Any) -> None:
            setter = getattr(controller, method_name, None)
            if not callable(setter):
                self.send_log(
                    f"截图缩放 {description} 未生效：当前 MaaFramework binding 没有 "
                    f"{method_name}，保持默认短边 720"
                )
                return
            detail = ""
            try:
                applied = setter(*args)
            except Exception as exc:  # noqa: BLE001 - 设不上不该挡住运行
                applied = False
                detail = f"：{exc}"
            if applied is False:
                self.send_log(
                    f"截图缩放 {description} 设置失败{detail}，保持 MaaFramework 默认值"
                )
            else:
                self.send_log(f"截图缩放: {description}")

        if display.get("display_raw") is True:
            apply("set_screenshot_use_raw_size", "原始分辨率", True)
            return

        expand = display.get("display_expand")
        if expand is not None:
            size = _positive_int_pair(expand)
            if size is not None:
                apply(
                    "set_screenshot_target_expand", f"Expand {size[0]}x{size[1]}", *size
                )
                return
            self.send_log(
                f"interface 的 display_expand 必须是 [宽, 高] 两个正数，已忽略: {expand!r}"
            )

        long_side = _positive_int(display.get("display_long_side"))
        if long_side is not None:
            apply("set_screenshot_target_long_side", f"长边 {long_side}", long_side)
            return

        raw_short = display.get("display_short_side")
        short_side = _positive_int(raw_short)
        if short_side is not None:
            apply("set_screenshot_target_short_side", f"短边 {short_side}", short_side)
        elif raw_short is not None:
            self.send_log(
                f"interface 的 display_short_side 不是正数，已忽略: {raw_short!r}"
            )

    def _fallback_unsupported_win32_method(
        self,
        label: str,
        enum_cls: Any,
        value: int,
        default: int,
        *,
        combinable: bool,
    ) -> int:
        if _supported_win32_method(enum_cls, value, combinable=combinable):
            return value
        loaded, binding = describe_loaded_maafw()
        self.send_log(
            f"Win32 {label} {int(value)} 当前 MaaFramework 不支持"
            f"（原生库 {loaded or '未知'}，binding {binding or '未知'}），"
            f"已改用 {_format_enum_methods(enum_cls, default)}；"
            "需要该方式请更新项目自带的 MaaFramework"
        )
        return default

    def _log_controller_config(self, device_config: MaaFWDeviceConfig) -> None:
        if device_config.type == "Adb":
            screencap_methods = (
                device_config.screencapMethods or MaaAdbScreencapMethodEnum.Default
            )
            input_methods = device_config.inputMethods or MaaAdbInputMethodEnum.Default
            screencap_label = (
                "截图方法" if _is_single_method(screencap_methods) else "截图候选集合"
            )
            input_label = (
                "输入方法" if _is_single_method(input_methods) else "输入候选集合"
            )
            self.send_log(
                "ADB controller 传入: "
                f"{screencap_label}="
                f"{_format_enum_methods(MaaAdbScreencapMethodEnum, screencap_methods)}; "
                f"{input_label}="
                f"{_format_enum_methods(MaaAdbInputMethodEnum, input_methods)}; "
                f"地址={device_config.address}"
            )
            if device_config.config:
                self.send_log(
                    "ADB controller 扩展配置: "
                    f"{json.dumps(device_config.config, ensure_ascii=False)}"
                )
            return

        if device_config.type == "Win32":
            self.send_log(
                "Win32 controller 配置: "
                f"截图方式={_format_enum_methods(MaaWin32ScreencapMethodEnum, device_config.screencapMethod)}; "
                f"鼠标方式={_format_enum_methods(MaaWin32InputMethodEnum, device_config.mouseMethod)}; "
                f"键盘方式={_format_enum_methods(MaaWin32InputMethodEnum, device_config.keyboardMethod)}; "
                f"HWnd={device_config.hWnd}"
            )

    def _wait_adb_device_ready(self, device_config: MaaFWDeviceConfig) -> None:
        if not device_config.adbPath or not device_config.address:
            return

        last_detail = ""
        network_connect_logged = False
        # 宿主下发了该模拟器的等待预算就用它，否则退回常量
        retry_count = ADB_READY_RETRY_COUNT
        configured_timeout = getattr(device_config, "adbReadyTimeout", None)
        if isinstance(configured_timeout, int) and configured_timeout > 0:
            retry_count = max(1, int(configured_timeout / ADB_READY_RETRY_INTERVAL))

        emulator_pid = getattr(device_config, "emulatorPid", None)
        emulator_started_at = getattr(device_config, "emulatorStartedAt", None)
        for attempt in range(retry_count):
            # 模拟器进程已经没了（例如被显卡驱动重置带走），再等也连不上：立即失败，交给外层重试重开
            if (
                isinstance(emulator_pid, int)
                and emulator_pid > 0
                and _process_exited(emulator_pid, emulator_started_at)
            ):
                raise RuntimeError(
                    f"模拟器进程（pid {emulator_pid}）已退出，不再等待 ADB: "
                    f"{device_config.address}"
                    + (f"; 最后状态: {last_detail}" if last_detail else "")
                )
            connect_detail = ""
            if _should_adb_connect(device_config.address, attempt):
                connected, connect_detail = self._connect_adb_network_device(
                    device_config,
                )
                if connected and not network_connect_logged:
                    self.send_log(
                        f"ADB 网络设备已连接: {device_config.address}; {connect_detail}"
                    )
                    network_connect_logged = True

            try:
                result = subprocess.run(
                    [
                        device_config.adbPath,
                        "-s",
                        device_config.address,
                        "get-state",
                    ],
                    capture_output=True,
                    timeout=ADB_COMMAND_TIMEOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
                state = (result.stdout or "").strip()
                detail = (result.stderr or state or "").strip()
                if result.returncode == 0 and state == "device":
                    latency = self._measure_adb_latency(device_config)
                    self.send_log(
                        f"ADB 连接测速: {device_config.address}; 往返延迟={latency}"
                    )
                    self.send_log(f"ADB 设备已就绪: {device_config.address}")
                    return
                last_detail = detail or f"exit={result.returncode}"
            except subprocess.TimeoutExpired:
                last_detail = f"get-state 超时 ({ADB_COMMAND_TIMEOUT}s)"
            except Exception as exc:
                last_detail = str(exc)

            if connect_detail and not network_connect_logged:
                last_detail = (
                    f"{last_detail}; connect: {connect_detail}"
                    if last_detail
                    else f"connect: {connect_detail}"
                )

            should_log = (
                attempt == 0 or attempt == retry_count - 1 or (attempt + 1) % 15 == 0
            )
            if should_log:
                self.send_log(
                    f"ADB 设备未就绪，等待重试 "
                    f"({attempt + 1}/{retry_count}): "
                    f"{device_config.address}; {last_detail}"
                )
            time.sleep(ADB_READY_RETRY_INTERVAL)

        raise RuntimeError(
            f"ADB 设备未就绪: {device_config.address}; 最后状态: {last_detail}\n"
            f"请确认模拟器已完全启动，且 "
            f"`{device_config.adbPath} devices` 中该设备状态为 device，而不是 offline/unauthorized。"
        )

    def _measure_adb_latency(self, device_config: MaaFWDeviceConfig) -> str:
        if not device_config.adbPath or not device_config.address:
            return "unknown"

        try:
            started_at = time.perf_counter()
            result = subprocess.run(
                [
                    device_config.adbPath,
                    "-s",
                    device_config.address,
                    "shell",
                    "echo",
                    "auto_mas_ready",
                ],
                capture_output=True,
                timeout=ADB_COMMAND_TIMEOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            elapsed = time.perf_counter() - started_at
        except subprocess.TimeoutExpired:
            return f"检测超时 ({ADB_COMMAND_TIMEOUT}s)"
        except Exception as exc:
            return str(exc)

        detail = _subprocess_detail(result)
        if result.returncode == 0 and "auto_mas_ready" in (result.stdout or ""):
            return _format_latency(elapsed)
        return f"检测失败: {detail}"

    def _connect_adb_network_device(
        self,
        device_config: MaaFWDeviceConfig,
    ) -> tuple[bool, str]:
        if not device_config.adbPath or not device_config.address:
            return False, ""

        try:
            result = subprocess.run(
                [
                    device_config.adbPath,
                    "connect",
                    device_config.address,
                ],
                capture_output=True,
                timeout=ADB_COMMAND_TIMEOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except subprocess.TimeoutExpired:
            return False, f"connect 超时 ({ADB_COMMAND_TIMEOUT}s)"
        except Exception as exc:
            return False, str(exc)

        detail = _subprocess_detail(result)
        return result.returncode == 0 and _is_adb_connect_success(detail), detail

    def _start_agents(self) -> None:
        self._load_embedded_agents()
        self.prepare_agent_python_envs()

        for agent_plan in self.plan.agents:
            if agent_plan.embedded:
                continue
            self._check_native_agent_runtime(agent_plan)
            agent_client = self._create_agent_client(
                agent_plan.childExec,
                identifier=self._run_agent_identifier(
                    agent_plan.identifier, agent_plan.childExec
                ),
            )
            if not agent_client.bind(self.resource):
                raise RuntimeError("AgentClient 绑定资源失败")

            identifier = agent_client.identifier
            if not identifier:
                raise RuntimeError("AgentClient 未返回可用连接标识")
            command = [
                item if item != "<socket_id>" else identifier
                for item in agent_plan.command
            ]
            env = self._build_agent_env(agent_plan)
            creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            # 带上实际参数（入口脚本可能已按 CFA 兜底换过），末尾的连接标识不打。
            launch = " ".join(
                [
                    Path(command[0]).name,
                    *(item for item in agent_plan.command[1:] if item != "<socket_id>"),
                ]
            )
            # 参数与 cwd 里的用户目录换成 <HOME>：这行会经 worker 转发进 app.log。
            self.send_log(
                mask_home_path(f"启动 Agent 子进程: {launch} (cwd={agent_plan.cwd})")
            )
            try:
                process = subprocess.Popen(
                    command,
                    cwd=agent_plan.cwd,
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    creationflags=creationflags,
                )
            except OSError as exc:
                hint = _agent_spawn_error_hint(exc)
                if hint is None:
                    raise
                raise RuntimeError(
                    f"启动 Agent 子进程失败（{command[0]}）：{hint}。原始错误: {exc}"
                ) from exc
            self.agent_clients.append(agent_client)
            self.agent_processes.append(process)
            self._agent_labels[process.pid] = Path(command[0]).name
            self._start_agent_output_reader(process, Path(command[0]).name)
            try:
                self._connect_agent_client(
                    agent_client,
                    process,
                    Path(command[0]).name,
                    agent_plan,
                )
            except Exception:
                with suppress(Exception):
                    process.terminate()
                raise

            if not agent_client.register_sink(
                self.resource,
                self.controller,
                self.tasker,
            ):
                raise RuntimeError("AgentClient 注册 sink 失败")

            self.send_log(f"Agent 已启动: {command[0]}")

    def _check_native_agent_runtime(self, agent_plan: Any) -> None:
        """原生 agent（Go / C++ 的 exe）启动前核对它要加载的原生库与 runner 是不是同一版本。

        现有的原生 agent（MaaEnd、MaaYYs）都固定从 ``<项目>/maafw`` 加载 MaaFramework，
        没法像 Python agent 那样经 ``MAAFW_BINARY_PATH`` 指给它。项目里混装了两份原生库、
        runner 又选了另一份时，版本不同协议就可能不同，agent 起来也连不上；在启动前说清楚，
        不等满连接超时。版本相同或读不出时放行。
        """

        if getattr(agent_plan, "runtimeKind", None) != "project_binary":
            return
        project_path = Path(self.plan.path)
        agent_runtime = project_path / "maafw"
        if not (agent_runtime / "MaaFramework.dll").is_file():
            return
        runner_runtime = runner_maafw_runtime_path(project_path)
        if runner_runtime is None or _same_directory(runner_runtime, agent_runtime):
            return
        agent_version = _read_runtime_maafw_version(agent_runtime)
        runner_version = _read_runtime_maafw_version(runner_runtime)
        if not agent_version or not runner_version or agent_version == runner_version:
            return
        try:
            runner_where = str(runner_runtime.relative_to(project_path))
        except ValueError:
            runner_where = str(runner_runtime)
        raise RuntimeError(
            f"原生 Agent（{Path(agent_plan.executable).name}）固定从 maafw 目录加载 "
            f"MaaFramework {_display_maafw_version(agent_version)}，runner 用的是 "
            f"{runner_where} 里的 {_display_maafw_version(runner_version)}："
            "项目里混装了两份不同版本的原生库。请用干净的发行包重新导入，或更新项目"
        )

    def prepare_agent_python_envs(self) -> None:
        """Prepare all MaaFW agent Python environments without starting agents."""

        if not self.plan.agents:
            self.send_log("[Python环境] 当前 MaaFW 项目没有声明 Agent")
            return

        process_agents = [agent for agent in self.plan.agents if not agent.embedded]
        if not process_agents:
            self.send_log(
                "[Python环境] 所有 Agent 均为 embedded，跳过子进程 Python 环境准备"
            )
            return

        self.send_log(f"[Python环境] 开始准备 {len(process_agents)} 个 Agent 环境")
        from app.task.MaaFW.tools.core.agent_env.env import (
            prepare_agent_envs,
        )

        # 项目没自带原生库时 agent 的 maafw 钉成本 worker 实际加载的 binding 版本（宿主备 runner
        # 环境时解析出的同一个，也在 job 的 PI_CLIENT_MAAFW_VERSION 里）。
        result = prepare_agent_envs(
            Path(self.plan.path),
            process_agents,
            send_log=self.send_log,
            runner_maafw_version=_agent_runner_maafw_version(self.plan),
            # 运行时口径「报错照跑」：项目自带 Python 检查没通过也照常起 agent，原因留着，
            # agent 很快退出时带进「Agent 进程已退出」的报错（_connect_agent_client）。
            lenient_health_check=True,
        )
        self._agent_health_warnings = list(result.healthWarnings)
        self.send_log("[Python环境] Agent 环境准备完成")

    def _load_embedded_agents(self) -> None:
        embedded_agents = [agent for agent in self.plan.agents if agent.embedded]
        if not embedded_agents:
            return
        raise RuntimeError(
            "embedded Agent must run as an isolated subprocess in AUTO-MAS; "
            "rebuild the MaaFW run plan before starting agents"
        )

    def _run_agent_identifier(self, declared: str | None, label: str) -> str | None:
        """本次运行实际用的 agent 连接标识。

        interface 写了固定的 identifier 时拼成 ``{identifier}_{本次运行实例标识}``（照
        MFAA ``AgentHelper.cs``）：同一项目的两个脚本并行时，IPC 模式下 socket 名是
        ``maafw-agent-{identifier}.sock``，不加后缀两边会抢同一个 socket。agent 子进程
        从命令行拿到的是 AgentClient 实际用的那个（``<socket_id>``），两边一致。
        纯数字（1–65535）按 MaaFramework ``Transceiver::parse_tcp_port`` 是 TCP 端口，
        拼后缀会把它变成 IPC 名、改掉语义，所以原样用；这种写法并行时仍会抢同一端口。
        """

        text = str(declared or "").strip()
        if not text:
            return None
        # 只认 ASCII 0-9：框架用 std::isdigit（C locale），str.isdigit 还认全角 / 阿拉伯
        # 等 Unicode 数字，那些在框架里是 IPC 名。
        if text.isascii() and text.isdigit() and 1 <= int(text) <= 65535:
            self.send_log(
                f"interface 声明的 agent identifier={text} 是 TCP 端口，按原样使用；"
                f"同一项目的多个脚本同时运行会抢同一端口: {label}"
            )
            return text
        return f"{text}_{self._run_instance_tag}"

    def _create_agent_client(
        self, label: str, *, identifier: str | None = None
    ) -> AgentClient:
        declared = str(identifier or "").strip()
        if declared:
            # interface 的 agent.identifier：连接标识符，填了就用（PI 协议），项目自己的
            # agent 可能按这个名字连。老版本绑定库的 AgentClient 不收这个参数，或者按它
            # 建不起来时，告警后退回自动生成的标识——agent 从命令行拿到的是实际那个。
            if "identifier" not in _callable_parameters(AgentClient):
                self.send_log(
                    f"interface 声明了 agent identifier={declared!r}，当前 MaaFramework "
                    f"binding 的 AgentClient 不支持指定，已改用自动生成的标识: {label}"
                )
            else:
                try:
                    agent_client = AgentClient(identifier=declared)
                except Exception as exc:  # noqa: BLE001 - 退回自动标识，不挡运行
                    self.send_log(
                        f"按 interface 声明的 identifier={declared!r} 创建 AgentClient "
                        f"失败，已改用自动生成的标识: {label}: {exc}"
                    )
                else:
                    self.send_log(
                        f"AgentClient 使用 interface 声明的标识: "
                        f"{label}, identifier={agent_client.identifier}"
                    )
                    return agent_client
        try:
            agent_client = AgentClient()
            self.send_log(
                f"AgentClient 使用 IPC 模式: "
                f"{label}, identifier={agent_client.identifier}"
            )
            return agent_client
        except Exception as exc:
            if os.name == "nt":
                try:
                    agent_client = AgentClient.create_tcp()
                    self.send_log(
                        f"AgentClient IPC 模式创建失败，已回退 TCP: "
                        f"{label}, identifier={agent_client.identifier}"
                    )
                    return agent_client
                except Exception as tcp_exc:
                    raise RuntimeError(
                        f"创建 AgentClient 失败: {label}: IPC={exc}; TCP={tcp_exc}"
                    ) from tcp_exc
            raise RuntimeError(f"创建 AgentClient 失败: {label}: {exc}") from exc

    def _connect_agent_client(
        self,
        agent_client: AgentClient,
        process: subprocess.Popen,
        label: str,
        agent_plan: Any = None,
    ) -> None:
        last_error: Exception | None = None
        declared_timeout = getattr(agent_plan, "timeout", None)
        budget = agent_connect_budget_seconds(declared_timeout)
        if declared_timeout is not None:
            self.send_log(
                f"interface 声明了 agent.timeout={declared_timeout}，"
                f"连接 Agent 最多等 {budget:.0f} 秒: {label}"
            )
        if not agent_client.set_timeout(AGENT_CONNECT_TIMEOUT_MS):
            self.send_log(f"AgentClient 设置连接超时失败: {label}")
        started_at = time.monotonic()
        next_progress_at = AGENT_CONNECT_BASELINE_SECONDS
        attempt = 0
        while True:
            attempt += 1
            exit_code = process.poll()
            if exit_code is not None:
                # 运行前检查「报错照跑」放过去的原因带上：agent 很快退出多半就是它，
                # 用户看最后这句报错就知道根因，不用翻前面的日志。
                raise RuntimeError(
                    f"Agent 进程已退出，无法连接: {label}, exit={exit_code}"
                    + "".join(
                        f"；运行前检查发现：{reason}"
                        for reason in self._agent_health_warnings
                    )
                )
            if self._stop_requested.is_set():
                raise RuntimeError(f"已停止，不再等待 Agent 连接: {label}")
            if self._deadline_hit.is_set():
                # RunTimeLimit 比连接预算短时，到点就按超时收尾（timedOut 结果回传），
                # 不能一直等到宿主「限时 + 宽限」强杀 worker。
                self._log(
                    f"{RUN_TIMEOUT_MESSAGE}，不再等待 Agent 连接: {label}",
                    level=LEVEL_WARNING,
                )
                raise MaaFWRunTimeoutError(RUN_TIMEOUT_MESSAGE)
            handshake_error = self._agent_handshake_errors.get(process.pid)
            if handshake_error:
                # 协议版本对不上是确定性的，重试到预算用完只是白等（原先要等满 600 秒）。
                raise RuntimeError(f"Agent 拒绝连接：{handshake_error}: {label}")

            try:
                if agent_client.connect():
                    # 超时只管「等连上」：连上之后恢复成不限时，不能让它变成运行期每次
                    # 请求的超时（MAES 写 8 秒，超过 8 秒的自定义动作会被判超时）。
                    if not agent_client.set_timeout(-1):
                        self.send_log(f"AgentClient 恢复运行超时失败: {label}")
                    if attempt > 1:
                        self.send_log(
                            f"AgentClient 已连接: {label}, 尝试次数 {attempt}，"
                            f"用时 {time.monotonic() - started_at:.0f} 秒"
                        )
                    return
            except Exception as exc:
                last_error = exc

            elapsed = time.monotonic() - started_at
            if elapsed >= budget:
                break
            if elapsed >= next_progress_at:
                self.send_log(
                    f"仍在等待 agent 启动（已等 {elapsed:.0f} 秒，上限 {budget:.0f} 秒）: {label}"
                )
                next_progress_at = elapsed + AGENT_CONNECT_PROGRESS_LOG_SECONDS
            if self._stop_requested.wait(AGENT_CONNECT_RETRY_INTERVAL):
                raise RuntimeError(f"已停止，不再等待 Agent 连接: {label}")

        detail = f": {last_error}" if last_error else ""
        hint = self._describe_agent_maafw_mismatch(agent_plan)
        raise RuntimeError(
            f"AgentClient 连接超时（等了 {time.monotonic() - started_at:.0f} 秒）: "
            f"{label}{detail}{hint}"
        )

    def _describe_agent_maafw_mismatch(self, agent_plan: Any) -> str:
        """连不上时补一句版本诊断。

        AgentServer 与 AgentClient 之间有协议版本号，跨版本会被直接拒绝握手；
        原生日志里写着 ``Protocol version mismatch``，但传到用户眼前只剩一句
        「连接超时」，看不出该动什么。这里现读两侧版本拼出真正的原因。

        **只在失败路径上跑**：正常连上时零开销，也不会因为判断失误挡下本来
        能跑起来的组合。
        """

        venv_path = getattr(agent_plan, "isolatedVenvPath", None)
        runtime_kind = str(getattr(agent_plan, "runtimeKind", "") or "")
        if venv_path:
            agent_root = Path(venv_path)
            where = "agent 隔离 venv"
            advice = "删掉该 venv 让它重建即可"
        elif runtime_kind == "project_python":
            # 项目自带的解释器：binding 装在它自己的 site-packages 里。项目的部署脚本
            # 若不加约束地 ``pip install --upgrade maafw``，就会升到比自带原生库更新的
            # 协议版本（Maa_bbb v1.12.8 实测：binding 5.13.1/协议 8 对原生库 5.11.1/协议 7）。
            executable = str(getattr(agent_plan, "executable", "") or "")
            if not executable:
                return ""
            agent_root = Path(executable).parent
            where = "项目自带 Python 里"
            advice = (
                "多半是项目自己的部署脚本把 binding 升过了头：更新项目到自带新原生库的版本，"
                "或把它降回与原生库相同的版本"
            )
        else:
            return ""
        agent_version = _installed_maafw_version(agent_root)
        runner_version, _ = describe_loaded_maafw()
        if not agent_version or not runner_version:
            return ""
        if _normalize_maafw_version(agent_version) == _normalize_maafw_version(
            runner_version
        ):
            return ""
        return (
            f"；{where}的 maafw 是 {agent_version}，runner 加载的"
            f" MaaFramework 是 {_display_maafw_version(runner_version)}，"
            f"两者的 Agent 协议版本不兼容。{advice}"
        )

    def _start_agent_output_reader(
        self,
        process: subprocess.Popen,
        label: str,
    ) -> None:
        if process.stdout is None:
            return

        thread = threading.Thread(
            target=self._read_agent_output,
            args=(process.stdout, label, process.pid),
            kwargs={"process": process},
            name=f"maafw-agent-log-{process.pid}",
            daemon=True,
        )
        thread.start()
        self.agent_output_threads.append(thread)

    def _read_agent_output(
        self,
        stream: BinaryIO | TextIO,
        label: str,
        pid: int | None = None,
        *,
        process: subprocess.Popen | None = None,
    ) -> None:
        try:
            while True:
                line = stream.readline()
                if line in ("", b""):
                    self._log_agent_output_closed(label, process)
                    break
                message = self._decode_agent_output_line(line).rstrip()
                if message:
                    self.send_log(f"[Agent:{label}] {message}")
                    if (
                        pid is not None
                        and pid not in self._agent_handshake_errors
                        and AGENT_PROTOCOL_MISMATCH_MARK in message
                    ):
                        self._agent_handshake_errors[pid] = (
                            describe_agent_protocol_mismatch(message)
                        )
        except ValueError:
            return
        except Exception as exc:
            self.send_log(f"读取 agent 输出失败: {exc}")

    def _log_agent_output_closed(
        self, label: str, process: subprocess.Popen | None
    ) -> None:
        """agent 输出读到结尾时记一行退出码：运行中崩溃时这是唯一能直接看出根因的一行。"""

        if process is None:
            return
        exit_code: int | None = None
        try:
            exit_code = process.wait(timeout=AGENT_EXIT_CODE_WAIT_SECONDS)
        except Exception:
            with suppress(Exception):
                exit_code = process.poll()
        if exit_code is None:
            # 输出关了但进程还活着（agent 自己关了 stdout）：不能说成已退出
            self._log_detail(
                f"{DETAIL_LOG_PREFIX}Agent 输出已关闭，进程仍在运行: {label}"
            )
            return
        if self._stop_requested.is_set() or not self._initialized:
            # 收尾时是我们自己结束的 agent；连接阶段退出由连接循环报错。只进 .worker.log
            self._log_detail(
                f"{DETAIL_LOG_PREFIX}Agent 进程已退出: {label}, exit={exit_code}"
            )
            return
        self.send_log(f"Agent 进程已退出: {label}, exit={exit_code}")

    @staticmethod
    def _decode_agent_output_line(line: bytes | str) -> str:
        text = decode_bytes(line) if isinstance(line, bytes) else line
        return ANSI_ESCAPE_RE.sub("", text)

    def _install_resource_sink(self) -> None:
        try:
            sink = _MaaFWResourceLogSink(self.send_log)
            if self.resource.add_sink(sink) is not None:
                self.event_sinks.append(sink)
        except Exception as exc:
            self.send_log(f"注册 MaaFW resource 日志监听失败: {exc}")

    def _record_controller_action_failure(self, action: str) -> None:
        self._failed_controller_actions.add(action)

    def _install_controller_sink(self, controller: Controller) -> None:
        try:
            sink = _MaaFWControllerLogSink(
                self.send_log,
                self._record_controller_action_failure,
            )
            if controller.add_sink(sink) is not None:
                self.event_sinks.append(sink)
        except Exception as exc:
            self.send_log(f"注册 MaaFW controller 日志监听失败: {exc}")

    def _install_tasker_sink(self) -> None:
        """挂 tasker 与 context 两个监听器。

        MaaFW 5.x 里 tasker sink 只收 ``Tasker.Task.*``，节点级的 ``Node.*``
        （focus 文案、节点失败）全部只走 context sink（5.12.3 实测）。老 binding
        没有 ``add_context_sink`` 时 ``Node.*`` 仍从 tasker sink 来，退回由它处理。
        两条路只能开一条，否则 focus 会打两遍。
        """

        tasker_sink: _MaaFWTaskerLogSink | None = None
        try:
            tasker_sink = _MaaFWTaskerLogSink(
                self.send_log,
                self._on_node_notification,
                self._note_tasker_entry,
                log=self._log,
            )
            if self.tasker.add_sink(tasker_sink) is not None:
                self.event_sinks.append(tasker_sink)
        except Exception as exc:
            self.send_log(f"注册 MaaFW tasker 日志监听失败: {exc}")
        if _ContextEventSinkBase is None or not hasattr(
            self.tasker, "add_context_sink"
        ):
            return
        try:
            context_sink = _MaaFWContextLogSink(self._on_node_notification)
            if self.tasker.add_context_sink(context_sink) is not None:
                self.event_sinks.append(context_sink)
                if tasker_sink is not None:
                    tasker_sink.handle_node_events = False
        except Exception as exc:
            self.send_log(f"注册 MaaFW context 日志监听失败: {exc}")

    def _build_agent_env(self, agent_plan: Any) -> dict[str, str]:
        """构造 agent 子进程环境，严格隔离 AUTO-MAS 自身环境。

        清理 VIRTUAL_ENV、PYTHONHOME、旧 PYTHONPATH 等会导致串环境的变量，
        再显式设置当前项目所需的 PYTHONPATH；PATH 前置 agent Python 目录、
        Scripts 目录、runner 实际使用的项目原生库目录，再是项目根目录与其余必要 dll 目录。
        项目自带解释器没有 maa/bin 时，``MAAFW_BINARY_PATH`` 指向 runner 那份库。
        """
        # 先按共用名单剔除 worker 自己与宿主的 Python 变量，再叠加项目 interface 声明的
        # 环境：项目给自己 agent 设的值要保留。worker 自己需要 PYTHONSAFEPATH（见
        # build_runner_environment），但不能透传给项目 agent：agent 以 `python ./agent/main.py`
        # 启动，靠脚本目录进 sys.path[0] 才能 import 同级模块，官方模板就是这么写的，
        # 继承过去会当场 ModuleNotFoundError——它随 PYTHON* 前缀一起被剔除。
        # 用户在 MAS 里填了代理时，宿主起 worker 前已把 HTTP(S)_PROXY / ALL_PROXY /
        # NO_PROXY 写进 worker 环境（host_environment.subprocess_proxy_scope），
        # 这里从 os.environ 复制会一并带上，项目 agent 进程因此也走这个代理——
        # 有意为之：agent 自己 pip 装依赖、拉资源同样在用户的网络环境里。
        env = strip_host_python_environment()
        # 宿主给 worker 的约束目录指向只给 worker 用，不往 agent 里传。
        env.pop(AGENT_PIP_CONSTRAINT_DIR_ENV, None)
        env.update(self.plan.piEnv)

        project_path = Path(self.plan.path)

        # 不继承 MAS 的 PYTHONPATH，显式设置为当前项目根目录
        python_path_items: list[str] = []
        if getattr(agent_plan, "runtimeKind", None) == "isolated_venv":
            venv_path_str = getattr(agent_plan, "isolatedVenvPath", None)
            if venv_path_str:
                try:
                    python_path_items.append(
                        str(write_agent_compat_shims(Path(venv_path_str)))
                    )
                except Exception as exc:
                    self.send_log(f"[Python环境] 写入 Agent 兼容层失败: {exc}")
        python_path_items.append(str(project_path))
        env["PYTHONPATH"] = os.pathsep.join(python_path_items)
        env["PYTHONIOENCODING"] = "utf-8"
        # UTF-8 模式（open() / Path.read_text() 不写 encoding 时按 UTF-8）：MFAA 与 MXU
        # 起 agent 都设，项目作者是在它下面测的；不设的话中文 Windows 上不写 encoding
        # 的读写按 cp936 走，同一个 agent 在 MAS 里可能读坏自己的 UTF-8 文件。项目自带的
        # 嵌入式 Python 有 ._pth（隔离模式、PYTHONPATH 不生效），这个变量照样生效
        # （本机实测 3.12.7 / 3.13.7）。只设给 agent，worker 自己不受影响。
        env["PYTHONUTF8"] = "1"
        # agent 的 stdout 接的是管道，Python 默认 8 KB 块缓冲：裸 print() 的输出会
        # 攒到进程结束才一起冒出来。关掉缓冲让 [Agent:xxx] 行实时进任务日志。
        env["PYTHONUNBUFFERED"] = "1"
        # pyc 集中到 <项目根>/.pycache：内嵌副本不再被运行期的字节码缓存弄脏，
        # 也不会把 2000 个小文件散进项目自带的 python/Lib。
        set_project_pycache_prefix(env, project_path)

        # 项目自带解释器没有 wheel 的 maa/bin 时（M9A v4.10+），agent 自己找原生库：设了
        # MAAFW_BINARY_PATH 就沿用，否则按 runtimes/ → maafw/ 的固定顺序找第一份。两份并存
        # 时那未必是 runner 选的，所以指给它 runner 那份（与健康检查同一个函数）。
        # 隔离 venv 与带 maa/bin 的自带解释器用 wheel 自带的库，照旧不设。
        if getattr(agent_plan, "runtimeKind", None) == "project_python":
            binary_path = project_python_agent_binary_path(
                agent_plan.executable, project_path
            )
            if binary_path is not None and "MAAFW_BINARY_PATH" not in env:
                env["MAAFW_BINARY_PATH"] = str(binary_path)
                self.send_log(
                    f"Agent 使用 runner 同一份原生库: MAAFW_BINARY_PATH={binary_path}"
                )

        # PATH 前置：agent Python 目录、Scripts 目录、runner 用的项目原生库目录、项目根
        # 目录、项目必要 dll 目录。再把官方原生库目录放在项目路径之后、宿主 PATH 之前：
        # 项目自带的原生库仍然优先，缺库的项目则从运行池为这个版本备的 native 目录拿到
        # 同版本的 DLL（binding 目录里的 maa/bin 只是占位，没有 DLL）。
        python_exe = Path(agent_plan.executable)
        path_items: list[str] = []
        python_dir = python_exe.parent
        if python_dir.is_dir():
            path_items.append(str(python_dir))
            scripts_dir = python_dir / ("Scripts" if os.name == "nt" else "bin")
            if scripts_dir.is_dir():
                path_items.append(str(scripts_dir))
        for candidate in agent_env_path_dirs(
            project_path, project_maafw_runtime_path(project_path)
        ):
            if candidate.is_dir():
                path_items.append(str(candidate))

        maa_bin_path = _pool_native_runtime_path() or (
            Path(maa_package.__file__).resolve().parent / "bin"
        )
        if maa_bin_path.is_dir():
            path_items.append(str(maa_bin_path))

        current_path = env.get("PATH", "")
        env["PATH"] = (
            os.pathsep.join([*path_items, current_path])
            if current_path
            else os.pathsep.join(path_items)
        )

        # 项目部署脚本在 agent 启动后自己 pip install --upgrade maafw（MAA_bbb）会把准备时钉住的
        # 版本升掉、与 runner 混用：给 agent 挂上 pip 约束，项目自己钉了版本的不挂。
        _inject_agent_pip_constraint(env, self.plan, agent_plan, self.send_log)
        return env

    def _post_self_stop(self) -> None:
        """MAS 自己发起停止，并给随之而来的 MaaTaskerPostStop 通知记账。

        通知是异步送达的，可能晚到下一轮 `run()` 清完标志之后才到；不记账就会被
        `_note_tasker_entry` 当成脚本侧强停，把重试的第一个任务判成失败、后面的
        全部跳过。`post_stop()` 返回即代表停止任务已入队、通知必然会来；它抛异常
        时没有入队，所以计数必须放在调用返回之后。
        """

        if self.tasker is None:
            return
        job = self.tasker.post_stop()
        with self._self_stop_lock:
            self._pending_self_stops += 1
        job.wait()

    def _note_tasker_entry(self, noti_type: NotificationType, entry: str) -> None:
        """从 tasker 事件流里捕获「被外部强停」。"""

        if entry != MAAFW_POST_STOP_ENTRY:
            return
        # 一次 post_stop 会先后发出 Starting 和 Succeeded 两条通知。只认第一条，
        # 记账才能和 `_post_self_stop` 的调用一一对应。
        if noti_type != NotificationType.Starting:
            return
        with self._self_stop_lock:
            if self._pending_self_stops > 0:
                self._pending_self_stops -= 1
                return
        if self._stop_requested.is_set():
            return
        self._external_stop_seen.set()

    def _external_stop_active(self, tasker: Tasker | None) -> bool:
        """tasker 是不是被脚本侧强停了。

        主判据是同步查询 `MaaTaskerStopping`，不是上面那个事件标志：事件是异步
        送达的，实测比 `job.wait()` 返回晚约 19ms，光靠它会漏掉**当前**这个任务，
        于是它照旧被记成「任务完成」——这正是要修的 bug。
        post_stop 因果上必然早于 wait() 返回，所以此刻 stopping 一定还是 true。
        事件标志留作兜底，覆盖两个任务之间到达的强停。
        """

        if self._stop_requested.is_set():
            return False
        if self._external_stop_seen.is_set():
            return True
        if tasker is None:
            return False
        try:
            if bool(tasker.stopping):
                self._external_stop_seen.set()
                return True
        except Exception:
            # 老版本 MaaFW 没有 MaaTaskerStopping，退回只靠事件标志。
            return False
        return False

    def _wait_task_start_gate(self) -> None:
        """桌面游戏刚启动时，等画面稳定（最多等到宿主给的时刻）再投递第一个任务。

        窗口出现时 Unity 游戏还在黑屏加载，登录界面要二三十秒后才渲染；MaaEnd 的
        SceneManager 见连续画面不变十几秒就判「环境识别异常」直接失败。资源、
        controller、agent 的初始化已经在前面做完，这里只补足剩余的等待；游戏早就
        在跑（重试轮次、AttachOnly、宿主没给时刻）时剩余 ≤ 0，直接过。

        等待期间每秒截一帧，两条提前放行：画面有内容且连续几秒不再变化（静态登录界面
        渲染完成）；或者画面连续 ``STARTUP_SCREEN_CONTENT_SECONDS`` 秒都有内容，哪怕一直
        在动（动态背景、进度条）——黑屏 / 纯色会把两个计数都清零。截不到图就等到上限，
        和以前一样。用 stop 事件的 wait 代替 sleep，取消能立即打断。

        宿主要求按读盘判断（``task_start_gate_mode="disk_quiet"``）时改走
        :meth:`_wait_task_start_disk_quiet`。
        """

        not_before = self._task_start_not_before
        if not_before is None:
            return
        if self._task_start_gate_mode == TASK_START_GATE_DISK_QUIET:
            self._wait_task_start_disk_quiet(not_before)
            return
        remaining = min(not_before - time.time(), TASK_START_GATE_MAX_SECONDS)
        if self._run_deadline_at is not None:
            # 截止时刻比等待结束还早时只等到截止时刻，下面按超时收尾。
            remaining = min(remaining, self._run_deadline_at - time.time())
        if remaining <= 0:
            self._raise_if_deadline_hit()
            return
        self.send_log(
            f"游戏刚启动，最多再等 {remaining:.0f}s；画面连续 "
            f"{STARTUP_SCREEN_STABLE_SECONDS}s 没有变化、或连续 "
            f"{STARTUP_SCREEN_CONTENT_SECONDS}s 有内容就提前下发任务"
        )
        gate_ends_at = time.monotonic() + remaining
        previous: Any | None = None
        stable_seconds = 0
        content_seconds = 0
        capture_error_logged = False
        # 最后一帧的状态，等满上限时按它说明为什么没提前放行。
        last_state: str | None = None
        while True:
            if self._stop_requested.wait(
                timeout=STARTUP_SCREEN_SAMPLE_INTERVAL_SECONDS
            ):
                raise RuntimeError("MaaFW 任务已停止")
            self._raise_if_deadline_hit()
            left = gate_ends_at - time.monotonic()
            if left <= 0:
                state_text = {
                    "no_frame": "截不到画面",
                    "blank": "画面仍是黑屏或纯色",
                    "changing": "画面仍在变化",
                }.get(last_state or "")
                state_part = f"{state_text}，" if state_text else ""
                self.send_log(f"等满 {remaining:.0f}s，{state_part}按上限下发任务")
                return
            try:
                frame = _sample_startup_screen(self.controller)
            except Exception as exc:
                if not capture_error_logged:
                    capture_error_logged = True
                    self.send_log(f"启动画面截图失败，改为等满上限: {exc}")
                frame = None
            if frame is None:
                last_state = "no_frame"
            elif _startup_screen_is_blank(frame):
                last_state = "blank"
            else:
                last_state = "changing"
            if last_state != "changing":
                # 截不到、黑屏、纯色：都还在加载，两个计数都重来
                previous = None
                stable_seconds = 0
                content_seconds = 0
                continue
            content_seconds += 1
            if previous is not None and not _startup_screen_changed(previous, frame):
                stable_seconds += 1
            else:
                stable_seconds = 0
            previous = frame
            if stable_seconds >= STARTUP_SCREEN_STABLE_SECONDS:
                self.send_log(
                    f"画面连续 {stable_seconds}s 没有变化，提前下发任务"
                    f"（实际等了 {remaining - left:.0f}s）"
                )
                return
            if content_seconds >= STARTUP_SCREEN_CONTENT_SECONDS:
                self.send_log(
                    f"画面连续 {content_seconds}s 有内容（仍在变化），提前下发任务"
                    f"（实际等了 {remaining - left:.0f}s）"
                )
                return

    def _wait_task_start_disk_quiet(self, not_before: float) -> None:
        """按「画面有内容、读盘停下来」放行（``task_start_gate_mode="disk_quiet"``）。

        有的游戏加载页和标题都一直在动、都有内容，CPU 和出帧也是标题比加载更忙，像素判断
        分不出两者；读盘量分得出：加载时客体持续读盘，到标题后几乎为 0。宿主在这类场合
        （例如模拟器冷启动）传这个模式，这里每秒读一次客体 ``/proc/vmstat`` 的 ``pgpgin`` 算读盘速度：

        1. 读速连续 ``DISK_QUIET_SAMPLES`` 次低于 ``DISK_QUIET_READ_BYTES_PER_SECOND``、且当前画面
           有内容，就下发；
        2. 到 ``not_before``（上限）时画面有内容就按上限下发；还是黑屏 / 纯色就继续等，出画面
           再下发，从开始等算满 ``TASK_START_GATE_MAX_SECONDS`` 照常下发；
        3. 截不到图、或读不到 ``pgpgin``，退回按时间：等满上限就下发。
        """

        started = time.monotonic()
        hard_end = started + TASK_START_GATE_MAX_SECONDS
        if self._run_deadline_at is not None:
            # 截止时刻比上限还早时只等到截止时刻，下面按超时收尾。
            hard_end = min(hard_end, started + self._run_deadline_at - time.time())
        cap_end = min(started + (not_before - time.time()), hard_end)
        self.send_log(
            f"游戏刚启动，最多等 {max(cap_end - started, 0):.0f}s；画面有内容且读盘连续 "
            f"{DISK_QUIET_SAMPLES}s 低于 1 MB/s 就提前下发任务"
        )

        try:
            last_bytes = _guest_read_bytes(self.controller)
        except Exception as exc:
            self._hold_task_start_by_time(cap_end, f"读不到客体读盘量（{exc}）")
            return
        last_at = time.monotonic()

        quiet_samples = 0
        while time.monotonic() < cap_end:
            self._hold_task_start_until(
                min(time.monotonic() + DISK_QUIET_SAMPLE_INTERVAL_SECONDS, cap_end)
            )
            try:
                read_bytes = _guest_read_bytes(self.controller)
            except Exception as exc:
                self._hold_task_start_by_time(cap_end, f"读不到客体读盘量（{exc}）")
                return
            now = time.monotonic()
            # 计数器回绕或变小（重启过之类）时增量截成 0
            read_rate = max(read_bytes - last_bytes, 0) / max(now - last_at, 1e-3)
            last_bytes, last_at = read_bytes, now
            if read_rate >= DISK_QUIET_READ_BYTES_PER_SECOND:
                quiet_samples = 0
                continue
            quiet_samples += 1
            if quiet_samples < DISK_QUIET_SAMPLES:
                continue
            state = self._startup_screen_state()
            if state is None:
                self._hold_task_start_by_time(cap_end, "截不到画面")
                return
            if state == "content":
                self.send_log(
                    f"画面有内容、读盘已连续 {DISK_QUIET_SAMPLES}s 低于 1 MB/s，下发任务"
                    f"（实际等了 {time.monotonic() - started:.0f}s）"
                )
                return

        self._raise_if_deadline_hit()
        state = self._startup_screen_state()
        if state is None:
            self.send_log("截不到画面，按上限下发任务")
            return
        if state == "content":
            self.send_log(
                f"等满 {time.monotonic() - started:.0f}s，画面有内容，按上限下发任务"
            )
            return
        left = hard_end - time.monotonic()
        self.send_log(
            f"等满上限时画面仍是黑屏或纯色，继续等画面出来（最多再等 {max(left, 0):.0f}s）"
        )
        blank_since = time.monotonic()
        while True:
            left = hard_end - time.monotonic()
            if left <= 0:
                self._raise_if_deadline_hit()
                self.send_log(
                    f"已等到上限 {TASK_START_GATE_MAX_SECONDS:.0f}s，画面仍是黑屏或纯色，"
                    "照常下发任务"
                )
                return
            self._hold_task_start_until(
                time.monotonic() + min(STARTUP_SCREEN_SAMPLE_INTERVAL_SECONDS, left)
            )
            state = self._startup_screen_state()
            if state is None:
                self.send_log("截不到画面，按上限下发任务")
                return
            if state == "content":
                self.send_log(
                    f"画面出来了，下发任务（黑屏多等了 {time.monotonic() - blank_since:.0f}s）"
                )
                return

    def _startup_screen_state(self) -> str | None:
        """当前画面：``content`` 有内容、``blank`` 黑屏或纯色、``None`` 截不到。"""

        try:
            frame = _sample_startup_screen(self.controller)
        except Exception:
            return None
        if frame is None:
            return None
        return "blank" if _startup_screen_is_blank(frame) else "content"

    def _hold_task_start_until(self, end: float) -> None:
        """等到单调时钟 ``end``；停止请求、运行截止都能立即打断。"""

        while True:
            left = end - time.monotonic()
            if left <= 0:
                return
            if self._stop_requested.wait(timeout=min(1.0, left)):
                raise RuntimeError("MaaFW 任务已停止")
            self._raise_if_deadline_hit()

    def _hold_task_start_by_time(self, cap_end: float, reason: str) -> None:
        """判据取不到时退回按时间：等满上限就下发。"""

        self.send_log(f"{reason}，退回按时间：等满上限就下发任务")
        self._hold_task_start_until(cap_end)
        self._raise_if_deadline_hit()

    def _run_tasks(self) -> list[str]:
        completed_tasks: list[str] = []
        self._completed_tasks = completed_tasks
        self._failed_task_errors = []
        total_tasks = len(self.plan.tasks)
        for index, task in enumerate(self.plan.tasks):
            # 先于停止检查设：两个任务之间点停止时，记的是接下来要跑的这个，
            # 不是上一个已完成的
            self._current_task_name = task.name
            if self._stop_requested.is_set():
                raise RuntimeError("MaaFW 任务已停止")
            tasker = self.tasker
            if tasker is None:
                raise RuntimeError("MaaFW tasker 已释放，无法继续投递任务")
            display_name = _task_display_name(task)
            self.send_log(_format_task_config_log(task))
            self._log_detail(_format_task_config_detail_log(task))
            self.send_log(f"正在运行任务: {display_name}")
            self._task_failure_summaries.clear()
            self._node_success_seq.clear()
            with self._focus_lock:
                self._focus_log_count = 0
            self._failed_controller_actions.clear()
            with self._signal_lock:
                self._project_stop_node = None
            # 上一个任务超时留下的标记要在投递前清掉：投递本身抛错时定时器还没起，
            # 不清的话这次投递失败会被当成「单任务超时」收尾。
            self._task_deadline_hit.clear()
            if self._loop_guard is not None:
                # 上一个任务若是被单任务时限抢先收尾，打转判定发起的停止可能还没落地；
                # 先等它做完，否则它会停掉这次投递的任务，被当成脚本侧强停跳过本轮。
                self._join_loop_guard_stop()
                # 每个任务从零开始数循环；上一个任务的命中标记同理清掉。
                with self._loop_guard_lock:
                    self._loop_guard.reset()
                    self._loop_guard_hit = None
            pipeline_override = self._task_pipeline_override(task)
            try:
                with self._post_lock:
                    self._raise_if_deadline_hit()
                    # 运行记录的「任务开始」放在投递前这次截止检查之后：两个任务之间整轮
                    # 时限到点时，下一个任务从没投递，应保持「没轮到」，不能记成开始后超时。
                    # 投递本身失败仍算开始过（按失败收尾）。
                    self._record_task_started(index, task)
                    # 在投递之前置位（仍在锁内，定时器看不到中间态）：投递返回前就可能
                    # 有节点通知送达，信号判定要认得出它属于这个任务。
                    self._set_task_in_flight(task.name)
                    try:
                        if pipeline_override:
                            job = tasker.post_task(task.entry, pipeline_override)
                        else:
                            job = tasker.post_task(task.entry)
                        # 仍在投递锁内：定时器到点前一定看得到「这个任务在跑」。
                        self._start_task_deadline_timer(task)
                    except BaseException:
                        self._cancel_task_deadline_timer()
                        self._set_task_in_flight(None)
                        raise
                try:
                    self._wait_job(job)
                finally:
                    # 先撤定时器再撤「在跑」标记：撤了标记之后触发的定时器会看到
                    # 「没有任务在跑」而直接放过，不会再停掉下一个任务。
                    self._cancel_task_deadline_timer()
                    self._set_task_in_flight(None)
            except Exception as exc:
                if self._stop_requested.is_set():
                    raise RuntimeError("MaaFW 任务已停止") from exc
                # 信号节点命中后是我们自己 post_stop 的：要先于超时与脚本侧强停判定，
                # 否则会被记成任务失败或「任务被脚本侧强制停止」。
                if self._finish_on_signal(task, display_name):
                    break
                if isinstance(exc, MaaFWRunTimeoutError):
                    # 投递前就到点了（锁内那次检查抛的）：截一张当前画面再往上抛
                    self._raise_if_deadline_hit(task.name)
                # 超时的 post_stop 也会让当前任务以失败返回，要先于普通失败判定：
                # 否则它会被记成任务失败，甚至被 `_external_stop_active` 当成脚本侧强停。
                self._raise_if_deadline_hit(task.name, only_if_stopped=True)
                # 单任务时限到了同样是 post_stop 打断的返回，要早于普通失败判定，
                # 否则用户看到的是「任务失败」而不是「超时」。
                if handled := self._handle_task_deadline(task, index):
                    if handled == "skip_rest":
                        break
                    time.sleep(0.1)
                    continue
                # 原地打转检测的停止同样是我们自己 post_stop 的，同一个位置收尾。
                if handled := self._handle_loop_guard(task, index):
                    if handled == "skip_rest":
                        break
                    time.sleep(0.1)
                    continue
                message = str(exc)
                if isinstance(exc, MaaFWTaskError) and exc.user_message:
                    reason = exc.user_message
                else:
                    # 诊断原文可能是多行（Python 异常、原生 backtrace）：给人看的只取首个
                    # 非空行，否则多任务失败那句的括号会被换行截断。
                    reason = next(
                        (line.strip() for line in message.splitlines() if line.strip()),
                        "MaaFramework 未给出失败原因",
                    )
                if not task.nonFatalMessage:
                    self._failed_task_errors.append(
                        _FailedTask(name=task.name, diagnostic=message, reason=reason)
                    )
                self._mark_task_outcome(
                    OUTCOME_FAILED,
                    CATEGORY_TASK_FAILED,
                    counted=not task.nonFatalMessage,
                )
                self._capture_failure_screenshot(task.name)
                self._raise_if_game_launch_failed(display_name, message, cause=exc)
                if not task.nonFatalMessage:
                    self._raise_if_agent_exited(display_name, message, cause=exc)
                if task.nonFatalMessage:
                    # 特调声明的收尾任务（如 M9A 的关闭游戏）：截图、记一行，不算本轮失败。
                    # 被脚本侧强停时照旧跳过本轮剩余任务，同样不算失败。
                    if self._external_stop_active(tasker):
                        self._mark_task_outcome(
                            OUTCOME_STOPPED, CATEGORY_SCRIPT_STOPPED, counted=False
                        )
                        self.send_log(
                            f"任务被脚本侧强制停止，本轮剩余任务已跳过: "
                            f"{display_name}；{task.nonFatalMessage}"
                        )
                        break
                    self._log(
                        f"任务失败: {display_name}: {reason}；{task.nonFatalMessage}",
                        level=LEVEL_WARNING,
                    )
                    time.sleep(0.1)
                    continue
                if task.abortRoundMessage:
                    # 特调声明的关键任务（如切换账号）没做成，后面的任务会跑在错的状态上
                    raise MaaFWTaskError(
                        f"{task.abortRoundMessage}，本轮已结束: {display_name}: {message}",
                        user_message=(
                            f"{task.abortRoundMessage}，{self._round_end_phrase(index)}"
                            + (f"：{reason}" if reason else "")
                        ),
                    ) from exc
                if self._external_stop_active(tasker):
                    self._mark_task_outcome(OUTCOME_STOPPED, CATEGORY_SCRIPT_STOPPED)
                    self.send_log(
                        f"任务被脚本侧强制停止，本轮剩余任务已跳过: "
                        f"{display_name}: {reason}"
                    )
                    break
                # 这条现在会实时出现在任务日志里，措辞不能对最后一个
                # 任务说「将继续后续任务」。
                if index + 1 < total_tasks:
                    self._log(
                        f"任务失败，将继续后续任务: {display_name}: {reason}",
                        level=LEVEL_ERROR,
                    )
                else:
                    self._log(f"任务失败: {display_name}: {reason}", level=LEVEL_ERROR)
                time.sleep(0.1)
                continue
            if self._stop_requested.is_set():
                raise RuntimeError("MaaFW 任务已停止")
            # 被我们 post_stop 打断的任务 job 不报失败（5.12.3 实测状态是 invalid），
            # 同样先看信号。
            if self._finish_on_signal(task, display_name):
                break
            self._raise_if_deadline_hit(task.name, only_if_stopped=True)
            # 被单任务时限 post_stop 打断的入口也可能回报成功，同样要早于
            # _external_stop_active（我们自己的强停会把 stopping 置位）。
            if handled := self._handle_task_deadline(task, index):
                if handled == "skip_rest":
                    break
                time.sleep(0.1)
                continue
            if handled := self._handle_loop_guard(task, index):
                if handled == "skip_rest":
                    break
                time.sleep(0.1)
                continue
            # MaaFW 会把「被 post_stop 打断」的入口回报成 Task.Succeeded——强停是
            # 由 pipeline 里的动作节点触发的，那个节点本身返回成功。只看
            # `job.failed` 会把一件没做的事记成「任务完成」，整轮还可能被报成
            # 全部成功。这里必须独立判一次。
            if task.nonFatalMessage and self._external_stop_active(tasker):
                # 特调声明的收尾任务：截图、跳过本轮剩余任务，但不算本轮失败
                self._mark_task_outcome(
                    OUTCOME_STOPPED, CATEGORY_SCRIPT_STOPPED, counted=False
                )
                self._capture_failure_screenshot(task.name)
                self._raise_if_game_launch_failed(
                    display_name, "任务被脚本侧强制停止（MaaTaskerPostStop）"
                )
                self.send_log(
                    f"任务被脚本侧强制停止，本轮剩余任务已跳过: "
                    f"{display_name}；{task.nonFatalMessage}"
                )
                break
            if self._external_stop_active(tasker):
                message = "任务被脚本侧强制停止（MaaTaskerPostStop）"
                self._failed_task_errors.append(
                    _FailedTask(name=task.name, diagnostic=message, reason=message)
                )
                self._mark_task_outcome(OUTCOME_STOPPED, CATEGORY_SCRIPT_STOPPED)
                self._capture_failure_screenshot(task.name)
                self.send_log(
                    f"任务未完成，本轮剩余任务已跳过: {display_name}: {message}"
                )
                break
            # 我们自己的停止（用户、超时、打转、信号）和脚本侧 post_stop 上面都已分流；
            # 走到这里还执行过 StopTask 的，是项目自己让它停的。
            # - 命名 pipeline 节点（如按设计提前收尾的节点）：照旧记入 completed_tasks 并标被停止；
            # - Context::run_action_direct 合成的 ``action/StopTask/<uuid>``（如回主界面保护拦停）：
            #   不记入 completed_tasks，避免重试去重、周期记账与完成计数把未执行的任务当成已完成。
            project_stop_node = self._take_project_stop_node()
            if project_stop_node is not None:
                if not project_stop_node.startswith(
                    f"action/{MAAFW_STOP_TASK_ACTION}/"
                ):
                    completed_tasks.append(task.name)
                    self._project_stopped_indexes.append(len(completed_tasks) - 1)
                self._mark_task_outcome(OUTCOME_SUCCEEDED, CATEGORY_PROJECT_STOPPED)
                self._log_detail(
                    f"{DETAIL_LOG_PREFIX}节点 {project_stop_node or '?'} 执行了 "
                    f"{MAAFW_STOP_TASK_ACTION}，任务 {task.name} 被项目停止"
                )
                self.send_log(f"{PROJECT_STOPPED_LOG_PREFIX}{display_name}")
            else:
                completed_tasks.append(task.name)
                self._mark_task_outcome(OUTCOME_SUCCEEDED)
                self.send_log(f"任务完成: {display_name}")
            time.sleep(0.1)
        self._close_task_record()
        return completed_tasks

    def _note_project_stop(self, message: str, details: Any) -> None:
        """节点动作通知里认出 pipeline 的 StopTask：记下投递中的任务是被项目停下的。

        只看结构化字段 ``action_details.action``，不看节点名与文案。动作开始的通知还不带
        ``action_details``；结束时 5.x 发 Succeeded，6.x 发 Cancelled，都认。不比 task_id：
        5.x 里 Context.run_task 起的子任务与主任务共用同一个停止标志，子任务里的 StopTask
        同样停掉主任务，而子任务的通知带的是它自己的 task_id。任务已经回来之后晚到的通知
        不算到下一个任务头上。
        """

        if not message.startswith("Node.Action.") or not isinstance(details, dict):
            return
        action_details = details.get("action_details")
        if not isinstance(action_details, dict):
            return
        if action_details.get("action") != MAAFW_STOP_TASK_ACTION:
            return
        node = details.get("name") or action_details.get("name") or ""
        with self._signal_lock:
            if self._task_in_flight and self._project_stop_node is None:
                self._project_stop_node = str(node)

    def _take_project_stop_node(self) -> str | None:
        """取走当前任务记下的 StopTask 节点名；没执行过 StopTask 返回 None。"""

        with self._signal_lock:
            node, self._project_stop_node = self._project_stop_node, None
        return node

    def _set_task_in_flight(self, task_name: str | None) -> None:
        with self._signal_lock:
            self._task_in_flight = task_name is not None
            self._in_flight_task = task_name

    def _finish_on_signal(self, task: MaaFWTaskRunPlan, display_name: str) -> bool:
        """当前任务是因为信号节点命中而停下的：截证据图、记日志，返回 True 让本轮收尾。

        命中的是哪个任务在回调里就记下了（``_signal_task``），这里不再按「刚回来的
        是谁」推断。
        """

        with self._signal_lock:
            hit = self._signal_hit
            signal_task = self._signal_task
        if hit is None:
            return False
        self._join_signal_stop()
        signal, _ = hit
        self._mark_task_outcome(OUTCOME_STOPPED, CATEGORY_SIGNAL)
        task_name = signal_task or task.name
        if task_name != task.name:
            display_name = next(
                (
                    _task_display_name(item)
                    for item in self.plan.tasks
                    if item.name == task_name
                ),
                task_name,
            )
        self._capture_failure_screenshot(
            task_name, kind=SIGNAL_SCREENSHOT_KINDS[signal]
        )
        self.send_log(f"{SIGNAL_MESSAGES[signal]}，本轮剩余任务已跳过: {display_name}")
        return True

    def _on_signal_notification(self, message: str, details: Any) -> None:
        """信号节点识别命中：置位并在单独线程里停掉当前任务。

        这是框架的回调线程，不能在这里等 post_stop 的 job（停止要等当前任务从回调里
        返回，原地等就是死锁）；截图与收尾留给主线程，和超时截止同一个做法。
        """

        if message != SIGNAL_NOTIFICATION or not isinstance(details, dict):
            return
        name = details.get("name")
        if not isinstance(name, str) or not name:
            return
        spec = self._signal_spec_for(name)
        if spec is None:
            return
        signal, texts = match_signal(spec, details)
        if signal is None:
            self._log_unmatched_signal(name, texts)
            return
        thread: threading.Thread | None = None
        with self._signal_lock:
            if self._signal_hit is not None or self._stop_requested.is_set():
                return
            in_flight_task = self._in_flight_task
            # 只认投递中的任务：任务已经回来了才晚到的通知，不能算到下一个任务头上
            if self._task_in_flight and in_flight_task is not None:
                self._signal_hit = (signal, name)
                self._signal_task = in_flight_task
                thread = threading.Thread(
                    target=self._post_signal_stop,
                    name="maafw-signal-stop",
                    daemon=True,
                )
                self._signal_stop_thread = thread
        if thread is None:
            self._log_detail(
                f"{DETAIL_LOG_PREFIX}信号节点 {name} 命中时没有任务在投递中，已忽略"
            )
            return
        self._log_detail(
            f"{DETAIL_LOG_PREFIX}信号节点 {name} 命中：{signal}，正在停止当前任务"
        )
        thread.start()

    def _log_unmatched_signal(self, name: str, texts: list[str] | None) -> None:
        key = (name, tuple(texts or ()))
        if (
            key in self._signal_unmatched_logged
            or len(self._signal_unmatched_logged) >= SIGNAL_UNMATCHED_LOG_LIMIT
        ):
            return
        self._signal_unmatched_logged.add(key)
        if texts:
            detail = "识别文本: " + " / ".join(texts)
        else:
            detail = "不是 OCR 识别或没有识别文本，按规则无法判定"
        self._log_detail(
            f"{DETAIL_LOG_PREFIX}信号节点 {name} 命中但未匹配任何信号规则，{detail}"
        )

    def _post_signal_stop(self) -> None:
        try:
            self._post_self_stop()
        except Exception as exc:
            self.send_log(f"停止 MaaFW tasker 失败: {exc}")

    def _join_signal_stop(self) -> None:
        thread = self._signal_stop_thread
        if thread is None or thread is threading.current_thread():
            return
        with suppress(RuntimeError):
            thread.join(timeout=SIGNAL_STOP_JOIN_SECONDS)

    def _capture_failure_screenshot(
        self, task_name: str, *, kind: str = "failed"
    ) -> None:
        """把任务失败当刻的画面存成 PNG，随运行结果回传宿主。

        画面就是用户排查时最想看的那一眼——卡在哪个弹窗、哪个界面。
        取消（stop_requested）不算失败，不截；controller 已经没了也截不到。
        截图失败只记一行日志，绝不能反过来影响任务结果。
        ``kind`` 进文件名：普通失败是 ``failed``，超时停下的是 ``timeout``，信号节点
        命中的证据图是 ``maintenance`` / ``clientupdate``。
        """

        directory = self._failure_screenshot_dir
        controller = self.controller
        if directory is None or controller is None or self._stop_requested.is_set():
            return
        try:
            data = _encode_current_screen_png(controller)
            directory.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%H%M%S")
            name = _FAILURE_SCREENSHOT_NAME_RE.sub("_", task_name).strip("._")
            name = name[:FAILURE_SCREENSHOT_NAME_LIMIT] or "task"
            prefix = (
                f"{self._failure_screenshot_prefix}."
                if self._failure_screenshot_prefix
                else ""
            )
            path = directory / f"{prefix}{kind}-{stamp}-{name}.png"
            path.write_bytes(data)
        except Exception as exc:
            self.send_log(f"任务失败截图未能保存: {exc}")
            return
        self._failure_screenshots.append(
            MaaFWFailureScreenshot(task=task_name, path=str(path))
        )
        # 信号节点的证据图不是失败截图（维护是跳过）
        label = (
            "截图已保存"
            if kind in SIGNAL_SCREENSHOT_KINDS.values()
            else "任务失败截图已保存"
        )
        self.send_log(f"{label}: {path}")

    def _completed_task_names(self) -> list[str]:
        completed_tasks = getattr(self, "_completed_tasks", [])
        return list(completed_tasks)

    def _wait_job(
        self, job: Job | JobWithResult, *, failure: str | None = None
    ) -> None:
        """等 job 结束，失败时抛带原因的 RuntimeError。

        ``failure``：资源加载、控制器连接这类不是任务的 job 用的说明（如「加载资源失败:
        <路径>」）。它们是普通 Job，取不到节点与失败事件，不给说明就会抛出空串，
        宿主那边只剩「任务执行失败」。
        """

        # MaaFW returns a Job wrapper even when the native Tasker rejects a
        # task (for example, an invalid pipeline override); in that case the
        # native task id is 0 and ``job.failed`` is not reliable.  Treat it as
        # a submission failure instead of reporting an instant success.
        if getattr(job, "job_id", 1) == 0:
            if failure is not None:
                self._log_detail(
                    f"{DETAIL_LOG_PREFIX}{failure}: MaaFW job id=0", level=LEVEL_ERROR
                )
                raise RuntimeError(
                    f"{failure}：MaaFramework 未接受这个请求，原因见本次运行的 .maafw.log"
                )
            self._log_detail(
                f"{DETAIL_LOG_PREFIX}MaaFW tasker 未接受任务（task_id=0）",
                level=LEVEL_ERROR,
            )
            raise RuntimeError(
                "MaaFramework 拒绝了这个任务（多半是任务选项生成的覆盖无效），"
                "原因见本次运行的 .maafw.log"
            )
        job.wait()
        if job.failed:
            detail = None
            if isinstance(job, JobWithResult):
                detail = job.get()
            user_message = self._build_job_failure_message(detail)
            message = self._build_job_failure_diagnostic(detail)
            if not message:
                lead = failure or "MaaFramework 未给出失败原因"
                message = f"{lead}，详见本次运行的 .maafw.log"
            elif failure is not None:
                message = f"{failure}：{message}"
            self._log_detail(f"{DETAIL_LOG_PREFIX}{message}", level=LEVEL_ERROR)
            raise MaaFWTaskError(message, user_message=user_message or None)

    def _on_node_notification(self, message: str, details: dict[str, Any]) -> None:
        """框架每条原始通知都进这里：先打 focus 文案，再记失败摘要。

        任何异常都吞掉——这是框架线程上的回调，抛出去只会让原生层丢通知。
        """

        try:
            self._on_signal_notification(message, details)
        except Exception as exc:  # pragma: no cover - 同上，不能反噬任务
            with suppress(Exception):
                self.send_log(f"处理 MaaFW 信号节点通知失败: {exc}")
        try:
            self._note_project_stop(message, details)
        except Exception as exc:  # pragma: no cover - 同上，不能反噬任务
            with suppress(Exception):
                self._log_detail(
                    f"{DETAIL_LOG_PREFIX}处理 StopTask 通知失败: {exc}",
                    level=LEVEL_WARNING,
                )
        if self._loop_guard is not None:
            try:
                self._on_loop_guard_notification(message, details)
            except Exception as exc:  # pragma: no cover - 同上，不能反噬任务
                if not self._loop_guard_error_logged:
                    self._loop_guard_error_logged = True
                    with suppress(Exception):
                        self._log_detail(
                            f"{DETAIL_LOG_PREFIX}处理原地打转检测通知失败: {exc}",
                            level=LEVEL_WARNING,
                        )
        try:
            focus_texts = self._resolve_focus_texts(message, details)
            for text in focus_texts:
                self._emit_focus(text)
            self._record_task_failure_summary(
                message, details, focus_texts[0] if focus_texts else None
            )
        except Exception as exc:  # pragma: no cover - 诊断路径不能反噬任务
            with suppress(Exception):
                self.send_log(f"处理 MaaFW 通知失败: {exc}")

    def _resolve_focus_texts(self, message: str, details: dict[str, Any]) -> list[str]:
        """按 MaaFW focus 协议取出这条消息要给用户看的文案（已翻译、换好占位、去掉 HTML）。

        新协议（以消息类型为键）之外，同时认 MFAA 的旧协议（``_legacy_focus_values``）：
        Maa_bbb、MaaDuDuL、MaaFgo、MRA、MaaTOT 的发行包里还在用。旧协议只翻译不换
        占位——MFAA 旧协议里的 ``{x}`` 是它私有的计数器语法，不是 details 字段。
        """

        if not isinstance(details, dict):
            return []
        focus = details.get("focus")
        texts: list[str] = []
        if isinstance(focus, dict):
            for raw in _focus_values(focus.get(message)):
                cleaned = _clean_focus_text(
                    _replace_focus_placeholders(self._translate_focus(raw), details)
                )
                if cleaned:
                    texts.append(cleaned)
        for parts in _legacy_focus_values(focus, message):
            cleaned = _clean_focus_text(
                "：".join(self._translate_focus(part) for part in parts)
            )
            if cleaned:
                texts.append(cleaned)
        return texts

    def _translate_focus(self, raw: str) -> str:
        if not raw.startswith("$"):
            return raw
        # 翻不出来就原样打 $key：可见优于隐藏
        return _lookup_i18n_text(raw, self.plan.i18n) or raw

    def _emit_focus(self, text: str) -> None:
        with self._focus_lock:
            self._focus_log_count += 1
            count = self._focus_log_count
        if count <= FOCUS_LOG_LIMIT_PER_TASK:
            self.send_log(f"{FOCUS_LOG_PREFIX}{text}")
            return
        if count == FOCUS_LOG_LIMIT_PER_TASK + 1:
            self.send_log(
                f"{FOCUS_LOG_PREFIX}本任务提示已超过 {FOCUS_LOG_LIMIT_PER_TASK} 条，"
                "其余只进本次运行的 .worker.log"
            )
        if count <= FOCUS_LOG_HARD_LIMIT_PER_TASK:
            self._log_detail(f"{DETAIL_LOG_PREFIX}{FOCUS_LOG_PREFIX}{text}")

    def _record_task_failure_summary(
        self,
        message: str,
        details: dict[str, Any],
        focus_text: str | None = None,
    ) -> None:
        if message == "Node.Action.Succeeded":
            # 节点后来又走通了（on_error 恢复后重跑同一节点、动作成功）：它之前的失败
            # 已经过时，给用户的原因里不能再用。诊断原文照旧保留全部事件。
            # 只认动作成功：WaitFreezes 等其他 Succeeded 在动作失败后照样会发
            # （MaaFW 动作失败后仍执行 post_wait_freezes），不代表恢复。
            name = details.get("name") if isinstance(details, dict) else None
            if name:
                self._failure_event_seq += 1
                self._node_success_seq[str(name)] = self._failure_event_seq
            return
        if message not in MAAFW_FAILURE_EVENT_MESSAGES:
            return
        diagnostic = _format_maafw_failure_event(message, details, focus_text)
        if not diagnostic:
            return
        self._failure_event_seq += 1
        self._log_detail(
            f"{DETAIL_LOG_PREFIX}框架失败事件: {diagnostic}", level=LEVEL_WARNING
        )
        node_details = details.get("node_details")
        summary = _TaskFailureSummary(
            event=message,
            name=str(details.get("name") or ""),
            node_name=str(
                (node_details.get("name") if isinstance(node_details, dict) else None)
                or ""
            ),
            has_action=isinstance(details.get("action_details"), dict),
            texts=tuple(_collect_maafw_detail_texts(details)),
            focus=focus_text,
            diagnostic=diagnostic,
            seq=self._failure_event_seq,
        )
        for previous in self._task_failure_summaries:
            if previous.diagnostic == diagnostic:
                self._task_failure_summaries.remove(previous)
                break
        self._task_failure_summaries.append(summary)
        if len(self._task_failure_summaries) > MAAFW_FAILURE_SUMMARY_LIMIT:
            del self._task_failure_summaries[:-MAAFW_FAILURE_SUMMARY_LIMIT]

    def _resolve_node_names(self, detail: Any | None) -> list[str]:
        """把最后几个节点的数字 id 解析成名字。

        数字 id 对用户没有任何意义，节点名才说明它停在哪一步。只取末尾几个：
        再往前是正常走过的路径，列出来只会淹没重点。逐个容错——取不到就跳过，
        诊断信息不该因为取不到名字而失败。
        """

        node_ids = list(getattr(detail, "node_id_list", None) or [])
        if not node_ids or self.tasker is None:
            return []

        names: list[str] = []
        for node_id in node_ids[-FAILURE_NODE_NAME_LIMIT:]:
            try:
                node = self.tasker.get_node_detail(int(node_id))
            except Exception:  # pragma: no cover - 诊断信息，取不到就算了
                continue
            name = str(getattr(node, "name", "") or "").strip()
            if name and (not names or names[-1] != name):
                names.append(name)
        return names

    def _build_job_failure_message(self, detail: Any | None) -> str:
        """项目 focus、最后停留节点与画面文字组成的用户失败原因。"""

        parts: list[str] = []
        success_seq = self._node_success_seq
        # 节点在这条失败之后又走通过的（on_error 恢复后重跑），这条已经过时
        summaries = [
            item
            for item in self._task_failure_summaries
            if item.seq > success_seq.get(item.name, -1)
            and (not item.node_name or item.seq > success_seq.get(item.node_name, -1))
        ]
        # Tasker 只是任务级汇总；节点的最后一条才说明停在哪、画面上有什么。
        last = next(
            (
                item
                for item in reversed(summaries)
                if item.event != "Tasker.Task.Failed"
            ),
            summaries[-1] if summaries else None,
        )
        # focus、失败类型、画面文字都只取最后那条和它同节点的事件：别的节点的失败
        # 多半已经被 on_error 恢复过，带过来会把旧问题安到最后停下的地方。
        related: list[_TaskFailureSummary] = []
        if last is not None:
            target = last.node_name or last.name
            related = [
                event
                for event in reversed(summaries)
                if event is last or (target and event.name == target)
            ]
        focus = next((item.focus for item in related if item.focus), None)
        if focus:
            parts.append(focus)
        names = self._resolve_node_names(detail)
        location = f"停在 {names[-1]}" if names else ""
        if not location and getattr(detail, "entry", None):
            location = f"入口 {detail.entry} 未能走完"
        if location:
            failure_type = ""
            for event in related:
                if event.event == "Node.NextList.Failed":
                    failure_type = "没认出接下来的画面"
                    break
                if event.event == "Node.Action.Failed" or (
                    event.event == "Node.PipelineNode.Failed" and event.has_action
                ):
                    failure_type = "操作没有完成"
                    break
            parts.append(location + (f"，{failure_type}" if failure_type else ""))
        if last is not None and last.texts:
            parts.append("画面文字：" + " / ".join(last.texts))
        return "；".join(parts)

    def _build_job_failure_diagnostic(self, detail: Any | None) -> str:
        """保留原有节点链与失败事件，供 errorMessage 和 worker 日志排障。"""

        parts: list[str] = []

        names = self._resolve_node_names(detail)
        if names:
            parts.append("最后停在 " + " → ".join(names))
        elif getattr(detail, "entry", None):
            # 连节点名都取不到时，入口名至少还能定位到是哪条流程
            parts.append(f"入口 {detail.entry} 未能走完")

        events = self._describe_failure_events(detail)
        if events:
            parts.append(events)

        return "；".join(parts)

    def _describe_failure_events(self, detail: Any | None) -> str:
        """框架报的失败事件，去掉与节点信息重复的部分。"""

        if not self._task_failure_summaries:
            return ""
        entry = str(getattr(detail, "entry", "") or "").strip()
        kept: list[str] = []
        for event in self._task_failure_summaries[-3:]:
            summary = event.diagnostic
            # `Tasker.Task.Failed, <entry>` 只是重复上面已经说过的入口名
            if entry and summary.strip() in (
                f"Tasker.Task.Failed, {entry}",
                f"Tasker.Task.Failed {entry}",
            ):
                continue
            kept.append(summary)
        return "框架失败事件: " + "；".join(kept) if kept else ""

    def _round_end_phrase(self, index: int) -> str:
        """结束本轮时给人看的结尾：后面确实还有任务才说「剩余任务已跳过」。"""

        if index + 1 < len(self.plan.tasks):
            return "本轮剩余任务已跳过"
        return "本轮已结束"

    def _build_failed_tasks_user_message(self) -> str:
        labels = {task.name: _task_display_name(task) for task in self.plan.tasks}
        failures = self._failed_task_errors
        if len(failures) == 1:
            failed = failures[0]
            return f"{labels[failed.name]}：任务失败" + (
                f"，{failed.reason}" if failed.reason else ""
            )
        parts = []
        for failed in failures[:2]:
            # 多任务时每个括号只留 focus 和「停在哪」，画面文字太长不带；
            # 括号里改用逗号，免得和任务之间的「；」混在一起。
            reason = "，".join(
                part
                for part in failed.reason.split("；")
                if part and not part.startswith("画面文字：")
            )
            parts.append(labels[failed.name] + (f"（{reason}）" if reason else ""))
        if len(failures) > 2:
            parts.append(
                f"另有 {len(failures) - 2} 个："
                + "、".join(labels[failed.name] for failed in failures[2:])
            )
        return f"{len(failures)} 个任务失败：" + "；".join(parts)


def _sample_startup_screen(controller: Any) -> Any | None:
    """截一帧并按 stride 抽样，供启动画面稳定判定用；controller 还没有时返回 None。"""

    if controller is None:
        return None
    job = controller.post_screencap()
    job.wait()
    if job.failed:
        raise RuntimeError("controller 截图失败")
    image = controller.cached_image
    if image is None or getattr(image, "size", 0) == 0:
        return None
    stride = STARTUP_SCREEN_SAMPLE_STRIDE
    return image[::stride, ::stride].astype(np.int16)


def _controller_shell(controller: Any, cmd: str) -> str:
    """经 controller 在设备上跑一条 shell（只有 ADB 控制器支持），返回输出。"""

    post_shell = getattr(controller, "post_shell", None)
    if controller is None or post_shell is None:
        raise RuntimeError("当前 controller 不支持 shell")
    _declare_shell_signatures(Library.framework())
    job = post_shell(cmd, DISK_QUIET_SHELL_TIMEOUT_MS).wait()
    # 只认 succeeded：作业 invalid 时 get() 读到的是 controller 上一次的 shell 输出，
    # 计数不变会被当成「读盘停了」
    if not job.succeeded:
        raise RuntimeError(f"shell 执行失败: {cmd}")
    return str(job.get() or "")


def _declare_shell_signatures(framework: Any) -> None:
    """给 shell 的两个 C 接口补上 ctypes 签名（binding 自己声明过就不动）。

    老 binding（实测 5.12.3、5.14.0b1）没声明：64 位控制器句柄按 C int 传，``post_shell``
    一调用就 ``argument 1: OverflowError: int too long to convert``，读盘闸门因此一直读不到
    读盘量、退回按时间等满上限。5.14.2 起 binding 自己声明了，这里照它的签名补
    （同 :func:`_encode_current_screen_png`）。
    """

    from maa.define import (
        MaaBool,
        MaaControllerHandle,
        MaaCtrlId,
        MaaStringBufferHandle,
    )

    post_shell = framework.MaaControllerPostShell
    if post_shell.argtypes is None:
        post_shell.restype = MaaCtrlId
        post_shell.argtypes = [MaaControllerHandle, ctypes.c_char_p, ctypes.c_int64]
    get_output = framework.MaaControllerGetShellOutput
    if get_output.argtypes is None:
        get_output.restype = MaaBool
        get_output.argtypes = [MaaControllerHandle, MaaStringBufferHandle]


def _guest_read_bytes(controller: Any) -> int:
    """客体累计读入的字节数：``/proc/vmstat`` 的 ``pgpgin``（KB）× 1024。

    找不到 ``pgpgin`` 行、或者值不是数字就抛错，调用方按「读不到」退回按时间。
    """

    for line in _controller_shell(controller, "cat /proc/vmstat").splitlines():
        fields = line.split()
        if len(fields) >= 2 and fields[0] == "pgpgin":
            try:
                return int(fields[1]) * 1024
            except ValueError:
                break
    raise RuntimeError("/proc/vmstat 里没有可用的 pgpgin")


def _startup_screen_is_blank(frame: Any) -> bool:
    """黑屏或整屏一个颜色：还在加载，不算稳定。"""

    return float(frame.std()) < STARTUP_SCREEN_BLANK_STD


def _startup_screen_changed(previous: Any, frame: Any) -> bool:
    """两帧之间有没有肉眼可见的变化。

    逐像素取通道最大差，超过 ``STARTUP_SCREEN_PIXEL_DELTA`` 的抽样点多于
    ``STARTUP_SCREEN_CHANGED_PIXELS`` 个就算变了。数个数而不是看平均差：进度条这种
    只动一小条的变化平均下来会被整屏稀释掉。宁可误判成「在变」——那只是等到上限，
    和以前一样；判「稳定」判早了才会把加载画面交给脚本。
    """

    if previous.shape != frame.shape:
        return True
    delta = np.abs(frame - previous)
    if delta.ndim == 3:
        delta = delta.max(axis=2)
    return (
        int((delta > STARTUP_SCREEN_PIXEL_DELTA).sum()) > STARTUP_SCREEN_CHANGED_PIXELS
    )


def _encode_current_screen_png(controller: Any) -> bytes:
    """截一张当前画面并让 MaaFramework 自己编码成 PNG。

    运行池 venv 里只有 maa + numpy，没有 cv2 / PIL，Python 侧编不了图；
    而 ``MaaImageBufferGetEncoded`` 是 C API 一直导出的函数（返回 PNG 字节），
    只是 Python 绑定从没声明过它，这里自己补上 ctypes 签名。
    """

    job = controller.post_screencap()
    job.wait()
    if job.failed:
        raise RuntimeError("controller 截图失败")
    framework = Library.framework()
    get_encoded = framework.MaaImageBufferGetEncoded
    get_encoded.restype = ctypes.c_void_p
    get_encoded.argtypes = [MaaImageBufferHandle]
    get_encoded_size = framework.MaaImageBufferGetEncodedSize
    get_encoded_size.restype = MaaSize
    get_encoded_size.argtypes = [MaaImageBufferHandle]

    buffer = ImageBuffer()
    if not framework.MaaControllerCachedImage(controller._handle, buffer._handle):
        raise RuntimeError("读取截图缓存失败")
    size = int(get_encoded_size(buffer._handle))
    address = get_encoded(buffer._handle)
    if not size or not address:
        raise RuntimeError("截图缓存为空")
    return ctypes.string_at(address, size)


class _MaaFWResourceLogSink(ResourceEventSink):
    def __init__(self, send_log: Callable[[str], None]) -> None:
        super().__init__()
        self.send_log = send_log

    def on_resource_loading(
        self,
        resource: Resource,
        noti_type: NotificationType,
        detail: ResourceEventSink.ResourceLoadingDetail,
    ) -> None:
        self.send_log(
            f"[MaaFW Resource] {_notification_label(noti_type)}: {detail.path}"
        )


class _MaaFWControllerLogSink(ControllerEventSink):
    def __init__(
        self,
        send_log: Callable[[str], None],
        record_action_failure: Callable[[str], None],
    ) -> None:
        super().__init__()
        self.send_log = send_log
        self.record_action_failure = record_action_failure

    def on_controller_action(
        self,
        controller: Controller,
        noti_type: NotificationType,
        detail: ControllerEventSink.ControllerActionDetail,
    ) -> None:
        if noti_type == NotificationType.Failed:
            self.record_action_failure(str(detail.action or ""))
            self.send_log(
                f"[MaaFW Controller] {_notification_label(noti_type)}: {detail.action}"
            )


class _MaaFWTaskerLogSink(TaskerEventSink):
    def __init__(
        self,
        send_log: Callable[[str], None],
        on_notification: Callable[[str, dict[str, Any]], None],
        note_entry: Callable[[NotificationType, str], None] | None = None,
        log: Callable[..., None] | None = None,
    ) -> None:
        super().__init__()
        self.send_log = send_log
        self.on_notification = on_notification
        self.note_entry = note_entry
        # 带去向 / 级别的出口（MaaFWRunner._log）；没给时只按文案发 send_log
        self.log = log
        # 装上 context sink 后 Node.* 由它负责；这里只剩 Tasker.Task.*。
        # 老 binding 没有 context sink 时保持 True，Node.* 仍从这里过。
        self.handle_node_events = True

    def on_tasker_task(
        self,
        tasker: Tasker,
        noti_type: NotificationType,
        detail: TaskerEventSink.TaskerTaskDetail,
    ) -> None:
        message = f"[MaaFW Tasker] {_notification_label(noti_type)}: {detail.entry}"
        if self.log is None:
            self.send_log(message)
        elif noti_type in (
            NotificationType.Starting,
            NotificationType.Succeeded,
            NotificationType.Failed,
        ):
            # 开始 / 成功是英文入口名，与前后的「正在运行任务 / 任务完成」重复；失败是原样
            # 回声，runner 另发整理过的「任务失败」：都只进 .worker.log
            self.log(
                message,
                audience=AUDIENCE_WORKER_LOG,
                level=(
                    LEVEL_WARNING
                    if noti_type == NotificationType.Failed
                    else LEVEL_INFO
                ),
            )
        else:
            self.log(message)
        if self.note_entry is not None:
            self.note_entry(noti_type, detail.entry)

    def on_raw_notification(
        self,
        tasker: Tasker,
        msg: str,
        details: dict[str, Any],
    ) -> None:
        if msg.startswith("Node.") and not self.handle_node_events:
            return
        self.on_notification(msg, details)


class _MaaFWContextLogSink(_ContextEventSinkBase or EventSink):
    """节点级通知（``Node.*``）的监听器：focus 文案与节点失败摘要都从这里来。

    binding 没有 ContextEventSink 时基类退成 EventSink 只为让模块能导入；
    那种情况下 ``_install_tasker_sink`` 根本不会实例化它。
    """

    def __init__(self, on_notification: Callable[[str, dict[str, Any]], None]) -> None:
        super().__init__()
        self.on_notification = on_notification

    def on_raw_notification(
        self,
        context: Any,
        msg: str,
        details: dict[str, Any],
    ) -> None:
        self.on_notification(msg, details)


def _notification_label(noti_type: NotificationType) -> str:
    if noti_type == NotificationType.Starting:
        return "开始"
    if noti_type == NotificationType.Succeeded:
        return "成功"
    if noti_type == NotificationType.Failed:
        return "失败"
    return "事件"


def _format_task_config_log(task: MaaFWTaskRunPlan) -> str:
    """界面上的那一行：只说任务叫什么、哪些选项改过默认值。

    ``name`` / ``entry`` / ``override_nodes`` 和完整 options 对用户没有意义，
    走 ``_format_task_config_detail_log`` 那条只进 worker.log 的行。
    """

    display_name = _task_display_name(task)
    head = f"任务配置: {display_name} · "
    if not task.nonDefaultOptions:
        return head + "选项全部默认"
    pairs = [
        f"{key}={_format_option_display_value(value)}"
        for key, value in task.nonDefaultOptions.items()
    ]
    line = head + "非默认选项: " + ", ".join(pairs)
    if len(line) <= TASK_CONFIG_LOG_UI_LIMIT:
        return line
    # 逐个去掉尾部的选项，直到放得下「…(+N)」
    kept = list(pairs)
    while kept:
        kept.pop()
        omitted = len(pairs) - len(kept)
        line = (
            head
            + "非默认选项: "
            + ", ".join(kept)
            + f"{', ' if kept else ''}…(+{omitted})"
        )
        if len(line) <= TASK_CONFIG_LOG_UI_LIMIT:
            return line
    return line[: TASK_CONFIG_LOG_UI_LIMIT - 1] + "…"


def _format_option_display_value(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "/".join(str(item) for item in value) or "无"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{k}={v}" for k, v in value.items()) + "}"
    return json.dumps(value, ensure_ascii=False)


def _format_task_config_detail_log(task: MaaFWTaskRunPlan) -> str:
    """完整的任务配置（只进 worker.log）：入口名、全部 options、覆盖的节点。"""

    option_text = json.dumps(
        task.logOptions,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    if len(option_text) > TASK_CONFIG_LOG_VALUE_LIMIT:
        option_text = option_text[:TASK_CONFIG_LOG_VALUE_LIMIT] + "..."

    override_text = ", ".join(task.overrideNodes[:12]) or "-"
    if len(task.overrideNodes) > 12:
        override_text += f", ...(+{len(task.overrideNodes) - 12})"

    return (
        f"{DETAIL_LOG_PREFIX}任务配置: "
        f"name={task.name}; entry={task.entry}; options={option_text}; "
        f"override_nodes={override_text}"
    )


def _format_loop_guard_reason(verdict: LoopGuardVerdict) -> str:
    """原地打转的错误消息：``MaaFW 任务原地打转（A → B 已循环 257 轮 / 10.0 分钟）``。"""

    return (
        f"{LOOP_GUARD_MESSAGE}（{' → '.join(verdict.cycle)} 已循环 "
        f"{verdict.iterations} 轮 / {verdict.elapsed_seconds / 60:.1f} 分钟）"
    )


def _format_loop_guard_detail(verdict: LoopGuardVerdict) -> str:
    """worker 日志里的判定详情：节点循环、轮数、分钟、指纹种数、单轮中位秒数。"""

    return (
        f"{' → '.join(verdict.cycle)}，已循环 {verdict.iterations} 轮 / "
        f"{verdict.elapsed_seconds / 60:.1f} 分钟，最近 {WINDOW_ITERATIONS} 轮识别结果 "
        f"{verdict.distinct_fingerprints} 种，单轮中位 "
        f"{verdict.median_iteration_seconds:.1f} 秒"
    )


def _format_task_limit(seconds: int) -> str:
    """把时限秒数写成用户能对照配置看的单位（整分钟写分钟）。"""

    if seconds > 0 and seconds % 60 == 0:
        return f"{seconds // 60} 分钟"
    return f"{seconds} 秒"


def _task_display_name(task: MaaFWTaskRunPlan) -> str:
    label = task.label
    if isinstance(label, str) and label.strip() and not label.lstrip().startswith("$"):
        return label.strip()
    return task.name


def _format_maafw_failure_event(
    message: str,
    details: dict[str, Any],
    focus_text: str | None = None,
) -> str:
    """把一条失败通知压成一句。details 形状按 MaaFW 5.12.3 实测：

    - ``Node.PipelineNode.Failed``：``name`` 是当前节点，``node_details``
      （``name`` / ``node_id``）是没走通的那个候选；动作失败时还带 ``action_details``。
    - ``Node.Action.Failed``：``action_details.action`` 是动作类型（Click 等），
      ``action_details.name`` 只是节点名的重复。
    - ``Tasker.Task.Failed``：只有 ``entry``。
    """

    parts = [message]

    name = details.get("name") or details.get("entry")
    if name:
        parts.append(str(name))

    node_details = details.get("node_details")
    if isinstance(node_details, dict):
        node_name = node_details.get("name")
        node_id = node_details.get("node_id")
        if node_name and node_id is not None:
            parts.append(f"node={node_name}({node_id})")
        elif node_name:
            parts.append(f"node={node_name}")

    action_details = details.get("action_details")
    if isinstance(action_details, dict):
        action_name = action_details.get("action") or action_details.get("name")
        if action_name:
            parts.append(f"action={action_name}")

    texts = _collect_maafw_detail_texts(details)
    if texts:
        parts.append("text=" + " / ".join(texts[:3]))

    if focus_text:
        parts.append("focus=" + _short_maafw_text(focus_text))

    return ", ".join(parts)


def _focus_values(value: Any) -> list[str]:
    """focus 里某条消息对应的原始文案列表。

    实际项目里出现的形态：字符串；字符串列表；``{"content": …, "display": …}``
    （content 同样是字符串或列表）；``{"trace": true}`` 之类不带 content 的对象
    是给调试器看的，不打。
    """

    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, list):
        return [item for item in value if isinstance(item, str) and item.strip()]
    if isinstance(value, dict):
        content = value.get("content")
        if content is not None:
            return _focus_values(content)
    return []


def _legacy_focus_values(focus: Any, message: str) -> list[tuple[str, ...]]:
    """focus 旧协议在这条消息上要打的原始文案（MFAA ``FocusHandler.ProcessOldProtocol``）。

    每项是一行日志的组成部分：调用方逐段翻译 ``$key``、再用「：」拼成一行。整串 focus
    等价于 ``start``；``toast`` 在动作开始时打，``[标题, 内容]`` 合成一行（MAS 只有运行
    日志这一个渠道），标题与内容分别翻译（MFAA 同）。``aborted``（MFAA 据此中止任务）
    不认：真实发行包里没有用的，而中止任务是行为变化，不在兼容范围内。
    """

    if isinstance(focus, str):
        if message == "Node.Action.Starting" and focus.strip():
            return [(focus,)]
        return []
    if not isinstance(focus, dict):
        return []
    key = _LEGACY_FOCUS_KEYS.get(message)
    if key is None:
        return []
    values: list[tuple[str, ...]] = [(item,) for item in _focus_values(focus.get(key))]
    if message == "Node.Action.Starting":
        toast = _focus_values(focus.get("toast"))
        if toast:
            values.append(tuple(toast[:2]))
    return values


def _replace_focus_placeholders(text: str, details: dict[str, Any]) -> str:
    """``{字段}`` 换成 details_json 里的同名值（MFAA / MXU / CFA 同口径）。

    details 里没有的原样保留（StellaSora 的「选择难度_{难度}」这种不是占位）；
    ``{image}`` 在 MFAA / MXU 里是截图，运行日志放不下图，直接去掉。
    """

    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key == "image":
            return ""
        value = details.get(key)
        if value is None:
            return match.group(0)
        if isinstance(value, str):
            return value
        return json.dumps(value, ensure_ascii=False)

    return _FOCUS_PLACEHOLDER_RE.sub(replace, text)


def _clean_focus_text(text: str) -> str:
    """去掉 HTML 与 ``[color:x]`` 标记、压平空白；带红色/加粗标记的文案前加 ⚠。"""

    unescaped = html.unescape(text)
    warn = bool(
        _FOCUS_WARNING_TAG_RE.search(unescaped)
        or _FOCUS_WARNING_COLOR_MARKUP_RE.search(unescaped)
    )
    unescaped = _FOCUS_COLOR_MARKUP_RE.sub("", unescaped)
    # <br> 换成空格，其余标签直接去掉：中文里内联标签两侧不该多出空格
    cleaned = " ".join(_HTML_TAG_RE.sub("", _HTML_BREAK_RE.sub(" ", unescaped)).split())
    if not cleaned:
        return ""
    # 项目自己写了 ⚠️ 的（MaaEnd 有）不再叠一个
    if warn and not cleaned.startswith("⚠"):
        cleaned = FOCUS_WARNING_MARK + cleaned
    return cleaned


def _collect_maafw_detail_texts(value: Any) -> list[str]:
    texts: list[str] = []

    def walk(item: Any) -> None:
        if len(texts) >= 3:
            return
        if isinstance(item, dict):
            text = item.get("text")
            if isinstance(text, str) and text and text not in texts:
                texts.append(_short_maafw_text(text))
            for child in item.values():
                walk(child)
        elif isinstance(item, list):
            for child in item:
                walk(child)

    walk(value)
    return texts


def _short_maafw_text(text: str, limit: int = 80) -> str:
    sanitized = " ".join(text.split())
    if len(sanitized) <= limit:
        return sanitized
    return sanitized[: limit - 3] + "..."
