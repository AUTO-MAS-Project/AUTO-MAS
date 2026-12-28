"""存量专项的客户端调用借用当前游戏插件，不再各自创建游戏进程管理器。"""

import asyncio
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

import psutil

from app.models.config.game_binding import GameBindingOwner
from app.plugin.base.game import DeviceHandle, GameControl
from app.task.game import game_target_id
from app.task.proxy_helpers import split_args
from app.utils import ProcessInfo, ProcessManager, get_logger
from app.utils.common.process.operations import (
    iter_scoped_process_info,
    terminate_process,
)

logger = get_logger("客户端进程")

_LAUNCH_MARKER = "AUTO_MAS_CLIENT_LAUNCH"
_LAUNCH_POLL_SECONDS = 0.1


def client_executable_path(
    owner: GameBindingOwner, *, device: DeviceHandle | None = None
) -> Path | None:
    """[即将移除][兼容旧专项] 从显式句柄或配置读取路径；新代码直接读取配置。"""
    control = _bound_client(owner, device=device)
    return control.config.info.path if control is not None else None


def client_launcher_path(
    owner: GameBindingOwner, *, device: DeviceHandle | None = None
) -> Path | None:
    """[即将移除][兼容旧专项] 从显式句柄或配置读取启动器路径，不要求订阅。"""
    control = _bound_client(owner, device=device)
    return control.config.info.launch_path if control is not None else None


def _bound_client(
    owner: GameBindingOwner, *, device: DeviceHandle | None = None
) -> GameControl | None:
    from app.core import Config

    if device is not None:
        return device.control if device.control.config.info.type == "client" else None
    uid = game_target_id(owner)
    if uid == "-":
        return None
    entry = Config.GameConfig.get(uid)
    return entry._control if entry is not None and entry.info.type == "client" else None


_METHODS = {
    "clear",
    "kill",
    "close",
    "is_running",
    "is_visible",
    "activate_window",
    "show_window",
    "hide_window",
    "minimize_window",
    "open_process",
    "open_protocol",
    "search_process",
}
_PROPERTIES = {"main_pid", "main_hwnd", "target_process"}


@dataclass(slots=True)
class ConfiguredClientLaunch:
    """一次通用托管通过启动器拉起客户端的记录，随本轮占用完成收尾。"""

    manager: "ClientProcess"
    executable: Path
    launcher: Path
    arguments: tuple[str, ...]
    cwd: Path | None
    _marker: str = field(default_factory=lambda: uuid4().hex, init=False)
    _started_at: float | None = field(default=None, init=False)
    _deadline: float = field(default=0, init=False)
    _stop_deadline: float = field(default=float("inf"), init=False)
    _client: psutil.Process | None = field(default=None, init=False)
    _reused_existing: bool = field(default=False, init=False)
    _observed_unowned: bool = field(default=False, init=False)
    _termination_sent: bool = field(default=False, init=False)
    _stopped: bool = field(default=False, init=False)

    async def start(self, *, deadline: float) -> ProcessInfo:
        self._deadline = deadline
        self._started_at = time.time()
        logger.info(f"通过启动器启动游戏: {self.launcher}")
        await self.manager.open_launcher(
            self.launcher,
            *self.arguments,
            cwd=self.cwd,
            env=os.environ | {_LAUNCH_MARKER: self._marker},
        )
        found = await self._wait_for_client(deadline, require_owner=False)
        if found is None:
            raise RuntimeError("未能在限定时间内找到目标进程")
        process, owned = found
        if owned:
            self._client = process
            logger.info(f"已确认本轮启动的游戏进程: {process.pid}")
        else:
            self._observed_unowned = True
            logger.info("已找到目标游戏进程，但无法确认本轮启动归属，仅借用游戏")
        return ProcessInfo(pid=process.pid, exe=str(self.executable))

    def reuse_existing(self) -> None:
        """已有游戏窗口只供本轮使用，不转移进程归属。"""
        self._reused_existing = True

    def limit_stop(self, deadline: float) -> None:
        self._stop_deadline = min(self._stop_deadline, deadline)

    async def stop(self) -> None:
        if self._stopped:
            return
        if self._reused_existing:
            logger.warning("游戏在任务前已运行，保留游戏，不执行强制关闭")
            self._stopped = True
            return
        if self._started_at is None:
            return

        if self._observed_unowned:
            logger.warning(
                "无法确认借用游戏的进程归属，保留游戏（若仍运行），不执行强制关闭"
            )
        if self._client is None:
            found = await self._wait_for_client(
                min(self._deadline, self._stop_deadline), require_owner=True
            )
            if found is not None:
                self._client = found[0]
        process = self._client
        if process is None:
            if not self._observed_unowned:
                logger.warning(
                    f"未能确认本轮启动器拉起的客户端，不执行强制关闭: {self.executable}"
                )
            self._stopped = True
            return

        try:
            remaining = self._stop_deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            if not self._termination_sent:
                if not terminate_process(process, force=True):
                    raise ProcessLookupError(f"无法确认客户端所在会话: {process.pid}")
                self._termination_sent = True
            await asyncio.to_thread(process.wait, timeout=remaining)
        except psutil.NoSuchProcess:
            pass
        except (TimeoutError, psutil.TimeoutExpired):
            logger.warning(f"在停止期限内未确认客户端退出: {process.pid}")
        except (OSError, psutil.AccessDenied) as error:
            logger.warning(f"关闭本轮启动的客户端未确认: {process.pid}, {error}")
        self._stopped = True

    async def _wait_for_client(
        self, deadline: float, *, require_owner: bool
    ) -> tuple[psutil.Process, bool] | None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        try:
            async with asyncio.timeout(remaining):
                while True:
                    found = await asyncio.to_thread(self._find_client, require_owner)
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return None
                    if found is not None:
                        return found
                    await asyncio.sleep(min(_LAUNCH_POLL_SECONDS, remaining))
        except TimeoutError:
            return None

    def _find_client(self, require_owner: bool) -> tuple[psutil.Process, bool] | None:
        assert self._started_at is not None
        owned = []
        observed = []
        for process, info in iter_scoped_process_info(
            ["exe", "create_time"], current_session_only=True
        ):
            exe, created = info["exe"], info["create_time"]
            if not exe or Path(exe) != self.executable or created is None:
                continue
            if created < self._started_at or not process.is_running():
                continue

            # 路径和创建时间只能用于观察。独立启动的同路径实例、已有共享
            # 启动器经 IPC 拉起的进程不会继承本轮启动器的环境标记。
            try:
                marker = process.environ().get(_LAUNCH_MARKER)
            except psutil.NoSuchProcess:
                continue
            except psutil.AccessDenied:
                marker = None

            if marker == self._marker:
                owned.append(process)
            elif not require_owner:
                observed.append(process)

        if len(owned) == 1:
            return owned[0], True
        if not owned and len(observed) == 1:
            return observed[0], False
        return None


class ClientProcess(ProcessManager):
    """[即将移除][兼容旧专项] 从显式 handle 适配旧进程操作，沿用原进程归属。"""

    def __init__(self, device: DeviceHandle | None = None) -> None:
        self._device = device
        super().__init__()

    def _binding(self):
        device = self._device
        if device is None:
            return None
        if device.control.config.info.type != "client":
            raise TypeError("传入的设备不是本地游戏客户端")
        device.control.check_subscription(device.device_uid, device.ticket)
        return device.control, device.device_uid, device.ticket

    def configured_launcher(
        self, owner: GameBindingOwner, executable: Path
    ) -> ConfiguredClientLaunch | None:
        control = _bound_client(owner, device=self._device)
        if control is None:
            return None
        info = control.config.info
        launcher = getattr(info, "launch_path", None)
        if (
            not getattr(info, "launch_with_launcher", False)
            or launcher is None
            or launcher.resolve() == executable.resolve()
        ):
            return None

        # 旧版 Windows 进程插件已将参数拆为列表，新版提供命令行字符串。
        arguments = getattr(info, "arguments", ())
        if isinstance(arguments, str):
            arguments = split_args(arguments)
        return ConfiguredClientLaunch(
            self,
            executable,
            launcher,
            tuple(arguments),
            getattr(info, "working_directory", None),
        )

    async def open_launcher(
        self,
        program: Path,
        *args: str,
        cwd: Path | None = None,
        env: dict[str, str] | None = None,
    ) -> None:
        """拉起启动器，交由专项完成后续交互与游戏就绪检查。"""
        if binding := self._binding():
            control, device_uid, ticket = binding
            control.checked_process(device_uid, ticket=ticket)
        launcher = ProcessManager()
        try:
            await launcher.open_process(
                program, *args, cwd=cwd, breakaway=True, owned=False, env=env
            )
        finally:
            await launcher.clear()

    def __getattribute__(self, name: str) -> Any:
        if name in _METHODS:

            async def invoke(*args, **kwargs):
                binding = self._binding()
                if binding is None:
                    # 未绑定的托管仍可沿用专项自身的进程管理。
                    return await getattr(super(ClientProcess, self), name)(
                        *args, **kwargs
                    )
                control, device_uid, ticket = binding
                manager = control.checked_process(device_uid, ticket=ticket)
                if name == "open_process":
                    return await control.start_process(
                        device_uid, *args, ticket=ticket, **kwargs
                    )
                if name == "search_process":
                    return await control.track_process(
                        device_uid, *args, ticket=ticket, **kwargs
                    )
                if name == "kill":
                    return await control.stop_process(device_uid, ticket=ticket)
                if name == "open_protocol":
                    return await control.start_protocol(
                        device_uid, *args, ticket=ticket, **kwargs
                    )
                return await getattr(manager, name)(*args, **kwargs)

            return invoke
        if name in _PROPERTIES:
            binding = self._binding()
            if binding is not None:
                control, device_uid, ticket = binding
                return getattr(
                    control.checked_process(device_uid, ticket=ticket),
                    name,
                )
        return super().__getattribute__(name)
