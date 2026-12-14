"""启动静音：在宿主启动时静音系统默认输出，任务结束后恢复原状态。

这个功能只负责“启动时把系统默认输出设备静音”，与 ``Function.IfSilence``（把脚本
窗口放到后台）和 ``Start.IfMinimizeDirectly``（启动后收进托盘）都不是同一件事。

还原按「设备 ID + 旧值」进行：任务期间用户换了默认输出，只把当时那台设备还回去，
不会把旧状态写到耳机上。记录同时落盘到 ``runtime-state/startup-mute.json``：进程被
强杀后下次启动会先按残留记录自愈，再按配置重新静音；恢复失败时保留记录，退出前
再试一次。强制结束进程无法保证当场执行恢复，残留记录是这条路径的兜底。
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

from app.utils import get_logger
from app.utils.contracts.audio import SystemMuteState

from .task_manager import _TaskManager

logger = get_logger("启动静音")

_STATE_SCHEMA = 1
_STATE_FILE = Path("runtime-state") / "startup-mute.json"


def _state_path() -> Path | None:
    """静音记录的落盘位置；配置还没初始化时没有数据目录，返回 ``None``。"""
    try:
        from app.core import Config

        root = Config.work_path
    except Exception:  # noqa: BLE001 - 配置未就绪时只是没法落盘，不影响静音
        return None
    return Path(root) / _STATE_FILE


def _write_state(path: Path | None, state: SystemMuteState) -> None:
    """原子写入静音记录；失败只记日志，静音本身照常生效。"""
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(f"{path.name}.tmp")
        temp.write_text(
            json.dumps(
                {
                    "schema": _STATE_SCHEMA,
                    "endpointId": state.endpoint_id,
                    "muted": state.muted,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        os.replace(temp, path)
    except OSError:
        logger.opt(exception=True).warning("写入启动静音记录失败，强杀后将无法自愈")


def _read_state(path: Path | None) -> SystemMuteState | None:
    """读回上次留下的静音记录；没有、损坏或版本不符都返回 ``None``。"""
    if path is None:
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        logger.opt(exception=True).warning("启动静音记录损坏，已忽略")
        _delete_state(path)
        return None
    if (
        not isinstance(payload, dict)
        or payload.get("schema") != _STATE_SCHEMA
        or not isinstance(payload.get("endpointId"), str)
        or not payload["endpointId"]
        or not isinstance(payload.get("muted"), bool)
    ):
        _delete_state(path)
        return None
    return SystemMuteState(endpoint_id=payload["endpointId"], muted=payload["muted"])


def _delete_state(path: Path | None) -> None:
    if path is None:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        logger.opt(exception=True).warning("清理启动静音记录失败")


class _StartupMute:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._state: SystemMuteState | None = None
        # 已被取消但线程里仍在执行的静音调用；退出前必须先收束它再决定怎么还原。
        self._in_flight: asyncio.Task[SystemMuteState | None] | None = None
        _TaskManager.task_ended.connect(self._on_task_ended)
        _TaskManager.all_stopped.connect(self._on_all_stopped)

    def close(self) -> None:
        """断开任务信号；测试与重建单例时使用。"""
        _TaskManager.task_ended.disconnect(self._on_task_ended)
        _TaskManager.all_stopped.disconnect(self._on_all_stopped)

    async def apply(self) -> None:
        """启动时先按上次残留的记录自愈，再按配置决定是否静音。"""
        await self.recover()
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

    async def recover(self) -> None:
        """上次没能还原时，开工前先按记录把设备恢复回去，再删掉记录。"""
        state = await asyncio.to_thread(_read_state, _state_path())
        if state is None:
            return
        if not await self._restore_state(state):
            logger.warning("上次退出时留下的静音记录暂时无法恢复，保留到退出时再试")

    async def mute(self) -> None:
        """静音一次并记住端点与静音前的状态；已经静音时直接跳过。"""
        async with self._lock:
            if self._state is not None or self._in_flight is not None:
                return
            from app.utils import audio

            # 独立任务 + shield：调用方被取消（如关闭时取消后台初始化）不会中断
            # 线程里的系统调用，结果留在 _in_flight 里由 restore() 收束。
            task = asyncio.ensure_future(audio.mute_system_once())
            self._in_flight = task
            try:
                state = await asyncio.shield(task)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - 非 Windows 等平台没有实现
                logger.opt(exception=True).warning("当前平台无法静音系统默认输出")
                self._in_flight = None
                return
            self._in_flight = None
            if state is None:
                logger.warning("启动静音未能静音系统默认输出")
                return
            self._state = state
            await asyncio.to_thread(_write_state, _state_path(), state)
            logger.info(
                "启动静音已生效，系统默认输出已静音（端点：{}，原状态：{}）",
                state.endpoint_id,
                "静音" if state.muted else "未静音",
            )

    async def restore(self) -> None:
        """恢复记录里的端点状态；恢复失败时保留记录，留待退出时再试。"""
        async with self._lock:
            await self._settle_locked()
            state = self._state
            if state is None:
                return
            if not await self._restore_state(state):
                logger.warning("启动静音恢复失败，将在退出时重试")
                return
            self._state = None

    async def _settle_locked(self) -> None:
        """收束被取消的在途静音调用，并把结果登记下来。"""
        task, self._in_flight = self._in_flight, None
        if task is None:
            return
        try:
            state = await task
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - 在途调用失败等价于没静上
            return
        if state is None or self._state is not None:
            return
        self._state = state
        await asyncio.to_thread(_write_state, _state_path(), state)
        logger.info("启动静音在途调用已收束（端点：{}）", state.endpoint_id)

    async def _restore_state(self, state: SystemMuteState) -> bool:
        from app.utils import audio

        try:
            restored = await audio.restore_system(state)
        except Exception:  # noqa: BLE001 - 非 Windows 等平台没有实现
            logger.opt(exception=True).warning("当前平台无法恢复系统默认输出")
            return False
        if not restored:
            return False
        await asyncio.to_thread(_delete_state, _state_path())
        logger.info(
            "启动静音已恢复系统默认输出（端点：{}，原状态：{}）",
            state.endpoint_id,
            "静音" if state.muted else "未静音",
        )
        return True

    async def _on_task_ended(self, sender: _TaskManager, *, task: object) -> None:
        """全部任务结束后恢复；单个任务结束时还有别的任务在跑则保持静音。"""
        del task
        if not sender.idle:
            return
        await self.restore()

    async def _on_all_stopped(self, sender: _TaskManager) -> None:
        """「停止全部」收尾期间任务结束信号判为不空闲，屏障解除后补一次。"""
        if not sender.idle:
            return
        await self.restore()


StartupMute = _StartupMute()
