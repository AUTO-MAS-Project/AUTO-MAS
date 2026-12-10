"""CDK 到期提醒。

到点提醒这件事交给通知系统本身：命中条件时走 :meth:`Notify.send_global`，
用户已经启用的 Server 酱 / QQ / webhook 等渠道照常收到，不需要另做界面，
也不用起进程。

两个触发时机，各自**每天最多一次**：

1. 主界面连上来（用户打开 MAS）时；
2. 队列里所有任务都跑完之后。

两个入口都只把活提交给宿主的有界后台任务组，不在信号链里等网络——
task_ended 是任务收尾的一环，卡住它会拖住整个队列的环境变更。
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime
from typing import Literal
from uuid import uuid4

from app.core import BackgroundTaskManager, Config, Notify
from app.models.config.setting import NEVER_NOTIFIED
from app.models.config.shared import local_timezone
from app.models.notification import NotifyPayload
from app.services.common.update import transport as _service_update_transport
from app.utils import get_logger

logger = get_logger("CDK提醒")

DAY_SECONDS = 86_400

Trigger = Literal["startup", "task"]
"""提醒时机：启动后 / 任务全部结束。"""

_TRIGGER_FIELDS: dict[str, str] = {
    "startup": "CdkNoticeLastDate",
    "task": "CdkNoticeLastTaskDate",
}

# 每个时机各一把锁：同一天只允许一条，且并发的第二次要等第一次结束后重检。
_locks: dict[str, asyncio.Lock] = {}


def _lock_for(trigger: str) -> asyncio.Lock:
    """取该时机的串行锁。"""
    lock = _locks.get(trigger)
    if lock is None:
        lock = asyncio.Lock()
        _locks[trigger] = lock
    return lock


def _remaining_days(expired_time: int) -> int:
    """到期时间戳换算成剩余整天数（向下取整）。"""
    return int((int(expired_time) - int(time.time())) // DAY_SECONDS)


def _background_group():
    """CDK 提醒专用的有界后台任务组。"""
    global _GROUP
    if _GROUP is None:
        _GROUP = BackgroundTaskManager.register_group(
            f"cdk-notice:{uuid4()}", max_running=2, max_retained=4
        )
    return _GROUP


_GROUP = None


_PENDING: set[str] = set()


def spawn_notify(trigger: Trigger) -> None:
    """把一次检查提交到后台任务组；同一时机已在跑就不再重复入组。"""
    if trigger in _PENDING:
        logger.info(f"CDK 提醒（{trigger}）已在执行，跳过重复提交")
        return
    _PENDING.add(trigger)
    group = _background_group()
    handle = group.spawn(lambda: notify_if_due(trigger=trigger), retain_result=False)
    if handle is None:
        # 没进组就不会有任务去清标记，这里自己收回
        _PENDING.discard(trigger)
        logger.info("CDK 提醒任务未受理（后台任务已满），等下一个时机再看")
    else:
        logger.info(f"CDK 提醒已排入后台任务（{trigger}）")


async def notify_if_due(*, trigger: Trigger = "startup") -> None:
    """按设置检查 CDK，命中就通过已启用的通知渠道提醒一次。

    条件：开关打开、CDK 已填、查询状态正常、剩余天数不高于阈值，
    并且该时机的提醒今天还没发过。

    Args:
        trigger: 触发时机，决定用哪个日期字段做去重。
    """
    try:
        async with _lock_for(trigger):
            await _notify_locked(trigger=trigger)
    finally:
        _PENDING.discard(trigger)


async def _notify_locked(*, trigger: Trigger) -> None:
    """持锁执行：进入发送区后再确认一次当天状态，避免并发重复发送。"""
    logger.info(f"CDK 提醒开始检查（{trigger}）")
    update = Config.setting.Update
    if not update.CdkBannerNotice:
        return

    cdk = (update.MirrorChyanCDK or "").strip()
    if not cdk:
        return

    # 与配置字段的 tz(local_timezone) 保持同一时区，否则换日判定会错一天
    now = datetime.now(tz=local_timezone())
    today = now.date()
    field = _TRIGGER_FIELDS[trigger]
    last = getattr(update, field, NEVER_NOTIFIED)
    if last is not None and last.date() == today:
        return

    try:
        result = await _service_update_transport.query_mirror_cdk_status(
            "AUTO_MAS",
            cdk=cdk,
            channel=update.Channel,
            proxy=Config.proxy,
        )
    except Exception as error:
        # 网络异常可能包含带 CDK 的请求 URL，只记录类型。
        logger.warning(f"CDK 状态查询失败: {type(error).__name__}")
        return

    if result.status != "ok" or not result.expired_time:
        logger.info(f"CDK 状态为 {result.status}，本次不提醒")
        return

    remaining = _remaining_days(result.expired_time)
    if remaining > update.CdkBannerDays:
        logger.info(f"CDK 剩余 {remaining} 天，未到阈值 {update.CdkBannerDays}")
        return

    payload = NotifyPayload(
        title="Mirror 酱 CDK 快到期了",
        text=f"当前 CDK 剩余 {remaining} 天，记得续期。",
    )
    try:
        # 纳入本机通知，渠道自身开关仍由用户在通知设置里控制
        result = await Notify.send_global(
            payload,
            include_system=True,
            empty_policy="skip",
            attempts=3,
            retry_delay=3,
        )
    except Exception as error:
        logger.warning(f"CDK 提醒发送失败: {type(error).__name__}")
        return

    if not result.succeeded:
        # 没送达就不写日期，也不挂定时器：等下一个时机（下次启动或下轮任务结束）
        # 再试一次。这样重试次数天然有界，也不会在队列忙时插队。
        if result.attempted == 0 and not result.failed:
            logger.info("没有已启用的通知渠道，CDK 提醒本次未发送")
        else:
            logger.warning(f"CDK 提醒发送失败：{'、'.join(result.failed)}")
        return

    # 跨零点保护：查询和发送可能跨过午夜，按"送达时的日期"记账，
    # 否则 23:59 发起、00:00 送达会被记成昨天，当天还能再提醒一次。
    sent_at = datetime.now(tz=local_timezone())
    # 隐藏字段走内部写入：普通更新路径会按 UI 显隐把 HIDE 字段静默跳过
    await Config.setting.update(
        type(Config.setting).model_validate({"Update": {field: sent_at}}),
        check_visibility=False,
    )
    logger.info(f"CDK 提醒已发送（{trigger}），剩余 {remaining} 天")


async def on_app_connected() -> None:
    """主界面连上后的入口：只提交任务，不等网络。"""
    try:
        spawn_notify("startup")
    except Exception as error:
        logger.warning(f"CDK 启动提醒调度失败: {type(error).__name__}")


async def on_task_ended(sender: object = None, **_: object) -> None:
    """任务结束后的入口：队列空了才提交检查，同样不等网络。

    Args:
        sender: 发出信号的 TaskManager；为空时退化为直接判断全局空闲状态。
        **_: 信号附带的其它参数（例如 task），这里用不到。
    """
    try:
        from app.core.task_manager import TaskManager

        if not TaskManager.idle:
            return
        spawn_notify("task")
    except Exception as error:
        logger.warning(f"CDK 任务提醒调度失败: {type(error).__name__}")


def bind_task_ended() -> None:
    """把任务结束信号接到提醒上；重复调用只连一次。"""
    from app.core.task_manager import TaskManager

    if getattr(TaskManager, "_cdk_notice_bound", False):
        return
    TaskManager.task_ended.connect(on_task_ended)
    TaskManager._cdk_notice_bound = True
