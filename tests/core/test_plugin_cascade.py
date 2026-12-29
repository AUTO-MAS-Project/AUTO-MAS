"""插件级联重载恢复状态，卸载等待全部下游的在途调用结束。"""

import asyncio
import sys
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest
import pytest_asyncio
from auto_mas_core.log_flow import LogMonitor

from app.core import Notify
from app.core.background_tasks import BackgroundTaskRegistry
from app.core.notify import tasks as notification_tasks
from app.core.notify.rendering import AsyncNotificationRenderer
from app.core.plugin.manager import _PluginManager
from app.models.config import (
    GlobalConfig,
    PluginMeta,
    PluginRecord,
    PluginRegistryCollection,
)
from app.models.notification.channel import ChannelTarget, DeliveryChannel, NotifyTarget
from app.models.notification.report import TaskReportPolicy, TaskResultReport
from app.models.task import TaskUserItem
from app.plugin.errors import PluginBusyError, PluginOperationError
from app.plugin.runtime import discover, loader
from app.plugin.types import PluginState
from app.utils.common.log_flow.analysis import analyze_logs
from app.utils.common.log_flow.contracts import PipelineSpec, WorkerPluginPackage
from app.utils.common.log_flow.declaration import SimpleFlowDeclaration
from app.utils.common.log_flow.push import SubmitResult
from app.utils.common.log_flow.session import LogFlowSession
from tests.support.scheduler import create_runtime_tree


@pytest_asyncio.fixture
async def cascade_plugins(isolated_app_paths, monkeypatch, tmp_path):
    """从临时插件包加载真实生命周期，隔离配置和插件背景任务的归属。"""
    registry = PluginRegistryCollection.build([PluginRecord])
    setting = GlobalConfig.build()
    await registry.activate()
    await setting.activate()
    monkeypatch.setattr(isolated_app_paths, "plugin_registry", registry)
    monkeypatch.setattr(isolated_app_paths, "setting", setting)
    manager = _PluginManager()
    records = {}

    async def load(
        dependencies,
        *,
        source="local",
        adapters=(),
        extensions=(),
        import_root=tmp_path,
    ):
        """按给定服务依赖建立普通插件包，每个包记录自己的业务启停次数。"""
        for name, requires in dependencies.items():
            package = import_root / name
            package.mkdir()
            header = "from app.plugin.base import BasePlugin\n"
            declaration = ""
            if name in extensions:
                header = "from app.plugin.base.extension import ExtensionPlugin as BasePlugin\n"
            if name in adapters:
                header = (
                    "from app.config import ConfigCollection, collection\n"
                    "from app.models.config import ScriptEntry, UserEntry\n"
                    "from app.models.task import TaskMode\n"
                    "from app.task.user_expander import UserExpander\n"
                    "from app.plugin.base.script import ScriptAdapterPlugin as BasePlugin, ScriptTypeDecl\n"
                    "class ProbeUser(UserEntry): pass\n"
                    "class ProbeExpander(UserExpander): pass\n"
                    "class ProbeScript(ScriptEntry):\n"
                    "    users: ConfigCollection[ProbeUser] = collection(ProbeUser)\n"
                )
                declaration = (
                    "    script_type_key = 'probe'\n"
                    "    decl = ScriptTypeDecl(script_type=ProbeScript, user_type=ProbeUser, expander_class=ProbeExpander, supported_modes=(TaskMode.AUTO_PROXY,))\n"
                )
            (package / "__init__.py").write_text(
                header
                + "class Adapter(BasePlugin):\n"
                + declaration
                + f"    requires = {tuple(requires)!r}\n"
                f"    provides_services = {{{name!r}: 'value', '{name}.sync': 'sync_value'}}\n"
                "    events = []\n"
                "    fail_enable = False\n"
                "    fail_disable = False\n"
                "    async def value(self, *, started=None, release=None, disable_self=False):\n"
                '        """可等待放行或发起自禁用，返回实例以核对调用和资源释放的先后。"""\n'
                "        if started is not None:\n"
                "            started.set()\n"
                "            await release.wait()\n"
                "            self.events.append('call-finished')\n"
                "        if disable_self:\n"
                "            from app.core.plugin import Plugin\n"
                "            await Plugin.disable(self.record)\n"
                "        return self\n"
                "    async def on_enable(self):\n"
                '        """记录启用并按插件故障开关注入业务失败。"""\n'
                "        self.events.append('enable')\n"
                "        if self.fail_enable: raise RuntimeError('plugin enable failed')\n"
                "    def sync_value(self):\n"
                '        """通过标准线程回调发起本插件禁用，验证真实线程往返的调用归属。"""\n'
                "        from asyncio import timeout\n"
                "        from anyio import from_thread\n"
                "        from app.core.plugin import Plugin\n"
                "        async def disable():\n"
                '            """给测试回调设置期限，归属回归时也能退出真实工作线程。"""\n'
                "            async with timeout(2):\n"
                "                await Plugin.disable(self.record)\n"
                "        from_thread.run(disable)\n"
                "        return {'disabled': self.record.info.state == 'disabled'}\n"
                "    async def on_disable(self):\n"
                '        """记录资源禁用；按插件故障开关注入收尾失败。"""\n'
                "        self.events.append('disable')\n"
                "        if self.fail_disable: raise RuntimeError('plugin disable failed')\n"
                "PLUGIN = Adapter\n",
                encoding="utf-8",
            )
            uid = registry.add(
                PluginRecord,
                payload={
                    "info": {
                        "plugin_name": name,
                        "import_name": name,
                        "source": source,
                        "enabled": False,
                    }
                },
            )
            await registry.commit()
            record = registry[uid]
            record._project_dir = import_root
            records[name] = record
            await manager.load(record)
        return manager, records

    try:
        yield load
    finally:
        await manager.shutdown()
        for record in records.values():
            if record._project_dir is not None:
                loader.clear(record)


@pytest.mark.asyncio
async def test_logflow_retry_replaces_previous_account_snapshot():
    from auto_mas_core.log_flow import LogFlow

    _, _, account = await create_runtime_tree(user_id="default")

    async def display(_lines, _timestamp):
        pass

    for text in ("first attempt", "second attempt"):

        async def source(_monitor):
            assert account.log_analysis.nodes == ()
            assert account.log_analysis.close_reason is None
            assert flow.reporter is not None
            assert flow.reporter.node("daily", text) == SubmitResult.ACCEPTED
            async with asyncio.timeout(5):
                while not account.log_analysis.nodes:
                    await asyncio.sleep(0.01)
            assert [node.text for node in account.log_analysis.nodes] == [text]
            assert account.log_analysis.close_reason is None

        flow = LogFlow(
            LogMonitor((0, 0), "", display, source_runner=source),
            account,
            SimpleFlowDeclaration(),
            accept_push=True,
        )
        await flow.run()
        assert [node.text for node in account.log_analysis.nodes] == [text]
        assert account.log_analysis.close_reason == "complete"


@pytest.mark.asyncio
async def test_reload_restores_complete_tree_without_enabling_inactive_descendants(
    cascade_plugins,
):
    """A→B→C 重载恢复全部服务，原本禁用的 B 下游不会被混入恢复树。"""
    manager, records = await cascade_plugins(
        {
            "cascade_a": (),
            "cascade_b": ("cascade_a",),
            "cascade_c": ("cascade_b",),
            "cascade_inactive": ("cascade_b",),
        }
    )
    await manager.enable(records["cascade_c"])
    previous = records["cascade_c"]._plugin
    result = await manager.reload(records["cascade_a"])
    expected = {"cascade_b": {"cascade_c": {}}}
    assert result["tear"] == expected
    assert result["restore"] == expected
    for name in ("cascade_a", "cascade_b", "cascade_c"):
        assert records[name].info.state == PluginState.ENABLED
        assert records[name].info.enabled
        assert await manager.services.require(name)() is records[name]._plugin
    assert records["cascade_c"]._plugin is not previous
    assert records["cascade_inactive"].info.state == PluginState.DISABLED
    assert not records["cascade_inactive"].info.enabled
    assert records["cascade_inactive"]._plugin_cls.events == []


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True], ids=["complete", "cancel"])
async def test_autoproxy_worker_explicitly_records_analysis_for_its_account(
    cancel, tmp_path
):
    from auto_mas_core import AutoProxyWorker, UserExpander
    from auto_mas_core.log_flow import LineRule, LogFlow, LogFlowTaskReport

    from app.models.config import GeneralConfig

    _, script, account = await create_runtime_tree(user_id="default")
    report = LogFlowTaskReport(script)
    declaration = SimpleFlowDeclaration(
        rules=(LineRule(match="^done:", node_type="daily", status="success"),),
    )
    processes = []
    tail_written = tmp_path / "tail-written"

    async def capture_display(_lines, _latest_timestamp):
        pass

    async def launch():
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-u",
            "-c",
            "from pathlib import Path; import sys; print('done:claim'); sys.stdin.readline(); "
            "print('done:tail', end=''); Path(sys.argv[1]).touch(); sys.stdin.readline()",
            str(tail_written),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )
        processes.append(process)
        return process

    class Worker(AutoProxyWorker):
        async def main_logic(self):
            monitor = LogMonitor((0, 0), "", capture_display, process_factory=launch)
            flow = LogFlow(monitor, self.user_info, declaration)
            await self.spawn(flow)
            assert flow.result is not None and monitor.source_returncode == 0
            report.record(self.user_info, "汇总", flow.result)
            await self.user_info.set_state(status="完成")

    class Expander(UserExpander):
        def build_worker(self, user, config, *, device=None):
            return Worker(self, user, config, device=device)

    worker = Expander(script, GeneralConfig.build()).build_worker(account, None)
    worker.start()
    try:
        async with asyncio.timeout(5):
            while not account.log_analysis.nodes:
                assert not worker.accomplish.is_set(), worker.error
                await asyncio.sleep(0.01)
        assert [node.text for node in account.log_analysis.nodes] == ["done:claim"]
        assert account.log_analysis.close_reason is None
        [process] = processes
        assert process.stdin is not None
        if cancel:
            process.stdin.write(b"\n")
            await process.stdin.drain()
            async with asyncio.timeout(5):
                while not tail_written.exists():
                    await asyncio.sleep(0.01)
            assert process.returncode is None
            await asyncio.wait_for(worker.stop(), 8)
        else:
            process.stdin.close()
            await asyncio.wait_for(worker.accomplish.wait(), 8)
        assert worker.error is None, worker.error
        assert process.returncode is not None
        assert account.log_analysis.close_reason == "complete"
        if cancel:
            assert account.status == "已取消"
            assert [node.text for node in account.log_analysis.nodes] == [
                "done:claim",
                "done:tail",
            ]
        else:
            assert account.status == "完成"
            assert [node.text for node in account.log_analysis.nodes] == [
                "done:claim",
                "done:tail",
            ]
            assert report.details_for(account) == ["✅ 成功: done:claim, done:tail"]
    finally:
        if not worker.accomplish.is_set():
            await worker.stop()


@pytest.mark.asyncio
async def test_log_flow_report_retry_depends_on_notify_acceptance(monkeypatch):
    from auto_mas_core.log_flow import LogFlowTaskReport

    from app.core.notify.coordinator import TaskReportCoordinator

    _, script, _ = await create_runtime_tree()
    report = LogFlowTaskReport(script)
    result = TaskResultReport("10:00", "10:01", 1, 0, "账号执行结果")

    def fail_before_acceptance(**_):
        raise asyncio.CancelledError

    attempts = []

    async def fail_after_acceptance(self, *, request, payload):
        attempts.append(payload.text)
        raise asyncio.CancelledError

    monkeypatch.setattr(
        Notify,
        "read_task_report_policy",
        lambda: TaskReportPolicy("任何时刻", wait_seconds=0),
    )
    monkeypatch.setattr(Notify, "global_target", fail_before_acceptance)
    monkeypatch.setattr(
        TaskReportCoordinator, "_dispatch_report_payload", fail_after_acceptance
    )
    with pytest.raises(asyncio.CancelledError):
        await report.send(title="任务报告", report=result)

    monkeypatch.setattr(Notify, "global_target", lambda **_: NotifyTarget())
    with pytest.raises(asyncio.CancelledError):
        await report.send(title="任务报告", report=result)

    await report.send(title="任务报告", report=result)
    assert len(attempts) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("uncompleted", [0, 1], ids=["all-complete", "mixed-result"])
async def test_explicit_log_flow_delivers_one_task_report_via_notify(
    tmp_path, monkeypatch, uncompleted
):
    from auto_mas_core.log_flow import FunctionRef, LogFlowTaskReport, WorkerFactorySpec

    task, script, first = await create_runtime_tree()
    second_uid = script.users.add(
        TaskUserItem, payload={"info": {"user_id": "second", "name": "Second"}}
    )
    muted_uid = script.users.add(
        TaskUserItem, payload={"info": {"user_id": "muted", "name": "Muted"}}
    )
    await script.users.commit()
    second, muted = script.users[second_uid], script.users[muted_uid]
    report = LogFlowTaskReport(script)
    delivered = []

    async def send_channel(*, channel, target, rendered):
        delivered.append((target.id, rendered.content))

    renderer = AsyncNotificationRenderer()
    tasks = notification_tasks.NotificationTasks()
    monkeypatch.setattr(
        notification_tasks, "BackgroundTaskManager", BackgroundTaskRegistry()
    )
    monkeypatch.setattr(Notify, "tasks", tasks)
    monkeypatch.setitem(Notify.__dict__, "_renderer", renderer)
    monkeypatch.setitem(
        Notify.__dict__, "_transport", SimpleNamespace(send_channel=send_channel)
    )
    monkeypatch.setattr(
        Notify,
        "read_task_report_policy",
        lambda: TaskReportPolicy("任何时刻", wait_seconds=0),
    )
    monkeypatch.setattr(
        Notify,
        "global_target",
        lambda **_: NotifyTarget(
            channels=(
                (DeliveryChannel("probe", None), ChannelTarget("probe", "Probe")),
            )
        ),
    )
    try:
        with Notify.task_notification_batch(task_id=task.task_id):
            for run, key, mode, text in [
                (first, "normal", "逐条", "first step"),
                (second, "slow", None, "second step"),
                (muted, "slow", "关闭", "muted step"),
            ]:
                sink = (
                    WorkerFactorySpec(
                        factory=FunctionRef(
                            name="test:sink",
                            module="tests.support.log_flow_functions",
                            attribute="sample_sink",
                        ),
                        options={
                            "path": str(tmp_path / "slow-sink.txt"),
                            "mode": "block_close",
                        },
                    )
                    if key == "slow" and mode != "关闭"
                    else None
                )
                async with analyze_logs(
                    SimpleFlowDeclaration(),
                    accept_push=True,
                    sink=sink,
                    close_timeout=0.5,
                    prepare_report=mode != "关闭",
                ) as flow:
                    assert flow.reporter is not None
                    assert flow.reporter.node("普通", text) == SubmitResult.ACCEPTED
                    if run is first:
                        assert (
                            flow.reporter.node("普通", "step outcome", status="failed")
                            == SubmitResult.ACCEPTED
                        )
                        assert (
                            flow.reporter.node("失败", "category only")
                            == SubmitResult.ACCEPTED
                        )
                    if run is not muted:
                        assert (
                            flow.reporter.node(
                                "步骤", f"{text} diagnostic", status="exception"
                            )
                            == SubmitResult.ACCEPTED
                        )
                assert flow.result is not None
                await run.record_log_analysis(flow.result)
                report.record(run, mode or "汇总", flow.result)
            assert second.log_analysis.close_reason == "timeout"
            assert muted.log_analysis.close_reason == "complete"
            assert report.details_for(muted) == []
            result = TaskResultReport(
                "10:00", "10:01", 3 - uncompleted, uncompleted, "账号执行结果"
            )
            assert (await report.send(title="任务报告", report=result)).queued
            duplicate = await LogFlowTaskReport(script).send(
                title="重复报告", report=result
            )
            assert not duplicate.queued and duplicate.attempted == 0
            assert delivered == []
        assert await tasks.drain_notifications(timeout=3)
        [(target, content)] = delivered
        assert target == "probe"
        assert f"未完成数: {uncompleted}" in content
        rendered_details = content.split("账号执行结果\n\n【User】\n", 1)[1]
        first_block, second_block = rendered_details.split("\n\n【Second】\n", 1)
        assert first_block.splitlines() == [
            "first step",
            "❌ 失败: step outcome",
            "category only",
            "⚠ 异常: first step diagnostic",
        ]
        assert second_block.splitlines()[:3] == [
            "second step",
            "⚠ 异常: second step diagnostic",
            "⚠️ 节点采集不完整",
        ]
        assert content.count(" diagnostic") == 2
        assert "muted step" not in content
    finally:
        await tasks.close()
        renderer.close()


@pytest.mark.asyncio
async def test_reload_restore_failure_skips_branch_and_continues_other_branches(
    cascade_plugins,
):
    """恢复失败保留故障记录与启用意图，不通过其子节点重试失败分支，其他分支继续恢复。"""
    manager, records = await cascade_plugins(
        {
            "cascade_a": (),
            "cascade_b": ("cascade_a",),
            "cascade_c": ("cascade_b",),
            "cascade_d": ("cascade_a",),
        }
    )
    await manager.enable(records["cascade_c"])
    await manager.enable(records["cascade_d"])
    records["cascade_b"]._plugin_cls.fail_enable = True
    with pytest.raises(
        PluginOperationError, match="cascade_b.*plugin enable failed"
    ) as error:
        await manager.reload(records["cascade_a"])
    assert "cascade_c" in error.value.message
    assert "cascade_d" not in error.value.message
    result = error.value.payload
    assert result["tear"] == {"cascade_b": {"cascade_c": {}}, "cascade_d": {}}
    assert result["restore"] == {"cascade_d": {}}
    assert records["cascade_a"].info.state == PluginState.ENABLED
    assert records["cascade_b"].info.state == PluginState.FAULT_RUNTIME
    # 故障态只说明这次没恢复起来，不说明用户不要它：启用意图必须留着。
    assert records["cascade_b"].info.enabled
    assert records["cascade_b"].info.last_error
    assert records["cascade_b"]._plugin_cls.events.count("enable") == 2
    assert records["cascade_c"].info.state == PluginState.DISABLED
    # 被跳过的子树同样保留启用意图，否则故障排除后要逐个手工重新启用。
    assert records["cascade_c"].info.enabled
    assert records["cascade_c"]._plugin_cls.events.count("enable") == 1
    assert records["cascade_d"].info.state == PluginState.ENABLED
    assert await manager.services.require("cascade_d")() is records["cascade_d"]._plugin


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform != "win32", reason="使用真实的 Windows Job")
async def test_shared_environment_kept_until_log_flow_worker_exit_is_confirmed(
    cascade_plugins, monkeypatch
):
    from app.plugin import uv

    manager, records = await cascade_plugins({"worker_reader": ()}, source="installed")
    record = records["worker_reader"]
    await manager.enable(record)
    session = await LogFlowSession.open(
        PipelineSpec(
            accept_push=True,
            plugin_package=WorkerPluginPackage(
                name="worker_reader",
                import_root=str(record._project_dir),
                dependency_root=str(uv.site_dir(activate=False)),
                sdk_root=str(Path("plugins/auto_mas_core/src").resolve()),
            ),
        )
    )
    process = psutil.Process(session.pid)
    job = session._job
    assert job is not None
    removed = []

    async def remove(package):
        removed.append(package)

    async def prepare_install(_package, *, has_shared_environment_readers, **_kwargs):
        assert has_shared_environment_readers()
        return True

    async def keep_fixture_registry():
        pass

    def denied():
        raise PermissionError("无法结束启动器")

    def cannot_confirm():
        raise TimeoutError("无法确认采集进程退出")

    monkeypatch.setattr(uv, "uninstall", remove)
    monkeypatch.setattr(uv, "install", prepare_install)
    monkeypatch.setattr(discover, "refresh", keep_fixture_registry)
    try:
        process.suspend()
        with monkeypatch.context() as blocked:
            blocked.setattr(session._process, "kill", denied)
            blocked.setattr(job, "kill", cannot_confirm)
            summary = await session.close(timeout=0)
            assert summary.reason == "timeout" and "退出未确认" in summary.detail
            meta = PluginMeta.build(
                info={
                    "package_name": "auto-mas-worker-replacement",
                    "plugin_name": "worker_replacement",
                }
            )
            assert await manager.install(meta) == {"restart_required": True}
            with pytest.raises(PluginBusyError):
                await manager.uninstall(record)
            assert not removed and record.info.state == PluginState.ENABLED
        await manager.uninstall(record)
        assert removed == ["worker_reader"]
        # Windows 的已终止进程对象可能仍可查询；检查退出句柄，不以 PID 可见性代替退出确认。
        await asyncio.to_thread(process.wait, timeout=0)
    finally:
        await LogFlowSession.retry_unconfirmed_workers()
        with suppress(psutil.NoSuchProcess):
            process.kill()
            await asyncio.to_thread(process.wait, timeout=2)


@pytest.mark.asyncio
async def test_uninstall_blocks_new_shared_environment_readers(
    cascade_plugins, monkeypatch
):
    from app.plugin import uv

    manager, records = await cascade_plugins(
        {"being_removed": (), "separate_reader": ()}, source="installed"
    )
    await manager.enable(records["being_removed"])
    await manager.enable(records["separate_reader"])
    uninstalling = asyncio.Event()
    finish_uninstall = asyncio.Event()

    async def remove(_package):
        uninstalling.set()
        await finish_uninstall.wait()

    monkeypatch.setattr(uv, "uninstall", remove)
    removal = asyncio.create_task(manager.uninstall(records["being_removed"]))
    package = WorkerPluginPackage(
        name="separate_reader",
        import_root=str(records["separate_reader"]._project_dir),
        dependency_root=str(uv.site_dir(activate=False)),
        sdk_root=str(Path("plugins/auto_mas_core/src").resolve()),
    )
    try:
        await asyncio.wait_for(uninstalling.wait(), timeout=5)
        async with analyze_logs(
            SimpleFlowDeclaration(), accept_push=True, plugin_package=package
        ) as blocked:
            assert blocked.reporter is not None
            assert blocked.reporter.text("line") is SubmitResult.CLOSED
        assert blocked.result is not None and blocked.result.reason == "worker_error"

        async with analyze_logs(SimpleFlowDeclaration(), accept_push=True) as built_in:
            assert built_in.reporter is not None
            assert built_in.reporter.text("line") is SubmitResult.ACCEPTED
        assert built_in.result is not None and built_in.result.complete
    finally:
        finish_uninstall.set()
        await asyncio.wait_for(removal, timeout=5)

    async with analyze_logs(
        SimpleFlowDeclaration(), accept_push=True, plugin_package=package
    ) as resumed:
        assert resumed.reporter is not None
        assert resumed.reporter.text("line") is SubmitResult.ACCEPTED
    assert resumed.result is not None and resumed.result.complete


@pytest.mark.asyncio
async def test_reload_restore_failure_keeps_enable_intent_for_signflow_token(
    cascade_plugins, monkeypatch
):
    """SignFlow Token 获取在依赖重载里没恢复起来，仍算「用户要它开着」：故障排除后重新启用不再要解锁。"""
    import app.core.plugin.manager as plugin_manager

    manager, records = await cascade_plugins(
        {"cascade_a": (), "signflow_token": ("cascade_a",)}
    )
    unlocked = True
    monkeypatch.setattr(plugin_manager, "is_unlocked", lambda: unlocked)

    await manager.enable(records["signflow_token"])
    record = records["signflow_token"]
    assert record.info.state == PluginState.ENABLED
    assert record.info.enabled

    # 依赖重载会先拆下游再恢复，这次让恢复失败：只有走真实这段代码才盖得住。
    record._plugin_cls.fail_enable = True
    with pytest.raises(PluginOperationError, match="signflow_token") as error:
        await manager.reload(records["cascade_a"])
    result = error.value.payload
    assert result["tear"] == {"signflow_token": {}}
    assert result["restore"] == {}
    assert record.info.state == PluginState.FAULT_RUNTIME
    assert record.info.last_error
    assert record.info.enabled

    # 故障排除但当日未解锁：老用户点「启用」不能被当成首次使用。
    unlocked = False
    record._plugin_cls.fail_enable = False
    await manager.enable(record)
    assert record.info.state == PluginState.ENABLED
    assert record.info.enabled


@pytest.mark.asyncio
async def test_disable_on_faulty_record_only_cancels_next_start(cascade_plugins):
    """故障记录没有可拆的实例：显式停用只取消下次启动，不改状态也不跑插件收尾。"""
    manager, records = await cascade_plugins({"cascade_a": ()})
    record = records["cascade_a"]
    await manager.enable(record)
    # 模拟运行期故障：实例已被失败分支摘掉，只剩故障态与启用意图。
    record.info.state = PluginState.FAULT_RUNTIME
    record.info.last_error = "plugin crashed"
    await record.commit()

    assert await manager.disable(record) == {}

    assert record.info.state == PluginState.FAULT_RUNTIME
    assert not record.info.enabled
    # 没有实例可收尾，钩子不能为「停用一个出错的东西」再跑一遍。
    assert record._plugin_cls.events == ["enable"]


@pytest.mark.asyncio
async def test_reload_failure_keeps_enable_intent_of_torn_down_downstream(
    cascade_plugins, tmp_path
):
    """重载自身失败也要还回已拆下游的启用意图，否则故障排除后得逐个手工重开。"""
    manager, records = await cascade_plugins(
        {"cascade_a": (), "cascade_b": ("cascade_a",)}
    )
    await manager.enable(records["cascade_b"])
    assert records["cascade_b"].info.enabled

    # 让被重载的插件在重新加载时失败：下游此时已被拆掉，正卡在失败路径上。
    (tmp_path / "cascade_a" / "__init__.py").write_text(
        "raise RuntimeError('plugin reload failed')\n", encoding="utf-8"
    )
    with pytest.raises(PluginOperationError):
        await manager.reload(records["cascade_a"])

    assert records["cascade_a"].info.state == PluginState.FAULT_RUNTIME
    assert records["cascade_b"].info.state == PluginState.DISABLED
    # 拆下游是重载的内部动作，不是用户选择停用，启用意图必须留着。
    assert records["cascade_b"].info.enabled


@pytest.mark.asyncio
async def test_reload_teardown_failure_keeps_enable_intent_of_already_stopped_branch(
    cascade_plugins, monkeypatch
):
    """重载拆到一半失败：已经停稳的最下层不在父层名单里，也不能被当成用户主动停用。"""
    import app.core.plugin.manager as plugin_manager

    manager, records = await cascade_plugins(
        {
            "cascade_a": (),
            "cascade_b": ("cascade_a",),
            "signflow_token": ("cascade_b",),
        }
    )
    monkeypatch.setattr(plugin_manager, "is_unlocked", lambda: True)
    await manager.enable(records["signflow_token"])
    assert records["signflow_token"].info.enabled

    # 中间层收尾失败：最下层已经停稳并把结果交给了它，但中间层抛错后，
    # 最外层收到的名单里没有这一支，事后补不回来。
    records["cascade_b"]._plugin_cls.fail_disable = True
    with pytest.raises(PluginOperationError):
        await manager.reload(records["cascade_a"])

    assert records["signflow_token"].info.state == PluginState.DISABLED
    # 临时停一下不等于用户说关掉：意图留着，故障排除后还能自己起来。
    assert records["signflow_token"].info.enabled

    # 当日未解锁也照样能重新启用：它不是首次启用，不该被门禁拦下。
    records["cascade_b"]._plugin_cls.fail_disable = False
    monkeypatch.setattr(plugin_manager, "is_unlocked", lambda: False)
    await manager.enable(records["signflow_token"])
    assert records["signflow_token"].info.state == PluginState.ENABLED


@pytest.mark.asyncio
async def test_uninstall_waits_for_indirect_downstream_call_before_releasing_resources(
    cascade_plugins, monkeypatch, isolated_app_paths
):
    """卸载 A 时先停止 A→B→C 全部准入，C 的旧调用结束后才释放级联资源并卸包。"""
    from app.plugin.uv import ops

    manager, records = await cascade_plugins(
        {"cascade_a": (), "cascade_b": ("cascade_a",), "cascade_c": ("cascade_b",)},
        source="installed",
    )
    await manager.enable(records["cascade_c"])
    events = {name: record._plugin.events for name, record in records.items()}
    instance = records["cascade_c"]._plugin
    service = manager.services.require("cascade_c")
    started, release = asyncio.Event(), asyncio.Event()
    commands = []

    async def execute(*args, **kwargs):
        """隔离 uv 子进程，记录卸包请求而不修改真实安装环境。"""
        commands.append(args)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(ops, "ensure", lambda: "uv")
    monkeypatch.setattr(ops.ProcessRunner, "run_process", execute)
    call = asyncio.create_task(service(started=started, release=release))
    await started.wait()
    uninstall = asyncio.create_task(manager.uninstall(records["cascade_a"]))
    try:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.shield(uninstall), timeout=0.1)
        assert not commands
        assert all(history == ["enable"] for history in events.values())
        assert all(record._plugin is not None for record in records.values())
        with pytest.raises(PluginBusyError):
            await service()

        release.set()
        assert await call is instance
        assert await uninstall == {"cascade_b": {"cascade_c": {}}}
        assert events["cascade_c"] == ["enable", "call-finished", "disable"]
        assert all(record._plugin is None for record in records.values())
        assert not list(isolated_app_paths.plugin_registry.values())
        assert len(commands) == 1 and commands[0][3] == "cascade_a"
    finally:
        release.set()
        await asyncio.gather(call, uninstall, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("threaded", [False, True])
async def test_service_disables_itself_after_other_calls_finish(
    cascade_plugins, monkeypatch, threaded
):
    """服务内自禁用不等待自己，但必须等待另一服务调用退出，之后才能释放实例。"""
    from app.core import plugin

    manager, records = await cascade_plugins({"self_disable_probe": ()})
    monkeypatch.setattr(plugin, "Plugin", manager)
    record = records["self_disable_probe"]
    await manager.enable(record)
    instance = record._plugin
    service = manager.services.require("self_disable_probe")
    from fastapi import APIRouter, FastAPI
    from httpx import ASGITransport, AsyncClient

    app, router = FastAPI(), APIRouter()
    if threaded:
        router.get("/stop")(manager.services.require("self_disable_probe.sync"))
        manager.http.bind_app(app)
        manager.http.mount(
            "self_disable_probe", [], router=router, gate=manager._calls[record.uid]
        )
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")

    async def stop():
        """分别通过原异步服务或线程端点请求同一真实生命周期禁用。"""
        if threaded:
            response = await client.get("/stop")
            assert response.status_code == 200
            assert response.json() == {"disabled": True}
            return instance
        return await service(disable_self=True)

    started, release = asyncio.Event(), asyncio.Event()
    other = asyncio.create_task(service(started=started, release=release))
    await started.wait()
    stopping = asyncio.create_task(stop())
    try:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.shield(stopping), timeout=0.1)
        assert record._plugin is instance
        assert instance.events == ["enable"]
        with pytest.raises(PluginBusyError):
            await service()

        release.set()
        assert await asyncio.wait_for(asyncio.gather(other, stopping), timeout=2) == [
            instance,
            instance,
        ]
        assert instance.events == ["enable", "call-finished", "disable"]
        assert record.info.state == PluginState.DISABLED
        assert record._plugin is None
        with pytest.raises(PluginBusyError):
            await service()
    finally:
        release.set()
        await asyncio.gather(other, stopping, return_exceptions=True)
        await client.aclose()
        if record.info.state == PluginState.ENABLED:
            await manager.disable(record)


@pytest.mark.asyncio
async def test_reload_checks_locked_indirect_adapter_before_tearing_down(
    cascade_plugins, isolated_app_paths, monkeypatch
):
    """最下游适配器的配置仍被任务占用时，重载上游应在拆卸任何实例前拒绝。"""
    from app.config import ConfigCollection
    from app.core import plugin
    from app.models.config import PlanEntry, ScriptEntry
    from app.plugin.errors import PluginPrecheckError

    scripts = ConfigCollection[ScriptEntry].build([ScriptEntry])
    plans = ConfigCollection[PlanEntry].build([PlanEntry])
    await scripts.activate()
    await plans.activate()
    monkeypatch.setattr(isolated_app_paths, "ScriptConfig", scripts)
    monkeypatch.setattr(isolated_app_paths, "PlanConfig", plans)
    manager, records = await cascade_plugins(
        {"cascade_a": (), "cascade_b": ("cascade_a",), "cascade_c": ("cascade_b",)},
        adapters=("cascade_c",),
    )
    monkeypatch.setattr(plugin, "Plugin", manager)
    await manager.enable(records["cascade_c"])
    uid = scripts.add(records["cascade_c"]._plugin.decl.script_type)
    await scripts.commit()
    ticket = await scripts[uid].try_lock_x()
    assert ticket is not None
    before = {name: record._plugin for name, record in records.items()}
    try:
        with pytest.raises(PluginPrecheckError, match="已锁定"):
            await manager.reload(records["cascade_a"])
        assert all(record._plugin is before[name] for name, record in records.items())
        assert all(
            record.info.state == PluginState.ENABLED for record in records.values()
        )
        assert all(instance.events == ["enable"] for instance in before.values())
    finally:
        await scripts[uid].unlock(ticket)
        # 连带停用名下还有托管的专项会被拒绝，收尾先删掉托管。
        scripts.remove(uid)
        await scripts.commit()
        await manager.disable(records["cascade_a"])


@pytest_asyncio.fixture
async def cascaded_adapter(cascade_plugins, isolated_app_paths, monkeypatch):
    """上游服务插件 cascade_a 加一个依赖它的专项 cascade_c，托管与计划表集合都是真实集合。"""
    from app.config import ConfigCollection
    from app.core import plugin
    from app.models.config import PlanEntry, ScriptEntry
    from app.models.config.script import ScriptConfigCollection

    class ProbePlan(PlanEntry):
        pass

    scripts = ScriptConfigCollection.build([ScriptEntry])
    plans = ConfigCollection[PlanEntry].build([PlanEntry, ProbePlan])
    await scripts.activate()
    await plans.activate()
    monkeypatch.setattr(isolated_app_paths, "ScriptConfig", scripts)
    monkeypatch.setattr(isolated_app_paths, "PlanConfig", plans)
    manager, records = await cascade_plugins(
        {"cascade_a": (), "cascade_c": ("cascade_a",)}, adapters=("cascade_c",)
    )
    monkeypatch.setattr(plugin, "Plugin", manager)
    await manager.enable(records["cascade_c"])
    return SimpleNamespace(
        manager=manager,
        records=records,
        scripts=scripts,
        plans=plans,
        plan_type=ProbePlan,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["upstream", "restore", "reload"])
async def test_failed_reload_removes_unrestored_script_configs(
    cascaded_adapter, tmp_path, failure
):
    """重载失败只清理这次已拆卸且未恢复的扩展，修复后可以再次启用。"""
    env = cascaded_adapter
    record = env.records["cascade_c"]
    script_type = record._plugin.script_type
    uid = env.scripts.add(script_type)
    await env.scripts.commit()
    if failure == "restore":
        from app.config.core.manager import ConfigManager

        record._plugin_cls.fail_enable = True
        manager = ConfigManager()
        background = BackgroundTaskRegistry()
        manager.initialize_triggers(background, max_running=1)
        try:
            task = manager.submit_trigger(
                env.records["cascade_a"], group="info", field="reload", value=True
            )
            assert await background.get_group("config-triggers").drain(5)
            result = background.public_result(task)
            assert result.state == "failed"
            assert "cascade_c" in result.message
        finally:
            await manager.shutdown_triggers()
        assert env.records["cascade_a"].info.state == PluginState.ENABLED
    else:
        target = "cascade_a" if failure == "upstream" else "cascade_c"
        path = tmp_path / target / "__init__.py"
        source = path.read_bytes()
        path.write_text("raise RuntimeError('reload failed')\n", encoding="utf-8")
        with pytest.raises(PluginOperationError, match=target):
            await env.manager.reload(env.records[target])
        path.write_bytes(source)

    assert record.info.enabled and record._plugin is None
    assert (
        uid not in env.scripts and script_type.__name__ not in env.scripts.entry_types
    )
    assert record.uid not in env.manager.script_types
    if failure == "reload":
        await env.manager.reload(record)
        assert record.info.state == PluginState.ENABLED
        assert script_type.__name__ in env.scripts.entry_types


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "retry"), [("enable", "reload"), ("frontend", "enable")]
)
async def test_reload_after_script_cleanup_rollback_preserves_uid_and_directory(
    cascaded_adapter, isolated_app_paths, monkeypatch, tmp_path, failure, retry
):
    """换类前后任一阶段出错且托管目录被占用时，重试能接回原配置。"""
    from app.core.i18n import PluginResources

    env = cascaded_adapter
    record = env.records["cascade_c"]
    old_type = record._plugin.script_type
    uid = env.scripts.add(old_type)
    await env.scripts.commit()
    directory = isolated_app_paths.data_path / str(uid)
    directory.mkdir()
    data = directory / "data.txt"
    data.write_text("original", encoding="utf-8")
    entry = tmp_path / "cascade_c" / "__init__.py"
    source = entry.read_text(encoding="utf-8")
    rename = Path.rename

    def fail_mount(*args, **kwargs):
        assert type(env.scripts[uid]) is not old_type
        raise RuntimeError("frontend failed")

    def deny_rename(path, target):
        if path == directory:
            raise PermissionError("托管目录被占用")
        return rename(path, target)

    with monkeypatch.context() as patch:
        if failure == "enable":
            entry.write_text(
                source.replace("fail_enable = False", "fail_enable = True"),
                encoding="utf-8",
            )
        else:
            patch.setattr(PluginResources, "load_frontend", fail_mount)
        patch.setattr(Path, "rename", deny_rename)
        with pytest.raises(PluginOperationError) as error:
            await record.on_reload()
    assert f"{failure} failed" in error.value.message
    assert "cascade_c 配置清理失败" in error.value.message
    assert type(env.scripts[uid]) is old_type
    assert str(directory) not in error.value.message
    if retry == "reload":
        entry.write_text(source, encoding="utf-8")
        await record.on_reload()
    else:
        await env.manager.enable(record)
    assert record.info.state == PluginState.ENABLED
    assert type(env.scripts[uid]) is record._plugin.script_type is not old_type
    assert data.read_text(encoding="utf-8") == "original"


@pytest.mark.asyncio
async def test_reload_refuses_to_replace_foreign_script_type(cascaded_adapter):
    """同名登记已经不属于当前插件时，重载和失败清理都不能接管它。"""
    env = cascaded_adapter
    record = env.records["cascade_c"]
    cls = record._plugin.script_type
    foreign = type(cls.__name__, (cls,), {})
    env.scripts.reload_type(foreign)
    await env.scripts.commit()
    uid = env.scripts.add(foreign)
    await env.scripts.commit()

    with pytest.raises(PluginOperationError, match="类型名冲突"):
        await record.on_reload()
    assert env.scripts.entry_types[cls.__name__] is foreign
    assert type(env.scripts[uid]) is foreign


@pytest.mark.asyncio
async def test_direct_disable_removes_adapter_configs(cascaded_adapter, tmp_path):
    """直接停用适配插件时删除所属配置，再启用不会恢复已删除的成员。"""
    from app.config import config_manager
    from app.utils import io

    env = cascaded_adapter
    record = env.records["cascade_c"]
    path = tmp_path / "scripts.yaml"
    config_manager.register_root(env.scripts, path)
    uid = env.scripts.add(record._plugin.decl.script_type)
    await env.scripts.commit()
    old = env.scripts[uid]
    await config_manager.flush()
    assert str(uid) in io.read_dict_file(path)["data"]

    await env.manager.disable(record)
    await config_manager.flush()
    assert old.deleted and uid not in env.scripts
    assert io.read_dict_file(path) == {"order": [], "data": {}}

    await env.manager.enable(record)
    assert uid not in env.scripts


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["disable", "uninstall"])
async def test_teardown_refuses_when_cascaded_adapter_still_has_scripts(
    cascaded_adapter, action
):
    """停用 / 卸载上游时连带的专项名下还有托管：整体拒绝，原因列出专项和托管数，什么都不动。"""
    from app.plugin.errors import PluginPrecheckError

    env = cascaded_adapter
    manager, records, scripts = env.manager, env.records, env.scripts
    uid = scripts.add(records["cascade_c"]._plugin.decl.script_type)
    await scripts.commit()
    before = {name: record._plugin for name, record in records.items()}
    with pytest.raises(PluginPrecheckError) as caught:
        await getattr(manager, action)(records["cascade_a"])
    assert "`cascade_c`（1 个托管、0 张计划表）" in caught.value.message
    assert caught.value.payload == {
        "inUse": [{"plugin": "cascade_c", "scripts": 1, "plans": 0}]
    }
    assert uid in [entry.uid for entry in scripts.values()]
    assert all(record._plugin is before[name] for name, record in records.items())
    assert all(record.info.state == PluginState.ENABLED for record in records.values())

    # 重载不删数据，照常放行；删掉托管之后停用照旧连带停用下游。
    await manager.reload(records["cascade_a"])
    assert records["cascade_c"].info.state == PluginState.ENABLED
    scripts.remove(uid)
    await scripts.commit()
    assert await manager.disable(records["cascade_a"]) == {"cascade_c": {}}
    assert records["cascade_c"].info.state == PluginState.DISABLED


@pytest.mark.asyncio
async def test_disable_refuses_when_cascaded_adapter_only_has_plans(
    cascaded_adapter, monkeypatch
):
    """连带的专项名下没有托管、只有计划表时同样拒绝。"""
    from app.plugin.errors import PluginPrecheckError

    env = cascaded_adapter
    adapter = env.records["cascade_c"]._plugin
    monkeypatch.setattr(adapter, "plan_type", env.plan_type)
    uid = env.plans.add(env.plan_type)
    await env.plans.commit()
    try:
        with pytest.raises(PluginPrecheckError) as caught:
            await env.manager.disable(env.records["cascade_a"])
        assert "`cascade_c`（0 个托管、1 张计划表）" in caught.value.message
        assert env.records["cascade_c"].info.state == PluginState.ENABLED
    finally:
        env.plans.remove(uid)
        await env.plans.commit()
        monkeypatch.setattr(adapter, "plan_type", None)


async def _execute_confirmed_plan(tmp_path, plan):
    """复用已通过两轮检查的真实登记和三目录基线，不替换生命周期实现。"""
    import json

    from app.config import config_manager
    from app.core.operation_backup import inventory, source_digest
    from app.core.operation_restore import _active_path
    from app.core.plugin.batch_lifecycle import run_batch

    op = plan["operationId"]
    await run_batch(plan, execute=False)
    await config_manager.flush()
    active = _active_path(tmp_path)
    active.parent.mkdir(parents=True, exist_ok=True)
    active.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "handoffProtocol": 1,
                "writer": "electron",
                "operationId": op,
                "stage": "handoff_pending",
                "kind": "online_plugin_batch",
                "lock": {"sha256": plan["lock"]},
                "pluginBatch": {"lifecycle": plan},
                "backup": {
                    "lifecycle": True,
                    "directories": ["config", "data"],
                    "beforeDigest": source_digest(inventory(tmp_path)),
                },
            }
        )
    )
    return await run_batch(plan, execute=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("remove", [False, True])
async def test_batch_lifecycle(cascade_plugins, monkeypatch, tmp_path, remove):
    """同一张旧依赖图只拆一次，重启语境和正式卸载均以已确认计划为准。"""
    import json

    import app.core
    from app.config import config_manager
    from app.core.operation_backup import inventory, source_digest
    from app.core.operation_restore import _active_path
    from app.core.plugin.batch_lifecycle import finalize_batch, plan_batch, run_batch
    from app.plugin.types import LifecycleContext

    manager, records = await cascade_plugins(
        {"cascade_a": (), "cascade_b": ("cascade_a",)}
    )
    monkeypatch.setattr(app.core, "Plugin", manager)
    config_manager.register_root(
        app.core.Config.plugin_registry, tmp_path / "config/plugin_registry.yaml"
    )
    monkeypatch.setenv("AUTO_MAS_APP_ROOT", str(tmp_path))
    await manager.enable(records["cascade_b"])
    for name, record in records.items():
        record.info.source = "installed"
        record.info.is_local = False
        record.info.version = "1.0"
        record.info.package_name = name.replace("_", "-")
        await record.commit()
    events = []
    plugin = records["cascade_a"]._plugin
    downstream = records["cascade_b"]._plugin
    stop = downstream.on_disable

    async def release_bindings():
        service = downstream.services.require("cascade_a")
        with pytest.raises(PluginBusyError):
            await asyncio.create_task(service())
        assert await service() is plugin
        await stop()

    monkeypatch.setattr(downstream, "on_disable", release_bindings)

    async def unloaded():
        events.append(list(plugin.events))

    monkeypatch.setattr(plugin, "on_unload", unloaded)
    op = "01K9T1B000A1B2C3D4E5F6G7H8"
    plan = plan_batch(
        op,
        "instance",
        "a" * 64,
        {"cascade-b": "1.0"} if remove else {"cascade-a": "2.0", "cascade-b": "1.0"},
        ["cascade_a"] if remove else [],
        {},
    )
    assert [(row["name"], row["action"]) for row in plan["items"]] == [
        ("cascade_b", "cascade"),
        ("cascade_a", "unload" if remove else "reload"),
    ]
    result = await _execute_confirmed_plan(tmp_path, plan)
    active = _active_path(tmp_path)
    assert result["success"], result
    assert await run_batch(plan, execute=True) == result
    assert records["cascade_b"].info.pending_context == {
        "operation_id": op,
        "context": LifecycleContext.RELOAD_CASCADE.value,
    }
    if remove:
        assert events == [["enable", "disable"]]
        assert app.core.Config.plugin_registry.by_name("cascade_a") is None
    else:
        assert not events
        assert (
            records["cascade_a"].info.pending_context["context"]
            == LifecycleContext.RELOAD.value
        )
    finalize_batch(tmp_path)
    receipt = json.loads((active.parent / op / "lifecycle.json").read_bytes())
    assert receipt["postDigest"] == source_digest(inventory(tmp_path))
    if not remove:
        assert op in (tmp_path / "config/plugin_registry.yaml").read_text(
            encoding="utf8"
        )
        manager._verifying_batch = op
        contexts = []

        async def pre_enable(self):
            contexts.append((self.record.info.plugin_name, self.lifecycle_context))

        for record in records.values():
            monkeypatch.setattr(record._plugin_cls, "pre_enable", pre_enable)
        await manager.enable(records["cascade_b"])
        assert dict(contexts) == {
            "cascade_a": LifecycleContext.RELOAD,
            "cascade_b": LifecycleContext.RELOAD_CASCADE,
        }
        assert all(
            not rec.info.pending_context and rec.info.state == PluginState.ENABLED
            for rec in records.values()
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_batch_requires_explicit_missing_package(
    cascade_plugins, monkeypatch, enabled
):
    import app.core
    from app.core.plugin.batch_lifecycle import plan_batch
    from app.plugin.types import PluginCodeDrift

    manager, records = await cascade_plugins({"cascade_missing": ()})
    monkeypatch.setattr(app.core, "Plugin", manager)
    record = records["cascade_missing"]
    record.info.source = "installed"
    record.info.is_local = False
    record.info.package_name = "cascade-missing"
    record.info.code_drift = PluginCodeDrift.PACKAGE_REMOVED
    record.info.enabled = enabled
    await record.commit()
    base = ("01K9T1B000A1B2C3D4E5F6G7H8", "instance", "a" * 64)
    assert not plan_batch(*base, {}, [], {})["items"]
    targets = {"cascade-missing": "2.0"}
    with pytest.raises(ValueError, match="手动补装"):
        plan_batch(*base, targets, [], {})
    with pytest.raises(ValueError):
        plan_batch(*base, {}, ["cascade_missing"], {})
    with pytest.raises(ValueError, match="发行包不一致"):
        plan_batch(*base, targets, [], {"cascade_missing": "other"})
    plan = plan_batch(*base, targets, [], {"cascade_missing": "cascade-missing"})
    assert plan["enabled"] == {"cascade_missing": enabled}
    assert [(i["action"], i["uid"]) for i in plan["items"]] == [
        ("restore", str(record.uid))
    ]


@pytest.mark.asyncio
async def test_unload_disable_failure_cleans_leaf_once(cascade_plugins, monkeypatch):
    """嵌套停用失败只清理一次，外层不得误报为卸载失败。"""
    from app.plugin.types import LifecycleContext

    manager, records = await cascade_plugins({"cascade_leaf": ()})
    record = records["cascade_leaf"]
    await manager.enable(record)
    plugin = record._plugin
    plugin.fail_disable = True
    calls = []

    async def cleanup(during, ctx, exc):
        calls.append((during, ctx, str(exc)))

    monkeypatch.setattr(plugin, "on_fail_cleanup", cleanup)
    with pytest.raises(PluginOperationError, match="plugin disable failed"):
        await manager.unload(record, ctx=LifecycleContext.UNLOAD)
    assert calls == [
        (PluginState.DISABLING, LifecycleContext.UNLOAD, "plugin disable failed")
    ]


@pytest.mark.asyncio
async def test_batch_preserves_disabled_provider(cascade_plugins):
    manager, records = await cascade_plugins(
        {"cascade_a": (), "cascade_b": ("cascade_a",)}
    )
    provider = records["cascade_a"]
    provider.info.enabled = False
    manager._batch_disabled = {"cascade_a"}
    with pytest.raises(PluginOperationError, match="cascade_a.*用户停用"):
        await manager.enable(records["cascade_b"])
    assert not provider.info.enabled
    assert provider._plugin is None


@pytest.mark.asyncio
async def test_batch_timeout_reports_and_releases_gates(
    cascade_plugins, monkeypatch, tmp_path
):
    import app.core
    from app.core.plugin.batch_lifecycle import preview_blockers, run_batch
    from app.plugin.errors import PluginPrecheckError

    manager, records = await cascade_plugins({"cascade_a": ()})
    monkeypatch.setattr(app.core, "Plugin", manager)
    monkeypatch.setattr(app.core.Config, "work_path", tmp_path)
    monkeypatch.setattr("app.core.plugin.manager._PAUSE_DRAIN_TIMEOUT", 0.02)
    record = records["cascade_a"]
    await manager.enable(record)
    plugin = record._plugin
    calls = 0

    async def blocked():
        nonlocal calls
        calls += 1
        if calls == 2:
            return []
        await asyncio.Event().wait()

    monkeypatch.setattr(plugin, "teardown_blockers", blocked)
    plan = {
        "operationId": "01K9T1B000A1B2C3D4E5F6G7H8",
        "items": [{"action": "reload", "name": "cascade_a"}],
        "digest": "abc",
    }
    assert await preview_blockers(plan) == [
        {"plugin": "cascade_a", "reason": "拆卸占用检查超时"}
    ]
    with pytest.raises(PluginPrecheckError, match="超时"):
        await asyncio.wait_for(run_batch(plan, execute=False), timeout=2)
    assert calls == 3 and not manager._busy.locked()
    assert record._plugin is plugin and plugin.events == ["enable"]


@pytest_asyncio.fixture
async def installed_batch(cascade_plugins, monkeypatch, tmp_path):
    """用临时包走真实装载和服务登记，发行包版本由固定输入给出。"""
    import app.core
    from app.config import config_manager
    from app.core.plugin.batch_lifecycle import plan_batch

    monkeypatch.setenv("AUTO_MAS_APP_ROOT", str(tmp_path))
    config_manager.register_root(
        app.core.Config.plugin_registry, tmp_path / "config/plugin_registry.yaml"
    )

    async def prepare(
        dependencies, enabled, *, upgrades=(), removals=(), extensions=()
    ):
        manager, records = await cascade_plugins(dependencies, extensions=extensions)
        monkeypatch.setattr(app.core, "Plugin", manager)
        for name in enabled:
            await manager.enable(records[name])
        targets = {}
        for name, record in records.items():
            info = record.info
            info.source = "installed"
            info.is_local = False
            info.version = "1.0"
            info.package_name = name.replace("_", "-")
            await record.commit()
            if name not in removals:
                targets[info.package_name] = "2.0" if name in upgrades else "1.0"
        plan = plan_batch(
            "01K9T1B000A1B2C3D4E5F6G7H8",
            "instance",
            "a" * 64,
            targets,
            list(removals),
            {},
        )
        return manager, records, plan

    return prepare


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fault",
    [
        "pre_unload",
        "pre_reload",
        "pre_disable",
        "system_disable",
        "on_disable",
        "on_unload",
        "on_reload",
        "pre_enable",
        "on_enable",
        "system_enable",
        "system_rollback",
        "on_fail_cleanup",
    ],
)
async def test_batch_hook_failure_boundaries(
    installed_batch, monkeypatch, tmp_path, fault
):
    """旧端失败不继续卸载；新端失败不发布服务。清理错误不能取代叶子错误。"""
    from app.core.plugin.batch_lifecycle import run_batch
    from app.plugin.types import LifecycleContext

    name = "batch_probe"
    restoring = fault in {"pre_enable", "on_enable", "system_enable"}
    reload = restoring or fault in {"pre_reload", "on_reload"}
    manager, records, plan = await installed_batch(
        {name: (), "later": ()},
        [name, "later"],
        upgrades=[name] if reload else [],
        removals=["later"] if reload else [name, "later"],
        extensions=[name],
    )
    record = records[name]
    cls = record._plugin_cls
    later = records["later"]._plugin
    cleanups = []
    primary = "on_disable" if fault in {"system_rollback", "on_fail_cleanup"} else fault

    async def fail(self):
        raise RuntimeError("injected " + primary)

    def cleanup(hook):
        async def execute(self, during, ctx, exc):
            cleanups.append((hook, during, ctx, str(exc)))
            if hook == fault:
                raise RuntimeError("secondary " + hook)

        return execute

    monkeypatch.setattr(cls, primary, fail)
    for hook in ("system_rollback", "on_fail_cleanup"):
        monkeypatch.setattr(cls, hook, cleanup(hook))
    result = await _execute_confirmed_plan(tmp_path, plan)
    if restoring:
        assert result["success"], result
        manager._verifying_batch = plan["operationId"]
        with pytest.raises(
            (RuntimeError, PluginOperationError), match="injected " + primary
        ):
            await manager.enable(record)
        assert record._plugin is None and record.info.state != PluginState.ENABLED
        assert record.info.pending_context["context"] == LifecycleContext.RELOAD.value
    else:
        assert not result["success"] and "injected " + primary in result["error"]
        assert [(row["name"], row["status"]) for row in result["items"]] == [
            (name, "failed"),
            ("later", "pending"),
        ]
        assert records["later"]._plugin is later and later.events == ["enable"]
        assert await run_batch(plan, execute=True) == result
        if primary != fault:
            assert any("secondary " + fault in msg for msg in result["cleanupErrors"])
    if primary in {"pre_unload", "pre_reload", "pre_enable"}:
        assert not cleanups
        return
    stage = {
        "pre_disable": PluginState.UNLOADING,
        "on_unload": PluginState.UNLOADING,
        "on_reload": PluginState.RELOADING,
        "on_enable": PluginState.ENABLING,
        "system_enable": PluginState.ENABLING,
    }.get(primary, PluginState.DISABLING)
    context = LifecycleContext.RELOAD if reload else LifecycleContext.UNLOAD
    assert cleanups == [
        (hook, stage, context, "injected " + primary)
        for hook in ("system_rollback", "on_fail_cleanup")
    ]


@pytest.mark.asyncio
async def test_batch_shared_downstream_and_inactive_plugins(
    installed_batch, monkeypatch, tmp_path
):
    """两个上游同时升级，共用下游仅重载一次。独立停用项不构造实例。"""
    import app.core
    from app.plugin.types import LifecycleContext

    path = tmp_path / "config/plugins/unused.yaml"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(b"probe: true\n")
    manager, records, plan = await installed_batch(
        {
            "left": (),
            "right": (),
            "middle": ("left", "right"),
            "leaf": ("middle",),
            "paused": (),
            "unused": (),
        },
        ["leaf"],
        upgrades=["left", "right", "paused"],
        removals=["unused"],
    )

    def unexpected(*args, **kwargs):
        pytest.fail("停用项不应构造实例")

    for name in ("paused", "unused"):
        monkeypatch.setattr(records[name]._plugin_cls, "__init__", unexpected)
    result = await _execute_confirmed_plan(tmp_path, plan)
    assert result["success"], result
    order = [step["name"] for step in result["items"]]
    assert len(order) == len(set(order)) == 6
    assert (
        order.index("leaf")
        < order.index("middle")
        < min(order.index("left"), order.index("right"))
    )
    assert (
        next(s for s in result["items"] if s["name"] == "unused")["unloadHook"]
        == "not_mounted"
    )
    assert (
        not path.exists() and app.core.Config.plugin_registry.by_name("unused") is None
    )
    assert (
        not records["paused"].info.enabled
        and not records["paused"].info.pending_context
    )
    restored = []

    async def enabled(self):
        restored.append((self.record.info.plugin_name, self.lifecycle_context))

    for name in ("left", "right", "middle", "leaf"):
        monkeypatch.setattr(records[name]._plugin_cls, "on_enable", enabled)
    manager._verifying_batch = plan["operationId"]
    await manager.enable(records["leaf"])
    assert {n for n, _ in restored[:2]} == {"left", "right"}
    assert [n for n, _ in restored[2:]] == ["middle", "leaf"]
    assert [ctx for _, ctx in restored] == [LifecycleContext.RELOAD] * 2 + [
        LifecycleContext.RELOAD_CASCADE
    ] * 2
    assert all(not records[n].info.pending_context for n, _ in restored)


@pytest.mark.asyncio
async def test_batch_confirmation_binds_config_and_plugin_identity(
    installed_batch, tmp_path, monkeypatch
):
    """即便清理条目数量相同，替换文件内容或版本也须重新确认。"""
    from fastapi import HTTPException

    from app.api.core import BatchLifecycleIn, batch_lifecycle
    from app.core import ChangeGate
    from app.core.change_drain import ActiveChange

    config = tmp_path / "config/plugins/selected.yaml"
    config.parent.mkdir(exist_ok=True)
    config.write_bytes(b"option: 1\n")
    _, records, plan = await installed_batch(
        {"selected": ()}, ["selected"], removals=["selected"]
    )
    owner = "operation:" + plan["operationId"]
    lease = ActiveChange(owner, "wait")
    monkeypatch.setattr(ChangeGate, "_active", lease)
    body = BatchLifecycleIn(
        **{
            k: plan[k]
            for k in ("operationId", "lock", "targets", "installs", "removals")
        },
        instanceId=ChangeGate.instance_id,
        ownerId=owner,
        leaseId=lease.lease_id,
        action="preview",
    )
    initial = await batch_lifecycle(body)
    assert len(initial["items"][0]["cleanup"]) == 1
    check = body.model_copy(update={"action": "check", "digest": initial["digest"]})
    assert (await batch_lifecycle(check))["digest"] == initial["digest"]
    config.write_bytes(b"option: 2\n")
    with pytest.raises(HTTPException) as changed:
        await batch_lifecycle(check)
    assert changed.value.detail["code"] == "PLAN_CHANGED"
    config.write_bytes(b"option: 1\n")
    record = records["selected"]
    record.info.version = "1.1"
    await record.commit()
    with pytest.raises(HTTPException) as changed:
        await batch_lifecycle(check)
    assert changed.value.detail["code"] == "PLAN_CHANGED"
    assert record._plugin.events == ["enable"] and config.is_file()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario", ["stable", "interrupted", "replace", "missing_root"]
)
async def test_batch_exit_digest_reuses_only_valid_snapshot(
    installed_batch, tmp_path, monkeypatch, scenario
):
    import json
    import os

    from app.core.operation_backup import inventory, source_digest
    from app.core.operation_restore import _active_path
    from app.core.plugin.batch_lifecycle import (
        BatchReservation,
        finalize_batch,
        run_batch,
    )

    class Confirmed(BatchReservation):
        async def _run(self):
            return await run_batch(self.plan, execute=True, reservation=self)

    _, _, plan = await installed_batch({"probe": ()}, ["probe"], upgrades=["probe"])
    op = plan["operationId"]
    from app.core.operation_backup import BackupSnapshot

    stable = tmp_path / "config/old"
    stable.parent.mkdir(exist_ok=True)
    stable.write_bytes(b"abc")
    os.utime(stable, (1600000000, 1600000000))
    state = tmp_path / "data/plugin-state"
    state.mkdir(parents=True)
    (state / "value").write_bytes(b"before")
    recent = tmp_path / "config/new"
    recent.write_bytes(b"one")
    stamp = recent.stat()
    active = _active_path(tmp_path)
    active.parent.mkdir(parents=True, exist_ok=True)
    job = Confirmed(plan, "owner", "lease", BackupSnapshot())
    published = await asyncio.wait_for(job.ready, timeout=10)
    archive = tmp_path / published["backup"]["archivePath"]
    saved_archive = archive.read_bytes()
    active.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "handoffProtocol": 1,
                "writer": "electron",
                "operationId": op,
                "stage": "handoff_pending",
                "kind": "online_plugin_batch",
                "lock": {"sha256": plan["lock"]},
                "pluginBatch": {"lifecycle": plan},
                "backup": {
                    "lifecycle": True,
                    "directories": published["backup"]["directories"],
                    "beforeDigest": published["sourceDigest"],
                },
            }
        )
    )
    original = Path.open
    reads = []

    def observe(path, *args, **kwargs):
        if path.absolute() == stable:
            reads.append(stable)
        return original(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", observe)
        job.decision.set_result(True)
        assert (await job.worker)["success"]
        recent.write_bytes(b"two")
        os.utime(recent, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        if scenario == "replace":
            state.rename(tmp_path / "previous")
            state.mkdir()
            (state / "value").write_bytes(b"after")
        elif scenario == "missing_root":
            state.parent.rename(tmp_path / "previous")
        elif scenario == "interrupted":
            saved = active.read_bytes()
            active.unlink()
            finalize_batch(tmp_path)
            active.write_bytes(saved)
        monkeypatch.chdir(tmp_path)
        finalize_batch(Path("."))
        assert reads == ([] if scenario == "stable" else [stable])
        reads.clear()
        first = json.loads((active.parent / op / "lifecycle.json").read_bytes())
        finalize_batch(tmp_path)
        assert reads == [stable]
    assert archive.read_bytes() == saved_archive
    assert first["postDigest"] == source_digest(inventory(tmp_path))
    receipt = json.loads((active.parent / op / "lifecycle.json").read_bytes())
    assert receipt["postDigest"] == source_digest(inventory(tmp_path))
