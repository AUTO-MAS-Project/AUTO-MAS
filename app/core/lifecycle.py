#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2024-2025 DLmaster361
#   Copyright © 2025 MoeSnowyFox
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
from contextlib import suppress
from typing import Awaitable, Callable, Literal, Optional

from app.utils import get_logger

logger = get_logger("生命周期")

ExitReason = Literal["normal", "restart", "update_restart"]
_EXIT_PRIORITY = {"normal": 0, "restart": 1, "update_restart": 2}
Teardown = Callable[[], Awaitable[None]]


class _ShutdownCoordinator:
    """后端关闭协调器。

    完整的非 WS teardown（停止任务、定时器、遥测等）只执行一次，
    供 `/close` 关闭流程与 uvicorn lifespan 收尾共用：
    - `/close` 先跑完整 teardown，成功后才向前端发 backend.shutdown.ready，
      再置 `should_exit`，避免前端在清理途中触发强制关闭。
    - lifespan yield 后再次调用（幂等），覆盖 taskkill 等未经 `/close` 的退出路径。
    """

    def __init__(self) -> None:
        self._teardown: Optional[Teardown] = None
        self._lock = asyncio.Lock()
        self._done = False
        self._exit_task: asyncio.Task[None] | None = None

        self._exit_reason: ExitReason | None = None
        self._restart_notice: asyncio.Task[None] | None = None
        self._exit_committed = False
        self._frontend_notice_committed = False

    @property
    def exit_reason(self) -> ExitReason | None:
        return self._exit_reason

    def _latch(self, reason: ExitReason) -> None:
        if self._frontend_notice_committed and reason == "update_restart":
            from app.core.change_drain import ChangeConflict

            raise ChangeConflict(
                "frontend_notice_committed",
                "已通知前端关闭或重启，无法切换为更新退出。",
            )
        if self._exit_committed:
            return
        if (
            self.exit_reason is None
            or _EXIT_PRIORITY[reason] > _EXIT_PRIORITY[self.exit_reason]
        ):
            self._exit_reason = reason

    def request_exit(
        self, *, restart: bool = False, reason: ExitReason | None = None
    ) -> None:
        """内部退出先通知前端；停止业务时不会反向等待发起者。"""
        self._latch(reason or ("restart" if restart else "normal"))
        self._schedule_exit(notify_frontend=self.exit_reason != "update_restart")
        if self.exit_reason == "restart":
            self._notify_frontend_restart()

    def request_close(self, reason: ExitReason, *, preserve_backend: bool) -> bool:
        """前端或监督器已请求关闭；留驻开发后端只清理当前业务。"""
        previous = self.exit_reason
        if not preserve_backend or reason == "update_restart":
            self._latch(reason)
        scheduled = self._schedule_exit(notify_frontend=False)
        if (
            not scheduled
            and self.exit_reason != previous
            and self.exit_reason == "restart"
        ):
            self._notify_frontend_restart()
        return scheduled

    def _notify_frontend_restart(self) -> None:
        if (
            self._restart_notice is None
            and self._exit_task is not None
            and not self._exit_task.done()
        ):
            self._restart_notice = asyncio.create_task(
                self._send_frontend_exit_notice(restart=True)
            )

    async def _send_frontend_exit_notice(self, *, restart: bool) -> None:
        from app.core import Publisher
        from app.core.ws import protocol
        from app.models.schema import WSFrontendCloseRequestedData

        # 通知协程开始前，普通重启可能已被更新退出覆盖。
        if restart and self.exit_reason != "restart":
            return
        self._frontend_notice_committed = True
        await Publisher.send(
            id=protocol.ID_MAIN,
            type=protocol.FRONTEND_RESTART_REQUESTED
            if restart
            else protocol.FRONTEND_CLOSE_REQUESTED,
            data=WSFrontendCloseRequestedData(),
        )

    def _schedule_exit(self, *, notify_frontend: bool) -> bool:
        if self._exit_task is not None:
            if not self._exit_task.done():
                return False
            if (
                self._done
                and not self._exit_task.cancelled()
                and self._exit_task.exception() is None
            ):
                return False

        self._exit_task = asyncio.create_task(
            self._exit(notify_frontend), name="application-exit"
        )
        self._exit_task.add_done_callback(self._finished)
        return True

    @staticmethod
    def _finished(task: asyncio.Task[None]) -> None:
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.opt(exception=error).error("应用退出收尾失败")

    async def _exit(self, notify_frontend: bool) -> None:
        from app.core import ChangeGate, Config, Power, Publisher, TaskManager
        from app.core.ws import protocol

        if self._restart_notice is not None:
            await self._restart_notice
        elif notify_frontend and self.exit_reason == "normal":
            await self._send_frontend_exit_notice(restart=False)
        if self.exit_reason is None:
            sealed = ChangeGate.active
            await TaskManager.stop_task("ALL")
            with suppress(RuntimeError):
                await Power.cancel_power_task()
            if self.exit_reason is None:
                active = ChangeGate.active
                if (
                    sealed is not None
                    and active is not None
                    and active.lease_id == sealed.lease_id
                ):
                    ChangeGate.abort(
                        sealed.owner_id, source=sealed.source, lease_id=sealed.lease_id
                    )
                await Publisher.send(
                    id=protocol.ID_MAIN, type=protocol.BACKEND_SHUTDOWN_READY
                )
                if self.exit_reason is None:
                    return
        # 轻量清理或发送通知期间仍可能收到真实退出请求，必须先完成 teardown。
        await self.run_teardown()
        if self._restart_notice is not None:
            await self._restart_notice
        await Publisher.send(id=protocol.ID_MAIN, type=protocol.BACKEND_SHUTDOWN_READY)
        # 就绪消息发送期间也可能升级，退出前等补发完成。
        if self._restart_notice is not None:
            await self._restart_notice
        self._exit_committed = True
        if Config.server is not None:
            Config.server.should_exit = True

    def set_teardown(self, teardown: Teardown) -> None:
        """注册完整 teardown 步骤（应用启动时调用一次）。"""
        self._teardown = teardown

    async def run_teardown(self) -> None:
        """执行完整 teardown，幂等：并发/重复调用只真正执行一次。

        Raises:
            Exception: teardown 步骤抛出的异常向上传播，供调用方决定是否发送
                完成信号。
        """
        self._latch("normal")
        async with self._lock:
            if self._done:
                return
            if self._teardown is None:
                logger.warning("未注册 teardown，跳过后端清理")
                self._done = True
                return
            # 仅在完整成功后置位：清理中途失败时保留可重试性，
            # 各 teardown 步骤本身幂等，重试不会重复副作用
            await self._teardown()
            self._done = True


ShutdownCoordinator = _ShutdownCoordinator()


__all__ = ["ExitReason", "ShutdownCoordinator"]
