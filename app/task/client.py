"""存量专项的客户端调用借用当前游戏插件，不再各自创建游戏进程管理器。"""

import asyncio
import time
from pathlib import Path
from typing import Any

from app.models.config.game_binding import GameBindingOwner
from app.plugin.base.game import DeviceHandle, GameControl
from app.task.game import game_target_id
from app.task.proxy_helpers import split_args
from app.utils import ProcessInfo, ProcessManager, get_logger
from app.utils.common.process.operations import (
    iter_scoped_process_info,
    managed_process,
)

logger = get_logger("客户端进程")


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

    async def open_configured_launcher(
        self,
        owner: GameBindingOwner,
        executable: Path,
        *,
        deadline: float,
    ) -> bool:
        """旧通用托管借用游戏目标的启动器，同时跟踪本轮拉起的游戏。"""
        control = _bound_client(owner, device=self._device)
        if control is None:
            return False
        info = control.config.info
        launcher = getattr(info, "launch_path", None)
        if (
            not getattr(info, "launch_with_launcher", False)
            or launcher is None
            or launcher.resolve() == executable.resolve()
        ):
            return False

        # 旧版 Windows 进程插件已将参数拆为列表，新版提供命令行字符串。
        arguments = getattr(info, "arguments", ())
        if isinstance(arguments, str):
            arguments = split_args(arguments)

        started_at = time.time()
        logger.info(f"通过启动器启动游戏: {launcher}")
        try:
            await self.open_launcher(
                launcher,
                *arguments,
                cwd=getattr(info, "working_directory", None),
            )
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("未能在限定时间内启动目标进程")
            await self.search_process(
                ProcessInfo(exe=str(executable)),
                timeout_seconds=remaining,
                min_create_time=started_at,
            )
        except (asyncio.CancelledError, Exception):
            # 尚未登记本轮游戏 PID 时也可能已由启动器拉起游戏。只收当前
            # 会话、本次启动之后的目标客户端，不关闭启动器或残留实例。
            try:
                await self.stop_launcher_client(executable, started_at)
            except Exception as e:
                logger.opt(exception=True).warning(f"关闭本轮启动的游戏失败: {e}")
            raise
        return True

    async def open_launcher(
        self, program: Path, *args: str, cwd: Path | None = None
    ) -> None:
        """拉起启动器，交由专项完成后续交互与游戏就绪检查。"""
        if binding := self._binding():
            control, device_uid, ticket = binding
            control.checked_process(device_uid, ticket=ticket)
        # 启动器由专项按安装路径收尾。插件管理器只跟踪游戏，
        # 这样交互中止时插件仍能按已绑定的客户端路径发现并关闭游戏。
        launcher = ProcessManager()
        try:
            await launcher.open_process(
                program, *args, cwd=cwd, breakaway=True, owned=False
            )
        finally:
            await launcher.clear()

    async def stop_launcher_client(self, client_path: Path, started_at: float) -> None:
        """收尾时只接管本轮启动、属于当前会话的目标客户端。"""

        def find_started_client() -> tuple[int, float] | None:
            candidates = []
            for proc, info in iter_scoped_process_info(
                ["exe", "create_time"], current_session_only=True
            ):
                exe = info["exe"]
                created = info["create_time"]
                if (
                    exe
                    and Path(exe) == client_path
                    and created is not None
                    and created >= started_at
                ):
                    candidates.append((proc.pid, created))
            if len(candidates) > 1:
                raise RuntimeError("本轮发现多个同路径客户端，无法确认应关闭的进程")
            return candidates[0] if candidates else None

        client = await asyncio.to_thread(find_started_client)
        if client is None:
            return
        pid, created = client
        await self.search_process(
            ProcessInfo(pid=pid, exe=str(client_path)),
            timeout_seconds=1,
            min_create_time=created,
            owned=False,
        )
        try:
            await self.kill()
        except RuntimeError:
            if await asyncio.to_thread(
                managed_process, pid, expected_create_time=created
            ):
                raise
            # 插件关闭后可能还会刷新同路径的其他实例，本轮进程已经退出。
            logger.opt(exception=True).debug(f"已确认本轮客户端退出: {pid}")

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
