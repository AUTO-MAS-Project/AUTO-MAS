"""装配任务运行时，执行插件声明的同一个 L3 入口。"""

from __future__ import annotations

import asyncio
import os
import sys
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING
from uuid import UUID

from app.execution_session.errors import SessionUnsupported
from app.execution_session.protocol import Frame, Reader, Writer
from app.task.runtime.services import (
    WorkerPlugin,
    WorkerServices,
    bind_account_leases,
    install_worker_services,
)

from .clients import (
    Accounts,
    Bridge,
    HistorySession,
    Maintenance,
    Notifications,
    WorkerDownloads,
)
from .outcome import terminal
from .plugins import _enable_worker_plugin, _import_plugin_class, service_plan

if TYPE_CHECKING:
    from app.execution_session.child_session.worker_diagnostics import QueuedWorkerLog
    from app.task.user_expander import UserExpander


def _build_worker_config(request: Frame) -> SimpleNamespace:
    from app.utils.common.environment import state_directory

    paths = request["paths"]
    resolved = {k: Path(v) for k, v in paths.items()}
    source_root = resolved["source_root"]
    work_path = resolved["work_path"]
    proxy = request.get("proxy")
    attrs: dict[str, object] = {
        "source_path": source_root,
        "config_path": work_path / "config",
        "resource_path": source_root / "res",
        "cache_path": work_path / "cache",
        "state_path": state_directory(work_path),
        "backup_path": work_path / "backup",
        "temp_path": work_path / "temp",
        "debug_path": work_path / "debug",
        **resolved,
        "VERSION": request.get("version", ""),
        "proxy": proxy,
        "proxy_url": proxy,
        # 子执行器只持有当前托管，不具备全量托管配置视图，禁止触发全局维护清理。
        "managed_configs_loaded": lambda: False,
        "script_config_loaded_intact": lambda: False,
    }
    return SimpleNamespace(**attrs)


def _required_view(source: Frame, name: str) -> Frame:
    """Require a host-issued view instead of constructing a local fallback."""
    view = source.get(name)
    if not isinstance(view, dict) or not view.get("lease"):
        raise SessionUnsupported(f"宿主未提供配置租约：{name}")
    return view


async def run_request(
    request: Frame,
    reader: Reader,
    writer: Writer,
    *,
    log: QueuedWorkerLog | None = None,
) -> None:
    await serve(request, Bridge(reader, writer), log=log)


async def serve(
    request: Frame, bridge: Bridge, *, log: QueuedWorkerLog | None = None
) -> None:
    async def run() -> None:
        failure_type = None
        if log is not None:
            log("worker_business_started")
        try:
            from app.config.core.remote import worker_bridge

            with worker_bridge(lambda: bridge.config):
                await execute(request, bridge, log=log)
        except asyncio.CancelledError:
            result = terminal(None, True)
        except Exception as error:
            failure_type = type(error).__name__
            result = terminal(error, False)
        else:
            result = terminal(None, False)
        if log is not None:
            log(
                "worker_business_finished",
                code=result["code"],
                errorType=failure_type,
                parentDisconnected=bridge.disconnected,
            )
        if bridge.disconnected:
            return
        bridge.emit(result)

    await bridge.pump(run)


async def execute(
    request: Frame, bridge: Bridge, *, log: QueuedWorkerLog | None = None
) -> None:

    paths = request["paths"]
    sys.path[:] = request["import_roots"]
    from app.utils.common.log_flow.runtime_env import (
        restore_catalog,
        set_catalog_provider,
    )
    from app.utils.common.source_import import prefer_package_source

    # 对本次实际用到的本地源码插件复用源码优先查找器，避免捡到上一代旧字节码缓存。
    for local_plugin in request.get("local_plugins") or ():
        prefer_package_source(local_plugin["name"], Path(local_plugin["import_root"]))
    os.chdir(paths["cwd"])
    config = _build_worker_config(request)
    history_session = HistorySession(bridge)
    worker_plugin = WorkerPlugin()
    # 子执行器只使用本轮宿主下发的授权目录；快照缺失或非法时固定返回 None，不得回退宿主注册表。
    catalog = restore_catalog(request.get("plugin_imports"))
    set_catalog_provider(lambda _names=None: catalog)
    install_worker_services(
        WorkerServices(
            config=config,
            publisher=bridge,
            history=history_session,
            notify=Notifications(bridge),
            game_manager=None,
            game_maintenance=Maintenance(bridge),
            downloads=WorkerDownloads(bridge),
            plugin=worker_plugin,
        )
    )
    from app.config import ConfigCollection, config_manager
    from app.core import BackgroundTaskManager, GameManager
    from app.execution_session.services import bind_execution_session
    from app.models.config import GlobalConfig, ScriptEntry
    from app.models.config.game import GameEntry
    from app.models.config.plan import PlanEntry
    from app.models.task import TaskMode
    from app.plugin.execution import build_expander
    from app.plugin.services import ServiceRegistry
    from app.task.game import acquire_configured_device
    from app.task.user_expander import _automatic_task_config
    from app.utils.common.process.scope import TaskProcessScope, current_process_scope

    from . import mirror
    from .games import mount_client

    service_registry = ServiceRegistry()
    worker_plugin.bind_registry(service_registry)

    from app.config.core.remote import transaction_bridge

    from .config_client import ConfigClient

    config_client = ConfigClient(bridge)
    config_client.epoch = request["config_session"]
    config.setting = config_client.mount(
        cls=GlobalConfig, view=_required_view(request, "setting_view")
    )

    config.GameConfig = ConfigCollection.build([GameEntry], name="games")
    config.PlanConfig = ConfigCollection.build([PlanEntry], name="PlanConfig")
    config.ScriptConfig = ConfigCollection.build([ScriptEntry], name="ScriptConfig")

    if log is not None:
        log("worker_plugin_import_started")
    plugin = _import_plugin_class(request["module"])
    if log is not None:
        log("worker_plugin_imported")
    decl = plugin.decl
    if decl is None or TaskMode.AUTO_PROXY not in decl.supported_modes:
        raise SessionUnsupported("子执行器加载的插件不支持自动代理")
    tree = request["tree"]
    if plugin.script_type_key != tree["info"]["script_type"]:
        raise SessionUnsupported("插件类型与托管不符")
    worker_plugin.register_script_decl(decl)
    # 专项声明只用于解析宿主返回的类型。挂载集合不在执行器内激活、加类型或提交。
    views = request.get("collections", {})
    for name, entry_type in (
        ("GameConfig", None),
        ("PlanConfig", decl.plan_type),
        ("ScriptConfig", decl.script_type),
    ):
        root = getattr(config, name)
        config_client.bind(root, _required_view(views, name), entry_type=entry_type)
    refs = {
        "PlanConfig": config.PlanConfig,
        "games": config.GameConfig,
        "ScriptConfig": config.ScriptConfig,
    }
    for model in (decl.script_type, decl.user_type):
        model.related_config = dict(refs)

    assembled_plugins: list[tuple[str, object, object]] = []
    max_ops = max(1, int(config.setting.plugin.max_operations))
    service_specs = list(request.get("service_plugins") or ())
    scope = TaskProcessScope()
    token = current_process_scope.set(scope)
    ticket = None
    config_scope = ExitStack()
    if "config_session" in request:
        config_scope.callback(
            transaction_bridge.reset, transaction_bridge.set(config_client)
        )
    try:
        await mount_client(request["game"], client=config_client, scope=config_scope)
        for name, cls in service_plan(plugin, request, service_specs):
            assembled_plugins.append(
                await _enable_worker_plugin(
                    name=name,
                    plugin_cls=cls,
                    configs=request.get("plugin_configs", {}),
                    service_registry=service_registry,
                    worker_plugin=worker_plugin,
                    max_operations=max_ops,
                )
            )

        entry = config_client.mount(
            cls=decl.script_type,
            view=_required_view(request, "script_view"),
            parent=config.ScriptConfig,
        )
        config_scope.enter_context(
            bind_account_leases(Accounts(bridge, decl.user_type, script_entry=entry))
        )
        _task, script = mirror.restore(tree, config_client)
        config_scope.enter_context(_automatic_task_config(entry, _task.mode))
        from pydantic import TypeAdapter

        from app.services.common.update.prefetch import (
            PREFETCH_PATHS_KEY,
            prefetch_paths,
        )

        prefetch_paths.set(
            TypeAdapter(dict[str, str]).validate_python(
                script.info.params.get(PREFETCH_PATHS_KEY, {})
            )
        )
        device = None
        if game := request["game"]:
            ticket, device = await acquire_configured_device(
                entry,
                subscriber_id=_task.uid,
                usage=script.info.name,
                reserved=(UUID(game["uid"]), UUID(game["device_id"])),
            )

        async def run_expander() -> UserExpander:
            # 构造时暂存的赋值归当前 Task。与主桌面一致，由同一 Task 进入 check 和主流程。
            expander = build_expander(decl, script, entry, device=device)
            expander.history = history_session
            if log is not None:
                log("worker_task_started")
            try:
                await expander.run()
            except asyncio.CancelledError:
                # 保留准入与收尾结果，在资源释放后通知宿主取消。
                expander.cancelled = True
            return expander

        from app.execution_session.child_session.taskbar_guard import monitor

        config_scope.enter_context(
            bind_execution_session(script.info.execution_session.kind)
        )
        run = asyncio.create_task(run_expander())
        stop = asyncio.create_task(bridge.stop.wait())
        try:
            with monitor(os.name == "nt", log):
                done, _ = await asyncio.wait(
                    [run, stop], return_when=asyncio.FIRST_COMPLETED
                )
                if run not in done:
                    # 检查本身可能写配置。先取消持有宿主执行入口的任务，避免相互等待。
                    if config_client.holds_execution_gate():
                        run.cancel()
                    await scope.run_checks()
                    if not run.done() and not run.cancelling():
                        run.cancel()
                expander = await run
        finally:
            stop.cancel()
            if not run.done():
                run.cancel()
                await asyncio.gather(run, return_exceptions=True)
        # 账号准入由插件判定，主端据此决定是否允许执行队列完成后的电源操作。
        if script._plugin_has_admitted_user is not None:
            bridge.emit(
                {
                    "type": "account_admission",
                    "admitted": script._plugin_has_admitted_user,
                }
            )
        for user in script.users.values():
            if user._completion_details:
                bridge.emit(
                    {
                        "type": "details",
                        "uid": str(user.uid),
                        "lines": user._completion_details,
                    }
                )
    finally:
        try:
            if ticket is not None:
                await GameManager.unsubscribe(ticket)
        finally:
            try:
                current_process_scope.reset(token)
                await scope.force_close()
            finally:
                try:
                    service_registry.seal()
                    for name, instance, bg_group in reversed(assembled_plugins):
                        try:
                            await instance.on_teardown()
                        except Exception:
                            pass
                        service_registry.unregister_owner(name)
                        try:
                            await BackgroundTaskManager.unregister_group(bg_group)
                        except Exception:
                            pass
                finally:
                    config_scope.close()
    # 执行器退出只保存自身的运行数据。专项显式调用 flush 时才通过桥接保存宿主配置。
    await config_manager.flush()
    if expander.error:
        raise expander.error
    if expander.cancelled:
        raise asyncio.CancelledError
