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
from datetime import date, datetime, time, timedelta, timezone
from functools import partial
from pathlib import Path
from typing import Any

from app.config import config_manager
from app.core import Startup
from app.core.auto_start_countdown import AutoStartCountdowns, TimedSlot, TriggerKey
from app.core.change_drain import ChangeGate, TaskAdmissionClosed
from app.models.schema import TaskSelectionNode
from app.models.task import TaskMode, TaskTriggerReason
from app.services import telemetry as _service_telemetry
from app.utils import UTC4, get_logger, startup
from app.utils import environment as _utils_environment

from .config import Config
from .game_calendar import CALENDAR_REFRESH_INTERVAL_SECONDS, GameCalendar

logger = get_logger("主业务定时器")

# 定时错过后的补跑宽限：计划时刻过去不超过这么久（按真实流逝时间）才补跑一次。
# 只兜住短暂的睡眠 / 卡顿与春季跳表，不补长时间关机或整夜睡眠错过的定时。
TIMED_START_GRACE = timedelta(minutes=10)


def _local_now() -> datetime:
    """当前时刻（带本地偏移），单独抽出便于测试注入。"""

    return datetime.now().astimezone()


def _timed_slots_in_window(
    prev_wall: datetime, now_wall: datetime, time_str: str | time | datetime
) -> list[datetime]:
    """列出本地墙钟区间 ``(prev_wall, now_wall]`` 内的 ``HH:MM`` 计划时刻。

    计划时刻按本地墙钟日期逐日展开；墙钟回拨（``now_wall <= prev_wall``）时区间为空。
    """

    try:
        if isinstance(time_str, datetime):
            slot_time = time_str.time()
        else:
            slot_time = (
                time_str if isinstance(time_str, time) else time.fromisoformat(time_str)
            )
    except (TypeError, ValueError):
        return []

    slots: list[datetime] = []
    day: date = prev_wall.date()
    while day <= now_wall.date():
        planned = datetime.combine(day, slot_time)
        if prev_wall < planned <= now_wall:
            slots.append(planned)
        day += timedelta(days=1)
    return slots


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
        self.countdowns = AutoStartCountdowns()
        self._startup_dispatched = False
        self._startup_scan_pending = False
        self._startup_attempted: set[str] = set()
        self.wakeup_timer: asyncio.Task[None] | None = None
        self.second_timer: asyncio.Task[None] | None = None
        self.hour_timer: asyncio.Task[None] | None = None
        self.calendar_timer: asyncio.Task[None] | None = None
        self.calendar_send_task: asyncio.Task[None] | None = None
        # 已完整扫描到的时刻，首次扫描或封口时确定左边界。
        self._timed_cursor: datetime | None = None
        # 保留期清理上次执行到的本地日期（YYYY-MM-DD），None 表示本次运行尚未执行
        self._last_cleanup_date: str | None = None
        # 已触发过的 (队列, 时间槽, 计划时刻)，防止秋季回拨重复的钟点再触发一次
        self._timed_fired: set[tuple[str, str, datetime]] = set()
        # 定时循环里各步骤最近一次的异常摘要，用于同一错误只记一次日志
        self._loop_errors: dict[str, str] = {}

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
        if not startup.supported or not Config.setting.Start.IfScheduledWakeUp:
            return
        now_wall = at.replace(tzinfo=None)
        for queue in Config.QueueConfig.values():
            if not queue.Info.TimeEnabled:
                continue
            last_run = queue.Data.LastTimedStart.replace(tzinfo=None)
            for slot in queue.TimeSet.values():
                if not slot.Info.Enabled:
                    continue
                for day_offset in range(-1, 8):
                    day = now_wall.date() + timedelta(days=day_offset)
                    planned = datetime.combine(day, slot.Info.Time.time())
                    if planned > last_run and planned.strftime("%A") in slot.Info.Days:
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

    async def _start_automatic_work(self) -> None:
        await Startup.wait()
        self.second_timer = asyncio.create_task(self.second_task())
        self.wakeup_timer = asyncio.create_task(self.wakeup_task())
        self.hour_timer = asyncio.create_task(self.hour_task())
        self.calendar_timer = asyncio.create_task(self.calendar_task())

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
            await self.countdowns.publish(set())

    async def second_task(self):
        """每秒定期任务"""
        logger.info("每秒定期任务启动")

        if self.startup_task is not None:
            await self.startup_task
        while True:
            await self._run_loop_step("定时启动检查", self.timed_start)
            await self._run_loop_step(
                "游戏日历日程派发", self.schedule_calendar_notifications
            )
            await asyncio.sleep(1)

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
            await self._run_loop_step(
                "诊断文件清理",
                partial(asyncio.to_thread, Config.clean_debug_diagnostics),
            )

        while True:
            await self._run_loop_step("遥测日活", record_telemetry_active)
            await self._run_loop_step(
                "托管删除残留清理", Config.ScriptConfig.clean_removed_data
            )
            await self._run_loop_step("日志清理", clean_expired_data)
            await asyncio.sleep(3600)

    async def calendar_task(self) -> None:
        """启动后登记活动日程，之后每小时补充新活动。"""

        while True:
            await self._run_loop_step("游戏日历日程刷新", GameCalendar.refresh_schedule)
            await asyncio.sleep(CALENDAR_REFRESH_INTERVAL_SECONDS)

    async def schedule_calendar_notifications(self) -> None:
        """按已登记日程到点派发推送，不阻塞队列的定时启动。"""

        if not ChangeGate.accepting:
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
        时进行。本轮倒计时不占用补跑窗口。超过窗口的时段记日志放弃。
        星期按计划时刻所在的本地日期判定。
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
        self._startup_scan_pending |= (
            startup and Startup.start_reason != "update_restart"
        )
        if not ChangeGate.accepting or TaskManager.stopping_all:
            await self.countdowns.pause()
            return

        waiting: set[TriggerKey] = set()
        seconds = Config.setting.Function.AutoStartCountdown

        # 已触发记录只需覆盖秋季回拨的重复钟点，保留前一天即可
        self._timed_fired = {
            key
            for key in self._timed_fired
            if key[2].date() >= now_wall.date() - timedelta(days=1)
        }

        for uid, queue in list(Config.QueueConfig.items()):
            if not ChangeGate.accepting or TaskManager.stopping_all:
                return
            try:
                due, expired = self._due_timed_slots(uid, queue, prev_wall, prev, now)
                startup_due = (
                    self._startup_scan_pending
                    and str(uid) not in self._startup_attempted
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
                keys: list[TriggerKey] = []
                if startup_due:
                    keys.append(
                        (str(uid), TaskTriggerReason.STARTUP, queue.Info.StartUpMode)
                    )
                for batch in self.countdowns.timed_batches(str(uid), due, expired):
                    keys.append((str(uid), TaskTriggerReason.TIMED, tuple(batch)))
                if cycle_due:
                    keys.append((str(uid), TaskTriggerReason.CYCLE, next_cycle))
                for key in keys:
                    if not ChangeGate.accepting or TaskManager.stopping_all:
                        return
                    _, reason, schedule = key
                    slots = schedule if isinstance(schedule, tuple) else ()
                    decision = self.countdowns.check(
                        key, queue.Info.Name, seconds, scan_from=prev if slots else None
                    )
                    if decision is None:
                        waiting.add(key)
                        continue
                    if decision == "skip":
                        if reason == TaskTriggerReason.CYCLE:
                            # 只消费仍然到期的这轮，不覆盖用户刚设的新时间。
                            async with config_manager.transaction():
                                if (
                                    Config.QueueConfig.get(uid) is queue
                                    and queue.Info.CycleEnabled
                                    and queue.Cycle.NextRunAt == next_cycle
                                ):
                                    queue.advance_cycle_timer(now)
                                    await queue.commit()
                        elif reason == TaskTriggerReason.TIMED:
                            for time_set_id, planned in slots:
                                self._timed_fired.add((str(uid), time_set_id, planned))
                        else:
                            self._startup_attempted.add(str(uid))
                        logger.info(f"已跳过本次队列自动启动：{uid} ({reason.value})")
                        continue
                    try:
                        await TaskManager.start(
                            TaskMode.AUTO_PROXY,
                            {0: TaskSelectionNode(uid=str(uid))},
                            trigger=reason,
                        )
                    except TaskAdmissionClosed:
                        return
                    except CycleScheduleChanged:
                        # 用户已把本次运行改到未来：不派发旧判定，保留新排期。
                        logger.debug(f"循环排期已改到未来，跳过本次派发：{uid}")
                        continue
                    except Exception as error:
                        if TaskManager.stopping_all:
                            return
                        if reason == TaskTriggerReason.CYCLE:
                            # 未受理时排期不前进，重试同一轮沿用已完成的倒计时。
                            waiting.add(key)
                        logger.opt(exception=error).error(
                            f"队列 {reason.value} 触发失败：{uid}"
                        )
                    else:
                        if reason == TaskTriggerReason.TIMED:
                            for time_set_id, planned in slots:
                                self._timed_fired.add((str(uid), time_set_id, planned))
                    # 一般失败都已尝试启动；封口拒绝在上面返回，保留重试资格。
                    if reason == TaskTriggerReason.STARTUP:
                        self._startup_attempted.add(str(uid))
            except Exception as error:
                logger.opt(exception=error).error(f"队列触发失败：{uid}")

        if not ChangeGate.accepting or TaskManager.stopping_all:
            return
        # 倒计时仅保留已命中的具体时段，不能延长其他队列或新排期的补跑窗口。
        self._timed_cursor = now
        self._startup_scan_pending = any(
            reason == TaskTriggerReason.STARTUP for _, reason, _ in waiting
        )
        await self.countdowns.publish(waiting)

    def _due_timed_slots(
        self,
        uid,
        queue,
        prev_wall: datetime,
        prev: datetime,
        now: datetime,
    ) -> tuple[list[TimedSlot], set[TimedSlot]]:
        """区分仍可补跑和自然超时的时段，避免把删除、禁用或改期当成过期。"""

        if not queue.Info.TimeEnabled:
            return [], set()

        now_wall = now.replace(tzinfo=None)
        now_utc = now.astimezone(timezone.utc)
        last_timed_start = queue.Data.LastTimedStart.replace(tzinfo=None)
        due: list[TimedSlot] = []
        expired: set[TimedSlot] = set()

        for time_set_id, time_set in queue.TimeSet.items():
            if not time_set.Info.Enabled:
                continue

            pending = self.countdowns.timed_slots(str(uid), str(time_set_id))
            scheduled = time_set.Info.Time
            plans = _timed_slots_in_window(prev_wall, now_wall, scheduled)
            # 跨分钟后只补回仍与当前排期一致的原时刻。改期、禁用和删除都不续用。
            plans.extend(
                planned
                for planned in pending
                if planned <= prev_wall
                and planned <= now_wall
                and planned.time() == scheduled.time()
            )
            for planned in plans:
                if planned.strftime("%A") not in time_set.Info.Days:
                    continue

                key = (str(uid), str(time_set_id), planned)
                # 避免重复调起任务：本次运行内按时间槽与计划时刻去重（当天改了时间的
                # 槽按新时刻照常触发），重启后由专属 LastTimedStart 去重，其他原因不占用定时槽。
                if key in self._timed_fired:
                    continue
                # 上一轮延迟受理的时间可能晚于下一轮计划，已开始倒计时的下一轮仍有效。
                countdown_seconds, scan_from = pending.get(planned, (0, prev))
                if planned <= last_timed_start and not countdown_seconds:
                    continue

                # 迟到时长按真实流逝时间封顶：春季跳表时墙钟跨过一小时，真实只过了一瞬
                real_elapsed = now_utc - scan_from.astimezone(timezone.utc)
                lateness = min(now_wall - planned, real_elapsed)
                # 只扣除本轮主动等待的时长，不能让倒计时期间的长时间休眠绕过补跑上限。
                if lateness > TIMED_START_GRACE + timedelta(seconds=countdown_seconds):
                    self._timed_fired.add(key)
                    expired.add((str(time_set_id), planned))
                    logger.info(
                        f"定时 {planned:%Y-%m-%d %H:%M} 已错过 {lateness}，"
                        f"超出补跑窗口，不再唤起队列：{uid}"
                    )
                    continue

                due.append((str(time_set_id), planned))

        return due, expired


MainTimer = _MainTimer()


__all__ = ["MainTimer"]
