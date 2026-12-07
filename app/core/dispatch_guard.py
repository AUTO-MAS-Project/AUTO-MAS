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

"""定时 / 循环派发前检查：询问插件这次能不能自动启动队列。

插件在 ``provides_services`` 里登记 ``scheduler.dispatch_guard.<插件ID>``，指向一个
异步方法::

    async def check(*, queue_id: str, trigger: str, planned: datetime | None) -> dict

``trigger`` 为 ``"timed"`` 或 ``"cycle"``；``planned`` 是这次到点的计划时刻（带本地偏移）。
返回 ``{"allow": False, "reason": "..."}`` 表示这次不启动，``{"allow": True}`` 或 ``True``
表示放行。服务出错、超时或返回值看不懂一律放行并记警告：插件坏了不能让队列都不跑。
到期即放行，不等插件的取消收尾；收尾期间不再询问同一服务，定时器停止时统一回收。
手动运行和启动时运行不经过这里。
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Mapping
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from typing import Any, Literal

from app.utils import get_logger

logger = get_logger("派发前检查")

GUARD_PREFIX = "scheduler.dispatch_guard."
# 每个服务最多等这么久；定时循环每秒都跑，不能被一个慢插件拖住。
GUARD_TIMEOUT = 2.0
REASON_LIMIT = 200

# 到期或被宿主取消后仍在收尾的检查（按服务名）：宿主不再等它，这里持有引用直到
# 它退出；期间不再询问同一服务，免得慢插件每轮都堆一个新的调用。
_lingering: dict[str, asyncio.Future[Any]] = {}

Trigger = Literal["timed", "cycle"]


@dataclass(frozen=True)
class GuardBlock:
    """某个检查服务拦下了这次派发。"""

    service: str
    owner: str
    reason: str


def _decision(result: Any) -> tuple[bool, str] | None:
    """把服务返回值读成 (放行, 原因)；看不懂时返回 None。"""

    if isinstance(result, bool):
        return result, ""
    if isinstance(result, Mapping):
        allow, reason = result.get("allow"), result.get("reason", "")
    else:
        allow, reason = getattr(result, "allow", None), getattr(result, "reason", "")
    if not isinstance(allow, bool):
        return None
    return allow, str(reason or "")[:REASON_LIMIT]


def _reclaimed(name: str, task: asyncio.Future[Any]) -> None:
    if _lingering.get(name) is task:
        del _lingering[name]
    if not task.cancelled() and (error := task.exception()) is not None:
        logger.debug(f"派发前检查 {name} 收尾时出错: {type(error).__name__}: {error}")


def _abandon(name: str, task: asyncio.Future[Any]) -> None:
    """发出取消但不等收尾，交给 :func:`drain_lingering` 回收。"""

    task.cancel()
    _lingering[name] = task
    task.add_done_callback(partial(_reclaimed, name))


async def _within_deadline(name: str, awaitable: Awaitable[Any]) -> Any:
    """限时取回结果。到期或宿主取消时只发出取消就返回，插件收尾多久都不拖住派发。"""

    task = asyncio.ensure_future(awaitable)
    try:
        await asyncio.wait((task,), timeout=GUARD_TIMEOUT)
    except asyncio.CancelledError:
        _abandon(name, task)
        raise
    if not task.done():
        _abandon(name, task)
        raise TimeoutError
    return task.result()


async def drain_lingering(timeout: float) -> bool:
    """等仍在收尾的检查退出；超时返回 False，引用继续保留。"""

    tasks = [task for task in _lingering.values() if not task.done()]
    if not tasks:
        return True
    _, pending = await asyncio.wait(tasks, timeout=timeout)
    return not pending


async def _ask(
    name: str,
    service: Any,
    *,
    queue_id: str,
    trigger: Trigger,
    planned: datetime | None,
) -> tuple[bool, str]:
    """调用一个检查服务；出错、超时或返回值不合约定时放行。"""

    lingering = _lingering.get(name)
    if lingering is not None and not lingering.done():
        logger.warning(f"派发前检查 {name} 上次超时后仍在收尾，这次不询问，按放行处理")
        return True, ""
    try:
        result = service(queue_id=queue_id, trigger=trigger, planned=planned)
        if inspect.isawaitable(result):
            result = await _within_deadline(name, result)
    except asyncio.CancelledError:
        # 宿主停定时器时会取消这一路检查（cancelling() > 0），照常往外传；
        # 插件自己等的请求被取消只算这一路检查失败，不能把定时循环带走。
        task = asyncio.current_task()
        if task is None or task.cancelling():
            raise
        logger.warning(f"派发前检查 {name} 被取消，按放行处理")
        return True, ""
    except TimeoutError:
        logger.warning(f"派发前检查 {name} 超过 {GUARD_TIMEOUT:g} 秒未回复，按放行处理")
        return True, ""
    except Exception as error:
        logger.opt(exception=error).warning(
            f"派发前检查 {name} 出错，按放行处理: {type(error).__name__}: {error}"
        )
        return True, ""
    decision = _decision(result)
    if decision is None:
        logger.warning(f"派发前检查 {name} 返回值不合约定，按放行处理: {result!r}")
        return True, ""
    return decision


async def check_dispatch(
    services: Any,
    *,
    queue_id: str,
    trigger: Trigger,
    planned: datetime | None,
) -> GuardBlock | None:
    """询问已登记的检查服务；任一拦下时返回拦下的那一个，全部放行返回 None。

    各服务并发调用、各自限时；多个拦下时按服务名排序取第一个，结果与登记顺序无关。
    """

    owners = {
        name: owner
        for name, owner in services.list_services().items()
        if name.startswith(GUARD_PREFIX)
    }
    if not owners:
        return None
    names = sorted(owners)
    found = [(name, services.get(name)) for name in names]
    found = [(name, service) for name, service in found if callable(service)]
    if not found:
        return None
    answers = await asyncio.gather(
        *(
            _ask(name, service, queue_id=queue_id, trigger=trigger, planned=planned)
            for name, service in found
        )
    )
    for (name, _), (allow, reason) in zip(found, answers, strict=True):
        if not allow:
            return GuardBlock(service=name, owner=owners[name], reason=reason)
    return None
