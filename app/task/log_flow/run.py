"""L4 日志监控与运行树写入的生命周期。"""

import asyncio
from contextlib import AsyncExitStack

from app.models.task import TaskUserItem
from app.task.lifecycle import TaskBase
from app.utils import get_logger
from app.utils.common.log.flow_monitor import LogFlowMonitor
from app.utils.common.log_flow.analysis import LogAnalysis, analyze_logs
from app.utils.common.log_flow.contracts import (
    FileInput,
    WorkerFactorySpec,
    WorkerPluginPackage,
)
from app.utils.common.log_flow.declaration import (
    GeneralFlowDeclaration,
    SimpleFlowDeclaration,
)
from app.utils.common.log_flow.observation import NodeObservation, SessionSummary
from app.utils.common.log_flow.push import GuardedReporter, PushReporter

_PUBLISH_SECONDS = 0.05
logger = get_logger("LogFlow")


class _ConflictingPluginRoots(ValueError):
    """单个分析进程不能同时绑定不同源码入口。"""


def _resolve_plugin_package(
    declaration: SimpleFlowDeclaration | GeneralFlowDeclaration,
    source: WorkerFactorySpec | None,
    sink: WorkerFactorySpec | None,
    *,
    prepare_report: bool,
) -> WorkerPluginPackage | None:
    references = [spec.factory for spec in (source, sink) if spec is not None]
    if isinstance(declaration, SimpleFlowDeclaration):
        references.extend(declaration.functions)
        if declaration.preprocess is not None:
            references.append(declaration.preprocess)
        if declaration.processor is not None:
            references.append(declaration.processor.factory)
        if prepare_report and (postprocess := declaration.postprocess) is not None:
            references.append(
                postprocess.factory
                if isinstance(postprocess, WorkerFactorySpec)
                else postprocess
            )
    if not references:
        return None

    from app.core.config import Config
    from app.plugin.uv.ops import site_dir

    names = {reference.module.split(".", 1)[0] for reference in references}
    matches = [
        (record.info.import_name, record._project_dir.resolve())
        for record in Config.plugin_registry.values()
        if record.info.import_name in names
        and record._plugin_cls is not None
        and record._project_dir is not None
    ]
    if not matches:
        return None
    dependency_root = site_dir(activate=False).resolve()
    local = [(name, root) for name, root in matches if root != dependency_root]
    if len({root for _, root in local}) > 1:
        raise _ConflictingPluginRoots(
            "LogFlow 引用了多个本地插件源码目录，已跳过本轮分析："
            + "、".join(sorted(name for name, _ in local))
        )
    # 已安装插件共享同一目录；若引用本地插件，优先为它绑定源码入口。
    name, import_root = min(matches, key=lambda match: match[1] == dependency_root)
    return WorkerPluginPackage(
        name=name,
        import_root=str(import_root),
        dependency_root=str(dependency_root),
        sdk_root=str(Config.source_path / "plugins" / "auto_mas_core" / "src"),
    )


class LogFlow(TaskBase):
    """接管附着了本轮日志来源的监视器，并按批更新对应账号的运行节点。"""

    def __init__(
        self,
        monitor: LogFlowMonitor,
        user_info: TaskUserItem,
        declaration: SimpleFlowDeclaration | GeneralFlowDeclaration,
        *,
        file: FileInput | None = None,
        accept_push: bool = False,
        source: WorkerFactorySpec | None = None,
        sink: WorkerFactorySpec | None = None,
        plugin_package: WorkerPluginPackage | None = None,
        close_timeout: float = 2.0,
        prepare_report: bool = True,
    ) -> None:
        super().__init__()
        self._monitor = monitor
        self._user_info = user_info
        self._analysis: LogAnalysis | None = None
        if plugin_package is None:
            try:
                plugin_package = _resolve_plugin_package(
                    declaration, source, sink, prepare_report=prepare_report
                )
            except _ConflictingPluginRoots as exc:
                logger.warning(str(exc))
                observation = NodeObservation()
                observation.finish("worker_error", str(exc))
                self._analysis = LogAnalysis(
                    observation,
                    GuardedReporter(None, lambda: False) if accept_push else None,
                )
        self._analysis_context = (
            None
            if self._analysis is not None
            else analyze_logs(
                declaration,
                monitor=monitor,
                file=file,
                accept_push=accept_push,
                source=source,
                sink=sink,
                plugin_package=plugin_package,
                close_timeout=close_timeout,
                prepare_report=prepare_report,
            )
        )
        self._cleanup = AsyncExitStack()
        self._publishing: asyncio.Task[None] | None = None
        self._finished = asyncio.Event()
        self._started = False

    @property
    def result(self) -> SessionSummary | None:
        return self._analysis.result if self._analysis is not None else None

    @property
    def reporter(self) -> PushReporter | None:
        return self._analysis.reporter if self._analysis is not None else None

    async def run(self) -> None:
        """在 L4 的调用上下文中运行一次，并将执行错误交还调用方。"""
        if self._started:
            raise RuntimeError("同一日志运行只能执行一次")
        self._started = True
        await super().run()
        if self.error is not None:
            raise self.error

    async def main_task(self) -> None:
        await self._user_info.publish_log_analysis(nodes=(), close_reason=None)
        self._cleanup.push_async_callback(self._publish_final)
        if self._analysis is None:
            assert self._analysis_context is not None
            self._analysis = await self._cleanup.enter_async_context(
                self._analysis_context
            )
        self._cleanup.callback(self._finished.set)
        self._cleanup.push_async_callback(self._monitor.stop)
        # 退出栈先停生产进程，再从管道读到 EOF，最后结束分析。
        self._cleanup.push_async_callback(self._monitor.stop_owned_source)
        # 只在此子协程暂存并提交分析字段。业务配置与日志生产仍由 L4 调用协程管理。
        self._publishing = asyncio.create_task(self._publish_nodes(self._analysis))
        await self._monitor.run_source()

    async def _publish_nodes(self, analysis: LogAnalysis) -> None:
        last_sequence = 0
        observation = analysis.observation
        while not self._finished.is_set():
            try:
                await asyncio.wait_for(self._finished.wait(), timeout=_PUBLISH_SECONDS)
                break
            except TimeoutError:
                sequence = len(observation)
                if sequence != last_sequence:
                    await self._user_info.apply_log_analysis_changes(
                        observation.changes_since(last_sequence)
                    )
                    last_sequence = sequence

    async def _publish_final(self) -> None:
        try:
            if self._publishing is not None:
                await self._publishing
        finally:
            if (result := self.result) is not None:
                await self._user_info.record_log_analysis(result)
            else:
                await self._user_info.publish_log_analysis(
                    nodes=(), close_reason="worker_error"
                )

    async def final_task(self) -> None:
        await self._cleanup.aclose()
