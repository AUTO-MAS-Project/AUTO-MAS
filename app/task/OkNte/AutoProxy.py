#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team
#
#   This file is part of AUTO-MAS.
#
#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of
#   the License, or (at your option) any later version.
#
#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty
#   of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See
#   the GNU Affero General Public License for more details.
#
#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.
import ast
import asyncio
import json
import os
import re
import shutil
import time
import uuid
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from pathlib import Path

from app.config import ConfigCollection
from app.core import Notify, Publisher
from app.core.history import aggregate_data
from app.core.notify.task_content import (
    build_script_statistics_payload as build_script_statistics_payload,
)
from app.core.ws import protocol
from app.models.config import OkNteConfig, OkNtePlanConfig, OkNteUserConfig
from app.models.notification import LocalNotice
from app.models.schema import HistoryAggregationItem, HistoryWrite, WSTaskNoticeData
from app.models.task import LogRecord, ScriptItem, UserItem
from app.task.base import ScriptAutoProxyBase
from app.task.client import ClientProcess, client_executable_path, client_launcher_path
from app.task.proxy_helpers import (
    CONFIG_BASE_SHARED,
    push_dispatch_log,
    quick_config_takeover,
    resolve_config_base,
    split_args,
    user_uses_quick_config,
)
from app.task.run_flow import begin_attempt, operation, point
from app.utils import (
    LOG_TYPE_NORMAL,
    SIGN_MODE_REGEX,
    UTC4,
    LogMonitor,
    ProcessInfo,
    compile_log_signs,
    get_logger,
    is_process_alive,
    log_box,
    process,
    update_files,
)
from app.utils import io as _utils_io
from app.utils.common.log import sources as log_source
from app.utils.common.log.patterns import match_log_signs
from app.utils.common.process.manager import (
    has_process_window,
    wait_process_window_ready,
)
from app.utils.common.process.session import desktop_process_target

from . import push_log as _push_log
from .config_schema import (
    DAILY_ROUTINE_CONFIGS_FILE,
    DAILY_ROUTINE_TASK_FILE,
    KNOWN_BUILTIN_CONFIG_FILES,
    LEGACY_DAILY_TASK_FILE,
    _read_json_object,
    append_missing_plugin_routine_items,
    get_all_config_info,
    write_oknte_config_data,
)
from .tools.account_switch import async_switch_account
from .tools.arguments import task_argument
from .tools.backup_archive import (
    archive_mas_runtime_backup,
    ensure_quick_config_dir,
    mas_config_dir,
    quick_config_dir,
)
from .tools.launcher_start import (
    AUTOPLAY_ARG,
    LAUNCHER_EXES,
    LAUNCHER_PROFILES,
    async_start_game_via_launcher,
    async_wait_autoplay_game,
    detect_game_maintenance_text,
    is_known_launcher_exe,
    is_launcher_shell,
    launcher_process_paths,
)
from .tools.native_config import (
    _is_hidden_entry,
    backfill_missing_plugin_configs,
    copy_safe_native_config_dir,
    list_safe_native_json_files,
    publish_staged_config,
    resolve_native_baseline_dir,
    stage_config,
)
from .tools.runtime import OkNteProcessManager, runtime_dir

logger = get_logger("OK-NTE 自动代理")
_monotonic = time.monotonic

_NTE_CLIENT_PROCESS = "HTGame.exe"
_INVALID_CLIENT_MESSAGE = "游戏可执行文件不能填异环启动器，请在游戏管理中将其改为游戏客户端（如 HTGame.exe），启动器路径填在启动器栏"

# 启动方式（Game.LaunchMode）在调度台摘要里的展示文案；未知值按默认的 Autoplay 显示
_LAUNCH_MODE_LABELS = {
    "Autoplay": "静默启动",
    "LauncherUi": "启动器界面启动",
}

# 多账号切换时等待旧游戏完全退出的上限（秒）：
# 异环客户端「自退」不是瞬时的（ok-nte `-e` 退出约 70 秒），若不等待完全退出，
# 下个账号会把「正在退出的残影窗口」误判为可用游戏而复用，导致窗口句柄失效。
_GAME_EXIT_WAIT_SECONDS = 90
# 结束常驻启动器后等它退出（单实例互斥释放）的上限
_LAUNCHER_EXIT_WAIT_SECONDS = 15


def _same_executable_path(first: Path, second: Path | None) -> bool:
    if second is None:
        return False
    return os.path.normcase(os.path.abspath(str(first))) == os.path.normcase(
        os.path.abspath(str(second))
    )


def _load_nte_launcher_path(config_path: Path) -> Path | None:
    launcher_config_path = (
        config_path / "LauncherTask.json" if config_path.is_dir() else config_path
    )
    config = _utils_io.read_file(launcher_config_path)
    if not isinstance(config, dict):
        return None

    launcher_path = Path(str(config.get("Launcher Path") or "").strip())
    if not launcher_path.is_absolute():
        return None
    if is_launcher_shell(launcher_path) or any(
        launcher_path.parent.name.casefold() in (subdir.casefold(), "ntelauncher")
        and launcher_path.name.casefold() == window.casefold()
        for _, subdir, window in LAUNCHER_PROFILES
    ):
        return launcher_path
    return None


def _yes_no(value: bool) -> str:
    return "是" if value else "否"


# 对齐 MaaEnd：专项内置致命日志片段（非账号 Success/Error 配置）；`Script.ErrorLog` 仅追加补充子串
_OKNTE_BUILTIN_FATAL = {
    "disconnected": ("connected:False", "OK-NTE 未连接游戏客户端"),
    "resolution_error": ("Resolution Error", "OK-NTE 游戏分辨率不符合要求"),
    "game_timeout": ("Timed out waiting for game process", "OK-NTE 等待游戏进程超时"),
    "launcher_timeout": (
        "Timed out waiting for launcher process",
        "OK-NTE 等待启动器进程超时",
    ),
}
_OKNTE_BUILTIN_SUCCESS = compile_log_signs(
    r"Successfully Executed Task|任务执行完成|(?ai:task completed)", SIGN_MODE_REGEX
)

_OKNTE_DAILY_TASK_INDEX = 2
_OKNTE_DAILY_LEGACY_ACTIVITY_KEY = "完成每日活跃度"
_OKNTE_DAILY_LEGACY_REQUIRED_SUCCESS = "完成每日活跃度"
_OKNTE_DAILY_ROUTINE_ACTIVITY_IDS = ("daily_anomaly", "daily_anomaly_hunter")
_OKNTE_DAILY_LEGACY_SUCCESS_RE = re.compile(
    r"DailyTask:info_set success\s*(?P<success>\[[^\r\n]*\])"
)
_OKNTE_DAILY_ROUTINE_SUCCESS_RE = re.compile(
    r"DailyRoutineTask:info_set success\s*(?P<success>\[[^\r\n]*\])"
)
_OKNTE_DAILY_ROUTINE_SKIPPED_RE = re.compile(
    r"DailyRoutineTask:info_set skipped\s*(?P<skipped>\[[^\r\n]*\])"
)
_OKNTE_DAILY_ROUTINE_TASK_RE = re.compile(
    r"DailyRoutineTask:(开始任务|任务失败|任务完成): (.+?)\s*$"
)
_OKNTE_DAILY_ROUTINE_SUMMARY_RE = re.compile(
    r"DailyRoutineTask:info_set (success|failed|skipped)(?:[ \t]+(.*)|[ \t]*$)"
)


@dataclass(frozen=True)
class _OkNteDailyResult:
    error: str | None = None
    cinema_only: bool = False
    stop_retry: bool = False


_OKNTE_DAILY_NAME_ALIASES: dict[str, str] = {
    alias: canonical
    for canonical, aliases in (
        (
            "异象巡礼",
            (
                "Anomaly Pilgrimage",
                "異象巡禮",
                "異象巡礼",
                "이상 순례",
                "Peregrinación de anomalías",
                "Peregrinação de anomalias",
            ),
        ),
        (
            "异象界域",
            (
                "Anomaly Zone",
                "異象界域",
                "アノマリーゾーン",
                "아노말리 존",
                "Zona de Anomalías",
                "Zona de Anomalias",
            ),
        ),
        (
            "异象追猎",
            (
                "Anomaly Hunts",
                "異象追獵",
                "異象ハント",
                "이소 추적",
                "Caza de anomalías",
                "Caça às Anomalias",
            ),
        ),
        ("一咖舍", ("Cafe", "カフェ", "카페", "Cafetería", "Cafeteria")),
        (
            "日常领取",
            (
                "Daily Claim",
                "日常領取",
                "デイリー受取",
                "일일 수령",
                "Reclamación diaria",
                "Resgate Diário",
            ),
        ),
        (
            "影院约会",
            (
                "Cinema Date",
                "影院約會",
                "映画館デート",
                "영화관 데이트",
                "Cita en el cine",
                "Encontro no Cinema",
            ),
        ),
        (
            "喷泉签到",
            (
                "Fountain Check-in",
                "噴泉簽到",
                "噴水サインイン",
                "분수 출석 체크",
                "Registro de fuente",
                "Check-in da Fonte",
            ),
        ),
        (
            "异象家具",
            (
                "Anomaly Furniture",
                "異象家具",
                "アノマリー家具",
                "아노말리 가구",
                "Muebles de anomalía",
                "Móveis de Anomalia",
            ),
        ),
        (
            "羁遇赠礼",
            (
                "Bond Gifts",
                "羈遇贈禮",
                "絆の贈り物",
                "인연 선물",
                "Regalos de vínculo",
                "Presentes de vínculo",
            ),
        ),
        (
            "商店购买",
            (
                "Store Purchase",
                "商店購買",
                "ショップ購入",
                "상점 구매",
                "Compra en tienda",
                "Compra na loja",
            ),
        ),
    )
    for alias in aliases
}


def _oknte_daily_name(name: str) -> str:
    return _OKNTE_DAILY_NAME_ALIASES.get(name, name)


def _parse_oknte_daily_summary(raw: str) -> list[str] | None:
    try:
        items = ast.literal_eval(raw.strip())
    except (SyntaxError, ValueError):
        return None
    if isinstance(items, list) and all(isinstance(item, str) for item in items):
        return [_oknte_daily_name(item) for item in items]
    return None


def _oknte_cinema_failure_reason(cinema_log: str) -> tuple[str, bool]:
    if "CinemaDateTask:影院约会准备失败, 重试已用尽" in cinema_log:
        return ("约会准备失败，OK-NTE 已用尽内部重试", False)
    if "CinemaDateTask:left_click fallback_target" in cinema_log:
        return ("已尝试备用角色，约会结果未确认", False)
    if re.search(r"CinemaDateTask:找到目标 [^\r\n]* 但不可用", cinema_log):
        return ("指定的约会角色当前不可选", True)
    if "CinemaDateTask:未找到任何可选目标" in cinema_log:
        return ("未识别到可选约会角色", True)
    return ("OK-NTE 未提供具体的失败原因", False)


def _parse_oknte_info_list(raw: str) -> list[str]:
    try:
        value = ast.literal_eval(raw)
        if isinstance(value, list):
            return [str(item) for item in value]
    except Exception:
        pass

    return [
        item.strip().strip("'\"") for item in raw.strip("[]").split(",") if item.strip()
    ]


def _oknte_daily_requirements(config_dir: Path) -> tuple[bool, bool]:
    """读取旧版每日活跃度和新版日常领取是否必做。"""
    routine_path = config_dir / DAILY_ROUTINE_TASK_FILE
    if routine_path.is_file():
        try:
            data = json.loads(
                routine_path.read_text(encoding="utf-8").removeprefix("\ufeff")
            )
        except (OSError, ValueError):
            return True, True

        items = data.get("Routine Items") if isinstance(data, dict) else None
        if isinstance(items, list):
            activity_required = any(
                isinstance(item, dict)
                and item.get("id") in _OKNTE_DAILY_ROUTINE_ACTIVITY_IDS
                and bool(item.get("enabled"))
                for item in items
            )
            claim_required = next(
                (
                    bool(item.get("enabled"))
                    for item in items
                    if isinstance(item, dict) and item.get("id") == "daily_claim"
                ),
                True,
            )
            return activity_required, claim_required
        return True, True

    legacy_path = config_dir / LEGACY_DAILY_TASK_FILE
    if legacy_path.is_file():
        try:
            data = json.loads(
                legacy_path.read_text(encoding="utf-8").removeprefix("\ufeff")
            )
        except (OSError, ValueError):
            return True, True
        if isinstance(data, dict) and _OKNTE_DAILY_LEGACY_ACTIVITY_KEY in data:
            return bool(data[_OKNTE_DAILY_LEGACY_ACTIVITY_KEY]), True

    return True, True


def _analyze_oknte_daily_log(
    log: str, *, daily_activity_required: bool, daily_claim_required: bool = True
) -> _OkNteDailyResult:
    # 临时复用上游可见日志；上游提供可靠的子任务结果及失败原因后移除此判定。
    # 取最后一轮。结束后若出现新的任务或汇总事件，切到残留轮次；
    # 普通日常尾行只禁用影院停重试，不丢弃已闭合轮次的成败结果。
    _, routine_start, after_start = log.rpartition("DailyRoutineTask:开始执行日常任务")
    complete = False
    if routine_start:
        log, routine_end, trailing = after_start.partition(
            "DailyRoutineTask:结束执行日常任务"
        )
        has_trailing_event = any(
            _OKNTE_DAILY_ROUTINE_TASK_RE.search(line)
            or _OKNTE_DAILY_ROUTINE_SUMMARY_RE.search(line)
            for line in trailing.splitlines()
        )
        if has_trailing_event:
            log = trailing
        elif routine_end and "DailyRoutineTask:" not in trailing:
            complete = True

    summaries: list[tuple[str, list[str] | None]] = []
    recorded_failures: set[str] = set()
    stamina_exempt: set[str] = set()
    failures: dict[str, None] = {}
    cinema_segments: list[str | None] = []
    task_start = None
    task_lines: list[str] = []
    claim_completed = False
    limits = {"异象追猎": 60, "异象界域": 40}

    for line in log.splitlines():
        summary = _OKNTE_DAILY_ROUTINE_SUMMARY_RE.search(line)
        task_event = _OKNTE_DAILY_ROUTINE_TASK_RE.search(line)
        if summary:
            kind, raw = summary.groups()
            summaries.append((kind, _parse_oknte_daily_summary(raw or "")))
        elif task_event:
            event, raw_name = task_event.groups()
            name = _oknte_daily_name(raw_name)
            if event == "开始任务":
                task_start = name
                task_lines = []
                continue
            if event == "任务失败":
                recorded_failures.add(name)
                segment = "\n".join(task_lines)
                stamina = re.findall(r"info_set 当前体力 (\d+)", segment)
                limit = limits.get(name)
                insufficient = (
                    name == task_start
                    and limit is not None
                    and "体力不足，退出" in segment
                    and bool(stamina)
                    and 0 < int(stamina[-1]) < limit
                )
                if insufficient:
                    stamina_exempt.add(name)
                else:
                    failures.setdefault(name, None)
                if name == "影院约会":
                    cinema_segments.append(segment if name == task_start else None)
            elif event == "任务完成" and name == "日常领取":
                claim_completed = True
        else:
            if task_start is not None:
                task_lines.append(line)
            continue

        task_start = None
        task_lines = []

    failed_summaries = [items for kind, items in summaries if kind == "failed"]
    for items in failed_summaries:
        if items is not None:
            for name in items:
                if name not in recorded_failures:
                    failures.setdefault(name, None)
    summary_failed = failed_summaries[0] if len(failed_summaries) == 1 else None

    # 影院停重试仅在完整轮次内恰好有一条带匹配开始段的影院失败，且其余失败项均为
    # 明确体力不足豁免时生效。
    if (
        list(failures) == ["影院约会"]
        and recorded_failures <= {"影院约会", *stamina_exempt}
        and complete
        and [kind for kind, _ in summaries] == ["success", "failed", "skipped"]
        and all(items is not None for _, items in summaries)
        and summary_failed is not None
        and set(summary_failed) == recorded_failures
        and len(cinema_segments) == 1
        and (cinema_segment := cinema_segments[0]) is not None
    ):
        detail, stop_retry = _oknte_cinema_failure_reason(cinema_segment)
        error = (
            f"仅影院约会失败，已停止整轮重试（{detail}）"
            if stop_retry
            else f"OK-NTE 日常任务失败: 影院约会（{detail}）"
        )
        return _OkNteDailyResult(error, cinema_only=True, stop_retry=stop_retry)

    if failures:
        names = [name for name in failures if name != "影院约会"]
        if "影院约会" in failures:
            names.append("影院约会")
        return _OkNteDailyResult(f"OK-NTE 日常任务失败: {'、'.join(names)}")

    if routine_start:
        claim_lists = [
            items for kind, items in summaries if kind != "failed" and items is not None
        ]
        if not complete and (not claim_lists or "DailyRoutineTask error" in log):
            return _OkNteDailyResult("OK-NTE 日常任务未确认正常结束")
        if (
            claim_completed
            or any("日常领取" in items for items in claim_lists)
            or (complete and not daily_claim_required)
        ):
            return _OkNteDailyResult()
        return _OkNteDailyResult("OK-NTE 日常任务未完成日常领取")

    if claim_completed:
        return _OkNteDailyResult()

    routine_success = _OKNTE_DAILY_ROUTINE_SUCCESS_RE.findall(log)
    if routine_success:
        claim_lists = [_parse_oknte_info_list(routine_success[-1])]
        skipped = _OKNTE_DAILY_ROUTINE_SKIPPED_RE.findall(log)
        if skipped:
            claim_lists.append(_parse_oknte_info_list(skipped[-1]))
        if any(
            _oknte_daily_name(name) in _push_log.DAILY_CLAIM_NODES
            for items in claim_lists
            for name in items
        ):
            return _OkNteDailyResult()
        return _OkNteDailyResult("OK-NTE 日常任务未完成日常领取")

    if not daily_activity_required:
        return _OkNteDailyResult()

    legacy_success = _OKNTE_DAILY_LEGACY_SUCCESS_RE.findall(log)
    if not legacy_success:
        return _OkNteDailyResult("OK-NTE 日常任务未确认完成每日活跃度")
    if _OKNTE_DAILY_LEGACY_REQUIRED_SUCCESS not in _parse_oknte_info_list(
        legacy_success[-1]
    ):
        return _OkNteDailyResult("OK-NTE 日常任务未完成每日活跃度")
    return _OkNteDailyResult()


class AutoProxyTask(ScriptAutoProxyBase[OkNteConfig, OkNteUserConfig]):
    """OK-NTE 自动代理：拼 `-t N -e` 启动参数并监控日志"""

    def __init__(
        self,
        script_info: ScriptItem,
        script_config: OkNteConfig,
        user_config: ConfigCollection[OkNteUserConfig],
        game_manager: ClientProcess | None,
    ):
        super().__init__()
        if script_info.task_info is None:
            raise RuntimeError("ScriptItem 未绑定到 TaskItem")

        self.task_info = script_info.task_info
        self.script_info = script_info
        self.script_config = script_config
        self.user_config = user_config
        self.game_manager = game_manager
        self._launched_client: tuple[Path, float] | None = None

        self.cur_user_item: UserItem = self.script_info.user_list[
            self.script_info.current_index
        ]
        self.cur_user_uid = uuid.UUID(self.cur_user_item.user_id)
        self.cur_user_config: OkNteUserConfig = self.user_config[self.cur_user_uid]
        # 来源负责基线，面板独立保存，只在开启时覆盖。
        self.config_base, self.native_base = resolve_config_base(
            self.cur_user_config, CONFIG_BASE_SHARED
        )
        self.plan_active = self.cur_user_config.Info.PlanMode != "Fixed"
        self.curdate = ""
        self.user_run_result_persisted = False
        self.daily_activity_required = True
        self.daily_claim_required = True
        self._stop_daily_retry = False
        self.log_monitor: LogMonitor | None = None
        self._last_log_progress: tuple[datetime | None, float] = (None, _monotonic())
        # final_task 第一行就读取 run_complete；prepare() 中途抛错也会进入收尾，
        # 因此必须在此初始化，否则收尾变成 AttributeError 并跳过进程清理。
        self.run_complete = False
        # log_box：prepare 绑定用户会话，关闭模式不创建底层采集器。
        self._log_source: log_source.LogSource | None = None
        self._log_pipeline: log_box.LogPipeline | None = None
        self._log_user: UserItem | None = None
        self._log_failed = False
        self._log_close_task: asyncio.Task[None] | None = None

    async def _reset_daily_proxy_count(self) -> None:
        self.curdate = datetime.now(tz=UTC4).strftime("%Y-%m-%d")
        if self.cur_user_config.Data.LastProxyDate.strftime("%Y-%m-%d") != self.curdate:
            self.cur_user_config.Data.LastProxyDate = datetime.now(tz=UTC4)
            await self.cur_user_config.commit()
            self.cur_user_config.Data.ProxyTimes = 0
            await self.cur_user_config.commit()

    async def check(self) -> str:
        script_root_path = self.script_config.Info.RootPath
        if not script_root_path or not script_root_path.is_dir():
            return "请设置 OK-NTE 脚本路径"
        if (
            not self.script_config.Script.ScriptPath
            or not self.script_config.Script.ScriptPath.is_file()
        ):
            return "请设置 OK-NTE 脚本路径"
        # prepare() 依赖以下路径，未配置时在启动前拦截，避免任务中途崩溃
        if self.script_config.Script.LogPath is None:
            return "请设置 OK-NTE 日志路径"
        if self.script_config.Script.ConfigPath is None:
            return "请设置 OK-NTE 配置文件路径"

        if (
            self.cur_user_config.Info.PlanMode != "Fixed"
            and self.script_config.Script.ConfigPathMode == "File"
        ):
            return "OK-NTE 计划需要文件夹配置模式，请选择日常配置所在文件夹"

        await self._reset_daily_proxy_count()
        # 单独运行脚本是用户主动指定的一次性运行，不受单日代理次数上限约束
        if (
            self.task_info.is_queue_task
            and self.script_config.Run.ProxyTimesLimit != 0
            and (
                self.cur_user_config.Data.ProxyTimes
                >= self.script_config.Run.ProxyTimesLimit
            )
        ):
            await self.cur_user_item.set_state(status="跳过")
            return "今日代理次数已达上限, 跳过该账号"
        if self.cur_user_config.Info.RemainedDay == 0:
            await self.cur_user_item.set_state(status="跳过")
            return "账号剩余天数为 0, 跳过该账号"

        # 原生来源不做任何下发，脚本原生配置就是本次运行的全部配置来源：缺失时
        # 必须提前报错，否则会静默启动一个未配置的 ok-nte（对齐 Okww）。
        if self.native_base and not self._native_config_ready():
            return "未找到 OK-NTE 脚本原有配置，请先在 OK-NTE 中保存设置"

        if (
            self.script_config.Game.Enabled
            and self.script_config.Game.Type == "Client"
            and self.script_config.Game.LaunchBeforeTask
        ):
            client_path = client_executable_path(self.script_config)
            if client_path is None:
                return "请绑定异环客户端，确认游戏可执行文件路径"
            if is_known_launcher_exe(client_path):
                return _INVALID_CLIENT_MESSAGE
            if self._resolve_launcher_path(use_script_fallback=False) is None:
                return "请设置异环启动器路径"
        if (
            self.script_config.Game.Enabled
            and self.script_config.Game.Type == "URL"
            and self.script_config.Game.LaunchBeforeTask
        ):
            if not str(self.script_config.Game.URL or "").strip():
                return "请设置异环游戏 URL"
            if not str(self.script_config.Game.ProcessName or "").strip():
                return "请设置异环游戏进程名称"

        self.task_index = 2 if self.plan_active else self.cur_user_config.Task.TaskIndex
        try:
            self.task_cli_value = await asyncio.to_thread(
                task_argument, script_root_path, self.task_index
            )
        except ValueError as exc:
            return str(exc)
        return "Pass"

    async def prepare(self):
        self.oknte_process_manager = OkNteProcessManager(self.script_config)
        self.wait_event = asyncio.Event()

        self.user_start_time = datetime.now()
        self.log_start_time = datetime.now().astimezone()

        script_root_path = self.script_config.Info.RootPath
        if script_root_path is None:
            raise ValueError("RootPath未配置，请检查路径设置")
        self.script_root_path = script_root_path
        script_exe_path = self.script_config.Script.ScriptPath
        if script_exe_path is None:
            raise ValueError("ScriptPath未配置，请检查路径设置")
        self.script_exe_path = script_exe_path

        script_log_path = self.script_config.Script.LogPath
        if script_log_path is None:
            raise ValueError("LogPath未配置，请检查路径设置")
        self.script_log_path = script_log_path
        self.log_format = self.script_config.Script.LogPathFormat or ""
        if self.log_format:
            with suppress(ValueError):
                datetime.strptime(self.script_log_path.stem, self.log_format)
                self.log_format = f"{self.log_format}{self.script_log_path.suffix}"
        else:
            self.log_format = self.script_log_path.name

        self.log_time_range = (
            self.script_config.Script.LogTimeStart - 1,
            self.script_config.Script.LogTimeEnd,
        )
        self.log_time_format = self.script_config.Script.LogTimeFormat
        # 成功/失败标志：按显式模式编译，Split 为存量「|」分隔关键字子串包含，
        # Regex 为整条正则；非法正则视为已配置但永不命中，不中断任务执行
        script = self.script_config.Script
        self.log_signs = {
            **{
                key: compile_log_signs(needle)
                for key, (needle, _) in _OKNTE_BUILTIN_FATAL.items()
            },
            "failure": compile_log_signs(script.ErrorLog, script.ErrorLogMode),
            "builtin_success": _OKNTE_BUILTIN_SUCCESS,
            "success": compile_log_signs(script.SuccessLog, script.SuccessLogMode),
        }
        for key, name in (("success", "成功"), ("failure", "失败")):
            if self.log_signs[key].invalid:
                logger.warning(f"OK-NTE {name}日志正则语法错误，该标志将不会命中")
        if not self.log_signs["failure"].configured:
            # 回退到 OkNteConfig 的 ErrorLog 默认串（唯一来源，不在此另抄一份）
            self.log_signs["failure"] = compile_log_signs(OkNteConfig().Script.ErrorLog)
            logger.warning(
                "OK-NTE ErrorLog 去掉过宽容词后为空，已回退为内置默认失败关键词"
            )

        # ── log_box：按声明绑定用户节点采集会话 ──
        # 受账号级「节点详情推送模式」开关控制：关闭时不创建采集器（不读日志、不匹配、
        # 不处理），该账号 push_log 保持为空，报告聚合时自然不含其节点详情。
        # ok-nte 日志文本已是中文，无需前置翻译；open() 记录起始偏移，只采会话内新增。
        self._prepare_log_details(
            self._resolve_log_file_path(),
            mode=self.cur_user_config.Notify.PushLogMode,
            enabled=self.cur_user_config.Notify.PushLogMode != "关闭",
            rotated_name=f"{self.script_log_path.stem}.%Y-%m-%d{self.script_log_path.suffix}",
        )

        # 当前账号配置

        self.exit_on_finish = bool(self.cur_user_config.Task.ExitOnFinish)

        extra_args = split_args(self.script_config.Script.Arguments)

        self.oknte_args = ["-t", self.task_cli_value]
        if self.exit_on_finish:
            self.oknte_args.append("-e")
        self.oknte_args.extend(extra_args)

        # 游戏配置（对齐通用脚本逻辑）；启动器路径在启动时经 _resolve_launcher_path 解析
        self.game_url = self.script_config.Game.URL
        self.game_process_name = self.script_config.Game.ProcessName
        script_config_path = self.script_config.Script.ConfigPath
        if script_config_path is None:
            raise ValueError("ConfigPath未配置，请检查路径设置")
        self.script_config_path = script_config_path

        self.run_complete = False

    def _oknte_legacy_mas_config_dir(self) -> Path:
        return (
            Path.cwd() / "data" / self.script_info.script_id / "Default" / "ConfigFile"
        )

    def _native_config_ready(self) -> bool:
        """原生来源运行前检查：脚本原生配置是否存在（Folder=目录非空 / File=文件存在）。

        从 ScriptConfig 现场解析 ConfigPath：本方法在 check() 阶段调用，早于
        prepare()，此时 self.script_config_path 尚未赋值。
        """

        target = self.script_config.Script.ConfigPath
        if target is None:
            return False
        temp = Path.cwd() / "data" / self.script_info.script_id / "Temp"
        snapshot = _utils_io.read_native_config_snapshot(
            temp, expected_script_id=self.script_info.script_id
        )
        if snapshot is not None and not snapshot.original_exists:
            return False
        if self.script_config.Script.ConfigPathMode == "File":
            return target.is_file()
        with suppress(OSError):
            return target.is_dir() and any(target.iterdir())
        return False

    def _oknte_mas_config_dir(self) -> Path:
        return mas_config_dir(
            self.script_info.script_id,
            "Default"
            if self.config_base == CONFIG_BASE_SHARED
            else str(self.cur_user_uid),
        )

    def _oknte_source_config_dir(self, mas_config_dir: Path) -> Path | None:
        temp = Path.cwd() / "data" / self.script_info.script_id / "Temp"
        has_snapshot = (
            _utils_io.read_native_config_snapshot(
                temp, expected_script_id=self.script_info.script_id
            )
            is not None
        )
        candidates = [
            self._oknte_legacy_mas_config_dir(),
            temp,
        ]
        if not has_snapshot:
            candidates.extend(
                [
                    self.script_config_path,
                    runtime_dir(self.script_root_path) / "configs",
                    self.script_root_path / "configs",
                ]
            )
        for config_dir in candidates:
            if not config_dir.is_dir() or (
                config_dir == temp and not any(temp.iterdir())
            ):
                continue
            with suppress(OSError):
                if config_dir.resolve() == mas_config_dir.resolve():
                    continue
            return config_dir
        return None

    def _ensure_oknte_mas_config_dir(
        self, *, native_baseline: Path | None = None
    ) -> Path:
        mas_config_dir = self._oknte_mas_config_dir()
        if mas_config_dir.exists() and any(mas_config_dir.iterdir()):
            return mas_config_dir

        mas_config_dir.mkdir(parents=True, exist_ok=True)
        if self.script_config.Script.ConfigPathMode == "File":
            temp = Path.cwd() / "data" / self.script_info.script_id / "Temp"
            file_snapshot = _utils_io.read_native_config_snapshot(
                temp, expected_script_id=self.script_info.script_id
            )
            if file_snapshot is not None:
                snap_file = temp / "config.temp"
                source = (
                    snap_file
                    if file_snapshot.original_exists and snap_file.is_file()
                    else None
                )
            elif native_baseline is not None and native_baseline.is_file():
                source = native_baseline
            else:
                source = (
                    self.script_config_path
                    if self.script_config_path.is_file()
                    else None
                )
            if source is None:
                raise FileNotFoundError("OK-NTE 配置文件未初始化，请先设置有效配置路径")
            shutil.copy(
                source,
                mas_config_dir / self.script_config_path.name,
            )
            return mas_config_dir

        source_config_dir = self._oknte_source_config_dir(mas_config_dir)
        if source_config_dir is None:
            raise FileNotFoundError("OK-NTE 配置目录未初始化，请先设置有效配置路径")

        if source_config_dir == self._oknte_legacy_mas_config_dir():
            shutil.copytree(source_config_dir, mas_config_dir, dirs_exist_ok=True)
        else:
            copy_safe_native_config_dir(
                source_config_dir,
                mas_config_dir,
                script_id=self.script_info.script_id,
            )
        return mas_config_dir

    async def set_oknte(self) -> None:
        """将 MAS 侧 OK-NTE 任务配置下发到脚本 working 目录（对齐 General.set_general）。"""

        logger.info("开始配置 OK-NTE 运行参数: 自动代理")
        await process.kill_process(self.script_exe_path)
        if not await self.oknte_process_manager.confirm_stopped(all_sessions=True):
            raise RuntimeError("无法确认旧 OK-NTE 进程已退出，已停止下发配置")

        temp = Path.cwd() / "data" / self.script_info.script_id / "Temp"
        folder_mode = self.script_config.Script.ConfigPathMode == "Folder"
        if not self.native_base or user_uses_quick_config(self.cur_user_config):
            archive_mas_runtime_backup(
                self.script_info.script_id, str(self.cur_user_uid)
            )
        live = self.script_config_path
        if folder_mode:
            native_baseline = resolve_native_baseline_dir(
                temp, live, script_id=self.script_info.script_id
            )
        else:
            file_snapshot = _utils_io.read_native_config_snapshot(
                temp, expected_script_id=self.script_info.script_id
            )
            if file_snapshot is not None:
                snap_file = temp / "config.temp"
                native_baseline = (
                    snap_file
                    if file_snapshot.original_exists and snap_file.is_file()
                    else None
                )
            else:
                native_baseline = live if live.is_file() else None
        # 用任务开始前的原生基线或 MAS 账号配置作为本轮来源。
        if self.native_base:
            baseline = temp if folder_mode else temp / "config.temp"
            source = baseline if baseline.exists() else live
        else:
            mas_dir = self._ensure_oknte_mas_config_dir()
            source = mas_dir if folder_mode else mas_dir / live.name
        with stage_config(source, live, folder_mode=folder_mode) as staged:
            target_dir = staged if folder_mode else staged.parent
            if folder_mode and not self.native_base:
                backfill_missing_plugin_configs(
                    staged, native_baseline, script_id=self.script_info.script_id
                )
            if not folder_mode:
                for name in (DAILY_ROUTINE_TASK_FILE, LEGACY_DAILY_TASK_FILE):
                    sibling = Path(
                        update_files.native_path(live.parent / name, force=True)
                    )
                    if name != live.name and sibling.is_file():
                        shutil.copyfile(sibling, target_dir / name)

            quick_config_takeover(
                self.cur_user_config,
                lambda: self._apply_oknte_quick_config(
                    staged, native_baseline=native_baseline
                ),
            )
            if self.plan_active:
                from app.core import Config
                from app.models.schema import OkNtePlanKey

                from .tools.plan import apply_plan

                plan = Config.PlanConfig[self.cur_user_config.Info.PlanMode]
                if not isinstance(plan, OkNtePlanConfig):
                    raise ValueError("所选计划不是 OkNte 计划表")
                apply_plan(
                    target_dir, OkNtePlanKey.model_validate(plan.get_current_key())
                )
            self.daily_activity_required, self.daily_claim_required = (
                _oknte_daily_requirements(target_dir)
            )
            publish_staged_config(
                staged,
                live,
                temp,
                script_id=self.script_info.script_id,
                folder_mode=folder_mode,
            )
        logger.info("OK-NTE 运行参数配置完成: 自动代理")

    def _apply_oknte_quick_config(
        self, staged_path: Path, *, native_baseline: Path | None = None
    ) -> None:
        """覆盖编辑器实际保存的原生文件，保留暂存目录中缺失的插件日常项与插件子配置。"""

        source = ensure_quick_config_dir(
            self.script_info.script_id,
            str(self.cur_user_uid),
            self.script_config,
            native_config_dir=native_baseline,
        )
        if self.script_config.Script.ConfigPathMode == "Folder":
            from .config_schema import _KNOWN_ROUTINE_IDS

            for info in get_all_config_info():
                filename = info["filename"]
                src = source / filename
                if not src.is_file():
                    continue
                target = Path(
                    update_files.native_path(staged_path / src.name, force=True)
                )
                target.parent.mkdir(parents=True, exist_ok=True)
                if (
                    not self.native_base
                    and filename == DAILY_ROUTINE_TASK_FILE
                    and target.is_file()
                ):
                    quick_data = _read_json_object(src)
                    staged_data = _read_json_object(target)
                    if "Routine Items" in staged_data and not isinstance(
                        staged_data["Routine Items"], list
                    ):
                        raise ValueError(
                            f"OK-NTE 日常任务配置 Routine Items 必须是列表: {target}"
                        )
                    quick_items = quick_data.get("Routine Items")
                    staged_items = staged_data.get("Routine Items")
                    if isinstance(quick_items, list) and isinstance(staged_items, list):
                        merged_items = append_missing_plugin_routine_items(
                            quick_items, staged_items
                        )
                        if merged_items != quick_items:
                            write_oknte_config_data(
                                target, {**quick_data, "Routine Items": merged_items}
                            )
                            continue
                elif (
                    not self.native_base
                    and filename == DAILY_ROUTINE_CONFIGS_FILE
                    and target.is_file()
                ):
                    quick_data = _read_json_object(src)
                    staged_data = _read_json_object(target)
                    merged_data = dict(quick_data)
                    added = False
                    for key, value in staged_data.items():
                        if (
                            isinstance(key, str)
                            and not key.startswith("_")
                            and key not in _KNOWN_ROUTINE_IDS
                            and key not in merged_data
                        ):
                            merged_data[key] = value
                            added = True
                    if added:
                        write_oknte_config_data(target, merged_data)
                        continue
                tmp = target.with_suffix(".json.tmp")
                shutil.copyfile(update_files.native_path(src, force=True), tmp)
                tmp.replace(target)

            # 将 GUI 保存到 QuickConfig 的独立第三方插件 JSON（经安全过滤且排除所有已知内置配置）
            # 原样覆写到暂存目录，避免下轮托管仍读旧值并在任务结束后把旧值回写覆盖 QuickConfig。
            plugin_files = {
                key: src
                for key, src in list_safe_native_json_files(source, strict=True).items()
                if key not in KNOWN_BUILTIN_CONFIG_FILES
            }
            if plugin_files:
                staged_entries_by_key: dict[str, list[str]] = {}
                blocked_staged_keys: dict[str, str] = {}
                with os.scandir(
                    update_files.native_path(staged_path, force=True)
                ) as entries:
                    for entry in entries:
                        entry_key = entry.name.casefold()
                        if _is_hidden_entry(entry) or not entry.is_file(
                            follow_symlinks=False
                        ):
                            blocked_staged_keys.setdefault(entry_key, entry.name)
                            continue
                        staged_entries_by_key.setdefault(entry_key, []).append(
                            entry.name
                        )
                for key, src in plugin_files.items():
                    if key in blocked_staged_keys:
                        raise ValueError(
                            f"暂存目录存在不可覆写的同名隐藏或非普通文件: {blocked_staged_keys[key]}"
                        )
                    matched = staged_entries_by_key.get(key)
                    if matched and len(matched) > 1:
                        names = ", ".join(sorted(matched))
                        raise ValueError(f"暂存目录存在大小写冲突配置文件: {names}")
                    target_name = matched[0] if matched else src.name
                    target = Path(
                        update_files.native_path(staged_path / target_name, force=True)
                    )
                    target.parent.mkdir(parents=True, exist_ok=True)
                    tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
                    try:
                        shutil.copyfile(update_files.native_path(src, force=True), tmp)
                        tmp.replace(target)
                    finally:
                        if tmp.exists():
                            tmp.unlink()
        else:
            src = source / staged_path.name
            target = Path(update_files.native_path(staged_path, force=True))
            tmp = target.with_suffix(".tmp")
            shutil.copyfile(update_files.native_path(src, force=True), tmp)
            tmp.replace(target)
        logger.info("OK-NTE 覆写常规配置已应用")

    async def update_config(self) -> None:
        """将脚本侧配置回写 MAS ConfigFile（对齐 General.update_config）。"""

        # 原生来源：原生配置不属于 MAS，不得把它抄回 MAS 侧 ConfigFile——否则
        # 下一次切回独立来源会把这个原生来源账号的原生配置当成他的独立配置。
        if self.plan_active:
            return
        quick = user_uses_quick_config(self.cur_user_config)
        if self.native_base and not quick:
            logger.info("OK-NTE 原生来源配置：跳过配置回写 MAS")
            return

        mas_config_dir = (
            quick_config_dir(self.script_info.script_id, str(self.cur_user_uid))
            if quick
            else self._oknte_mas_config_dir()
        )
        mas_config_dir.mkdir(parents=True, exist_ok=True)
        if self.script_config.Script.ConfigPathMode == "Folder":
            shutil.copytree(self.script_config_path, mas_config_dir, dirs_exist_ok=True)
        elif self.script_config.Script.ConfigPathMode == "File":
            shutil.copy(
                self.script_config_path,
                mas_config_dir / self.script_config_path.name,
            )
        logger.success("OK-NTE 配置文件已更新")

    def _game_config_summary_lines(self) -> list[str]:
        """游戏配置摘要行（调度台展示用）。"""

        game_args = str(self.script_config.Game.Arguments or "").strip()
        launch_mode = str(self.script_config.Game.LaunchMode or "Autoplay").strip()
        return [
            f"[游戏配置] 账号: {self.cur_user_item.name}",
            f"  启用游戏配置: {_yes_no(bool(self.script_config.Game.Enabled))}",
            f"  任务前启动游戏: {_yes_no(bool(self.script_config.Game.LaunchBeforeTask))}",
            f"  任务后关闭游戏: {_yes_no(bool(self.script_config.Game.CloseOnFinish))}",
            f"  启动方式: {_LAUNCH_MODE_LABELS.get(launch_mode, _LAUNCH_MODE_LABELS['Autoplay'])}",
            f"  启动参数: {game_args or '（无）'}",
        ]

    async def _push_dispatch_log(self, line: str) -> None:
        """向调度台追加流程日志（赋值 script_info.log 会触发 WebSocket 推送）。"""

        await push_dispatch_log(self.script_info, line)

    async def _log_game_config_summary(self) -> None:
        """在调度台开头输出当前托管的游戏相关配置，便于用户确认与问题排查。"""

        await self.script_info.set_log("\n".join(self._game_config_summary_lines()))
        await asyncio.sleep(0)

    def _resolve_launcher_path(
        self, *, use_script_fallback: bool = True
    ) -> Path | None:
        """异环直启会卡界面，优先使用绑定的独立启动器，再从客户端位置推断。"""
        launcher = client_launcher_path(self.script_config)
        client = client_executable_path(self.script_config)
        if (
            launcher is not None
            and launcher.is_file()
            and not _same_executable_path(launcher, client)
            and launcher.name.casefold() != _NTE_CLIENT_PROCESS.casefold()
        ):
            return launcher
        if client is not None and client.is_file():
            for ancestor in client.parents:
                if ancestor.name.casefold() != "client":
                    continue
                for root in ancestor.parents[:2]:
                    for _, subdir, window in LAUNCHER_PROFILES:
                        candidate = root / subdir / window
                        if candidate.is_file():
                            return candidate
                    for window in LAUNCHER_EXES:
                        candidate = root / "NTELauncher" / window
                        if candidate.is_file():
                            return candidate
                    for shell, _, _ in LAUNCHER_PROFILES:
                        candidate = root / shell
                        if candidate.is_file():
                            return candidate
                break
        if use_script_fallback:
            return _load_nte_launcher_path(self.script_config_path)
        return None

    async def _mas_launch_game_before_task(self) -> None:
        """MAS 接管启动游戏，并将各步骤写入调度台日志。"""

        game_type = self.script_config.Game.Type
        await self._push_dispatch_log("正在准备由 MAS 启动游戏...")

        if self.game_manager is not None and game_type == "Client":
            self._launched_client = None
            client_path = client_executable_path(self.script_config)
            if client_path is None:
                raise RuntimeError("请绑定异环客户端，确认游戏可执行文件路径")
            if is_known_launcher_exe(client_path):
                raise RuntimeError(_INVALID_CLIENT_MESSAGE)
            client_process_name = client_path.name
            client_exe = str(client_path)
            await self._push_dispatch_log(
                f"正在检查异环客户端进程 ({client_process_name})..."
            )
            if await has_process_window(client_process_name, exe=client_exe):
                logger.info("检测到异环客户端进程已在运行，跳过由 MAS 重复启动游戏")
                await self._push_dispatch_log("检测到客户端已在运行，跳过启动")
                await self._note_launch_arguments_skipped()
                return

            await self._push_dispatch_log("未检测到运行中的客户端，正在拉起启动器...")
            launcher_path = self._resolve_launcher_path(use_script_fallback=False)
            if launcher_path is None:
                raise RuntimeError(
                    "未找到异环启动器路径，请重新选择游戏目录以定位 NTELauncher 启动器"
                )
            # 启动方式（Game.LaunchMode）：Autoplay = 静默启动（启动器带 /autoplay
            # 后台拉起，无需点击「开始游戏」）；LauncherUi = 启动器界面启动（打开启动器
            # 界面，由 launcher_start 的 OCR 交互点击「开始游戏」）。空值与非法值都按
            # Autoplay 处理，即保持现状行为。
            launch_mode = str(self.script_config.Game.LaunchMode or "Autoplay").strip()
            # 启动器交互在后台线程内同步执行，on_log 契约是同步回调；
            # _push_dispatch_log 是 async 方法，须经 run_coroutine_threadsafe
            # 调度回事件循环（与账号切换的 _push_switch_log 同理）。
            launch_loop = asyncio.get_running_loop()

            def _push_launch_log(line: str) -> None:
                asyncio.run_coroutine_threadsafe(
                    self._push_dispatch_log(line), launch_loop
                )

            window_ready = False

            if launch_mode == "LauncherUi":
                # 「启动器界面启动」保持旧现状：只打开启动器界面（常驻启动器已持有
                # OneSDK/登录管道，这里只是再拉起或把已有窗口调出来），随后由 launcher_start
                # 等启动器窗口、OCR 找并点击「开始游戏」（含更新/下载/弹窗分支）。
                # 不结束启动器：旧流程本就依赖它常驻；两支也绝不互相回退。
                message = (
                    "启动方式为「启动器界面启动」：将打开启动器界面并点击「开始游戏」"
                )
                logger.info(message)
                await self._push_dispatch_log(message)
                point(self, "start_game")
                self._launched_client = (client_path, time.time())
                await self.game_manager.open_launcher(launcher_path)
                window_ready = bool(
                    await async_start_game_via_launcher(
                        launcher_path, client_path=client_path, on_log=_push_launch_log
                    )
                )
            else:
                # 启动器是严格单实例（Global\CoreClient_StartEvent）：它已在运行时，新进程
                # 只会把旧实例窗口调出来后立即退出，/autoplay 既传不进去、也等不到游戏窗口。
                # 故先结束常驻启动器（收尾流程本就会结束它），再按「全新启动」静默拉起。
                launcher_paths = launcher_process_paths(launcher_path)
                if not all(
                    [await process.is_process_stopped(path) for path in launcher_paths]
                ):
                    message = f"检测到启动器 {launcher_path.name} 已在运行，重新拉起以静默启动"
                    logger.info(message)
                    await self._push_dispatch_log(message)
                    for path in launcher_paths:
                        if not await process.kill_process(path, kill_tree=False):
                            raise RuntimeError(f"无法关闭启动器: {path.name}")
                    if not await self._wait_launcher_exit(launcher_path):
                        raise RuntimeError("无法确认启动器已退出，请手动关闭后重试")
                # 优先带 /autoplay 静默拉起：启动器自行进游戏，省掉 OCR 找按钮点击
                # 「开始游戏」这一整段交互（含更新/弹窗等分支）。
                point(self, "start_game")
                self._launched_client = (client_path, time.time())
                await self.game_manager.open_launcher(launcher_path, AUTOPLAY_ARG)
                if await async_wait_autoplay_game(
                    launcher_path, client_path=client_path, on_log=_push_launch_log
                ):
                    window_ready = True
                    message = f"{AUTOPLAY_ARG} 静默启动成功，跳过点击「开始游戏」"
                    logger.info(message)
                    await self._push_dispatch_log(message)
                elif await has_process_window(client_process_name, exe=client_exe):
                    # 启动器等待结束后再次确认客户端窗口，覆盖刚起窗的情况。
                    window_ready = True
                    logger.info(f"{AUTOPLAY_ARG} 等待结束后检测到客户端窗口")
                    await self._push_dispatch_log("已检测到客户端窗口，按已启动处理")
                else:
                    # 静默启动只有 /autoplay 这一条路：超时（启动器没真正接管游戏，
                    # 例如待安装更新未被驱动）不回退去点「开始游戏」（那是「启动器
                    # 界面启动」的方式），直接抛错，交由调用方的失败处理（调度台日志 +
                    # 桌面通知 + 进程结束与重试）
                    raise RuntimeError(
                        f"{AUTOPLAY_ARG} 静默启动未出现游戏窗口（超时），"
                        "请人工确认启动器状态"
                    )
            wait_time = max(int(self.script_config.Game.WaitTime), 0)
            await self._push_dispatch_log(
                f"游戏窗口已出现，正在等待游戏完成启动（最多 {wait_time or 60}s）..."
                if window_ready
                else f"客户端进程已在运行，正在等待游戏完成启动（最多 {wait_time or 60}s）..."
            )
            # 启动器只保证窗口出现，引擎还在初始化时截图仍是空图，等客户区画出来再继续
            target = ProcessInfo(name=client_process_name, exe=client_exe)
            await wait_process_window_ready(target, wait_time)
            await self._push_dispatch_log("游戏启动完成")
            return

        if self.game_manager is not None and game_type == "URL":
            await self._push_dispatch_log("正在通过 URL 协议启动游戏...")
            game_url = str(self.game_url or "").strip()
            game_process_name = str(self.game_process_name or "").strip()
            if not game_url:
                raise RuntimeError("请设置异环游戏 URL")
            if not game_process_name:
                raise RuntimeError("请设置异环游戏进程名称")
            if await has_process_window(game_process_name):
                logger.info(
                    f"检测到异环客户端进程已在运行，跳过启动: {game_process_name}"
                )
                await self._push_dispatch_log("检测到客户端已在运行，跳过启动")
                await self._note_launch_arguments_skipped()
                return
            point(self, "start_game")
            await self.game_manager.open_protocol(
                game_url,
                ProcessInfo(name=game_process_name),
            )
            await wait_process_window_ready(
                ProcessInfo(name=game_process_name),
                max(int(self.script_config.Game.WaitTime), 0),
            )
            await self._push_dispatch_log("游戏启动指令已发送")
            return

    async def _wait_launcher_exit(self, launcher_path: Path) -> bool:
        """等常驻启动器退出：单实例互斥释放后 /autoplay 才能重新静默拉起。"""

        launcher_paths = launcher_process_paths(launcher_path)
        deadline = time.monotonic() + _LAUNCHER_EXIT_WAIT_SECONDS
        while time.monotonic() < deadline:
            # 按进程存活判断（不依赖窗口）：静默启动的启动器本就没有可见窗口
            if all([await process.is_process_stopped(path) for path in launcher_paths]):
                return True
            await asyncio.sleep(1)
        logger.warning(
            f"等待启动器退出超时（{_LAUNCHER_EXIT_WAIT_SECONDS}s）: "
            f"{launcher_path.name}"
        )
        return False

    async def _note_launch_arguments_skipped(self) -> None:
        """游戏已在运行时不会重复启动，配了启动参数的用户要知道这轮没生效。"""

        arguments = str(self.script_config.Game.Arguments or "").strip()
        if arguments:
            message = f"检测到游戏已在运行，本轮不会应用启动参数（{arguments}）"
            logger.info(message)
            await self._push_dispatch_log(message)

    async def handle_pre_oknte_error(
        self, error_message: str, e: Exception | None = None
    ) -> bool:
        """记录前置步骤失败，返回是否已确认旧 OK-NTE 进程退出。"""

        error_detail = f"{error_message}: {e}" if e is not None else error_message
        logger.opt(exception=e is not None).warning(
            f"账号: {self.cur_user_uid} - {error_detail}"
        )
        await self.cur_user_log.set_state(status=error_detail, content=[error_detail])
        await Publisher.send(
            id=self.task_info.task_id,
            type=protocol.TASK_NOTICE,
            data=WSTaskNoticeData(level="error", message=error_detail),
        )

        stopped = await self.kill_managed_process(
            kill_game=self._mas_should_close_game_on_retry()
        )

        try:
            await Notify.send_notice(
                LocalNotice(
                    title="OK-NTE 自动代理出现异常！",
                    message=f"账号 {self.cur_user_item.name} 自动代理时{error_detail}",
                    ticker=f"{self.cur_user_item.name}的自动代理出现异常",
                    duration_seconds=3,
                )
            )
        except Exception:
            pass
        return stopped

    async def main_task(self):
        await self.prepare()
        await self._reset_daily_proxy_count()
        detect_in_desktop = None
        if (desktop := desktop_process_target.get()) is not None:
            from app.task.desktop_session_worker import detect_desktop_maintenance

            detect_in_desktop = partial(
                detect_desktop_maintenance, desktop, "oknte_detect_maintenance", {}
            )

        await self.cur_user_item.set_state(status="运行")
        # 任务前脚本每账号一次，先于全部重试；后置脚本由收尾阶段成对执行
        await self.run_user_scripts_before()

        run_limit = int(self.script_config.Run.RunTimesLimit)
        for i in range(run_limit):
            if self.run_complete:
                break
            self._stop_daily_retry = False
            begin_attempt(self, i + 1)
            logger.info(
                f"账号 {self.cur_user_item.name} - 尝试次数: {i + 1}/{run_limit}"
            )
            await self.cur_user_item.set_state(status="运行")
            self.log_start_time = datetime.now().astimezone()
            await self.cur_user_item.add_log_record(self.log_start_time, LogRecord())
            self.cur_user_log = self.cur_user_item.log_record[self.log_start_time]

            await self._log_game_config_summary()

            # 总开关开启且勾选「任务前启动」时由 MAS 拉起游戏
            if (
                self.script_config.Game.Enabled
                and self.script_config.Game.LaunchBeforeTask
                and (self.game_manager is not None)
            ):
                try:
                    await self._mas_launch_game_before_task()
                except Exception as e:
                    await self._push_dispatch_log(f"游戏启动失败: {e}")
                    await self.cur_user_log.set_state(status=f"游戏启动失败: {e}")
                    await self.cur_user_log.set_state(content=[f"游戏启动失败: {e}"])
                    await Publisher.send(
                        id=self.task_info.task_id,
                        type=protocol.TASK_NOTICE,
                        data=WSTaskNoticeData(
                            level="error", message=f"游戏启动失败: {e}"
                        ),
                    )
                    await self.kill_managed_process(
                        kill_game=self._mas_should_close_game_on_retry()
                    )
                    try:
                        await Notify.send_notice(
                            LocalNotice(
                                title="OK-NTE 自动代理出现异常！",
                                message=f"账号 {self.cur_user_item.name} 游戏启动失败",
                                ticker=f"{self.cur_user_item.name}的自动代理出现异常",
                                duration_seconds=3,
                            )
                        )
                    except Exception:
                        pass
                    if i + 1 < run_limit:
                        await self._push_dispatch_log(
                            f"游戏启动失败，将在稍后重试 ({i + 1}/{run_limit})"
                        )
                        await asyncio.sleep(10)
                    else:
                        await self.cur_user_item.set_state(status="异常")
                    continue

            # 游戏窗口已就绪时先做画面维护检测（公告通道覆盖启动前，这里兜底
            # 「公告未覆盖但维护弹窗已出现」的场景）：命中即跳过当前账号；
            # 维护不会在重试间隔内结束，不再消耗剩余尝试次数
            if await self.skip_on_game_maintenance(
                detect_game_maintenance_text, detect_in_desktop=detect_in_desktop
            ):
                break

            # 游戏启动成功后、下发脚本配置前，按「运行前强制切换账号」开关切号。
            # 开关在游戏配置区，依赖 Game.Enabled 且需开启「任务前启动游戏」（否则游戏非
            # MAS 拉起、无窗口可切）；用户未填写手机号时跳过不切换。
            if (
                self.script_config.Game.AccountSwitch
                and self.script_config.Game.Enabled
                and self.script_config.Game.LaunchBeforeTask
                and (self.game_manager is not None)
            ):
                account_id = (self.cur_user_config.Info.Id or "").strip()
                if not account_id:
                    await self._push_dispatch_log("未配置账号，跳过账号切换")
                else:
                    try:
                        await self._push_dispatch_log("正在强制切换异环登录账号...")
                        # 账号切换在后台线程内同步执行，on_log 契约是同步回调；
                        # _push_dispatch_log 是 async 方法，须经 run_coroutine_threadsafe
                        # 调度回事件循环，否则进度不会推送到调度台且产生未等待协程告警。
                        switch_loop = asyncio.get_running_loop()

                        def _push_switch_log(line: str) -> None:
                            asyncio.run_coroutine_threadsafe(
                                self._push_dispatch_log(line), switch_loop
                            )

                        await async_switch_account(account_id, on_log=_push_switch_log)
                        await self._push_dispatch_log(
                            f"异环账号切换成功：****{account_id[-4:]}"
                        )
                    except Exception as e:
                        await self.handle_pre_oknte_error("异环账号切换失败", e)
                        if i + 1 < run_limit:
                            await self._push_dispatch_log(
                                f"异环账号切换失败，将在稍后重试 ({i + 1}/{run_limit})"
                            )
                            await asyncio.sleep(10)
                        else:
                            await self.cur_user_item.set_state(status="异常")
                        continue

            await self.set_oknte()
            await self._push_dispatch_log(
                f"启动 OK-NTE: -t {self.oknte_args[1]}"
                + (" -e" if self.exit_on_finish else "")
            )
            logger.info(
                f"启动 OK-NTE 进程: {self.script_exe_path} {' '.join(self.oknte_args)}"
            )

            initial_log_path = self._resolve_log_file_path()
            try:
                initial_log_stat = initial_log_path.stat()
            except OSError:
                log_initial_offset = 0
                log_initial_file_id: tuple[int, int] | None = None
            else:
                log_initial_offset = initial_log_stat.st_size
                log_initial_file_id = (
                    initial_log_stat.st_ino,
                    initial_log_stat.st_ctime_ns,
                )

            try:
                with operation(self, "start_script"):
                    await self.oknte_process_manager.open_oknte(
                        self.script_exe_path,
                        *self.oknte_args,
                        on_log=self._push_dispatch_log,
                    )
            except (OSError, RuntimeError) as e:
                stopped = await self.handle_pre_oknte_error("OK-NTE 启动失败", e)
                if not stopped:
                    message = "无法确认旧 OK-NTE 进程已退出，已停止重试"
                    await self.cur_user_log.append_content(f"\n{message}")
                    await self.cur_user_item.set_state(status="异常")
                    await self._push_dispatch_log(message)
                    break
                if i + 1 < run_limit:
                    await self._push_dispatch_log(
                        f"OK-NTE 启动失败，将在稍后重试 ({i + 1}/{run_limit})"
                    )
                    await asyncio.sleep(10)
                else:
                    await self.cur_user_item.set_state(status="异常")
                continue

            # 启动日志监控（文件日志）
            await asyncio.sleep(1)
            point(self, "run")
            self._last_log_progress = (None, _monotonic())
            self.wait_event.clear()
            monitor = LogMonitor(
                self.log_time_range, self.log_time_format, self.check_log
            )
            self.log_monitor = monitor
            if self._resolve_log_file_path() != initial_log_path:
                log_initial_offset = 0
                log_initial_file_id = None
            try:
                await monitor.start_monitor_file(
                    self._resolve_log_file_path,
                    self.log_start_time,
                    initial_offset=log_initial_offset,
                    initial_file_id=log_initial_file_id,
                )
                maintenance_watch = asyncio.create_task(
                    self.watch_game_maintenance(
                        detect_game_maintenance_text,
                        self.wait_event,
                        detect_in_desktop=detect_in_desktop,
                    )
                )
                try:
                    await self.wait_event.wait()
                finally:
                    maintenance_watch.cancel()
                    with suppress(asyncio.CancelledError):
                        await maintenance_watch
            finally:
                await monitor.stop()
                self.log_monitor = None
                current_task = asyncio.current_task()
                if current_task is not None and current_task.cancelling():
                    raise asyncio.CancelledError

            # 运行期间命中维护弹窗：按维护跳过收尾，不再重试；结论与内容
            # 在日志监控停止后落笔，避免被 check_log 的末次轮询覆盖
            if (
                self.user_state(self.cur_user_item).maintenance_skipped
                and self._maintenance_reason
                and self.cur_user_log.status != "Success!"
            ):
                await self.cur_user_log.set_state(status=self._maintenance_reason)
                await self.cur_user_log.append_content(self._maintenance_reason)
                await self.cur_user_item.set_state(status="跳过")
                await self.script_info.set_log(
                    f"{self._maintenance_reason}\n正在中止相关程序"
                )
                # 通知放在最终判定处推送，避免与随后的成功结论互相矛盾
                await self.notify_maintenance_skip(self._maintenance_reason)
                await self.kill_managed_process(
                    kill_game=self._mas_should_close_game_on_retry()
                )
                break

            if self.cur_user_log.status == "Success!":
                self.run_complete = True
                point(self, "run", state="succeeded", key=self._log_result_key)
                # 成功结论晚于维护命中时优先成功，清除标记避免误报维护跳过
                await self.clear_maintenance_hit()
                await self.script_info.set_log(
                    "检测到 OK-NTE 已完成任务\n正在等待相关进程结束"
                )
                # 对齐 MaaEnd：成功时先只结束 OK-NTE；是否关游戏由 Game.CloseOnFinish 在 final_task 决定
                await self._kill_oknte_process()
                if self.script_config.Script.UpdateConfigMode in ("Success", "Always"):
                    await self.update_config()
                await asyncio.sleep(3)
                break

            point(self, "run", state="failed", key=self._log_result_key)
            logger.warning(
                f"账号 {self.cur_user_item.name} - OK-NTE 代理异常: {self.cur_user_log.status}"
            )
            await self.script_info.set_log(
                f"{self.cur_user_log.status}\n正在中止相关程序"
            )
            await self.kill_managed_process(
                kill_game=self._mas_should_close_game_on_retry()
            )
            try:
                await Notify.send_notice(
                    LocalNotice(
                        title="OK-NTE 自动代理出现异常！",
                        message=(
                            f"账号 {self.cur_user_item.name}：{self.cur_user_log.status}"
                            if self._stop_daily_retry
                            else f"账号 {self.cur_user_item.name} 的自动代理出现一次异常"
                        ),
                        ticker=f"{self.cur_user_item.name}的自动代理出现异常",
                        duration_seconds=3,
                    )
                )
            except Exception:
                pass
            if self.script_config.Script.UpdateConfigMode in ("Failure", "Always"):
                await self.update_config()
            if self._stop_daily_retry:
                break
            if i + 1 < run_limit:
                await self.script_info.append_log(
                    f"\n将在稍后重试 ({i + 1}/{run_limit})"
                )
                await asyncio.sleep(10)

    def _game_management_enabled(self) -> bool:
        return bool(self.script_config.Game.Enabled)

    def _mas_should_close_game_after_success(self) -> bool:
        return bool(self.script_config.Game.CloseOnFinish)

    def _mas_should_close_game_on_retry(self) -> bool:
        """独立关闭开启，或由 MAS 启动游戏需要重试时结束游戏。"""
        return bool(self.script_config.Game.CloseOnFinish) or (
            self._game_management_enabled()
            and bool(self.script_config.Game.LaunchBeforeTask)
        )

    def _resolve_log_file_path(self) -> Path:
        # 若用户给了带日期模板的日志路径，则按启动时间格式化文件名
        if self.log_format and self.script_log_path.name != self.log_format:
            try:
                filename = self.log_start_time.strftime(self.log_format)
                return self.script_log_path.with_name(filename)
            except Exception:
                return self.script_log_path
        return self.script_log_path

    def is_log_stalled(
        self, latest_time: datetime, *, minutes: int, has_content: bool = True
    ) -> bool:
        previous, last_progress = self._last_log_progress
        now = _monotonic()
        if previous is None and not has_content:
            return now - last_progress > minutes * 60
        if previous != latest_time:
            last_progress = now
        self._last_log_progress = (latest_time, last_progress)
        return now - last_progress > minutes * 60

    async def check_log(self, log_content: list[str], latest_time: datetime) -> None:
        """与 MaaEnd 类似：内置致命片段优先，再读配置补充；成功；进程结束；超时；否则为运行中。

        `Script.ErrorLog` / `SuccessLog` 仅在 AutoProxy.prepare → 本回调中使用，全仓无第二处运行时判据，
        避免「配置一套、代码另一套」的分裂；内置项保证未改配置时也有基线行为。
        """
        self._stop_daily_retry = False
        log = "".join(log_content)
        await self.cur_user_log.set_state(content=log_content)
        await self.script_info.set_log(log)

        log_status = "OK-NTE 正常运行中"
        user_item_status: str | None = None
        hit = match_log_signs(log, self.log_signs)
        key = hit.key if hit else ""
        daily_result = _OkNteDailyResult()
        if self.task_index == _OKNTE_DAILY_TASK_INDEX and (
            (hit and key not in _OKNTE_BUILTIN_FATAL and key != "failure")
            or (not hit and not self.exit_on_finish)
        ):
            daily_result = _analyze_oknte_daily_log(
                log,
                daily_activity_required=self.daily_activity_required,
                daily_claim_required=self.daily_claim_required,
            )

        if key in _OKNTE_BUILTIN_FATAL:
            log_status = _OKNTE_BUILTIN_FATAL[key][1]
            user_item_status = "异常"
        elif hit and key == "failure":
            log_status = f"OK-NTE：{hit.text}"
            user_item_status = "异常"
        elif daily_result.error and (hit or daily_result.cinema_only):
            # 关闭任务后退出时，完整的影院失败结果可直接结算。
            self._stop_daily_retry = daily_result.stop_retry
            key = "daily_result_failed"
            log_status = daily_result.error
            user_item_status = "异常"
        elif hit:
            log_status = "Success!"
            user_item_status = "完成"
        elif not await self.oknte_process_manager.is_running():
            log_status, key = "OK-NTE 在完成任务前退出", "process_exit"
            user_item_status = "异常"
        elif self.is_log_stalled(
            latest_time,
            minutes=self.script_config.Run.RunTimeLimit,
            has_content=bool(log_content),
        ):
            log_status, key = "OK-NTE 运行超时", "log_timeout"
            user_item_status = "异常"

        self._log_result_key = key
        await self.cur_user_log.set_state(status=log_status)
        if user_item_status is not None:
            await self.cur_user_item.set_state(status=user_item_status)

        logger.debug(f"OK-NTE 日志分析结果: {self.cur_user_log.status}")
        if self.cur_user_log.status != "OK-NTE 正常运行中":
            logger.info(f"OK-NTE 任务结果: {self.cur_user_log.status}, 日志锁已释放")
            self.wait_event.set()

    async def final_task(self):
        self.history.begin_user_history_capture(
            self.script_info,
            self.cur_user_item,
            failed=bool(self.cur_user_item.log_record)
            and not self.run_complete
            and not self.user_state(self.cur_user_item).maintenance_skipped
            and not self.stopped_manually,
        )

        # 结束时先清理进程与监控
        if self.log_monitor is not None:
            with suppress(Exception):
                await self.log_monitor.stop()
        if self.run_complete and not self._mas_should_close_game_after_success():
            await self._kill_oknte_process()
        else:
            kill_game = (
                self._mas_should_close_game_after_success()
                if self.run_complete
                else self._mas_should_close_game_on_retry()
            )
            await self.kill_managed_process(kill_game=kill_game)

        # box 在后台线程读取与归并，返回前已在宿主写入最终节点；
        # 采集异常使用声明中的原有提示，既不阻断脚本收尾，也不改变任务判定。
        await self._close_log_details()

        # 写入历史记录（对齐 General/SRC/MaaEnd 行为）
        await self._persist_user_run_result()
        await self._wait_game_exit_before_next_user()

        await self.run_user_scripts_after()

        history_records = []
        for t, log_item in self.cur_user_item.iter_history_logs():
            if log_item.status == "OK-NTE 正常运行中" or (
                self.stopped_manually
                and log_item is self.cur_user_log
                and log_item.status == "未开始监看日志"
            ):
                await log_item.set_state(status="任务被用户手动中止")

            was_cancelled = (
                self.stopped_manually
                and log_item is self.cur_user_log
                and log_item.status == "任务被用户手动中止"
            )
            if not log_item.content:
                # 启动失败或无日志超时可能早于本体日志，历史和报告仍须保留已有结论。
                if log_item.status == "未开始监看日志":
                    await log_item.set_state(
                        status="未捕获到日志", content=["未捕获到任何日志内容"]
                    )
                else:
                    await log_item.set_state(content=[log_item.status])

            history_records.append(
                HistoryWrite(
                    time=t.astimezone(UTC4),
                    username=self.cur_user_item.name,
                    script_name=self.script_info.name,
                    status=(
                        "success"
                        if log_item.status == "Success!"
                        else "skipped"
                        if (
                            log_item is self.cur_user_log
                            and self.user_state(self.cur_user_item).maintenance_skipped
                        )
                        else "cancelled"
                        if was_cancelled
                        else "error"
                    ),
                    message=log_item.status,
                    logs="".join(log_item.content),
                )
            )

        if history_records:
            await self.history.save_user_history(
                history_records,
                script=self.script_info,
                user=self.cur_user_item,
                log_warning=logger.opt(exception=True).warning,
            )

        if history_records:
            statistics = {
                key: value.value
                for key, value in aggregate_data(
                    [
                        HistoryAggregationItem(time=record.time, data=record.data)
                        for record in history_records
                    ]
                ).data.items()
            }
            statistics["user_info"] = self.cur_user_item.name
            statistics["start_time"] = self.user_start_time.strftime(
                "%Y-%m-%d %H:%M:%S"
            )
            statistics["end_time"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            statistics["user_result"] = (
                "OK-NTE 任务全部完成"
                if self.run_complete
                else self.cur_user_item.result
            )
            # 维护跳过不是失败，统计标题用中性符号而非失败标记
            success_symbol = (
                "√"
                if self.run_complete
                else "-"
                if self.user_state(self.cur_user_item).maintenance_skipped
                else "X"
            )

            try:
                await Notify.push_statistics_report(
                    payload=build_script_statistics_payload(
                        title=f"{datetime.now().strftime('%m-%d')} |{success_symbol}|  {self.cur_user_item.name} 的 OK-NTE 自动代理统计报告",
                        message=statistics,
                        result_label="OK-NTE 执行结果",
                    ),
                    user_config=self.cur_user_config,
                    task_info=self.task_info,
                )
            except Exception as e:
                logger.opt(exception=True).warning(f"推送通知时出现异常: {e}")
                await Publisher.send(
                    id=self.task_info.task_id,
                    type=protocol.TASK_NOTICE,
                    data=WSTaskNoticeData(
                        level="error", message=f"推送通知时出现异常: {e}"
                    ),
                )

    async def _persist_user_run_result(self) -> None:
        if self.user_run_result_persisted:
            return
        self.user_run_result_persisted = True

        self.cur_user_config.Data.LastTaskIndex = getattr(self, "task_index", 0)
        await self.cur_user_config.commit()
        if self.run_complete:
            if (
                self.cur_user_config.Data.ProxyTimes == 0
                and self.cur_user_config.Info.RemainedDay != -1
            ):
                self.cur_user_config.Info.RemainedDay = (
                    self.cur_user_config.Info.RemainedDay - 1
                )
                await self.cur_user_config.commit()
            self.cur_user_config.Data.ProxyTimes = (
                self.cur_user_config.Data.ProxyTimes + 1
            )
            await self.cur_user_config.commit()
            self.cur_user_config.Data.LastProxyStatus = "成功"
            await self.cur_user_config.commit()
            if self.cur_user_item.status != "异常":
                await self.cur_user_item.set_state(status="完成")
            logger.success(f"账号 {self.cur_user_uid} 的 OK-NTE 自动代理任务已完成")
        else:
            maintenance_skipped = self.user_state(
                self.cur_user_item
            ).maintenance_skipped
            # 维护跳过不是失败：保留「跳过」状态并记录维护结果。
            self.cur_user_config.Data.LastProxyStatus = (
                "维护中" if maintenance_skipped else "失败"
            )
            await self.cur_user_config.commit()
            if maintenance_skipped:
                if self.cur_user_item.status not in ("完成", "跳过"):
                    await self.cur_user_item.set_state(status="异常")
            elif self.cur_user_item.status != "完成":
                await self.cur_user_item.set_state(status="异常")

    async def on_crash(self, e: Exception):
        await self.cur_user_item.set_state(status="异常")
        if hasattr(self, "cur_user_log"):
            await self.cur_user_log.set_state(status=f"OK-NTE 运行异常: {e}")
        logger.opt(exception=True).warning(f"OK-NTE 自动代理任务出现异常: {e}")
        if hasattr(self, "wait_event"):
            self.wait_event.set()
        await Publisher.send(
            id=self.task_info.task_id,
            type=protocol.TASK_NOTICE,
            data=WSTaskNoticeData(
                level="error", message=f"OK-NTE 自动代理任务出现异常: {e}"
            ),
        )
        await self.kill_managed_process(
            kill_game=self._mas_should_close_game_on_retry()
        )
        await self._persist_user_run_result()

        # 推送通知（复用 Notify）
        try:
            if (
                hasattr(self, "cur_user_log")
                and self.cur_user_log.status
                and self.cur_user_log.status != "Success!"
            ):
                await Notify.send_notice(
                    LocalNotice(
                        title="OK-NTE 运行异常",
                        message=f"账号 {self.cur_user_item.name}：{self.cur_user_log.status}",
                        ticker="异常",
                        duration_seconds=3,
                    )
                )
        except Exception:
            pass

    async def _kill_oknte_process(self) -> bool:
        """结束 OK-NTE 启动器与本体，并按路径确认退出。"""
        try:
            point(self, "stop_script")
            await self.oknte_process_manager.kill()
        except Exception as e:
            logger.opt(exception=True).warning(
                f"通过进程管理器中止 OK-NTE 进程失败: {e}"
            )
        # 更新前后的两种本体都清理，防止冻结 EXE 脱离启动器后继续占用配置。
        executables = self.oknte_process_manager.cleanup_executables()
        for exe in executables:
            try:
                if not await process.kill_process(exe):
                    logger.warning(f"未能完整清理 OK-NTE 进程，将复核退出状态: {exe}")
            except Exception as e:
                logger.opt(exception=True).warning(f"中止 OK-NTE 进程失败: {exe} ({e})")
        if self.script_config.Game.Enabled and self.script_config.Game.Type == "Client":
            await self._kill_launcher_process(use_script_fallback=False)

        return await self.oknte_process_manager.confirm_stopped()

    async def _kill_launcher_process(self, *, use_script_fallback: bool) -> None:
        try:
            launcher_path = self._resolve_launcher_path(
                use_script_fallback=use_script_fallback
            )
            if launcher_path is not None:
                paths = (
                    launcher_process_paths(launcher_path)
                    if is_launcher_shell(launcher_path)
                    else (launcher_path,)
                )
                # 不结束子进程：游戏由游戏关闭策略单独处理。
                for path in paths:
                    await process.kill_process(path, kill_tree=False)
        except Exception as e:
            logger.opt(exception=True).warning(f"中止异环启动器进程失败: {e}")

    async def _kill_game_process(self) -> None:
        """结束游戏：不依赖 LaunchBeforeTask（可自行开游戏，由 CloseOnFinish/失败重试触发）"""
        game_type = self.script_config.Game.Type
        if self.game_manager is not None:
            try:
                point(self, "stop_game")
                if self._launched_client is None:
                    await self.game_manager.kill()
                else:
                    await self.game_manager.stop_launcher_client(*self._launched_client)
            except Exception as e:
                logger.opt(exception=True).warning(f"通过进程管理器关闭异环失败: {e}")
        try:
            if game_type == "Client":
                # 明确关闭游戏时也清理启动器，包括由本体启动且未开启托管的情况。
                await self._kill_launcher_process(
                    use_script_fallback=not self.script_config.Game.LaunchBeforeTask
                )
        except Exception as e:
            logger.opt(exception=True).warning(f"关闭游戏进程失败: {e}")

    async def kill_managed_process(self, *, kill_game: bool = True) -> bool:
        """清理脚本与可选的游戏进程，返回脚本进程是否已确认退出。"""
        stopped = await self._kill_oknte_process()
        if kill_game:
            await self._kill_game_process()
        return stopped

    async def _wait_game_exit_before_next_user(self) -> None:
        """多账号切换：等上一账号的游戏完全退出后再进下个账号。

        异环客户端进程退出不是瞬时的（ok-nte `-e` 自退约 70 秒）。若不等其完全
        退出，下个账号会把「正在退出的残影窗口」误判为可用游戏而复用，导致
        PostMessage 无效句柄后任务被中止。仅在还有下一个账号、且本次运行预期会
        关闭游戏（`-e` 自退，或按 final_task 的实际 kill 决策结束游戏）时等待；
        最后一个账号与单账号任务不等待。
        """
        if self.script_info.current_index >= len(self.script_info.user_list) - 1:
            return
        # 与 final_task 的 kill_game 决策保持一致：失败/重试路径按
        # _mas_should_close_game_on_retry 结束游戏，也要纳入等待
        kill_game = (
            self._mas_should_close_game_after_success()
            if self.run_complete
            else self._mas_should_close_game_on_retry()
        )
        if not (getattr(self, "exit_on_finish", False) or kill_game):
            return
        if self.script_config.Game.Type == "Client":
            client_path = client_executable_path(self.script_config)
            process_name = (
                client_path.name
                if client_path is not None and not is_known_launcher_exe(client_path)
                else _NTE_CLIENT_PROCESS
            )
        else:
            process_name = str(self.script_config.Game.ProcessName or "").strip()
        if not process_name:
            return
        deadline = time.monotonic() + _GAME_EXIT_WAIT_SECONDS
        while time.monotonic() < deadline:
            # 按进程存活判断（不依赖窗口）：窗口销毁后进程可能仍存活片刻。
            # 全进程扫描是同步 IO，放到线程里免得每秒卡一次事件循环
            if not await asyncio.to_thread(is_process_alive, process_name):
                logger.info(f"游戏进程已完全退出，继续下一账号: {process_name}")
                return
            await asyncio.sleep(1)
        logger.warning(
            f"等待游戏进程退出超时（{_GAME_EXIT_WAIT_SECONDS}s），继续下一账号: {process_name}"
        )

    def _prepare_log_details(
        self, path: Path, *, mode: str, enabled: bool, rotated_name: str | None
    ) -> None:
        """本专项固定来源与账号；读取和交付时机由自身生命周期控制。"""
        self._log_user = self.cur_user_item
        self.user_state(self._log_user).push_log_mode = mode
        self._log_source = None
        self._log_pipeline = None
        self._log_close_task = None
        self._log_failed = False
        if not enabled:
            return
        try:
            pipeline = log_box.LogPipeline()

            for rule in _push_log.OKNTE_PUSH_RULES:
                pipeline.add_rule(*rule)
            pipeline.postprocessors.append(_push_log.oknte_resolve)
            source = log_source.LogSource(
                path, start_from_end=True, rotated_name=rotated_name
            )
            source.open()
            self._log_source = source
            self._log_pipeline = pipeline
        except Exception:
            self._log_failed = True
            logger.opt(exception=True).warning("OkNte 节点采集初始化失败")

    async def _close_log_details(self) -> None:
        """本专项只交付一次；取消先等待交付完成再继续传播。"""
        if self._log_user is None:
            return
        if self._log_close_task is None:
            self._log_close_task = asyncio.create_task(self._collect_log_details())
        cancelled = None
        while not self._log_close_task.done():
            try:
                await asyncio.shield(self._log_close_task)
            except asyncio.CancelledError as error:
                cancelled = error
        self._log_close_task.result()
        if cancelled is not None:
            raise cancelled

    async def _collect_log_details(self) -> None:
        user = self._log_user
        source = self._log_source
        pipeline = self._log_pipeline
        if user is None or (source is None and not self._log_failed):
            return
        if not self._log_failed:
            try:
                assert source is not None and pipeline is not None

                def read():
                    for line in source.read_new():
                        pipeline.feed(line, timestamp=time.time())
                    return pipeline.finish()

                entries = await asyncio.to_thread(read)
                for key in pipeline.matched_keys:
                    point(self, "special", state="matched", key=key)
                for entry in entries:
                    await self.user_state(user).append_push_log(
                        (entry.log_type, entry.text, entry.timestamp)
                    )
            except Exception:
                self._log_failed = True
                logger.opt(exception=True).warning("节点采集或交付失败")

        if self._log_failed:
            try:
                await self.user_state(user).append_push_log(
                    (LOG_TYPE_NORMAL, "⚠️ 节点采集失败", time.time())
                )
            except Exception:
                logger.opt(exception=True).warning("节点采集失败提示无法交付")
