import asyncio
import locale
import subprocess
import sys
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import psutil

from app.utils import get_logger

from .platform import breakaway_rejected
from .scope import current_process_scope, current_update_scope, detached_process_context
from .session import desktop_process_target, restricted_session

logger = get_logger("进程管理")
_PROCESS_CLEANUP_SECONDS = 8


async def kill_windows_process_tree_by_image(image: str) -> subprocess.CompletedProcess:
    """按完整镜像名强制结束 Windows 进程树。"""
    session_id = restricted_session()
    filters = ("/FI", f"SESSION eq {session_id}") if session_id is not None else ()
    return await ProcessRunner.run_process(
        "taskkill", "/IM", image, "/F", "/T", *filters, cleanup=True
    )


class ProcessCleanupUnconfirmed(RuntimeError):
    """进程未确认停止，调用方须保留可能仍被写入的文件。"""


def is_process_cleanup_unconfirmed(error: BaseException) -> bool:
    while isinstance(error, (asyncio.CancelledError, TimeoutError)):
        if error.__cause__ is None:
            return False
        error = error.__cause__
    return isinstance(error, ProcessCleanupUnconfirmed)


def popen_scoped(*args: Any, **kwargs: Any) -> subprocess.Popen:
    """工作线程的辅助命令也登记到调用任务；任务外调用保持原有行为。"""
    scope = current_process_scope.get()
    return (scope.popen if scope is not None else subprocess.Popen)(*args, **kwargs)


def run_process_sync(
    command: Sequence[str | Path],
    *,
    timeout: float,
    capture_output: bool = False,
    **kwargs: Any,
) -> subprocess.CompletedProcess:
    """运行同步辅助命令；输出、退出码和超时语义与现有调用保持一致。"""
    scope = current_process_scope.get()
    if scope is None:
        return subprocess.run(
            command, timeout=timeout, capture_output=capture_output, **kwargs
        )
    if capture_output:
        if "stdout" in kwargs or "stderr" in kwargs:
            raise ValueError("capture_output 不能与 stdout/stderr 同时使用")
        kwargs.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    process = popen_scoped(command, **kwargs)
    # 不使用 Popen.__exit__ 的无界等待；停止超时由任务 Job 回收整棵树。
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except BaseException:
        with suppress(ProcessLookupError):
            process.kill()
        try:
            process.communicate(timeout=1)
        except (OSError, subprocess.SubprocessError) as error:
            scope.cleanup_failed = True
            logger.error(f"同步命令清理未确认（pid {process.pid}），保留资源占用")
            raise ProcessCleanupUnconfirmed("同步命令进程未确认停止") from error
        raise
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def close_process_pipes(process: asyncio.subprocess.Process) -> None:
    """直接关闭本命令全部本地管道，不再等待输出 EOF。"""
    for fd in (0, 1, 2):
        pipe = process._transport.get_pipe_transport(fd)
        if pipe is not None:
            pipe.close()


async def wait_for_process_cleanup[T](task: asyncio.Task[T], *, timeout: float) -> T:
    """固定收尾预算；重复取消不延长期限，也不丢掉资源持有者。"""
    expires = asyncio.get_running_loop().time() + timeout
    cancellation: asyncio.CancelledError | None = None
    while not task.done():
        remaining = expires - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise TimeoutError
        try:
            done, _ = await asyncio.wait({task}, timeout=remaining)
            if not done:
                raise TimeoutError
        except asyncio.CancelledError as error:
            cancellation = error
            scope = current_process_scope.get()
            if scope is not None and scope.closed:
                raise TimeoutError from error
    result = task.result()
    if cancellation is not None:
        raise cancellation
    return result


def observe_process_exit(
    process: asyncio.subprocess.Process, *, after_task_cleanup: bool = False
) -> asyncio.Task[int]:
    """锁的退出观察者只记账；任务强制停止时须先等统一清理结束。"""
    scope = current_process_scope.get()

    async def observe() -> int:
        started = asyncio.get_running_loop().time()
        native = process._transport.get_extra_info("subprocess")
        while (code := process.returncode) is None:
            if (
                sys.platform == "win32"
                and asyncio.get_running_loop().time() - started >= 1
            ):
                # 原生 Popen 持有本次进程的系统句柄；poll 不依赖管道 EOF，
                # 也不会把后来复用同一 PID 的无关进程认成本次进程。
                code = native.poll()
                if code is not None:
                    logger.warning(
                        f"进程退出通知未更新（pid {process.pid}），原生句柄已确认退出: {code}"
                    )
                    break
            await asyncio.sleep(0.01)
        if after_task_cleanup and scope is not None and scope.requested:
            await scope.finished.wait()
            if scope.cleanup_failed:
                raise ProcessCleanupUnconfirmed("任务强制清理失败，安装目录仍保持占用")
        return code

    return asyncio.create_task(observe(), context=detached_process_context())


def _terminate_process_tree(pid: int, *, grace_period: float = 3) -> None:
    """同步终止进程及其当前子进程，用于取消异步命令时的兜底清理。"""

    from .session import process_in_scope

    if not process_in_scope(pid):
        return
    try:
        root = psutil.Process(pid)
        processes = [
            item
            for item in [*root.children(recursive=True), root]
            if process_in_scope(item.pid)
        ]
    except psutil.NoSuchProcess:
        return

    for process in reversed(processes):
        with suppress(psutil.NoSuchProcess, psutil.AccessDenied):
            process.terminate()

    _, alive = psutil.wait_procs(processes, timeout=grace_period)
    for process in alive:
        with suppress(psutil.NoSuchProcess, psutil.AccessDenied):
            process.kill()
    if alive:
        _, alive = psutil.wait_procs(alive, timeout=max(1, grace_period))
        if alive:
            raise ProcessCleanupUnconfirmed("无法确认子进程树已停止，不能释放更新目录")


async def stop_process(
    process: asyncio.subprocess.Process,
    *,
    kill_tree: bool = False,
    deadline: float | None = None,
    close_pipes: bool = True,
) -> None:
    """停止进程。仍需排空输出的调用方负责在读取结束后关闭管道。"""
    scope = current_process_scope.get()

    async def stop_and_wait() -> None:
        if kill_tree and process.pid is not None:
            handled = scope is not None and await asyncio.to_thread(
                scope.kill_process_tree, process.pid
            )
            if not handled:
                await asyncio.to_thread(
                    _terminate_process_tree,
                    process.pid,
                    grace_period=0 if deadline is not None else 3,
                )
        else:
            with suppress(ProcessLookupError):
                process.kill()

        # 退出确认边界：安装进程树已回收，主进程也必须已经退出。
        # 这里不使用 process.wait()，它可能被尚未关闭的输出管道拖住。
        try:
            async with asyncio.timeout(1):
                while process.returncode is None:
                    await asyncio.sleep(0.01)
        except TimeoutError as error:
            raise ProcessCleanupUnconfirmed(
                "无法确认进程已停止，不能释放更新目录"
            ) from error

        # 默认不等待 EOF，直接关闭命令的全部管道。日志监控仍需读取尾部。
        if close_pipes:
            close_process_pipes(process)

    # 停进程树在线程里执行；重复停止不能只取消等待，让 pip 等写入者继续运行。
    cleanup = asyncio.create_task(stop_and_wait(), context=detached_process_context())
    try:
        await wait_for_process_cleanup(cleanup, timeout=_PROCESS_CLEANUP_SECONDS)
    except (TimeoutError, ProcessCleanupUnconfirmed, psutil.Error, OSError) as error:
        cleanup.add_done_callback(_consume_result)
        close_process_pipes(process)
        if isinstance(error, TimeoutError):
            failure = ProcessCleanupUnconfirmed(
                "进程回收超时，已保留安装现场并转入任务统一清理"
            )
        elif isinstance(error, ProcessCleanupUnconfirmed):
            failure = error
        else:
            failure = ProcessCleanupUnconfirmed("进程未确认退出，安装现场仍保持占用")
        if (current := asyncio.current_task()) is not None and current.cancelling():
            raise asyncio.CancelledError from failure
        if failure is error:
            raise
        raise failure from error


def _consume_result(task: asyncio.Future) -> None:
    if not task.cancelled():
        task.exception()


@dataclass
class ProcessResult:
    stdout: str
    stderr: str
    returncode: int

    def failure_detail(self) -> str:
        """命令失败时的可读文案：returncode / stdout / stderr 一个都不能少。

        模拟器命令崩溃时这三者常常一起为空（雷电的 dnconsole.exe 返回 3221225480
        就是这种形态），只回 stdout 的话界面上只剩「命令执行失败: 」加一个空串，
        用户分不清是路径配置错、实例不存在，还是模拟器自身挂了。
        """

        return (
            f"returncode={self.returncode}, "
            f"stdout={self.stdout!r}, stderr={self.stderr!r}"
        )


# 在导入时求值一次: locale.getpreferredencoding() 每次调用都会做一轮
# 进程级 setlocale 往返, 而本函数位于日志逐行解码与 ADB 轮询热路径。
# 系统编码仍用于通用配置文件；已知脚本的中文输出应由调用方指定编码顺序。
ENCODINGS = tuple(
    e
    for e in dict.fromkeys(
        ["utf-8", "utf-8-sig", locale.getpreferredencoding(), "gbk", "gb18030"]
    )
    if e
)


def decode_bytes(
    data: bytes | None, *, encodings: tuple[str, ...] | None = None
) -> str:
    if not data:
        return ""
    for encoding in ENCODINGS if encodings is None else encodings:
        try:
            return data.decode(encoding, errors="strict")
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("latin1", errors="replace")


async def create_subprocess(
    program: Path | str,
    *args: str,
    breakaway: bool = False,
    cleanup: bool = False,
    owned: bool = True,
    **kwargs,
) -> asyncio.subprocess.Process:
    """按平台标志启动子进程；``breakaway=True`` 时额外脱离监督器的 Job Object。

    后端被 AUTO-MAS-Runtime 用 Job Object 监督时，子进程默认留在 Job 里，随
    后端一起被回收；只有游戏/模拟器这类不该随后端退出的进程才由调用点显式
    传 ``breakaway=True``（详见 WindowsProcessPlatform 的说明）。
    ``owned=False`` 不登记任务清理，供调用方按用户选项单独关闭游戏。

    父进程若恰好处在一个不允许 breakaway 的 Job 里，带
    CREATE_BREAKAWAY_FROM_JOB 的 CreateProcess 会以 ERROR_ACCESS_DENIED
    （WinError 5，映射为 PermissionError）失败——去掉该位重试一次，此时子进程
    会留在当前 Job 里。其他 OSError 原样抛出。
    """

    from app.utils import process_platform

    platform_process = process_platform.platform_process

    # 仅由明确的收尾命令使用；不加入已关闭的业务任务 Job。
    scope = None if cleanup else current_process_scope.get()
    if scope is not None:
        scope.ensure_can_start()

    base_flags = platform_process.creation_flags | kwargs.pop("creationflags", 0)
    if scope is not None and owned:
        base_flags |= scope.creation_flags
    breakaway_flags = platform_process.breakaway_flags if breakaway else 0
    creation_flags = base_flags | breakaway_flags
    try:
        process = await asyncio.create_subprocess_exec(
            program,
            *args,
            creationflags=creation_flags,
            **kwargs,
        )
    except OSError as exc:
        retry_flags = breakaway_rejected(
            exc, flags=creation_flags, breakaway_flags=platform_process.breakaway_flags
        )
        if retry_flags is None:
            raise

        get_logger("进程管理").warning(
            f"带 CREATE_BREAKAWAY_FROM_JOB 启动子进程被拒绝(WinError 5)，"
            f"父进程所在 Job 不允许脱离，去掉该标志重试: {program}"
        )
        # 后续按实际生效的标志登记归属：重试后子进程留在当前 Job 里。
        creation_flags = retry_flags
        process = await asyncio.create_subprocess_exec(
            program,
            *args,
            creationflags=creation_flags,
            **kwargs,
        )
    if scope is not None:
        if scope.closed:
            try:
                await stop_process(process, kill_tree=True, deadline=time.monotonic())
            except Exception as error:
                raise asyncio.CancelledError from error
            raise asyncio.CancelledError
        if not owned:
            return process
        try:
            scope.track_started(
                process,
                suspended=bool(scope.creation_flags),
                writer=current_update_scope.get() is scope,
                breakaway=bool(creation_flags & platform_process.breakaway_flags),
            )
        except BaseException:
            with suppress(ProcessLookupError):
                process.kill()
            raise
    return process


ProcessOutputCallback = Callable[[Literal["stdout", "stderr"], str], None]
_STREAM_READ_CHUNK_BYTES = 4096
_STREAM_UNBROKEN_FLUSH_BYTES = 8192
_STREAM_EOF_GRACE_SECONDS = 0.5
_DEFAULT_STREAM_TAIL_CHARS = 65_536


class _TailTextBuffer:
    """丢头留尾的定长文本缓冲，保证流式模式下返回值内存有界。"""

    def __init__(self, max_chars: int) -> None:
        self._max_chars = max(0, max_chars)
        self._chunks: deque[str] = deque()
        self._length = 0

    def append(self, text: str) -> None:
        if not text or self._max_chars <= 0:
            return
        if len(text) >= self._max_chars:
            self._chunks.clear()
            self._chunks.append(text[-self._max_chars :])
            self._length = self._max_chars
            return
        self._chunks.append(text)
        self._length += len(text)
        while self._length > self._max_chars and self._chunks:
            overflow = self._length - self._max_chars
            head = self._chunks[0]
            if len(head) <= overflow:
                self._chunks.popleft()
                self._length -= len(head)
            else:
                self._chunks[0] = head[overflow:]
                self._length -= overflow

    def build(self) -> str:
        return "".join(self._chunks)


def _split_complete_bytes(pending: bytearray) -> bytes:
    """优先按最后一个 \\n / \\r 边界切分，避免把多字节字符从中间截断。"""
    last_nl = pending.rfind(b"\n")
    last_cr = pending.rfind(b"\r")
    boundary = max(last_nl, last_cr)
    if boundary >= 0:
        end = boundary + 1
        data = bytes(pending[:end])
        del pending[:end]
        return data
    if len(pending) < _STREAM_UNBROKEN_FLUSH_BYTES:
        return b""
    # 长时间无换行时回退最多 4 字节寻找可完整解码的前缀，避免无限累积。
    raw = bytes(pending)
    for trim in range(min(4, len(raw))):
        candidate = raw if trim == 0 else raw[:-trim]
        for encoding in ENCODINGS:
            try:
                candidate.decode(encoding, errors="strict")
                del pending[: len(candidate)]
                return candidate
            except (UnicodeDecodeError, LookupError):
                continue
    data = bytes(pending)
    pending.clear()
    return data


class _StreamCollector:
    """流式采集子进程 stdout/stderr；执行期并发读取，根进程退出后独立限时排空。"""

    def __init__(
        self,
        process: asyncio.subprocess.Process,
        *,
        on_output: ProcessOutputCallback,
        tail_chars: int,
    ) -> None:
        self._process = process
        self._on_output = on_output
        self._stdout_tail = _TailTextBuffer(tail_chars)
        self._stderr_tail = _TailTextBuffer(tail_chars)
        self._readers = [
            asyncio.create_task(
                self._pump(process.stdout, "stdout", self._stdout_tail)
            ),
            asyncio.create_task(
                self._pump(process.stderr, "stderr", self._stderr_tail)
            ),
        ]

    async def _pump(
        self,
        stream: asyncio.StreamReader | None,
        name: Literal["stdout", "stderr"],
        tail: _TailTextBuffer,
    ) -> None:
        if stream is None:
            return
        pending = bytearray()

        def emit_text(text: str) -> None:
            tail.append(text)
            try:
                self._on_output(name, text)
            except Exception:
                # 观察回调失败不得停止排空管道，避免子进程写满管道阻塞至超时。
                logger.opt(exception=True).warning(
                    f"子进程流式输出回调异常({name})，继续排空管道"
                )

        try:
            while True:
                chunk = await stream.read(_STREAM_READ_CHUNK_BYTES)
                if not chunk:
                    break
                pending.extend(chunk)
                ready = _split_complete_bytes(pending)
                if ready:
                    emit_text(decode_bytes(ready))
        finally:
            if pending:
                emit_text(decode_bytes(bytes(pending)))

    async def cancel(self) -> None:
        """取消并回收全部读取协程，同时保留外层调用方自身的 CancelledError。"""
        for reader in self._readers:
            reader.cancel()
        try:
            await asyncio.gather(*self._readers, return_exceptions=True)
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if current is not None and current.cancelling() > 0:
                raise

    async def drain(self, *, timeout: float) -> tuple[str, str]:
        """根进程已确认退出后的独立限时排空，不计入脚本执行超时。"""
        try:
            done, pending = await asyncio.wait(self._readers, timeout=timeout)
            if pending:
                close_process_pipes(self._process)
                for reader in pending:
                    reader.cancel()
                # gather(return_exceptions=True) 只吸收子任务自身取消，
                # 外层调用方的 CancelledError 仍会正常向上传播。
                await asyncio.gather(*pending, return_exceptions=True)
            for reader in done:
                reader.result()
        except BaseException:
            await self.cancel()
            raise
        return self._stdout_tail.build(), self._stderr_tail.build()


class ProcessRunner:
    @staticmethod
    async def run_process(
        program: Path | str,
        *args: str,
        cwd: Path | None = None,
        timeout: float = 60,
        if_merge_std: bool = False,
        breakaway: bool = False,
        kill_tree_on_cancel: bool = False,
        env: Mapping[str, str] | None = None,
        deadline: float | None = None,
        cleanup: bool = False,
        retain_desktop_descendants: bool = False,
        on_output: ProcessOutputCallback | None = None,
        stream_tail_chars: int = _DEFAULT_STREAM_TAIL_CHARS,
    ) -> ProcessResult:
        """运行子进程并等待其结束，返回解码后的输出。

        breakaway 只给模拟器控制台这类会拉起不该随后端退出的进程的调用点，
        其余（taskkill/schtasks/adb 等工具）保持默认 False，留在监督器的 Job 里。
        deadline 可选，使用 time.monotonic() 的绝对时间，覆盖创建和执行；超时或
        取消后立即清理，最多再等 1 秒释放管道。要求回收进程树时，先等创建落定
        取得句柄；创建及回收各自最多等 8 秒，句柄晚到仍继续回收。
        未确认退出时保留原因，取消仍以 CancelledError 传播。
        各命令取消后的输出统一直接关闭，不再等待 EOF。
        cleanup 只用于明确的进程清理命令（如 taskkill），允许任务作用域关闭后执行。
        """

        command = [str(program), *args]
        started_at = time.monotonic()
        logger.debug(f"启动子进程: {command}")
        if deadline is not None and deadline <= started_at:
            raise TimeoutError
        loop = asyncio.get_running_loop()
        expires_at = (
            None
            if deadline is None
            else loop.time() + max(0, deadline - time.monotonic())
        )
        desktop = desktop_process_target.get()
        # 分身断线后仍需从主会话执行带会话范围的进程清理。
        if desktop is not None and not cleanup:
            from app.utils.windows.desktop_session.process_runner import (
                launch_desktop_process,
            )

            scope = current_process_scope.get()
            if scope is not None:
                scope.ensure_can_start()
            async with asyncio.timeout_at(expires_at):
                remote = await launch_desktop_process(
                    desktop,
                    argv=command,
                    cwd=cwd
                    or (Path(program).parent if Path(program).is_file() else None),
                    capture=True,
                    merge=if_merge_std,
                    env=env,
                    retain=retain_desktop_descendants and scope is not None,
                )
                try:
                    async with asyncio.timeout(timeout):
                        code, stdout, stderr = await remote.wait_result()
                    if code == 0 and retain_desktop_descendants and scope is not None:
                        scope.retain_desktop_process(remote.stop)
                    else:
                        await remote.stop()
                except BaseException:
                    await remote.stop()
                    raise
            decoded_stdout = decode_bytes(stdout)
            decoded_stderr = decode_bytes(stderr)
            if on_output is not None:
                if decoded_stdout:
                    on_output("stdout", decoded_stdout)
                if decoded_stderr:
                    on_output("stderr", decoded_stderr)
            return ProcessResult(decoded_stdout, decoded_stderr, code)

        process = None
        stdout: bytes | None = None
        stderr: bytes | None = None
        decoded_stdout: str | None = None
        decoded_stderr: str | None = None
        stream_returncode: int | None = None
        stream_collector: _StreamCollector | None = None
        try:
            async with asyncio.timeout_at(expires_at):
                creation = create_subprocess(
                    program,
                    *args,
                    breakaway=breakaway,
                    cleanup=cleanup,
                    cwd=cwd
                    or (Path(program).parent if Path(program).is_file() else None),
                    env=env,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=(
                        asyncio.subprocess.STDOUT
                        if if_merge_std
                        else asyncio.subprocess.PIPE
                    ),
                )
                if kill_tree_on_cancel:
                    # OS 已启动进程时，异步管道仍可能没有连好。直接取消
                    # create_subprocess 只会由 asyncio 杀根进程，失去构建子进程
                    # 的父子关系。等待句柄交还，再交由统一进程树清理回收。
                    pending = asyncio.create_task(creation)
                    scope = current_process_scope.get()
                    if scope is not None:
                        # OS 创建不可被强行打断；晚到句柄仍须交回已关闭的 scope 杀掉。
                        scope.pending_creations.add(pending)
                        pending.add_done_callback(scope.pending_creations.discard)
                    try:
                        process = await asyncio.shield(pending)
                    except asyncio.CancelledError as cancelled:
                        try:
                            if scope is not None and scope.closed:
                                raise TimeoutError
                            with suppress(asyncio.CancelledError):
                                await wait_for_process_cleanup(
                                    pending, timeout=_PROCESS_CLEANUP_SECONDS
                                )
                            process = pending.result()
                        except TimeoutError:

                            def reap_created(task: asyncio.Task) -> None:
                                if task.cancelled():
                                    return
                                try:
                                    created = task.result()
                                except (asyncio.CancelledError, Exception):
                                    return
                                closing = asyncio.create_task(
                                    stop_process(
                                        created, kill_tree=True, deadline=deadline
                                    ),
                                    context=detached_process_context(),
                                )
                                closing.add_done_callback(_consume_result)

                            pending.add_done_callback(reap_created)
                            raise cancelled from ProcessCleanupUnconfirmed(
                                "进程创建超时，停止等待；句柄返回后继续强制回收"
                            )
                        except Exception as error:
                            raise cancelled from error
                        raise
                else:
                    process = await creation
                if on_output is not None:
                    # 执行时限（timeout 与 deadline）只约束进程创建与根进程退出；
                    # 确认退出码后再离开计时作用域独立排空管道，避免误判超时。
                    stream_collector = _StreamCollector(
                        process,
                        on_output=on_output,
                        tail_chars=stream_tail_chars,
                    )
                    exit_observer = observe_process_exit(process)
                    try:
                        async with asyncio.timeout(timeout):
                            stream_returncode = await exit_observer
                    except BaseException:
                        exit_observer.cancel()
                        await stream_collector.cancel()
                        with suppress(asyncio.CancelledError):
                            await exit_observer
                        raise
                else:
                    stdout, stderr = await asyncio.wait_for(
                        process.communicate(), timeout=timeout
                    )
            if stream_collector is not None:
                decoded_stdout, decoded_stderr = await stream_collector.drain(
                    timeout=_STREAM_EOF_GRACE_SECONDS
                )
        except asyncio.CancelledError:
            # 取消运行脚本的任务时，communicate() 不会替调用方回收子进程；
            # 先结束进程并等待句柄释放，避免停止队列后留下孤儿脚本进程。
            if process is not None:
                await stop_process(
                    process, kill_tree=kill_tree_on_cancel, deadline=deadline
                )
            raise
        except asyncio.TimeoutError as timeout_error:
            if process is not None:
                try:
                    await stop_process(
                        process, kill_tree=kill_tree_on_cancel, deadline=deadline
                    )
                except ProcessCleanupUnconfirmed as cleanup_error:
                    logger.warning(
                        f"子进程命令超时且清理未确认: {command} - 用时: "
                        f"{time.monotonic() - started_at:.3f}秒 - 超时时间: {timeout}秒"
                    )
                    raise TimeoutError(str(cleanup_error)) from cleanup_error
            logger.warning(
                f"子进程命令超时: {command} - 用时: "
                f"{time.monotonic() - started_at:.3f}秒 - 超时时间: {timeout}秒"
            )
            raise timeout_error

        logger.info(
            f"子进程已退出: {command} - 用时: {time.monotonic() - started_at:.3f}秒"
        )
        scope = current_process_scope.get()
        if scope is not None and not cleanup:
            scope.forget(process)

        return ProcessResult(
            stdout=(
                decoded_stdout
                if decoded_stdout is not None
                else decode_bytes(stdout)
            ),
            stderr=(
                decoded_stderr
                if decoded_stderr is not None
                else decode_bytes(stderr)
            ),
            returncode=(
                stream_returncode
                if stream_returncode is not None
                else process.returncode
                if process.returncode is not None
                else await process.wait()
            ),
        )


__all__ = [
    "ProcessCleanupUnconfirmed",
    "ProcessOutputCallback",
    "ProcessResult",
    "ProcessRunner",
    "close_process_pipes",
    "create_subprocess",
    "decode_bytes",
    "is_process_cleanup_unconfirmed",
    "observe_process_exit",
    "stop_process",
    "popen_scoped",
    "run_process_sync",
    "wait_for_process_cleanup",
]
