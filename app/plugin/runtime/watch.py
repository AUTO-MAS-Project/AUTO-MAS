"""源码监视：watchdog 监听 ``plugins/*/`` 代码类变更 → 防抖 → ``sources_changed`` 载荷。

只发信号，不 reload（换码仍走正式 ``Manager.reload``）。监视层只按路径映射到
``plugins/<dir>`` 工程根；plugin_name 由 ``refresh`` 内解析。

对齐旧 HMR 忽略集；不排除 ``auto_mas_core``（新系统 core 也可本地改）。
"""

from __future__ import annotations

import asyncio
import contextlib
import os
from dataclasses import dataclass, field
from pathlib import Path

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer
from watchdog.observers.api import BaseObserver

from app.utils import get_logger

from ..signals import sources_changed
from ..types import SourceChange, SourcesChangedPayload
from .dev_selection import is_ignored_plugin_dir

logger = get_logger("插件源码监视")

_IGNORED_SUFFIXES = (".egg-info", ".dist-info", ".data")
_CODE_SUFFIXES = {".py", ".pyi"}
_METADATA_SUFFIXES = {".toml", ".json"}


@dataclass
class _Pending:
    """防抖窗口内累计的变更；到期合并为一次信号。"""

    changes: dict[Path, bool] = field(default_factory=dict)
    deadline: float = 0.0


class _Handler(FileSystemEventHandler):
    """观察者线程回调：过滤后把路径交给 watcher 入队。"""

    def __init__(self, watcher: "SourceWatcher") -> None:
        """将文件系统事件处理器绑定到对应源码观察器。"""
        super().__init__()
        self.watcher = watcher

    def on_any_event(self, event: FileSystemEvent) -> None:
        """忽略纯打开关闭事件，将文件变更及移动目标路径提交给源码观察器合并。"""
        if event.event_type in {"opened", "closed", "closed_no_write"}:
            return
        paths = [(Path(str(event.src_path)), event.is_directory)]
        dest_path = getattr(event, "dest_path", "")
        if dest_path:
            paths.append((Path(dest_path), event.is_directory))
        for path, is_directory in paths:
            self.watcher.enqueue(
                path,
                is_directory=is_directory,
                event_type=str(event.event_type),
            )


class SourceWatcher:
    """启动后监视 ``plugins/``；多次保存合并为一次 ``sources_changed``。"""

    def __init__(
        self,
        *,
        plugins_dir: Path | None = None,
        debounce: float = 0.75,
    ) -> None:
        """配置插件源码目录和防抖间隔，初始化待处理变更及观察线程、异步任务状态。"""
        self.plugins_dir = (plugins_dir or (Path.cwd() / "plugins")).resolve()
        self.debounce = debounce
        self._pending = _Pending()
        self._observer: BaseObserver | None = None
        self._task: asyncio.Task[None] | None = None
        self._event: asyncio.Event | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._running = False
        # Windows ReadDirectoryChangesW 会上报 LAST_ACCESS / ATTRIBUTES / SECURITY 等
        # 非内容变更，记录 (st_mtime_ns, st_size) 用于过滤无实质变动的 modified 事件。
        self._code_fingerprints: dict[Path, tuple[int, int]] = {}

    def start(self) -> None:
        """在可用事件循环中启动目录观察线程与防抖任务，已启动或目录不可用时不重复启动。"""
        if self._task is not None and not self._task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if not self.plugins_dir.is_dir():
            logger.warning(f"源码监视跳过：plugins 目录不存在 {self.plugins_dir}")
            return
        self._running = True
        self._loop = loop
        self._event = asyncio.Event()
        self._code_fingerprints = self._snapshot_code_files()
        observer = Observer()
        observer.schedule(_Handler(self), str(self.plugins_dir), recursive=True)
        observer.start()
        self._observer = observer
        self._task = loop.create_task(self._run())
        logger.info(f"源码监视已启动: {self.plugins_dir}")

    async def stop(self) -> None:
        """停止文件观察与异步合并任务，清空事件循环引用和待处理变更。"""
        self._running = False
        observer = self._observer
        self._observer = None
        if observer is not None:
            await asyncio.to_thread(self._stop_observer, observer)

        task = self._task
        self._task = None
        event = self._event
        if event is not None:
            event.set()
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        self._loop = None
        self._event = None
        self._code_fingerprints.clear()
        logger.info("源码监视已停止")

    @staticmethod
    def _stop_observer(observer: BaseObserver) -> None:
        """请求文件观察线程停止，并在限定时间内等待线程退出。"""
        observer.stop()
        observer.join(timeout=5.0)

    def enqueue(
        self,
        path: Path,
        *,
        is_directory: bool = False,
        event_type: str | None = None,
    ) -> None:
        """观察者线程入口：映射工程根后经 ``call_soon_threadsafe`` 回环入队。"""
        if not self._running:
            return
        local_dir = self._local_dir(path, is_directory=is_directory)
        if local_dir is None:
            return
        resolved = path.resolve()
        is_code = not is_directory and resolved.suffix.lower() in _CODE_SUFFIXES
        if is_code and not self._record_code_change(resolved, event_type=event_type):
            logger.debug(
                f"忽略无内容变更的源码事件 ({event_type or 'unknown'}): {resolved}"
            )
            return
        if event_type is not None:
            logger.debug(
                f"记录插件变更 ({event_type}, code={is_code}): {resolved} -> {local_dir}"
            )
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        loop.call_soon_threadsafe(self._add_pending, local_dir, is_code)

    def _snapshot_code_files(self) -> dict[Path, tuple[int, int]]:
        """启动时扫描未忽略目录下的 ``.py`` / ``.pyi`` 文件指纹。"""
        fingerprints: dict[Path, tuple[int, int]] = {}
        for root, dirnames, filenames in os.walk(self.plugins_dir):
            dirnames[:] = [
                name
                for name in dirnames
                if not is_ignored_plugin_dir(name)
                and not name.lower().endswith(_IGNORED_SUFFIXES)
            ]
            root_path = Path(root)
            if root_path == self.plugins_dir:
                continue
            for filename in filenames:
                file_path = root_path / filename
                if file_path.suffix.lower() not in _CODE_SUFFIXES:
                    continue
                fingerprint = self._stat_fingerprint(file_path)
                if fingerprint is not None:
                    fingerprints[file_path.resolve()] = fingerprint
        return fingerprints

    @staticmethod
    def _stat_fingerprint(path: Path) -> tuple[int, int] | None:
        try:
            st = path.stat()
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    def _record_code_change(self, resolved: Path, *, event_type: str | None) -> bool:
        """更新文件指纹；仅在真实变更时返回 True。"""
        previous = self._code_fingerprints.get(resolved)
        current = self._stat_fingerprint(resolved)
        if event_type == "modified":
            if current is None:
                if previous is None:
                    return False
                self._code_fingerprints.pop(resolved, None)
                return True
            if previous is not None and current == previous:
                return False
            self._code_fingerprints[resolved] = current
            return True
        if current is None:
            self._code_fingerprints.pop(resolved, None)
        else:
            self._code_fingerprints[resolved] = current
        return True

    def _local_dir(self, path: Path, *, is_directory: bool = False) -> Path | None:
        """映射到工程根 ``plugins/<dir>``；忽略目录/后缀；顶层文件无归属 → None。"""
        resolved = path.resolve()
        try:
            rel = resolved.relative_to(self.plugins_dir)
        except ValueError:
            return None
        parts = rel.parts
        if not parts:
            return None
        ignored_parts = parts if is_directory else parts[:-1]
        for part in ignored_parts:
            low = part.lower()
            if is_ignored_plugin_dir(part) or low.endswith(_IGNORED_SUFFIXES):
                return None
        if is_directory:
            return self._resolve_project_dir(parts)
        if len(parts) < 2:
            return None
        if resolved.suffix.lower() not in _CODE_SUFFIXES | _METADATA_SUFFIXES:
            return None
        return self._resolve_project_dir(parts)

    def _resolve_project_dir(self, parts: tuple[str, ...]) -> Path:
        """单包映射到 ``plugins/<dir>``，monorepo 子包映射到 ``plugins/<repo>/packages/<pkg>``。"""
        if len(parts) >= 3 and parts[1] == "packages":
            member = self.plugins_dir.joinpath(*parts[:3])
            if (member / "pyproject.toml").is_file():
                return member
        return self.plugins_dir / parts[0]

    def _add_pending(self, local_dir: Path, code_touched: bool) -> None:
        """合并同一插件目录的变更及源码修改标记，刷新防抖截止时间并唤醒处理任务。"""
        if not self._running:
            return
        pending = self._pending
        pending.changes[local_dir] = (
            pending.changes.get(local_dir, False) or code_touched
        )
        pending.deadline = asyncio.get_running_loop().time() + self.debounce
        if self._event is not None:
            self._event.set()

    async def _run(self) -> None:
        """等待并防抖合并文件变更，到期后发布源码变化事件，取消时退出观察循环。"""
        while self._running:
            try:
                if not self._pending.changes:
                    await self._wait()
                    continue
                remaining = self._pending.deadline - asyncio.get_running_loop().time()
                if remaining > 0:
                    await self._wait(timeout=remaining)
                    continue
                await self._flush()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(f"源码监视循环异常: {type(exc).__name__}: {exc}")

    async def _wait(self, timeout: float | None = None) -> None:
        """等待新文件事件或防抖超时，结束后清除已消费的唤醒标记。"""
        event = self._event
        if event is None:
            await asyncio.sleep(timeout if timeout is not None else self.debounce)
            return
        try:
            if timeout is None:
                await event.wait()
            else:
                await asyncio.wait_for(event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass
        finally:
            event.clear()

    async def _flush(self) -> None:
        """取走当前累计的目录变更，发布统一源码变化信号并开始下一批累计。"""
        pending = self._pending
        self._pending = _Pending()
        logger.debug(
            "发布源码变更信号: "
            + ", ".join(
                f"{local_dir} (code_touched={code_touched})"
                for local_dir, code_touched in sorted(pending.changes.items())
            )
        )
        sources_changed.send(
            self,
            payload=SourcesChangedPayload(
                changes=tuple(
                    SourceChange(
                        local_dir=str(local_dir),
                        code_touched=code_touched,
                    )
                    for local_dir, code_touched in sorted(pending.changes.items())
                ),
            ),
        )
