"""启动静音：在宿主启动时静音系统默认输出，任务结束后恢复原状态。

这个功能只负责“启动时把系统默认输出设备静音”，与 ``Function.IfSilence``（把脚本
窗口放到后台）和 ``Start.IfMinimizeDirectly``（启动后收进托盘）都不是同一件事。

恢复必须使用静音前记录的端点状态，而不是无条件取消静音：用户可能本来就把系统
静音了，任务结束时不能替他打开声音。强制结束进程无法保证执行恢复，正常退出与
``/close`` 会经过 ``main.shutdown_services`` 做兜底。
"""

from __future__ import annotations

import asyncio

from app.utils import get_logger

from .task_manager import _TaskManager

logger = get_logger("启动静音")


class _StartupMute:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._previous: bool | None = None
        self._muted = False
        _TaskManager.task_ended.connect(self._on_task_ended)

    async def apply(self) -> None:
        """按配置在启动时静音；配置关闭时保持系统当前状态不变。"""
        from app.core import Config

        if not Config.setting.Start.IfMuteOnStart:
            return
        await self.mute()

    async def refresh(self) -> None:
        """设置页切换开关后立即生效：打开即静音，关闭则恢复原状态。"""
        from app.core import Config

        if Config.setting.Start.IfMuteOnStart:
            await self.mute()
        else:
            await self.restore()

    async def mute(self) -> None:
        """静音一次并记住静音前的状态；已经由本管理器静音时直接跳过。"""
        async with self._lock:
            if self._muted:
                return
            from app.utils import audio

            previous = await audio.mute_system_once()
            if previous is None:
                logger.warning("启动静音未能静音系统默认输出")
                return
            self._previous = previous
            self._muted = True
            logger.info(
                "启动静音已生效，系统默认输出已静音（原状态：{}）",
                "静音" if previous else "未静音",
            )

    async def restore(self) -> None:
        """恢复静音前的端点状态；恢复失败时保留记录，留待退出时再试。"""
        async with self._lock:
            if not self._muted:
                return
            previous = self._previous
            if previous is None:
                self._muted = False
                return
            from app.utils import audio

            if not await audio.restore_system(previous):
                logger.warning("启动静音恢复失败，将在退出时重试")
                return
            self._previous = None
            self._muted = False
            logger.info(
                "启动静音已恢复系统默认输出（原状态：{}）",
                "静音" if previous else "未静音",
            )

    async def _on_task_ended(self, sender: _TaskManager, *, task: object) -> None:
        """全部任务结束后恢复；单个任务结束时还有别的任务在跑则保持静音。"""
        del task
        if not sender.idle:
            return
        await self.restore()


StartupMute = _StartupMute()
