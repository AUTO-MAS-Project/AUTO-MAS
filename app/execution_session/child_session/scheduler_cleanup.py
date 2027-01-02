"""仅移除本轮创建的任务注册，不结束已经通过管道接管的执行器。"""

import asyncio
import re
import subprocess
from collections.abc import Awaitable, Callable
from pathlib import Path

from ..errors import SessionCleanupUnconfirmed

_TASK_NAME = re.compile(r"AUTO-MAS-DesktopSession-[0-9a-f]{32}")
_NOT_FOUND = 0x80070002  # HRESULT_FROM_WIN32(ERROR_FILE_NOT_FOUND)


def _schtasks(*args: str) -> int:
    import win32api

    exe = Path(win32api.GetSystemDirectory()) / "schtasks.exe"
    result = subprocess.run(
        [str(exe), *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
        check=False,
        timeout=5,
    )
    return result.returncode & 0xFFFFFFFF


def remove_registration(name: str) -> None:
    if not _TASK_NAME.fullmatch(name):
        raise ValueError("invalid_executor_task_name")
    path = "\\" + name
    # 旧 COM folder.DeleteTask 曾造成原生访问冲突，不能由 except 保护。
    # /Delete 只移除精确注册，不停止进程。查询使用 HRESULT，不解析本地化文案。
    try:
        deleted = f"{_schtasks('/Delete', '/TN', path, '/F'):#x}"
    except subprocess.TimeoutExpired:
        # 命令超时前系统可能已经移除注册，仍以独立查询为准。
        deleted = "timeout"
    remaining = _schtasks("/Query", "/TN", path, "/HRESULT")
    if remaining != _NOT_FOUND:
        raise RuntimeError(
            f"executor_task_removal_unconfirmed: delete={deleted}, query={remaining:#x}"
        )


async def finish_cleanup(action: Callable[[], None]) -> None:
    await finish_cleanup_async(asyncio.to_thread(action))


async def finish_cleanup_async[T](
    action: Awaitable[T], *, failure: BaseException | None = None
) -> T:
    # 可重复取消，仍须等整组资源善后结束；不可在后台工作仍使用句柄时关闭或复用它。
    cleanup = asyncio.ensure_future(action)
    cancelled = None
    while True:
        try:
            result = await asyncio.shield(cleanup)
            break
        except asyncio.CancelledError as exc:
            if cleanup.cancelled():
                raise
            cancelled = exc
    # 外层仍需把清理失败交给会话管理器隔离，不能让收尾期间的取消覆盖它。
    if cancelled is not None and not isinstance(failure, SessionCleanupUnconfirmed):
        raise cancelled
    return result
