#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2024-2025 DLmaster361
#   Copyright © 2025-2026 AUTO-MAS Team

#   This file is part of AUTO-MAS.

#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of
#   the License, or (at your option) any later version.

#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty
#   of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See
#   the GNU Affero General Public License for more details.

#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.

#   Contact: DLmaster_361@163.com

import asyncio
import os
import time as monotonic_time
from collections.abc import Awaitable, Callable, Iterator
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.core import Community, Notify, Publisher, Startup
from app.core.change_drain import ChangeGate, TaskAdmissionClosed
from app.core.ws import protocol
from app.models.notification.community import community_notification_results
from app.models.schema import TaskSelectionNode, WSEnvelope
from app.models.task import TaskTriggerReason
from app.services import telemetry as _service_telemetry
from app.utils import UTC4, UTC8, get_logger, startup
from app.utils import environment as _utils_environment
from app.utils.common.process.scope import detached_process_context

from .community.scheduling import (
    TASK_COMMUNITY_SOURCES,
    CommunityTriggerSource,
)
from .config import Config
from .desktop_session.lifecycle import (
    DesktopSessionDisconnected,
    DesktopSessionLifecycle,
)
from .game_calendar import CALENDAR_REFRESH_INTERVAL_SECONDS, GameCalendar
from .schedule_plan import iter_timed_slots

logger = get_logger("主业务定时器")

# 定时错过后的补跑宽限：计划时刻过去不超过这么久（按真实流逝时间）才补跑一次。
# 只兜住短暂的睡眠 / 卡顿与春季跳表，不补长时间关机或整夜睡眠错过的定时。
TIMED_START_GRACE = timedelta(minutes=10)
# 没触发记录写库失败时最多积压的条数。
MISSED_BACKLOG = 500
_COMMUNITY_POWER_DRAIN_SECONDS = 30.0


def _local_now() -> datetime:
    """当前时刻（带本地偏移），单独抽出便于测试注入。"""

    return datetime.now().astimezone()


class _MainTimer:
    def __init__(self):
        self.started = False
        self._wakeup_signature: tuple[Path, tuple[tuple[int, int, int], ...]] | None = (
            None
        )
        self._wakeup_attempt: tuple[Path, tuple[tuple[int, int, int], ...]] | None = (
            None
        )
        self._wakeup_retry_at = 0.0
        self._wakeup_notice_sent = False
        self._resume_wakeup: bool | None = None
        self.startup_task: asyncio.Task[None] | None = None
        self._startup_dispatched = False
        self._startup_scan_pending = False
        self._startup_sign_pending = False
        self._startup_attempted: set[str] = set()
        self._login_request: str | None = None
        self._login_delivered = False
        self._waiting_startups: set[str] = set()
        self._ready_startups: set[str] = set()
        self._blocked_occurrences: set[tuple[str, TaskTriggerReason, object]] = set()
        self.wakeup_timer: asyncio.Task[None] | None = None
        self.second_timer: asyncio.Task[None] | None = None
        self.hour_timer: asyncio.Task[None] | None = None
        self.calendar_timer: asyncio.Task[None] | None = None
        self.calendar_send_task: asyncio.Task[None] | None = None
        self.community_sign_task: asyncio.Task | None = None
        # 已完整扫描到的时刻，首次扫描或封口时确定左边界。
        self._timed_cursor: datetime | None = None
        # 保留期清理上次执行到的本地日期（YYYY-MM-DD），None 表示本次运行尚未执行
        self._last_cleanup_date: str | None = None
        # 已触发过的 (队列, 时间槽, 计划时刻)，防止秋季回拨重复的钟点再触发一次
        self._timed_fired: set[tuple[str, str, datetime]] = set()
        # 定时循环里各步骤最近一次的异常摘要，用于同一错误只记一次日志
        self._loop_errors: dict[str, str] = {}
        # 计划了但没派发的触发，由运行区间记录一并写库：(队列, 原因, 计划时刻, 缘由)
        self._missed: list[tuple[str, str, datetime, str]] = []
        self._missed_seen: set[tuple[str, str, datetime]] = set()

    @property
    def timed_resume_from(self) -> datetime | None:
        """供跨进程更新重启接续使用的带偏移定时游标。"""
        return self._timed_cursor or self._update_resume_from()

    def _update_resume_from(self) -> datetime | None:
        resume = Startup.timed_resume_from
        if (
            Startup.start_reason == "update_restart"
            and resume is not None
            and not self.is_scheduled_wakeup()
        ):
            return resume.astimezone()
        return None

    def ensure_timed_cursor(self, now: datetime | None = None) -> datetime:
        if self._timed_cursor is None:
            now = now or _local_now()
            if self.is_scheduled_wakeup():
                self._timed_cursor = now - TIMED_START_GRACE - timedelta(microseconds=1)
            else:
                self._timed_cursor = self._update_resume_from() or (
                    now.replace(second=0, microsecond=0) - timedelta(microseconds=1)
                )
        return self._timed_cursor

    def is_scheduled_wakeup(self) -> bool:
        """明确的唤醒启动，或恢复时仍有前五分钟至补跑宽限内的有效定时。"""
        if os.getenv("AUTO_MAS_SCHEDULED_WAKEUP") == "1":
            return True
        resumed_at = os.getenv("AUTO_MAS_SYSTEM_RESUME")
        if not resumed_at:
            return False
        # 两个消费者共享启动时的判定，不能因初始化耗时、派发或重连而改变。
        if self._resume_wakeup is not None:
            return self._resume_wakeup
        self._resume_wakeup = self.has_pending_wakeup_schedule(
            datetime.fromisoformat(resumed_at).astimezone()
        )
        return self._resume_wakeup

    def has_pending_wakeup_schedule(self, at: datetime) -> bool:
        """是否有已进入提前唤醒或补跑窗口、且尚未派发的队列定时。"""
        now_wall = at.replace(tzinfo=None)
        return any(
            planned.replace(second=0, microsecond=0) - timedelta(minutes=5)
            <= now_wall
            <= planned + timedelta(minutes=10)
            for planned in self._pending_wakeup_slots(at)
        )

    def _pending_wakeup_slots(self, at: datetime) -> Iterator[datetime]:
        """枚举补跑窗口及未来一周内尚未派发的有效定时。"""
        if not Config.setting.Start.IfScheduledWakeUp:
            return
        now_wall = at.replace(tzinfo=None)
        # 覆盖前一天到七天后的整日，与提前唤醒同步的系统任务范围一致。
        window_start = datetime.combine(
            now_wall.date() - timedelta(days=1), datetime.min.time()
        ) - timedelta(microseconds=1)
        window_end = datetime.combine(
            now_wall.date() + timedelta(days=7), datetime.max.time()
        )
        for queue in Config.QueueConfig.values():
            last_run = queue.Data.LastTimedStart.replace(tzinfo=None)
            for _, planned in iter_timed_slots(queue, window_start, window_end):
                if planned > last_run:
                    yield planned

    async def sync_scheduled_wakeup(self, *, force: bool = False) -> None:
        """把已提交的队列定时同步到系统；开发环境不改系统任务。"""
        if _utils_environment.is_development_environment() or not startup.supported:
            return
        times: set[tuple[int, int, int]] = set()
        weekdays = (
            "Monday",
            "Tuesday",
            "Wednesday",
            "Thursday",
            "Friday",
            "Saturday",
            "Sunday",
        )
        if Config.setting.Start.IfScheduledWakeUp:
            for queue in Config.QueueConfig.values():
                if not queue.Info.TimeEnabled:
                    continue
                for slot in queue.TimeSet.values():
                    if not slot.Info.Enabled:
                        continue
                    for day in slot.Info.Days:
                        planned = datetime(2000, 1, 3) + timedelta(
                            days=weekdays.index(day),
                            hours=slot.Info.Time.hour,
                            minutes=slot.Info.Time.minute,
                        )
                        wake = planned - timedelta(minutes=5)
                        times.add((wake.weekday(), wake.hour, wake.minute))
        executable = Config.work_path / "AUTO-MAS.exe"
        signature = (executable, tuple(sorted(times)))
        if signature == self._wakeup_signature:
            return
        if (
            not force
            and signature == self._wakeup_attempt
            and monotonic_time.monotonic() < self._wakeup_retry_at
        ):
            return
        if signature != self._wakeup_attempt:
            self._wakeup_notice_sent = False
        report_failure = Config.setting.Start.IfScheduledWakeUp or bool(
            self._wakeup_attempt and self._wakeup_attempt[1]
        )
        self._wakeup_attempt = signature
        self._wakeup_retry_at = monotonic_time.monotonic() + 60
        # 注册可能只完成一部分后被取消；此后不能再把旧缓存当作系统现状。
        self._wakeup_signature = None
        # 冷启动会重读磁盘；配置未落盘时不能先更新系统任务。
        try:
            await Config.flush()
            if times and not executable.is_file():
                raise FileNotFoundError(f"找不到定时唤醒启动程序：{executable}")
            await startup.sync_wakeup(
                executable=executable,
                times=signature[1],
                name_prefix="AUTO-MAS_Wakeup",
                description="AUTO-MAS 定时前五分钟唤醒并启动",
                arguments="--scheduled-wakeup",
            )
        except Exception as exc:
            if not report_failure:
                # 首次关闭状态仍尝试清理旧任务；系统服务不可用时安静地等待重试。
                logger.debug(f"定时唤醒未启用，清理旧任务失败，稍后重试: {exc}")
                return
            if not self._wakeup_notice_sent:
                from app.core import Notify

                await Notify.push_system_notice(
                    level="warning",
                    title="定时唤醒同步失败",
                    lines=["请检查日志和 Windows 任务计划程序，修正后将自动重试。"],
                    title_key="core.setting.func.scheduledWakeupFailure",
                    line_keys=["core.setting.func.scheduledWakeupFailureTip"],
                )
                self._wakeup_notice_sent = True
            raise
        self._wakeup_signature = signature
        logger.info(f"定时唤醒已同步：{len(times)} 个每周触发时间")

    async def start(self) -> None:
        """启动定时器"""

        if self.started:
            logger.warning("主业务定时器仅能启动一次，无法重复启动")
            return

        self.started = True
        self.startup_task = asyncio.create_task(self._start_automatic_work())
        logger.info("主业务定时器启动")

    @property
    def community_sign_active(self) -> bool:
        task = self.community_sign_task
        return task is not None and not task.done()

    def _dispatch_pending_startup_sign(self) -> None:
        if not self._startup_sign_pending or ChangeGate.active is not None:
            return
        self._startup_sign_pending = False
        self.schedule_community_for_startup()

    async def _start_automatic_work(self) -> None:
        await Startup.wait()
        self.second_timer = asyncio.create_task(self.second_task())
        self.wakeup_timer = asyncio.create_task(self.wakeup_task())
        self.hour_timer = asyncio.create_task(self.hour_task())
        self.calendar_timer = asyncio.create_task(self.calendar_task())

        if Startup.start_reason != "update_restart":
            self._startup_sign_pending = True
            self._dispatch_pending_startup_sign()

        if not self._startup_dispatched:
            self._startup_dispatched = True
            await self._run_loop_step(
                "启动队列检查",
                partial(
                    self.timed_start, startup=Startup.start_reason != "update_restart"
                ),
            )

    async def stop(self):
        """停止定时器"""

        tasks = [
            task
            for task in (
                self.startup_task,
                self.second_timer,
                self.wakeup_timer,
                self.hour_timer,
                self.calendar_timer,
                self.calendar_send_task,
                self.community_sign_task,
            )
            if task is not None and not task.done()
        ]
        for task in tasks:
            task.cancel()
        try:
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
                logger.info("主业务定时器已关闭")
            if self.started:
                # 最后一次修改后立即退出时，也要把新计划或取消结果同步完。

                async def final_wakeup_sync() -> None:
                    await self.sync_scheduled_wakeup(force=True)

                await self._run_loop_step("定时唤醒同步", final_wakeup_sync)
        finally:
            self.started = False

    async def second_task(self):
        """每秒定期任务"""
        logger.info("每秒定期任务启动")

        if self.startup_task is not None:
            await self.startup_task
        while True:
            self._dispatch_pending_startup_sign()
            await self._run_loop_step("定时启动检查", self.timed_start)
            await self._run_loop_step("运行区间记录", self.record_run_spans)
            await self._run_loop_step(
                "游戏日历日程派发", self.schedule_calendar_notifications
            )
            await asyncio.sleep(1)

    async def record_run_spans(self) -> None:
        """采样正在运行的任务，记录调度时间轴用的实际起止时间。"""
        from app.core import TaskManager

        from .run_spans import get_recorder

        recorder = get_recorder()
        failure: Exception | None = None
        if self._missed:
            missed, self._missed = self._missed, []
            try:
                await recorder.record_missed(missed)
            except Exception as error:
                # 写库失败（如数据库被锁）时放回去下一秒再写，同一时刻由主键去重；
                # 一直写不进时只留最近的，不让列表无限增长。
                self._missed = (missed + self._missed)[-MISSED_BACKLOG:]
                failure = error
        await recorder.sample(TaskManager._running)
        if failure is not None:
            raise failure

    async def wakeup_task(self) -> None:
        """独立对账，不让系统任务注册阻塞原有定时启动检查。"""

        while True:
            await self._run_loop_step("定时唤醒同步", self.sync_scheduled_wakeup)
            await asyncio.sleep(1)

    async def hour_task(self):
        """每小时定期任务"""

        logger.info("每小时定期任务启动")

        async def record_telemetry_active() -> None:
            # 按 UTC 日期去重：Sentry 按 UTC 自然日聚合，跨日最多晚一小时记上
            today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            if Config.setting.Data.LastTelemetryActive.strftime("%Y-%m-%d") == today:
                return
            if _service_telemetry.record_daily_active():
                await Config.setting.update(
                    type(Config.setting).model_validate(
                        {"Data": {"LastTelemetryActive": datetime.now(timezone.utc)}}
                    ),
                    check_visibility=False,
                )

        async def clean_expired_data() -> None:
            # 每天一轮：把过期的历史记录、诊断文件与 MFW 原生日志备份清掉。
            # 清理本身幂等（只删超期的），守卫用内存日期即可，不必像遥测日活那样
            # 为跨重启去重而落持久化配置；重启后首轮重跑一次无害。
            today = datetime.now().strftime("%Y-%m-%d")
            if self._last_cleanup_date == today:
                return
            self._last_cleanup_date = today
            from app.core import History

            await self._run_loop_step(
                "历史记录清理",
                partial(
                    History.prune,
                    today=datetime.now(tz=UTC4).date(),
                    retention_days=Config.setting.Function.HistoryRetentionTime,
                ),
            )
            from .run_spans import get_recorder

            await self._run_loop_step(
                "运行区间清理",
                partial(
                    get_recorder().prune,
                    today=datetime.now(tz=UTC4).date(),
                    retention_days=Config.setting.Function.HistoryRetentionTime,
                ),
            )
            await self._run_loop_step(
                "诊断文件清理",
                partial(asyncio.to_thread, Config.clean_debug_diagnostics),
            )

        while True:
            await self._run_loop_step("遥测日活", record_telemetry_active)
            await self._run_loop_step("日志清理", clean_expired_data)
            await asyncio.sleep(3600)

    async def calendar_task(self) -> None:
        """启动后登记活动日程，之后每小时补充新活动。"""

        while True:
            await self._run_loop_step("游戏日历日程刷新", GameCalendar.refresh_schedule)
            await asyncio.sleep(CALENDAR_REFRESH_INTERVAL_SECONDS)

    async def schedule_calendar_notifications(self) -> None:
        """按已登记日程到点派发推送，不阻塞队列的定时启动。"""

        if ChangeGate.active is not None:
            return
        if self.calendar_send_task is not None and not self.calendar_send_task.done():
            return
        if GameCalendar.has_due_reminders():
            self.calendar_send_task = asyncio.create_task(
                self._run_loop_step("游戏日历日程推送", GameCalendar.send_due_reminders)
            )

    async def _run_loop_step(
        self, name: str, step: Callable[[], Awaitable[Any]]
    ) -> None:
        """执行定时循环里的一步，异常只记日志、不让整个循环退出。

        每秒循环里同一个错误会反复出现：同一步骤连续抛出相同的异常摘要时只记第一次，
        恢复正常后记一条恢复日志，之后再出错重新记录。
        """

        try:
            await step()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            signature = f"{type(error).__name__}: {error}"
            if self._loop_errors.get(name) != signature:
                self._loop_errors[name] = signature
                logger.opt(exception=error).error(
                    f"{name}异常，定时循环继续运行: {signature}"
                )
        else:
            if self._loop_errors.pop(name, None) is not None:
                logger.info(f"{name}已恢复正常")

    @logger.catch()
    async def timed_start(self, *, startup: bool = False):
        """定时启动代理任务

        以「上次检查 → 本次检查」的本地墙钟区间判定到点：计划时刻落在
        ``(上次检查, 本次检查]`` 内即视为到点，因此春季跳表跳过的钟点、短暂睡眠 /
        卡顿错过的定时都会在下一次检查时补上。区间左端始终不晚于当前分钟的零秒，
        与逐分钟精确匹配一致：这一分钟中途才设好的定时仍在本分钟内触发，同一分钟
        的重复命中由已触发记录挡住。补跑只在迟到不超过 ``TIMED_START_GRACE``
        时进行，超出的记日志放弃。星期按计划时刻所在的本地日期判定。
        """

        from app.core import TaskManager
        from app.core.task_manager import CycleScheduleChanged

        if (
            os.getenv("AUTO_MAS_BACKEND_REPO")
            and os.getenv("AUTO_MAS_DEVELOPER_AUTOMATION") != "1"
        ):
            if startup:
                logger.info("开发后端默认暂停队列的启动自动运行、定时运行和循环运行")
            return

        now = _local_now()
        now_wall = now.replace(tzinfo=None)
        minute_floor = now_wall.replace(second=0, microsecond=0) - timedelta(
            microseconds=1
        )
        prev = self.ensure_timed_cursor(now)
        prev_wall = min(prev.replace(tzinfo=None), minute_floor)
        resume = self._update_resume_from()
        if resume is not None:
            # 本分钟热加的定时也不能跨过旧进程交接的左边界。
            resume_wall = resume.replace(tzinfo=None)
            if minute_floor < resume_wall <= now_wall or prev == resume:
                prev_wall = max(prev_wall, resume_wall)
        real_elapsed = now.astimezone(timezone.utc) - prev.astimezone(timezone.utc)
        self._startup_scan_pending |= (
            startup and Startup.start_reason != "update_restart"
        )
        if ChangeGate.active or TaskManager.stopping_all:
            return

        # 已触发记录只需覆盖秋季回拨的重复钟点，保留前一天即可
        self._timed_fired = {
            key
            for key in self._timed_fired
            if key[2].date() >= now_wall.date() - timedelta(days=1)
        }
        self._missed_seen = {
            key
            for key in self._missed_seen
            if key[2].replace(tzinfo=None).date() >= now_wall.date() - timedelta(days=1)
        }

        ready_startups = self._ready_startups.copy()
        blocked: set[tuple[str, TaskTriggerReason, object]] = set()
        for uid, queue in list(Config.QueueConfig.items()):
            if ChangeGate.active or TaskManager.stopping_all:
                return
            try:
                resume = (
                    str(uid) in ready_startups
                    and queue.Info.ExecutionSession == "desktop"
                )
                due = self._due_timed_slots(
                    uid, queue, prev_wall, now_wall, real_elapsed
                )
                startup_due = (
                    (
                        (
                            self._startup_scan_pending
                            and str(uid) not in self._startup_attempted
                        )
                        or resume
                    )
                    and not self.is_scheduled_wakeup()
                    and (
                        queue.Info.StartUpMode == "Always"
                        or (
                            queue.Info.StartUpMode == "DailyFirst"
                            and queue.Data.LastStartupTime.astimezone(now.tzinfo).date()
                            != now.date()
                        )
                    )
                )
                next_cycle = queue.Cycle.NextRunAt
                cycle_due = queue.Info.CycleEnabled and (
                    next_cycle is None or next_cycle <= now
                )
                # 各触发条件独立创建普通任务；每项任务只有一个原因，不合并派发。
                for reason, matched in (
                    (TaskTriggerReason.STARTUP, startup_due),
                    (TaskTriggerReason.TIMED, bool(due)),
                    (TaskTriggerReason.CYCLE, cycle_due),
                ):
                    if not matched:
                        continue
                    if ChangeGate.active or TaskManager.stopping_all:
                        return
                    try:
                        await DesktopSessionLifecycle.start_configured_task(
                            TaskSelectionNode(uid=str(uid)),
                            trigger=reason,
                            require_desktop=resume
                            and reason == TaskTriggerReason.STARTUP,
                        )
                    except TaskAdmissionClosed:
                        return
                    except CycleScheduleChanged:
                        # 用户已把本次运行改到未来：不派发旧判定，保留新排期。
                        logger.debug(f"循环排期已改到未来，跳过本次派发：{uid}")
                        continue
                    except DesktopSessionDisconnected:
                        if not (reason == TaskTriggerReason.STARTUP and resume):
                            self._note_missed(uid, reason, due, next_cycle, "blocked")
                            occurrence = (
                                str(uid),
                                reason,
                                tuple(due)
                                if reason == TaskTriggerReason.TIMED
                                else next_cycle,
                            )
                            blocked.add(occurrence)
                            if occurrence not in self._blocked_occurrences:
                                self._blocked_occurrences.add(occurrence)
                                if self._login_request is None:
                                    self._login_request = str(uuid4())
                                    self._login_delivered = False
                                if reason == TaskTriggerReason.STARTUP:
                                    self._waiting_startups.add(str(uid))
                    except Exception as error:
                        if TaskManager.stopping_all:
                            return
                        logger.opt(exception=error).error(
                            f"队列 {reason.value} 触发失败：{uid}"
                        )
                        self._note_missed(uid, reason, due, next_cycle, "error")
                    else:
                        if reason == TaskTriggerReason.TIMED:
                            for time_set_id, planned in due:
                                self._timed_fired.add((str(uid), time_set_id, planned))
                            self._note_merged(uid, due)
                    # 一般失败和断联都已尝试启动；封口拒绝在上面返回，保留重试资格。
                    if reason == TaskTriggerReason.STARTUP:
                        self._startup_attempted.add(str(uid))
                        self._ready_startups.discard(str(uid))
            except Exception as error:
                logger.opt(exception=error).error(f"队列触发失败：{uid}")

        if ChangeGate.active or TaskManager.stopping_all:
            return
        self._timed_cursor = now
        self._startup_scan_pending = False
        self._ready_startups.difference_update(ready_startups)
        self._blocked_occurrences = blocked
        if self._login_request:
            self._waiting_startups.intersection_update(
                str(uid)
                for uid, queue in Config.QueueConfig.items()
                if queue.Info.ExecutionSession == "desktop"
                and queue.Info.StartUpMode != "Never"
            )
            if self._login_delivered and not self._waiting_startups and not blocked:
                self._login_request = None
        if self._login_request and not self._login_delivered:
            await self.send_pending_desktop_login()

    def _note_missed(
        self,
        uid,
        reason: TaskTriggerReason,
        due: list[tuple[str, datetime]],
        next_cycle: datetime | None,
        cause: str,
    ) -> None:
        """记下没派发的定时或循环触发；启动时运行没有计划时刻，不记。"""
        if reason == TaskTriggerReason.TIMED:
            planned_times = [planned for _, planned in due]
        elif reason == TaskTriggerReason.CYCLE and next_cycle is not None:
            planned_times = [next_cycle]
        else:
            return
        for planned in planned_times:
            key = (str(uid), reason.value, planned)
            if key in self._missed_seen:
                continue
            self._missed_seen.add(key)
            self._missed.append((str(uid), reason.value, planned, cause))

    def _note_merged(self, uid, due: list[tuple[str, datetime]]) -> None:
        """一次派发收下了几个到点的定时：运行只带最后一个计划时刻，前面的记为并入。

        时间轴只凭这条记录拿后一班的运行顶替前一班；普通启动后只派发后一班时没有它。
        """
        if not due:
            return
        latest = max(planned for _, planned in due)
        for planned in sorted({planned for _, planned in due if planned < latest}):
            self._missed.append((str(uid), "timed", planned, "merged"))

    async def send_pending_desktop_login(self) -> None:
        """主窗口首次连接或重连时重新投递仍在等待的登录请求。"""
        request_id = self._login_request
        if ChangeGate.active:
            # 新连接没有收到旧窗口的弹窗；解封后由下一轮重新核对并投递。
            self._login_delivered = False
            return
        if request_id:
            delivered = await Publisher.send(
                id=protocol.ID_MAIN,
                type=protocol.DESKTOP_SESSION_LOGIN_NEEDED,
                data={"requestId": request_id},
            )
            if self._login_request == request_id:
                self._login_delivered = delivered

    def finish_desktop_login(self, message: WSEnvelope) -> None:
        """仅恢复本次登录请求关联的启动队列，迟到或重复的回复直接忽略。"""
        if (
            not self._login_request
            or message.data.get("requestId") != self._login_request
        ):
            return
        if message.data.get("retryStartup") is True:
            self._ready_startups.update(self._waiting_startups)
        self._waiting_startups.clear()
        self._login_request = None

    def _due_timed_slots(
        self,
        uid,
        queue,
        prev_wall: datetime,
        now_wall: datetime,
        real_elapsed: timedelta,
    ) -> list[tuple[str, datetime]]:
        """列出队列在本次检查区间内到点、且仍在补跑窗口内的 (时间槽, 计划时刻)。"""

        if not queue.Info.TimeEnabled:
            return []

        last_timed_start = queue.Data.LastTimedStart.replace(tzinfo=None)
        due: list[tuple[str, datetime]] = []

        for time_set_id, planned in iter_timed_slots(queue, prev_wall, now_wall):
            key = (str(uid), time_set_id, planned)
            # 避免重复调起任务：本次运行内按时间槽与计划时刻去重（当天改了时间的
            # 槽按新时刻照常触发），重启后由专属 LastTimedStart 去重，其他原因不占用定时槽。
            if key in self._timed_fired or planned <= last_timed_start:
                continue

            # 迟到时长按真实流逝时间封顶：春季跳表时墙钟跨过一小时，真实只过了一瞬
            lateness = min(now_wall - planned, real_elapsed)
            if lateness > TIMED_START_GRACE:
                self._timed_fired.add(key)
                self._missed.append((str(uid), "timed", planned, "late"))
                logger.info(
                    f"定时 {planned:%Y-%m-%d %H:%M} 已错过 {lateness}，"
                    f"超出补跑窗口，不再唤起队列：{uid}"
                )
                continue

            due.append((time_set_id, planned))

        return due

    def schedule_community_for_startup(self) -> None:
        """Schedule one background community sign-in after application startup."""

        if ChangeGate.active is not None:
            logger.info("环境变更准备中，跳过启动游戏社区签到")
            return

        if not (
            Config.ToolsConfig.GameSign.Enabled
            and Config.ToolsConfig.GameSign.RunOnStartup
        ):
            return

        if self.community_sign_task is not None and not self.community_sign_task.done():
            logger.debug("游戏社区签到后台任务正在执行，跳过重复派发")
            return

        task = asyncio.create_task(
            self.try_community_for_task(source="startup"),
            context=detached_process_context(),
        )
        self.community_sign_task = task
        task.add_done_callback(self._on_community_sign_done)

    def _on_community_sign_done(self, task: asyncio.Task) -> None:
        """清理社区签到任务并记录未处理异常。"""

        if self.community_sign_task is task:
            self.community_sign_task = None
        if task.cancelled():
            return

        try:
            task.result()
        except Exception as e:
            logger.opt(exception=e).error("游戏社区签到后台任务异常")

    def schedule_community_for_task(
        self,
        *,
        source: CommunityTriggerSource,
        on_completed: Callable[[list[dict[str, object]] | None], None],
    ) -> None:
        """与脚本并行签到，通过完成回调交付结果，复用现有后台任务所有权。"""

        if ChangeGate.active is not None:
            logger.info("环境变更准备中，跳过本次游戏社区签到触发")
            on_completed([])
            return
        if not self._has_pending_community_sign(source=source):
            on_completed([])
            return
        if self.community_sign_task is not None and not self.community_sign_task.done():
            logger.info("游戏社区签到正在执行，跳过本次触发")
            on_completed([])
            return

        task = asyncio.create_task(
            self.try_community_for_task(source=source),
            context=detached_process_context(),
        )
        self.community_sign_task = task
        task.add_done_callback(self._on_community_sign_done)

        def receive_result(done_task: asyncio.Task) -> None:
            # 异常由原有回调记录；None 表示无法确认结果，[] 保留正常跳过语义。
            results: list[dict[str, object]] | None = []
            if not done_task.cancelled() and done_task.exception() is not None:
                results = None
            elif not done_task.cancelled():
                results = done_task.result()
            on_completed(results)

        task.add_done_callback(receive_result)

    async def drain_community_tasks(
        self, timeout: float = _COMMUNITY_POWER_DRAIN_SECONDS
    ) -> bool:
        """电源动作前结清后台签到及补发；超时不取消仍在进行的工作。"""

        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            signing = self.community_sign_task
            if signing is not None:
                # 即使已完成也统一等待，让结果回调先登记待补发通知。
                _, pending = await asyncio.wait(
                    {signing},
                    timeout=max(0, deadline - asyncio.get_running_loop().time()),
                )
                if pending:
                    return False
            if not await Notify.tasks.drain_notifications(
                max(0, deadline - asyncio.get_running_loop().time())
            ):
                return False
            if not await Notify.community.drain(
                max(0, deadline - asyncio.get_running_loop().time())
            ):
                return False
            # 补发期间新的定时任务（如跨零点）可能又启动签到，共用原截止时间。
            if self.community_sign_task is None:
                return True

    async def _execute_community_sign(
        self, *, source: CommunityTriggerSource = "scheduled"
    ) -> list[dict[str, object]]:
        """执行游戏社区签到并按触发来源决定通知方式。"""
        from app.core.community.sign import CommunitySignInProgressError
        from app.tools import community as _tool_community

        today = datetime.now(tz=UTC8).strftime("%Y-%m-%d")

        try:
            # 流程锁覆盖签到和结果落盘，通知在锁外发送。
            async with Community.community_sign_flow():
                logger.info("开始执行游戏社区签到")
                results = await Community.run_community_sign_in(force=False)

                # 如果所有用户都已签到（无新结果），保留已有结果
                if not results:
                    logger.info("所有用户今日已签到，跳过")
                    if Community.all_community_accounts_signed(
                        Config.ToolsConfig.GameSign_Accounts, today
                    ):
                        await Config.ToolsConfig.update(
                            type(Config.ToolsConfig).model_validate(
                                {"GameSign": {"LastSignDate": datetime.now(tz=UTC8)}}
                            ),
                            check_visibility=False,
                        )
                    return []

                # 格式化并合并结果
                formatted = _tool_community.format_community_sign_results(results)
                await Config.update_community_results(formatted)

                # 检查是否所有用户都已签到，更新全局 LastSignDate
                if Community.all_community_accounts_signed(
                    Config.ToolsConfig.GameSign_Accounts, today
                ):
                    await Config.ToolsConfig.update(
                        type(Config.ToolsConfig).model_validate(
                            {"GameSign": {"LastSignDate": datetime.now(tz=UTC8)}}
                        ),
                        check_visibility=False,
                    )

            logger.success("游戏社区签到执行完成")

            # 任务触发的结果由任务完成通知消费；其它自动来源单独发送。
            if source not in TASK_COMMUNITY_SOURCES:
                try:
                    failed_channels = await Notify.community.send(
                        community_notification_results(results)
                    )
                except Exception as exc:
                    logger.warning(f"游戏社区签到完成，但通知服务异常: {exc}")
                else:
                    if failed_channels:
                        logger.warning(
                            f"游戏社区结果通知部分失败: {'、'.join(failed_channels)}"
                        )
            return results

        except CommunitySignInProgressError:
            logger.info("游戏社区签到正在执行，跳过本次触发")
        except Exception as e:
            if source in TASK_COMMUNITY_SOURCES:
                # 交给后台任务完成回调记录并交付异常终态，不能混同正常空结果。
                raise
            logger.error(f"游戏社区签到执行失败: {e}")
            # 保留已有结果，不覆盖为错误信息
            logger.exception("游戏社区签到执行异常堆栈")
        return []

    async def try_community_for_task(
        self, *, source: CommunityTriggerSource | None = None
    ) -> list[dict[str, object]]:
        """执行 MAS 自动签到并返回结果。

        ``task`` 结果由任务完成通知汇总，``startup`` 结果独立通知。
        任务来源的异常由后台完成回调交付，正常跳过仍返回空结果。
        """
        if source is None:
            source = "task_manual"

        if not self._has_pending_community_sign(source=source):
            return []
        return await self._execute_community_sign(source=source)

    def _has_pending_community_sign(self, *, source: CommunityTriggerSource) -> bool:
        """共享后台派发和直接执行的触发条件，未启用或今日已完成时立即跳过。"""

        if not Community.should_run_community_for_source(
            enabled=Config.ToolsConfig.GameSign.Enabled,
            run_on_startup=Config.ToolsConfig.GameSign.RunOnStartup,
            source=source,
        ):
            return False

        today = datetime.now(tz=UTC8).strftime("%Y-%m-%d")

        return not Community.all_community_accounts_signed(
            Config.ToolsConfig.GameSign_Accounts, today
        )


MainTimer = _MainTimer()


__all__ = ["MainTimer"]
