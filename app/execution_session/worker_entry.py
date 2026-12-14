"""本地子执行器入口。标准输入输出由父进程独占，第三方打印转到标准错误。"""

import asyncio
import os
import sys
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace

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
from .services import WorkerServices, install_worker_services


async def execute(request: Frame, bridge: Bridge) -> None:
    paths = request["paths"]
    sys.path[:] = request["import_roots"]
    os.chdir(paths["cwd"])
    config = SimpleNamespace(**{k: Path(v) for k, v in paths.items()})
    install_worker_services(
        WorkerServices(
            config=config,
            publisher=bridge,
            history=bridge,
            notify=Notifications(bridge, request["global_statistics"]),
            game_manager=None,
            game_maintenance=Maintenance(bridge),
            downloads=WorkerDownloads(bridge),
        )
    )
    from app.config import ConfigCollection, config_manager
    from app.core import GameManager
    from app.models.config.game import GameEntry
    from app.models.config.plan import PlanEntry
    from app.task.game import acquire_configured_device
    from app.utils.common.process.scope import TaskProcessScope, current_process_scope

    from . import mirror
    from .games import mount_client

    config.GameConfig = ConfigCollection.build([GameEntry], name="games")
    await config.GameConfig.activate()
    config.PlanConfig = ConfigCollection.build([PlanEntry], name="PlanConfig")
    await config.PlanConfig.activate()
    module, _, name = request["module"].partition(":")
    plugin = getattr(import_module(module), name or "PLUGIN")
    decl = plugin.decl
    tree = request["tree"]
    if plugin.script_type_key != tree["info"]["script_type"]:
        raise SessionUnsupported("插件类型与托管不符")
    from .rpc_bridge import mount_plans

    if decl.plan_type is not None:
        config.PlanConfig.add_type(decl.plan_type)
        await config.PlanConfig.commit()
        for model in (decl.script_type, decl.user_type):
            model.related_config = {"PlanConfig": config.PlanConfig}
    await mount_plans(request["plans"], decl.plan_type)
    await mount_client(request["game"])
    entry = decl.script_type.build(
        uid=tree["info"]["script_id"], payload=request["config"]
    )
    await entry.activate()
    from .changes import RuntimeChanges

    script_changes = RuntimeChanges(entry, tree["script"], bridge)
    _task, script = await mirror.restore(tree)
    from pydantic import TypeAdapter

    from app.services.common.update.prefetch import PREFETCH_PATHS_KEY, prefetch_paths

    prefetch_paths.set(
        TypeAdapter(dict[str, str]).validate_python(
            script.info.params.get(PREFETCH_PATHS_KEY, {})
        )
    )
    # 集合父引用及信号接收器均为弱引用，保留到执行完毕。
    _observer = mirror.observe(script, bridge.emit)
    scope = TaskProcessScope()
    token = current_process_scope.set(scope)
    ticket = None
    try:
        ticket, device = await acquire_configured_device(
            entry, subscriber_id=_task.uid, usage=script.info.name
        )
        expander = decl.expander_class(script, entry, device=device)
        expander.history = HistorySession(bridge)
        accounts = Accounts(bridge, decl.user_type, decl.plan_type)
        expander.account_scope = accounts.open
        expander.account_group_scope = accounts.group
        expander.used_slots = accounts.used_slots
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
                await scope.run_checks()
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
        await config_manager.flush()
        if script_changes.failure:
            raise script_changes.failure
    finally:
        try:
            if ticket is not None:
                await GameManager.unsubscribe(ticket)
        finally:
            current_process_scope.reset(token)
            await scope.force_close()
    if expander.error:
        raise expander.error
    if expander.cancelled:
        raise asyncio.CancelledError


async def serve(request: Frame, bridge: Bridge) -> None:
    async def run() -> None:
        try:
            await execute(request, bridge)
        except asyncio.CancelledError:
            result = terminal(None, True)
        except Exception as error:
            result = terminal(error, False)
        else:
            result = terminal(None, False)
        if bridge.disconnected:
            return
        bridge.emit(result)
        await bridge.outbox.join()

    reader = asyncio.create_task(bridge.read())
    writer = asyncio.create_task(bridge.write())
    job = asyncio.create_task(run())
    try:
        done, _ = await asyncio.wait(
            [reader, writer, job], return_when=asyncio.FIRST_COMPLETED
        )
        if job in done:
            job.result()
        else:
            bridge.disconnect()
    finally:
        for task in (reader, writer, job):
            task.cancel()
        await asyncio.gather(reader, writer, job, return_exceptions=True)


async def start(reader: Reader, writer: Writer) -> None:
    # 分身使用 pythonw 启动，插件和日志模块导入前需要可写的标准流。
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    if sys.stdout is None:
        sys.stdout = sys.stderr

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
    request = await receive(reader)
    if request["type"] != "run":
        raise SessionUnsupported("未收到运行请求")
    await serve(request, Bridge(reader, writer))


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

    parser = argparse.ArgumentParser()
    parser.add_argument("--execution-worker", action="store_true", required=True)
    parser.add_argument("--pipe")
    parser.add_argument("--parent-pid", type=int)
    parser.add_argument("--session-id", type=int)
    args = parser.parse_args()
    if args.pipe:
        from app.execution_session.child_session.launcher import connect_executor_pipe
        from app.execution_session.child_session.native import process_session

        from .child_session.stream import PipeStream

        if process_session(os.getpid()) != args.session_id:
            raise SessionUnsupported("子执行器会话不符")
        stream = PipeStream(connect_executor_pipe(args.pipe, args.parent_pid))
        try:
            asyncio.run(start(stream, stream))
        finally:
            stream.close()
    else:
        stdio = Stdio()
        asyncio.run(start(stdio, stdio))


if __name__ == "__main__":
    main()
