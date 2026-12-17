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

from app.core.change_drain import ActiveChange, ChangeConflict, ChangeGate
from app.utils import get_logger

logger = get_logger("生命周期")

ExitReason = Literal["normal", "restart", "update_restart"]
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

    @property
    def exit_reason(self) -> ExitReason | None:
        return self._exit_reason

    def request_exit(
        self, *, restart: bool = False, reason: ExitReason | None = None
    ) -> bool:
        """内部退出先通知前端；停止业务时不会反向等待发起者。"""
        return self._schedule_exit(
            reason or ("restart" if restart else "normal"), notify_frontend=True
        )

    def request_close(self, reason: ExitReason, *, preserve_backend: bool) -> bool:
        """前端或监督器已请求关闭；留驻开发后端只清理当前业务。"""
        return self._schedule_exit(
            None if preserve_backend and reason != "update_restart" else reason,
            notify_frontend=False,
        )

    def _schedule_exit(
        self, reason: ExitReason | None, *, notify_frontend: bool
    ) -> bool:
        if ChangeGate.backup_in_progress:
            raise ChangeConflict("backup_in_progress", "正在备份操作数据")
        if self._exit_reason is not None and reason != self._exit_reason:
            if reason == "update_restart":
                raise ChangeConflict(
                    "exit_pending", "后端已开始退出，无法切换为更新退出。"
                )
            return False
        task = self._exit_task
        if task is not None and not task.done():
            if self._exit_reason is None and reason is not None:
                raise ChangeConflict(
                    "close_in_progress", "开发后端正在清理，请稍后重试退出。"
                )
            return False
        if self._exit_reason is not None and (
            task is None or (not task.cancelled() and task.exception() is None)
        ):
            return False
        self._exit_reason = reason
        sealed = ChangeGate.active if reason is None else None
        self._exit_task = asyncio.create_task(
            self._exit(reason, notify_frontend, sealed), name="application-exit"
        )
        self._exit_task.add_done_callback(self._finished)
        return True

    @staticmethod
    def _finished(task: asyncio.Task[None]) -> None:
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.opt(exception=error).error("应用退出收尾失败")

    async def _exit(
        self,
        reason: ExitReason | None,
        notify_frontend: bool,
        sealed: ActiveChange | None,
    ) -> None:
        from app.core import Config, Power, Publisher, TaskManager
        from app.core.ws import protocol

        if reason is None:
            await ChangeGate.wait_session_operations()
            await TaskManager.stop_task("ALL")
            with suppress(RuntimeError):
                await Power.cancel_power_task()
            active = ChangeGate.active
            if (
                self._exit_reason is None
                and sealed is not None
                and active is not None
                and active.lease_id == sealed.lease_id
            ):
                ChangeGate.abort(
                    sealed.owner_id, source=sealed.source, lease_id=sealed.lease_id
                )
        else:
            if notify_frontend and reason != "update_restart":
                from app.models.schema import WSFrontendCloseRequestedData

                await Publisher.send(
                    id=protocol.ID_MAIN,
                    type=protocol.FRONTEND_RESTART_REQUESTED
                    if reason == "restart"
                    else protocol.FRONTEND_CLOSE_REQUESTED,
                    data=WSFrontendCloseRequestedData(),
                )
            await self.run_teardown()
        await Publisher.send(id=protocol.ID_MAIN, type=protocol.BACKEND_SHUTDOWN_READY)
        if reason is not None and Config.server is not None:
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
        if self._exit_reason is None:
            self._exit_reason = "normal"
        async with self._lock:
            if self._done:
                return
            # 后端主动退出、重启或进程收尾都要先等已受理的本地会话操作结算。
            await ChangeGate.wait_session_operations()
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
