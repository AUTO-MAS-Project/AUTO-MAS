"""独立 LogFlow 工具通过真实 Windows/Linux 子进程采集日志。"""

import asyncio

import pytest

from app.utils.common.log_flow.analysis import analyze_logs
from app.utils.common.log_flow.contracts import LineRule
from app.utils.common.log_flow.declaration import SimpleFlowDeclaration
from app.utils.common.log_flow.push import SubmitResult


@pytest.mark.asyncio
async def test_analysis_flushes_accepted_lines_when_the_caller_is_cancelled():
    declaration = SimpleFlowDeclaration(
        rules=(LineRule(match=r"^ready:", node_type="step", status="success"),),
    )
    started = asyncio.Event()
    finished = asyncio.Event()

    async def run() -> None:
        try:
            async with analyze_logs(
                declaration, accept_push=True, close_timeout=10
            ) as analysis:
                assert analysis.reporter is not None
                started.set()
                try:
                    await finished.wait()
                finally:
                    assert (
                        analysis.reporter.text("ready: last line")
                        == SubmitResult.ACCEPTED
                    )
        finally:
            assert analysis.result is not None and analysis.result.complete
            assert [node.text for node in analysis.result.nodes] == ["ready: last line"]
            for mode in ("逐条", "汇总"):
                assert "ready: last line" in "\n".join(analysis.report_lines(mode=mode))

    task = asyncio.create_task(run())
    async with asyncio.timeout(5):
        await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [None, {"sources": "invalid"}])
async def test_missing_worker_catalog_preserves_business_source(monkeypatch, payload):
    from app.execution_session import services
    from app.utils.common.log_flow.contracts import FunctionRef
    from app.utils.common.log_flow.runtime_env import restore_catalog

    monkeypatch.setattr(
        services,
        "_worker",
        services.WorkerServices(
            config=None,
            publisher=None,
            history=None,
            notify=None,
            game_manager=None,
            game_maintenance=None,
            downloads=None,
            plugin_imports=restore_catalog(payload),
        ),
    )
    declaration = SimpleFlowDeclaration(
        preprocess=FunctionRef(
            name="test:strip", module="not_loaded", attribute="strip"
        )
    )
    async with analyze_logs(declaration, accept_push=True) as analysis:
        assert analysis.reporter.text("business still running") == SubmitResult.CLOSED
    assert analysis.result.reason == "worker_error"


@pytest.mark.asyncio
async def test_parallel_flows_keep_same_node_id_separate_on_cancellation():
    ready = [asyncio.Event(), asyncio.Event()]
    finish = asyncio.Event()
    results = {}

    async def run(index):
        try:
            async with analyze_logs(SimpleFlowDeclaration(), accept_push=True) as flow:
                assert (
                    flow.reporter.node("step", str(index), node_id="same")
                    == SubmitResult.ACCEPTED
                )
                ready[index].set()
                await finish.wait()
                assert (
                    flow.reporter.node("step", "updated", node_id="same")
                    == SubmitResult.ACCEPTED
                )
        finally:
            results[index] = [node.text for node in flow.result.nodes]

    async with asyncio.TaskGroup() as group:
        first = group.create_task(run(0))
        group.create_task(run(1))
        async with asyncio.timeout(10):
            await asyncio.gather(*(event.wait() for event in ready))
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            finish.set()
    assert results == {0: ["0"], 1: ["updated"]}


@pytest.mark.asyncio
async def test_job_creation_failure_does_not_abort_business_or_leak_reader(monkeypatch):
    from app.utils import process_platform
    from app.utils.common.log_flow.contracts import WorkerPluginPackage
    from app.utils.common.log_flow.session import LogFlowSession

    def unavailable(*, kill_on_close):
        raise RuntimeError("job unavailable")

    monkeypatch.setattr(
        process_platform.platform_process, "create_task_job", unavailable
    )
    package = WorkerPluginPackage(
        name="sample", import_root=".", dependency_root=".", sdk_root="."
    )
    async with analyze_logs(
        SimpleFlowDeclaration(), accept_push=True, plugin_package=package
    ) as flow:
        assert flow.reporter.text("ignored") == SubmitResult.CLOSED
    assert flow.result.reason == "worker_error"
    assert not LogFlowSession.has_shared_environment_readers()


def test_restricted_catalog_allows_host_builtins_and_resolves_host_paths(
    tmp_path, monkeypatch
):
    from pathlib import Path
    from types import SimpleNamespace

    from app.core.config import Config
    from app.utils.common.log_flow.runtime_env import (
        PluginImportCatalog,
        host_catalog,
        resolve_import_plan,
    )
    from app.utils.common.log_flow.session import SessionOpenError

    catalog = PluginImportCatalog(
        sdk_root=str(tmp_path / "sdk"),
        dependency_root=str(tmp_path / "deps"),
        sources=(),
        installed=("allowed_plugin",),
        restricted=True,
    )
    assert resolve_import_plan(frozenset({"app"}), catalog) is None
    sdk_plan = resolve_import_plan(frozenset({"auto_mas_core"}), catalog)
    assert sdk_plan is not None
    assert sdk_plan.sdk_root == str(tmp_path / "sdk")
    assert sdk_plan.sources == ()
    combined_plan = resolve_import_plan(
        frozenset({"app", "auto_mas_core", "allowed_plugin"}), catalog
    )
    assert combined_plan is not None
    assert combined_plan.sdk_root == str(tmp_path / "sdk")
    with pytest.raises(SessionOpenError, match="未授权"):
        resolve_import_plan(frozenset({"app", "other_plugin"}), catalog)

    local_dir = tmp_path / "local_pkg"
    local_dir.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        Config,
        "plugin_registry",
        {
            "local_pkg": SimpleNamespace(
                info=SimpleNamespace(import_name="local_pkg", source="local"),
                _plugin_cls=object,
                _project_dir=Path("local_pkg"),
            )
        },
    )
    resolved = host_catalog()
    assert resolved is not None
    assert len(resolved.sources) == 1
    assert resolved.sources[0].import_root == str(local_dir.resolve())


@pytest.mark.asyncio
async def test_broken_local_plugin_root_only_affects_matching_flow(
    tmp_path, monkeypatch
):
    from functools import partial
    from types import SimpleNamespace

    from app.core.config import Config
    from app.utils.common.log_flow.contracts import FunctionRef
    from app.utils.common.log_flow.session import LogFlowSession

    # 验证导入隔离而非启动性能；并行 CI 中子进程仍须真实就绪。
    monkeypatch.setattr(
        LogFlowSession, "open", partial(LogFlowSession.open, timeout=30)
    )

    class BrokenDir:
        def resolve(self):
            raise RuntimeError("symlink loop")

    good_dir = tmp_path / "good_pkg" / "src"
    pkg = good_dir / "good_pkg"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text(
        "def ok(text, args): return 'good:' + text\n", encoding="utf-8"
    )
    monkeypatch.setattr(
        Config,
        "plugin_registry",
        {
            "broken": SimpleNamespace(
                info=SimpleNamespace(import_name="broken_pkg", source="local"),
                _plugin_cls=object,
                _project_dir=BrokenDir(),
            ),
            "good": SimpleNamespace(
                info=SimpleNamespace(import_name="good_pkg", source="local"),
                _plugin_cls=object,
                _project_dir=good_dir,
            ),
        },
    )
    # 无关坏根不得影响其他插件或 app 内置引用。
    async with analyze_logs(
        SimpleFlowDeclaration(
            functions=(FunctionRef(name="p:ok", module="good_pkg", attribute="ok"),),
            rules=(LineRule(match="^hi$", extract="$().p:ok()", node_type="step"),),
        ),
        accept_push=True,
    ) as good_flow:
        assert good_flow.reporter.text("hi") == SubmitResult.ACCEPTED
    assert good_flow.result.reason == "complete"
    assert [node.text for node in good_flow.result.nodes] == ["good:hi"]

    # 命中坏根时只降级为 worker_error，不抛异常阻断业务且不回落旧包。
    async with analyze_logs(
        SimpleFlowDeclaration(
            functions=(FunctionRef(name="p:bad", module="broken_pkg", attribute="bad"),)
        ),
        accept_push=True,
    ) as broken_flow:
        assert broken_flow.reporter.text("still running") == SubmitResult.CLOSED
    assert broken_flow.result.reason == "worker_error"
