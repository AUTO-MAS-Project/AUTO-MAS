"""本地子执行器入口。标准输入输出由父进程独占，第三方打印转到标准错误。"""

from __future__ import annotations

import asyncio
import os
import sys
from contextlib import ExitStack
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING
from uuid import uuid4

from .errors import SessionUnsupported
from .protocol import VERSION, Frame, Reader, Writer, encode, receive, terminal
from .rpc_bridge import (
    Accounts,
    Bridge,
    HistorySession,
    Maintenance,
    Notifications,
    WorkerDownloads,
)
from .services import WorkerPlugin, WorkerServices, install_worker_services

if TYPE_CHECKING:
    from .child_session.worker_diagnostics import QueuedWorkerLog


def _build_worker_config(request: Frame) -> SimpleNamespace:
    paths = request["paths"]
    resolved = {k: Path(v) for k, v in paths.items()}
    source_root = resolved["source_root"]
    work_path = resolved["work_path"]
    proxy = request.get("proxy")
    attrs: dict[str, object] = {
        "source_path": source_root,
        "config_path": work_path / "config",
        "resource_path": source_root / "res",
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


def _import_plugin_class(spec: str) -> type:
    module, _, name = spec.partition(":")
    return getattr(import_module(module), name or "PLUGIN")


async def _enable_worker_plugin(
    *,
    name: str,
    plugin_cls: type,
    config_payload: Frame | None,
    configs: Frame,
    service_registry: object,
    worker_plugin: WorkerPlugin,
    max_operations: int,
) -> tuple[str, object, object]:
    from app.core import BackgroundTaskManager

    plugin_config = None
    config_cls = getattr(plugin_cls, "config_class", None)
    if config_cls is not None:
        managed = configs.get(name)
        from .config_client import ConfigClient

        if managed and (client := ConfigClient.current()) is not None:
            plugin_config = client.mount(
                cls=config_cls, view=managed["view"], snapshot=managed["snapshot"]
            )
        else:
            plugin_config = config_cls.build(payload=config_payload or {})
            await plugin_config.activate()
    instance = plugin_cls(config=plugin_config)
    bg_group = BackgroundTaskManager.register_group(
        f"worker-plugin:{name}:{uuid4()}",
        max_running=max_operations,
        max_retained=max_operations,
    )
    try:
        instance.bind_background_tasks(bg_group)
        instance.bind_services(worker_plugin.services)
        await instance.pre_enable()
        await instance.on_enable()
        for service_name, method_name in (
            getattr(instance, "provides_services", None) or {}
        ).items():
            method = getattr(instance, method_name, None)
            if callable(method):
                service_registry.register(service_name, method, owner=name)
    except BaseException:
        service_registry.unregister_owner(name)
        await BackgroundTaskManager.unregister_group(bg_group)
        raise
    return name, instance, bg_group


async def execute(
    request: Frame, bridge: Bridge, *, log: QueuedWorkerLog | None = None
) -> None:
    paths = request["paths"]
    sys.path[:] = request["import_roots"]
    from app.utils.common.log_flow.runtime_env import restore_catalog
    from app.utils.common.source_import import prefer_package_source

    # 对本次实际用到的本地源码插件复用源码优先查找器，避免捡到上一代旧字节码缓存。
    for local_plugin in request.get("local_plugins") or ():
        prefer_package_source(local_plugin["name"], Path(local_plugin["import_root"]))
    os.chdir(paths["cwd"])
    config = _build_worker_config(request)
    history_session = HistorySession(bridge)
    worker_plugin = WorkerPlugin()
    install_worker_services(
        WorkerServices(
            config=config,
            publisher=bridge,
            history=history_session,
            notify=Notifications(bridge, request["global_statistics"]),
            game_manager=None,
            game_maintenance=Maintenance(bridge),
            downloads=WorkerDownloads(bridge),
            plugin=worker_plugin,
            plugin_imports=restore_catalog(request.get("plugin_imports")),
        )
    )
    from app.config import ConfigCollection, config_manager
    from app.config.core.collection import CollectionOrderItem
    from app.core import BackgroundTaskManager, GameManager
    from app.models.config import GlobalConfig, ScriptEntry
    from app.models.config.game import GameEntry
    from app.models.config.plan import PlanEntry
    from app.models.notification.report_view import mount_task_policy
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
    if "config_session" in request:
        config_client.epoch = request["config_session"]
        bridge.on_change = config_client.changed
    if view := request.get("setting_view"):
        config.setting = config_client.mount(
            cls=GlobalConfig, view=view, snapshot=request["setting"]
        )
    else:
        config.setting = GlobalConfig.build(payload=request.get("setting") or {})
        await config.setting.activate()

    config.GameConfig = ConfigCollection.build([GameEntry], name="games")
    await config.GameConfig.activate()
    config.PlanConfig = ConfigCollection.build([PlanEntry], name="PlanConfig")
    await config.PlanConfig.activate()
    config_client.plans = config.PlanConfig
    config.ScriptConfig = ConfigCollection.build([ScriptEntry], name="ScriptConfig")
    await config.ScriptConfig.activate()

    if log is not None:
        log("worker_plugin_import_started")
    plugin = _import_plugin_class(request["module"])
    if log is not None:
        log("worker_plugin_imported")
    decl = plugin.decl
    tree = request["tree"]
    if plugin.script_type_key != tree["info"]["script_type"]:
        raise SessionUnsupported("插件类型与托管不符")
    worker_plugin.register_script_decl(decl)
    from .rpc_bridge import mount_plans

    if decl.plan_type is not None:
        config.PlanConfig.add_type(decl.plan_type)
        await config.PlanConfig.commit()
    refs = {
        "PlanConfig": config.PlanConfig,
        "games": config.GameConfig,
        "ScriptConfig": config.ScriptConfig,
    }
    for model in (decl.script_type, decl.user_type):
        model.related_config = dict(refs)
    await mount_plans(
        request["plans"],
        decl.plan_type,
        views=request.get("plan_views"),
        client=config_client,
    )

    assembled_plugins: list[tuple[str, object, object]] = []
    max_ops = max(1, int(config.setting.plugin.max_operations))
    service_specs = list(request.get("service_plugins") or ())
    script_uses_services = bool(
        getattr(plugin, "requires", ())
        or getattr(plugin, "wants", ())
        or getattr(plugin, "provides_services", None)
    )
    scope = TaskProcessScope()
    token = current_process_scope.set(scope)
    ticket = None
    config_scope = ExitStack()
    if "config_session" in request:
        config_scope.callback(
            transaction_bridge.reset, transaction_bridge.set(config_client)
        )
    try:
        await mount_client(request["game"], scope=config_scope)
        for item in service_specs:
            if item.get("phase", "before") != "before":
                continue
            assembled_plugins.append(
                await _enable_worker_plugin(
                    name=item["name"],
                    plugin_cls=_import_plugin_class(item["module"]),
                    config_payload=item.get("config"),
                    configs=request.get("plugin_configs", {}),
                    service_registry=service_registry,
                    worker_plugin=worker_plugin,
                    max_operations=max_ops,
                )
            )
        if script_uses_services:
            assembled_plugins.append(
                await _enable_worker_plugin(
                    name=request.get("plugin_name") or plugin.__name__,
                    plugin_cls=plugin,
                    config_payload=None,
                    configs=request.get("plugin_configs", {}),
                    service_registry=service_registry,
                    worker_plugin=worker_plugin,
                    max_operations=max_ops,
                )
            )
        for item in service_specs:
            if item.get("phase", "before") != "after":
                continue
            assembled_plugins.append(
                await _enable_worker_plugin(
                    name=item["name"],
                    plugin_cls=_import_plugin_class(item["module"]),
                    config_payload=item.get("config"),
                    configs=request.get("plugin_configs", {}),
                    service_registry=service_registry,
                    worker_plugin=worker_plugin,
                    max_operations=max_ops,
                )
            )

        config.ScriptConfig.add_type(decl.script_type)
        await config.ScriptConfig.commit()
        payload = mount_task_policy(request["config"], request.get("report_policy"))
        if "config_session" in request:
            entry = config_client.mount(
                cls=decl.script_type,
                view=request["script_view"],
                snapshot=payload,
                parent=config.ScriptConfig,
            )
        else:
            entry = decl.script_type.build(
                uid=tree["info"]["script_id"],
                payload=payload,
                parent=config.ScriptConfig,
            )
            await entry.activate()
        # 仅内存挂载当前托管，避免触发 ScriptConfig 的增删信号或落盘。
        config.ScriptConfig.data[entry.uid] = entry
        config.ScriptConfig.order.append(
            CollectionOrderItem(uid=entry.uid, type=decl.script_type.__name__)
        )
        _task, script = await mirror.restore(tree)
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
        # 集合父引用及信号接收器均为弱引用，保留到执行完毕。
        _observer = mirror.observe(script, bridge.emit)
        ticket, device = await acquire_configured_device(
            entry, subscriber_id=_task.uid, usage=script.info.name
        )
        expander = decl.expander_class(script, entry, device=device)
        expander.history = history_session
        accounts = Accounts(bridge, decl.user_type, decl.plan_type, script_entry=entry)
        expander.account_scope = accounts.open
        expander.account_group_scope = accounts.group
        expander.account_game_scope = accounts.game
        expander.used_slots = accounts.used_slots
        if log is not None:
            log("worker_task_started")
        run = asyncio.create_task(expander.run())
        stop = asyncio.create_task(bridge.stop.wait())
        try:
            done, _ = await asyncio.wait(
                [run, stop], return_when=asyncio.FIRST_COMPLETED
            )
            if run not in done:
                callback = getattr(expander, "on_stop_requested", None)
                if callback:
                    callback()
                # 检查本身可能写配置。先让持有事务的任务退出，以免检查等到自己的锁。
                if any(caller.tx for caller in list(config_client.callers.values())):
                    run.cancel()
                await scope.run_checks()
                if not run.done() and not run.cancelling():
                    run.cancel()
            await asyncio.gather(run, return_exceptions=True)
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


async def serve(
    request: Frame, bridge: Bridge, *, log: QueuedWorkerLog | None = None
) -> None:
    async def run() -> None:
        failure_type = None
        if log is not None:
            log("worker_business_started")
        try:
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


async def start(
    reader: Reader, writer: Writer, *, log: QueuedWorkerLog | None = None
) -> None:
    # 分身使用 pythonw 启动，插件和日志模块导入前需要可写的标准流。
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    if sys.stdout is None:
        sys.stdout = sys.stderr

    if log is not None:
        log("worker_waiting_for_hello")
    hello = await receive(reader)
    if hello["type"] != "hello" or hello["version"] != VERSION:
        raise SessionUnsupported("执行协议版本不匹配")
    writer.write(
        encode(
            {
                "type": "ready",
                "version": VERSION,
                "token": hello["token"],
                "pid": os.getpid(),
            }
        )
    )
    await writer.drain()
    if log is not None:
        log("worker_ready_sent")
    request = await receive(reader)
    if request["type"] != "run":
        raise SessionUnsupported("未收到运行请求")
    if log is not None:
        log("worker_run_received")
    await serve(request, Bridge(reader, writer), log=log)


class Stdio:
    """本地验证用子进程通道。"""

    def __init__(self) -> None:
        self.reader = sys.stdin.buffer
        self.writer = sys.stdout.buffer
        sys.stdout = sys.stderr

    async def readexactly(self, size: int) -> bytes:
        data = await asyncio.to_thread(self.reader.read, size)
        if len(data) != size:
            raise EOFError
        return data

    def write(self, data: bytes) -> None:
        self.writer.write(data)

    async def drain(self) -> None:
        self.writer.flush()

    def close(self) -> None:
        self.writer.flush()


def main() -> None:
    import argparse

    from app.utils.common.process_env import sanitize_child_runtime_environment

    sanitize_child_runtime_environment()
    parser = argparse.ArgumentParser()
    parser.add_argument("--execution-worker", action="store_true", required=True)
    parser.add_argument("--pipe")
    parser.add_argument("--parent-pid", type=int)
    parser.add_argument("--session-id", type=int)
    parser.add_argument("--diagnostics", type=Path)
    parser.add_argument("--correlation")
    args = parser.parse_args()
    if args.pipe:
        from app.execution_session.child_session.launcher import connect_executor_pipe
        from app.execution_session.child_session.native import process_session

        from .child_session.diagnostics import DesktopLog, error_fields
        from .child_session.stream import PipeStream
        from .child_session.worker_diagnostics import QueuedWorkerLog

        log = None
        correlation = args.correlation or ""
        if (
            args.diagnostics is not None
            and len(correlation) == 32
            and all(character in "0123456789abcdef" for character in correlation)
        ):
            log = QueuedWorkerLog(
                DesktopLog(
                    args.diagnostics,
                    role="business-worker",
                    correlation=correlation,
                    sessionId=args.session_id,
                )
            )
            log("worker_entry_started", controllerPid=args.parent_pid)
        stage = "session_identity"
        stream = None
        try:
            if process_session(os.getpid()) != args.session_id:
                raise SessionUnsupported("子执行器会话不符")
            stage = "pipe_connect"
            stream = PipeStream(connect_executor_pipe(args.pipe, args.parent_pid))
            if log is not None:
                log("worker_pipe_connected")
            stage = "protocol"
            asyncio.run(start(stream, stream, log=log))
        except BaseException as error:
            if log is not None:
                log("worker_entry_failed", stage=stage, **error_fields(error))
            raise
        finally:
            if stream is not None:
                stream.close()
    else:
        stdio = Stdio()
        asyncio.run(start(stdio, stdio))


if __name__ == "__main__":
    main()
