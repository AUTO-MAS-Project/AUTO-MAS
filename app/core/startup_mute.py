"""启动静音：在宿主启动时静音系统默认输出，任务结束后恢复原状态。

这个功能只负责“启动时把系统默认输出设备静音”，与 ``Function.IfSilence``（把脚本
窗口放到后台）和 ``Start.IfMinimizeDirectly``（启动后收进托盘）都不是同一件事。

还原按「设备 ID + 旧值」进行：任务期间用户换了默认输出，只把当时那台设备还回去，
不会把旧状态写到耳机上。没还回去的记录同时落盘到 ``runtime-state/startup-mute.json``：
进程被强杀后下次启动会先按残留记录自愈，再按配置重新静音；恢复失败时记录留在内存
和文件里，退出前再试一次，期间不会被新的静音覆盖掉。强制结束进程无法保证当场执行
恢复，残留记录是这条路径的兜底。
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

from app.utils import get_logger
from app.utils.contracts.audio import SystemMuteState

from .task_manager import _TaskManager

logger = get_logger("启动静音")

_STATE_SCHEMA = 2
_STATE_FILE = Path("runtime-state") / "startup-mute.json"


def _platform_supported() -> bool:
    """宿主是否提供系统端点静音能力；非 Windows 直接跳过，不刷无意义告警。"""
    return sys.platform == "win32"


def _state_path() -> Path | None:
    """静音记录的落盘位置；与 python 侧其它 runtime-state 一致以应用根为准。"""
    root = os.getenv("AUTO_MAS_APP_ROOT")
    if root:
        return Path(root) / _STATE_FILE
    try:
        from app.core import Config

        return Path(Config.work_path) / _STATE_FILE
    except Exception:  # noqa: BLE001 - 配置未就绪时只是没法落盘，不影响静音
        return None


def _write_records(path: Path | None, records: list[SystemMuteState]) -> None:
    """原子写入待还原记录；没有记录时删掉文件。失败只记日志，静音照常生效。"""
    if path is None:
        return
    if not records:
        _delete_state(path)
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(f"{path.name}.tmp")
        temp.write_text(
            json.dumps(
                {
                    "schema": _STATE_SCHEMA,
                    "records": [
                        {"endpointId": state.endpoint_id, "muted": state.muted}
                        for state in records
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        os.replace(temp, path)
    except OSError:
        logger.opt(exception=True).warning("写入启动静音记录失败，强杀后将无法自愈")


def _read_records(path: Path | None) -> list[SystemMuteState]:
    """读回上次留下的待还原记录；没有、损坏或结构不符都返回空列表。"""
    if path is None:
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        logger.opt(exception=True).warning("启动静音记录损坏，已忽略")
        _delete_state(path)
        return []
    if not isinstance(payload, dict):
        _delete_state(path)
        return []
    if payload.get("schema") == 1:
        # 早期版本只存一条
        entries = [payload]
    elif payload.get("schema") == _STATE_SCHEMA:
        entries = payload.get("records")
    else:
        entries = None
    if not isinstance(entries, list):
        _delete_state(path)
        return []
    records: list[SystemMuteState] = []
    dropped = 0
    for entry in entries:
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("endpointId"), str)
            or not entry["endpointId"]
            or not isinstance(entry.get("muted"), bool)
        ):
            dropped += 1
            continue
        records.append(
            SystemMuteState(endpoint_id=entry["endpointId"], muted=entry["muted"])
        )
    if dropped:
        logger.debug("启动静音记录有 {} 条结构不符，已跳过", dropped)
    if not records and entries:
        _delete_state(path)
    return records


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
        # 还没还回去的记录。同一端点只保留最早的一条：更早的旧值才是用户的原状态，
        # 恢复成功前既有记录不删、也不被后来的一次静音覆盖。
        self._pending: list[SystemMuteState] = []
        # 本次会话静音的那一条（端点 + 旧值）。判断「是否已经静音」只看它，
        # 别的设备留下的待还原记录不参与，免得一台旧设备恢复失败挡住当前设备再静音。
        self._current: SystemMuteState | None = None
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
        if not _platform_supported():
            return
        await self.recover()
        from app.core import Config

        if not Config.setting.Start.IfMuteOnStart:
            return
        await self.mute()

    async def refresh(self) -> None:
        """设置页切换开关后立即生效：打开即静音，关闭则恢复原状态。"""
        if not _platform_supported():
            return
        from app.core import Config

        if Config.setting.Start.IfMuteOnStart:
            await self.mute()
        else:
            await self.restore()

    async def recover(self) -> None:
        """上次没能还原的记录先按记录还回去；还原不了的留在待办里等退出再试。"""
        if not _platform_supported():
            return
        records = await asyncio.to_thread(_read_records, _state_path())
        if not records:
            return
        async with self._lock:
            for state in records:
                self._remember(state)
            await self._restore_pending_locked()

    async def mute(self) -> None:
        """静音一次并记住端点与静音前的状态；已经静音时直接跳过。"""
        if not _platform_supported():
            return
        async with self._lock:
            if self._current is not None or self._in_flight is not None:
                return
            from app.utils import audio

            # 独立任务 + shield：调用方被取消（如关闭时取消后台初始化）不会中断
            # 线程里的系统调用，结果留在 _in_flight 里由 restore() 收束。
            task = asyncio.ensure_future(audio.mute_system_once())
            self._in_flight = task
            try:
                state = await asyncio.shield(task)
            except asyncio.CancelledError:
                if task.cancelled():
                    # 在途调用自己失败了：与没静上等价，没有可记的状态
                    self._in_flight = None
                    return
                raise
            except Exception:  # noqa: BLE001 - 平台不支持等情况下没有可记的状态
                logger.opt(exception=True).warning("当前平台无法静音系统默认输出")
                self._in_flight = None
                return
            self._in_flight = None
            if state is None:
                logger.warning("启动静音未能静音系统默认输出")
                return
            self._remember(state)
            self._current = state
            await asyncio.to_thread(_write_records, _state_path(), list(self._pending))
            logger.info(
                "启动静音已生效，系统默认输出已静音（端点：{}，原状态：{}）",
                state.endpoint_id,
                "静音" if state.muted else "未静音",
            )

    async def restore(self) -> None:
        """还原全部待还原记录；失败的留着，留待退出时再试。"""
        if not _platform_supported():
            return
        async with self._lock:
            await self._settle_locked()
            if not self._pending:
                return
            if not await self._restore_pending_locked():
                logger.warning("启动静音恢复失败，将在退出时重试")

    def _remember(self, state: SystemMuteState) -> None:
        """登记一条待还原记录；同一端点只保留最早的一条。

        这条不变量同时兜住「还原失败后重新静音」：还原失败时设备仍是我们静音的状态，
        再次 ``mute()`` 读到的是「已静音」；如果按端点覆盖旧值，用户的原状态就被抹掉了。
        不要把它放宽成覆盖。
        """
        if any(item.endpoint_id == state.endpoint_id for item in self._pending):
            return
        self._pending.append(state)

    async def _settle_locked(self) -> None:
        """收束被取消的在途静音调用，并把结果登记下来。"""
        task, self._in_flight = self._in_flight, None
        if task is None:
            return
        try:
            state = await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.cancelled():
                # 在途调用自身被取消：结果无从得知，记录留着按退出流程再试
                return
            raise
        except Exception:  # noqa: BLE001 - 在途调用失败等价于没静上
            return
        if state is None:
            return
        self._remember(state)
        self._current = state
        await asyncio.to_thread(_write_records, _state_path(), list(self._pending))
        logger.info("启动静音在途调用已收束（端点：{}）", state.endpoint_id)

    async def _restore_pending_locked(self) -> bool:
        """尽力还原待办里的每一条；还原成功一条就从待办里去掉一条。"""
        if not self._pending:
            return True
        failed: list[SystemMuteState] = []
        for state in self._pending:
            # 这次静音已经进入还原流程：无论还原成功与否都结束「本次已应用」的状态。
            # 失败的那条留在待办里继续重试，但不能挡住随后对新默认设备的静音。
            if self._current is not None and (
                self._current.endpoint_id == state.endpoint_id
            ):
                self._current = None
            if not await self._restore_state(state):
                failed.append(state)
        if len(failed) != len(self._pending):
            # 只有全部失败时才会相等；这里只用来省一次无意义的文件重写，
            # 不再是「要不要清空待办」的判据（空列表会走到 _delete_state）。
            self._pending = failed
            await asyncio.to_thread(_write_records, _state_path(), list(failed))
        return not failed

    async def _restore_state(self, state: SystemMuteState) -> bool:
        from app.utils import audio

        try:
            restored = await audio.restore_system(state)
        except Exception:  # noqa: BLE001 - 平台不支持等情况下没法还原
            logger.opt(exception=True).warning("当前平台无法恢复系统默认输出")
            return False
        if not restored:
            return False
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
        """宿主确认空闲后补的一次检查：停止全部收尾，或创建窗口关闭。"""
        if not sender.idle:
            return
        await self.restore()


StartupMute = _StartupMute()
