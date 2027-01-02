#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2024-2025 DLmaster361
#   Copyright © 2025-2026 AUTO-MAS Team

#   This file is part of AUTO-MAS.

#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of
#   the License, or (at your option) any later version.

#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty of
#   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
#   GNU Affero General Public License for more details.

#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.

#   Contact: DLmaster_361@163.com

from __future__ import annotations

import asyncio
import inspect
import re
import sys
import time
from collections import deque
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from pathlib import Path
from typing import Literal, Protocol

from app.models.task import _LOG_PUSH_MAX_CHARS, TaskItem, current_task_info
from app.services import custom_script_native
from app.utils import ProcessRunner, get_logger, process_platform
from app.utils.common.process.runner import (
    ProcessOutputCallback,
    ProcessResult,
    is_process_cleanup_unconfirmed,
)

logger = get_logger("自定义脚本执行工具")

_CUSTOM_SCRIPT_TIMEOUT_SECONDS = 600.0
_FLUSH_INTERVAL_SECONDS = 0.3
# 调度台观察推送的短超时上限，防止慢 WS 连接拖慢脚本启动或收尾。
_OBSERVER_SEND_TIMEOUT_SECONDS = 0.5
# 清理终端 ANSI CSI/OSC 控制序列，避免纯文本调度台出现原始转义码。
_ANSI_ESCAPE_RE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
)
# 显式标记队列级或账号级执行作用域，避免队列后置误读最后一个托管/账号索引。
custom_script_scope: ContextVar[Literal["queue", "account"] | None] = ContextVar(
    "custom_script_scope", default=None
)


class ScriptProcessRunner(Protocol):
    """运行并等待命令；超时或取消时清理进程树，取消须继续上抛。"""

    def __call__(
        self,
        program: str,
        *args: str,
        cwd: Path,
        timeout: float,
        kill_tree_on_cancel: bool,
        on_output: ProcessOutputCallback | None = None,
    ) -> Awaitable[ProcessResult]: ...


class _ScriptStreamBuffer:
    """自定义脚本输出缓冲：折叠 \\r 进度条刷新，按丢头留尾保证内存恒定有界。"""

    def __init__(self, max_chars: int = _LOG_PUSH_MAX_CHARS) -> None:
        self._max_chars = max(1024, max_chars)
        self._lines: deque[str] = deque()
        self._lines_chars = 0
        self._active: dict[Literal["stdout", "stderr"], str] = {
            "stdout": "",
            "stderr": "",
        }
        self._pending_cr: dict[Literal["stdout", "stderr"], bool] = {
            "stdout": False,
            "stderr": False,
        }
        self._dirty = False

    @property
    def dirty(self) -> bool:
        return self._dirty

    def append_line(self, line: str) -> None:
        entry = line if line.endswith("\n") else line + "\n"
        self._push_line(entry)
        self._dirty = True

    def feed(self, stream: Literal["stdout", "stderr"], text: str) -> None:
        if not text:
            return
        text = _ANSI_ESCAPE_RE.sub("", text)
        if not text:
            return
        prefix = "[stderr] " if stream == "stderr" else ""
        active = self._active[stream]
        pending_cr = self._pending_cr[stream]

        idx = 0
        length = len(text)
        while idx < length:
            ch = text[idx]
            if pending_cr:
                pending_cr = False
                if ch == "\n":
                    self._push_line((prefix + active if active else "") + "\n")
                    active = ""
                    idx += 1
                    continue
                # 独立 \r：原地刷新进度条，丢弃本行旧内容，保留最新状态。
                active = ""

            if ch == "\r":
                pending_cr = True
                idx += 1
            elif ch == "\n":
                self._push_line((prefix + active if active else "") + "\n")
                active = ""
                idx += 1
            else:
                next_nl = text.find("\n", idx)
                next_cr = text.find("\r", idx)
                stops = [pos for pos in (next_nl, next_cr) if pos != -1]
                end = min(stops) if stops else length
                active += text[idx:end]
                if len(active) > self._max_chars:
                    active = active[-self._max_chars :]
                idx = end

        self._active[stream] = active
        self._pending_cr[stream] = pending_cr
        self._dirty = True

    def flush_active(self) -> None:
        for stream in ("stdout", "stderr"):
            active = self._active[stream]
            if active:
                prefix = "[stderr] " if stream == "stderr" else ""
                self._push_line(prefix + active + "\n")
                self._active[stream] = ""
                self._dirty = True
            self._pending_cr[stream] = False

    def render(self) -> str:
        self._dirty = False
        parts = list(self._lines)
        active_lines: list[str] = []
        for stream in ("stdout", "stderr"):
            active = self._active[stream]
            if active:
                prefix = "[stderr] " if stream == "stderr" else ""
                active_lines.append(prefix + active)
        if active_lines:
            parts.append("\n".join(active_lines))
        text = "".join(parts)
        if len(text) > self._max_chars:
            return text[-self._max_chars :]
        return text

    def _push_line(self, entry: str) -> None:
        if len(entry) >= self._max_chars:
            self._lines.clear()
            self._lines.append(entry[-self._max_chars :])
            self._lines_chars = self._max_chars
            return
        self._lines.append(entry)
        self._lines_chars += len(entry)
        while self._lines_chars > self._max_chars and self._lines:
            removed = self._lines.popleft()
            self._lines_chars -= len(removed)


def _format_dispatch_label(task: TaskItem, task_name: str) -> str:
    """结合当前作用域与运行树生成可读标签：队列级保留原名，账号级附带账号名。"""
    if custom_script_scope.get() == "queue":
        return task_name
    script = task.scripts.get(task.current.index) if task.current.index else None
    if script is None:
        return task_name
    user = script.users.get(script.current.index) if script.current.index else None
    if user is not None and user.info.name:
        return f"账号 {user.info.name} 的{task_name}"
    if script.info.name:
        return f"{script.info.name} 的{task_name}"
    return task_name


async def _send_task_notice(
    task: TaskItem | None,
    *,
    level: Literal["info", "warning", "error"],
    message: str,
) -> None:
    if task is None:
        return
    try:
        from app.core import Publisher
        from app.core.ws import protocol
        from app.models.schema import WSTaskNoticeData

        await asyncio.wait_for(
            Publisher.send(
                id=task.task_id,
                type=protocol.TASK_NOTICE,
                data=WSTaskNoticeData(level=level, message=message),
            ),
            timeout=_OBSERVER_SEND_TIMEOUT_SECONDS,
        )
    except Exception:
        logger.opt(exception=True).warning(f"推送自定义脚本调度台通知失败: {message}")


def _runner_accepts_on_output(run_process: ScriptProcessRunner) -> bool:
    try:
        sig = inspect.signature(run_process)
    except (TypeError, ValueError):
        return False
    return "on_output" in sig.parameters or any(
        param.kind == inspect.Parameter.VAR_KEYWORD for param in sig.parameters.values()
    )


class CustomScriptExecutor:
    """MAS 自定义脚本执行能力；进程等待与系统默认打开由宿主装配。"""

    def __init__(
        self,
        *,
        run_process: ScriptProcessRunner,
        open_file: Callable[[str], Awaitable[None]],
        flush_interval: float = _FLUSH_INTERVAL_SECONDS,
    ) -> None:
        self._run_process = run_process
        self._open_file = open_file
        self._flush_interval = flush_interval

    async def execute(self, script_path: Path | None, task_name: str) -> bool:
        """执行脚本并等待结束；普通失败返回 False，取消继续上抛。"""
        task = current_task_info.get()
        label = (
            _format_dispatch_label(task, task_name) if task is not None else task_name
        )
        buffer = _ScriptStreamBuffer()
        session_id = task.begin_custom_script_log() if task is not None else None

        async def push_log() -> None:
            if task is not None and session_id is not None:
                try:
                    await asyncio.wait_for(
                        task.update_custom_script_log(session_id, buffer.render()),
                        timeout=_OBSERVER_SEND_TIMEOUT_SECONDS,
                    )
                except Exception:
                    logger.opt(exception=True).warning(
                        f"推送自定义脚本实时日志失败: {label}"
                    )

        try:
            if script_path is None or not script_path.is_file():
                logger.warning(f"{task_name}脚本不存在")
                buffer.append_line(f"[{label}] 脚本不存在，无法执行")
                await push_log()
                await _send_task_notice(
                    task, level="warning", message=f"{label}脚本不存在，无法执行"
                )
                return False
            if sys.platform == "darwin":
                # 无后缀程序也必须从选中的文件启动，不能让 PATH 选择同名命令。
                script_path = script_path.absolute()

            if not script_path.suffix and sys.platform != "darwin":
                logger.warning(f"{task_name}脚本没有指定后缀名, 无法执行")
                buffer.append_line(
                    f"[{label}] 脚本缺少后缀名，无法执行: {script_path.name}"
                )
                await push_log()
                await _send_task_notice(
                    task, level="warning", message=f"{label}缺少后缀名，无法执行"
                )
                return False

            logger.info(
                f"开始执行{task_name}: {script_path}, 工作目录: {script_path.parent}"
            )
            buffer.append_line(f"[{label}] 开始执行: {script_path.name}")
            await push_log()
            await _send_task_notice(task, level="info", message=f"开始执行{label}")

            cmd = custom_script_native.build(script_path)
            if cmd is None:
                # 使用系统默认程序打开（无法感知外部程序最终运行结果）
                await self._open_file(str(script_path))
                buffer.append_line(f"[{label}] 已请求通过系统默认程序打开")
                await push_log()
                await _send_task_notice(
                    task, level="info", message=f"{label}已请求通过系统默认程序打开"
                )
                return True

            started_at = time.monotonic()
            flusher: asyncio.Task[None] | None = None
            if task is not None and session_id is not None:

                async def _flush_loop() -> None:
                    while True:
                        await asyncio.sleep(self._flush_interval)
                        if buffer.dirty:
                            await push_log()

                flusher = asyncio.create_task(_flush_loop())

            try:
                if _runner_accepts_on_output(self._run_process):
                    result = await self._run_process(
                        *cmd,
                        cwd=script_path.parent,
                        timeout=_CUSTOM_SCRIPT_TIMEOUT_SECONDS,
                        kill_tree_on_cancel=True,
                        on_output=buffer.feed,
                    )
                else:
                    result = await self._run_process(
                        *cmd,
                        cwd=script_path.parent,
                        timeout=_CUSTOM_SCRIPT_TIMEOUT_SECONDS,
                        kill_tree_on_cancel=True,
                    )
                    if result.stdout:
                        buffer.feed("stdout", result.stdout)
                    if result.stderr:
                        buffer.feed("stderr", result.stderr)
            finally:
                if flusher is not None:
                    flusher.cancel()
                    try:
                        await flusher
                    except asyncio.CancelledError:
                        current = asyncio.current_task()
                        # 只吸收 flusher 自身取消，外层调用方取消必须继续传播。
                        if current is not None and current.cancelling() > 0:
                            raise

            elapsed = time.monotonic() - started_at
            buffer.flush_active()
            if result.returncode == 0:
                logger.success(
                    f"{task_name}进程正常退出(返回码: {result.returncode}), "
                    f"输出:\n{result.stdout}"
                )
                if result.stderr:
                    logger.warning(f"{task_name}错误输出:\n{result.stderr}")
                buffer.append_line(
                    f"[{label}] 执行成功（返回码: 0，用时 {elapsed:.1f} 秒）"
                )
                await push_log()
                await _send_task_notice(task, level="info", message=f"{label}执行成功")
                return True

            logger.warning(f"{task_name}执行失败({result.returncode}):")
            logger.warning(f"  - 标准输出:{result.stdout}")
            logger.warning(f"  - 错误输出:{result.stderr}")
            buffer.append_line(
                f"[{label}] 执行失败（返回码: {result.returncode}，用时 {elapsed:.1f} 秒）"
            )
            await push_log()
            await _send_task_notice(
                task,
                level="warning",
                message=f"{label}执行失败（返回码: {result.returncode}）",
            )
            return False

        except asyncio.CancelledError as cancelled:
            buffer.flush_active()
            unconfirmed = is_process_cleanup_unconfirmed(cancelled)
            status_text = "已取消（进程未确认停止）" if unconfirmed else "已取消"
            buffer.append_line(f"[{label}] {status_text}")
            await push_log()
            await _send_task_notice(
                task, level="warning", message=f"{label}{status_text}"
            )
            raise
        except TimeoutError as error:
            buffer.flush_active()
            unconfirmed = is_process_cleanup_unconfirmed(error)
            limit_seconds = int(_CUSTOM_SCRIPT_TIMEOUT_SECONDS)
            status_text = (
                f"执行超时（上限 {limit_seconds} 秒，进程未确认停止）"
                if unconfirmed
                else f"执行超时（上限 {limit_seconds} 秒）"
            )
            logger.warning(f"执行{task_name}{status_text}")
            buffer.append_line(f"[{label}] {status_text}")
            await push_log()
            await _send_task_notice(
                task, level="warning", message=f"{label}{status_text}"
            )
            return False
        except Exception as e:
            buffer.flush_active()
            logger.opt(exception=True).warning(f"执行{task_name}时出现异常: {e}")
            buffer.append_line(f"[{label}] 执行异常: {e}")
            await push_log()
            await _send_task_notice(
                task, level="warning", message=f"{label}执行异常: {e}"
            )
            return False
        finally:
            if task is not None and session_id is not None:
                task.finish_custom_script_log(session_id)


execute_script_task = CustomScriptExecutor(
    run_process=ProcessRunner.run_process,
    open_file=process_platform.platform_process.open_protocol,
).execute
