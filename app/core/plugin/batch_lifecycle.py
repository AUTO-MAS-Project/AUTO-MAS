"""在线插件批次。旧进程只拆卸已确认的实例，发行包交给 Runtime。"""

import asyncio
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from packaging.utils import canonicalize_name
from packaging.version import Version

from app.config import UiVisibility, config_manager
from app.core.operation_backup import (
    BackupSnapshot,
    batch_digest,
    checkpoint_databases,
)
from app.core.operation_restore import _active_path, _record, check_location, hexdigest
from app.plugin.types import LifecycleContext, PluginCodeDrift, PluginState
from app.utils.common.log_flow.session import LogFlowSession


def fingerprint(value: object) -> str:
    wire = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(wire.encode()).hexdigest()


def _dedicated_file(record: Any) -> Path:
    from app.core import Config
    from app.plugin.types import PLUGIN_ID_PATTERN

    name = record.info.plugin_name
    if not PLUGIN_ID_PATTERN.fullmatch(name):
        raise ValueError("无效的插件配置路径")
    path = Config.config_path / "plugins" / f"{name}.yaml"
    check_location(path)
    if path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
        raise ValueError(f"{name} 配置文件归属不明")
    return path


def _authorized_entries(record: Any) -> list[dict[str, str]]:
    from app.core import Config
    from app.plugin.types import restricted_plugin_names

    info = record.info
    if (
        info.is_core
        or info.is_local
        or info.source != "installed"
        or info.plugin_name in restricted_plugin_names()
        or info.code_drift == PluginCodeDrift.PACKAGE_REMOVED
        or record._vis_uninstall() != UiVisibility.SHOW
    ):
        raise ValueError(f"{info.plugin_name} 不允许卸载，请核对保护状态和环境")
    result = []
    for kind, group in (
        ("script", Config.ScriptConfig),
        ("plan", Config.PlanConfig),
        ("game", Config.GameConfig),
        ("tool", Config.ToolConfig),
    ):
        for item in group.values():
            if type(item).__name__ != info.config_types.get(kind):
                continue
            if kind in ("script", "plan") or not record._plugin:
                raise ValueError(f"{info.plugin_name} 存在不可删除的配置引用")
            result.append(
                {
                    "type": kind,
                    "uid": str(item.uid),
                    "digest": fingerprint(item.model_dump(mode="json")),
                }
            )
    file = _dedicated_file(record)
    if file.exists():
        result.append(
            {"type": "config", "uid": str(record.uid), "digest": hexdigest(file)}
        )
    return result


def plan_batch(
    operation_id: str,
    instance: str,
    lock: str,
    targets: dict[str, str],
    removals: list[str],
    installs: dict[str, str],
) -> dict:
    """以锁定版本判定根项，按旧服务依赖进行一次后序遍历。"""
    from app.core import Config, Plugin

    registry = Config.plugin_registry
    removed = set(removals)
    if len(removed) != len(removals) or removed.intersection(installs):
        raise ValueError("插件批次选择冲突")
    roots = {}
    enabled = {}
    running = {}
    disabled = []
    missing = set()
    for record in registry.values():
        info = record.info
        name = info.plugin_name
        if info.source != "installed" or info.is_core or info.is_local:
            continue
        package = canonicalize_name(info.package_name)
        if name in installs and canonicalize_name(installs[name]) != package:
            raise ValueError(f"{name} 登记与目标发行包不一致")
        if info.state == PluginState.ENABLED:
            running[name] = {
                "package": package,
                "version": info.version,
                "uid": str(record.uid),
            }
        if not info.enabled and not info.auto_registered:
            disabled.append(name)
        if info.code_drift == PluginCodeDrift.PACKAGE_REMOVED:
            missing.add(name)
            if package in targets and name not in installs:
                raise ValueError(f"{name} 环境缺失，请先到插件市场手动补装")
            if name not in installs:
                continue
        enabled[name] = info.enabled
        if name in removed:
            if package in targets:
                raise ValueError(f"{name} 仍被目标环境依赖")
            roots[name] = "unload"
        elif package not in targets:
            raise ValueError(f"目标锁隐式移除了 {name}")
        elif name in missing:
            roots[name] = "restore"
        elif Version(targets[package]) != Version(info.version):
            roots[name] = "reload"
    if removed - roots.keys():
        raise ValueError("卸载对象缺失，请重新预览")
    for name, requested_package in installs.items():
        if canonicalize_name(requested_package) not in targets:
            raise ValueError(f"目标锁缺少 {name}")
        if registry.by_name(name) is None:
            roots[name] = "install"
    items: list[dict[str, Any]] = []
    visiting: set[str] = set()
    done: set[str] = set()

    def visit(name: str) -> None:
        if name in visiting:
            raise ValueError(f"旧插件服务依赖成环 {name}")
        if name in done:
            return
        visiting.add(name)
        record = registry.by_name(name)
        action = roots.get(name, "cascade")
        if record and action not in ("restore", "install"):
            for child in Plugin._downstream(record):
                if (
                    child.info.state == PluginState.ENABLED
                    or child.info.plugin_name in roots
                ):
                    visit(child.info.plugin_name)
        data = _authorized_entries(record) if action == "unload" else []
        items.append(
            {
                "name": name,
                "action": action,
                "mounted": bool(record and record._plugin is not None),
                "uid": str(record.uid) if record else None,
                "enabled": record.info.enabled if record else False,
                "state": record.info.state.value if record else None,
                "version": record.info.version if record else None,
                "cleanup": data,
            }
        )
        visiting.remove(name)
        done.add(name)

    for name in sorted(roots):
        visit(name)
    result = {
        "operationId": operation_id,
        "instanceId": instance,
        "lock": lock,
        "targets": targets,
        "installs": installs,
        "removals": removals,
        "items": items,
        "enabled": enabled,
        "running": running,
        "disabled": sorted(disabled),
    }
    return {**result, "digest": fingerprint(result)}


def _receipt_path(root: Path, operation_id: str) -> Path:
    path = _active_path(root).parent / operation_id / "lifecycle.json"
    check_location(path)
    return path


def _save(path: Path, value: dict) -> None:
    tmp = path.with_suffix(".tmp")
    check_location(tmp)
    with tmp.open("x", encoding="utf8") as stream:
        json.dump(value, stream, ensure_ascii=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp, path)


# 同一进程只保留最后一个成功批次。退出时先取走，回执缺失或状态变化也不遗留。
_pending_snapshots: dict[Path, tuple[str, BackupSnapshot]] = {}


def finalize_batch(root: Path) -> None:
    """在最后一次配置刷盘后生成独立退出证据，绝不重写原备份。"""
    pending = _pending_snapshots.pop(root.resolve(), None)
    path = _active_path(root)
    if not path.exists():
        return
    active = _record(path)
    if (
        active.get("kind") != "online_plugin_batch"
        or active.get("stage") != "handoff_pending"
    ):
        return
    if not active.get("backup", {}).get("lifecycle"):
        return
    snapshot = pending[1] if pending and pending[0] == active["operationId"] else None
    receipt = _receipt_path(root, active["operationId"])
    if not receipt.exists():
        return
    value = json.loads(receipt.read_bytes())
    if value.get("phase") == "prepared":
        return
    if value["digest"] != active["pluginBatch"]["lifecycle"]["digest"]:
        raise ValueError("插件操作回执不匹配")
    checkpoint_databases(root)
    value["postDigest"] = batch_digest(
        root, snapshot or BackupSnapshot.from_operation(active)
    )
    if not value["postDigest"]:
        raise ValueError("退出前数据库尚未停写")
    _save(receipt, value)


async def _execute_item(record: Any, action: str, operation_id: str) -> None:
    from app.core import Config, Plugin

    if action == "unload":
        from app.core.i18n import PluginResources

        name = record.info.plugin_name
        path = _dedicated_file(record)
        await Plugin.unload(
            record,
            held=True,
            ctx=LifecycleContext.UNLOAD,
            remove_record=False,
            planned=True,
        )
        check_location(path)
        path.unlink(missing_ok=True)
        Config.plugin_registry.remove(record.uid)
        await Config.plugin_registry.commit()
        await PluginResources.remove_package(name)
        return
    if record.info.state != PluginState.ENABLED:
        return
    ctx = (
        LifecycleContext.RELOAD
        if action == "reload"
        else LifecycleContext.RELOAD_CASCADE
    )
    record.info.lifecycle_context = ctx
    if action == "reload":
        record.info.state = PluginState.RELOADING
        await record.commit()
        try:
            await record._plugin.on_reload()
        except Exception as exc:
            await Plugin._fail_branch(
                record,
                fault=PluginState.FAULT_RUNTIME,
                during=PluginState.RELOADING,
                exc=exc,
                plugin=record._plugin,
            )
            raise
    await Plugin.disable(record, held=True, ctx=ctx)
    record.info.pending_context = {"operation_id": operation_id, "context": ctx.value}
    record.info.lifecycle_context = LifecycleContext.IDLE
    record.info.state = PluginState.DISABLED
    await record.commit()


class BatchFlushError(RuntimeError):
    """在线归档前未确认写盘，必须保持封口。"""


async def preview_blockers(plan: dict) -> list[dict[str, str]]:
    """只报告当前占用，实际执行仍独立复核两次。"""
    from app.core import Config, Plugin
    from app.plugin.errors import PluginPrecheckError

    records = []
    for item in plan["items"]:
        if item["action"] not in ("install", "restore"):
            record = Config.plugin_registry.by_name(item["name"])
            if record is None:
                raise ValueError("插件登记变化，请重新预览")
            records.append(record)
    try:
        await Plugin._precheck_teardown(records)
    except PluginPrecheckError as error:
        return (error.payload or {}).get("blockers", [])
    return []


class BatchReservation:
    """一次封口内由同一协程持有调用门和配置门，直到收齐执行决定或取消。"""

    def __init__(self, plan: dict, owner: str, lease: str, snapshot: BackupSnapshot):
        self.snapshot = snapshot
        self.plan = plan
        self.owner = owner
        self.lease = lease
        loop = asyncio.get_running_loop()
        self.ready = loop.create_future()
        self.decision = loop.create_future()
        self.worker = asyncio.create_task(self._run())

    async def _run(self):
        from app.core.change_drain import ChangeGate

        try:
            with ChangeGate.backup_window(self.owner):
                return await run_batch(self.plan, execute=True, reservation=self)
        except Exception as exc:
            if not self.ready.done():
                self.ready.set_exception(exc)
                return None
            raise
        finally:
            if not self.ready.done():
                self.ready.set_exception(ValueError("本操作已执行过，不能重新备份"))
            _reserved.pop(self.lease, None)

    async def publish(self, root: Path):
        from app.core.operation_backup import publish_backup

        try:
            await config_manager.flush()
        except Exception as error:
            raise BatchFlushError("配置刷盘未完成，请保留现场并修复") from error
        plan = self.plan
        current = plan_batch(
            plan["operationId"],
            plan["instanceId"],
            plan["lock"],
            plan["targets"],
            plan["removals"],
            plan["installs"],
        )
        if current != plan:
            raise ValueError("配置或插件状态已变化，请重新预览")
        backup = await asyncio.to_thread(
            publish_backup, root, plan["operationId"], snapshot=self.snapshot
        )
        if not backup.get("sourceDigest"):
            raise ValueError("归档时仍有写入，请重试")
        receipt = _receipt_path(root, plan["operationId"])
        receipt.parent.mkdir(exist_ok=True)
        _save(
            receipt,
            {
                "operationId": plan["operationId"],
                "digest": plan["digest"],
                "phase": "prepared",
            },
        )
        self.ready.set_result(backup)
        try:
            async with asyncio.timeout(120):
                return await self.decision
        except TimeoutError:
            return False


_reserved: dict[str, BatchReservation] = {}


async def reserve_batch(
    root: Path, op: str, owner: str, lease: str, digest: str, instance: str
) -> dict:
    active = _record(_active_path(root))
    plan = dict(active["pluginBatch"]["lifecycle"])
    plan.pop("blockers", None)
    if (
        active["operationId"] != op
        or active["kind"] != "online_plugin_batch"
        or active["stage"] != "backing_up"
        or plan["operationId"] != op
        or plan["instanceId"] != instance
        or plan["digest"] != digest
        or lease in _reserved
    ):
        raise ValueError("在线备份授权已失效")
    job = BatchReservation(plan, owner, lease, BackupSnapshot.from_operation(active))
    _reserved[lease] = job
    return await asyncio.shield(job.ready)


async def decide_batch(
    root: Path, op: str, lease: str, owner: str, digest: str
) -> dict:
    job = _reserved.get(lease)
    if not job:
        receipt = _receipt_path(root, op)
        if receipt.exists():
            saved = json.loads(receipt.read_bytes())
            if (
                saved.get("phase") != "prepared"
                and saved.get("operationId") == op
                and saved.get("digest") == digest
            ):
                return saved
        raise ValueError("未找到同一租约的备份，禁止执行")
    if (
        job.owner != owner
        or job.plan["operationId"] != op
        or job.plan["digest"] != digest
        or not job.ready.done()
    ):
        raise ValueError("执行决定与预览或租约不一致")
    if not job.decision.done():
        from app.core.change_drain import ChangeGate

        ChangeGate.commit_lifecycle(owner, lease)
        job.decision.set_result(True)
    result = await asyncio.shield(job.worker)
    if not result:
        raise ValueError("本次准备已失效")
    return result


async def cancel_reserved(owner: str, lease: str | None) -> None:
    if not lease or not (job := _reserved.get(lease)) or job.owner != owner:
        return
    if not job.decision.done():
        job.decision.set_result(False)
    await asyncio.shield(job.worker)


async def run_batch(
    plan: dict, *, execute: bool, reservation: BatchReservation | None = None
) -> dict:
    """两次检查之间排空调用。执行凭据绑定已持久化的预览和归档。"""
    from app.core import Config, Plugin

    root = Config.work_path
    op = plan["operationId"]
    receipt = _receipt_path(root, op)
    if receipt.exists():
        saved = json.loads(receipt.read_bytes())
        if saved.get("phase") != "prepared":
            if saved["digest"] != plan["digest"] or saved.get("operationId") != op:
                raise ValueError("操作号已用于其他预览")
            return saved
    work = [
        item for item in plan["items"] if item["action"] not in ("install", "restore")
    ]
    if Plugin._busy.locked():
        raise ValueError("插件正在变更，请稍后重试")
    records = []
    for item in work:
        entry = Config.plugin_registry.by_name(item["name"])
        if entry is None:
            raise ValueError("插件登记已变化，请重新预览")
        records.append(entry)
    async with Plugin._busy:
        await Plugin._precheck_teardown(records)
        async with Plugin._pause_owners([r.uid for r in records]):
            await Plugin._precheck_teardown(records)
            await LogFlowSession.retry_unconfirmed_workers()
            with LogFlowSession.block_new_shared_environment_readers():
                if LogFlowSession.has_shared_environment_readers():
                    raise ValueError("独立进程仍在使用插件环境")
                if not execute:
                    return {"digest": plan["digest"]}
                async with config_manager.execution_gate():
                    if reservation and not await reservation.publish(root):
                        return {}
                    active = _record(_active_path(root))
                    backup = active["backup"]
                    if (
                        active["operationId"] != op
                        or active["stage"] != "handoff_pending"
                        or active["kind"] != "online_plugin_batch"
                        or not backup.get("lifecycle")
                        or (
                            reservation is not None
                            and BackupSnapshot.from_operation(active).roots
                            != reservation.snapshot.roots
                        )
                        or {
                            k: v
                            for k, v in active["pluginBatch"]["lifecycle"].items()
                            if k != "blockers"
                        }
                        != plan
                        or active["lock"]["sha256"] != plan["lock"]
                    ):
                        raise ValueError("未确认对应的执行计划")
                    written: set[Path] = set()
                    await config_manager.flush(written=written)
                    snapshot = (
                        reservation.snapshot
                        if reservation
                        else BackupSnapshot.from_operation(active)
                    )
                    current = await asyncio.to_thread(
                        batch_digest, root, snapshot, written, unchanged=True
                    )
                    if not current or current != backup["beforeDigest"]:
                        raise ValueError("归档后数据发生变化，请重新预览")
                    receipt.parent.mkdir(exist_ok=True)
                    result: dict[str, Any] = {
                        "operationId": op,
                        "digest": plan["digest"],
                        "items": [
                            {
                                "name": i["name"],
                                "action": i["action"],
                                "status": "pending",
                                "unloadHook": "not_mounted"
                                if i["action"] == "unload" and not i["mounted"]
                                else None,
                            }
                            for i in work
                        ],
                        "success": False,
                    }
                    _save(receipt, result)
                    try:
                        for record, item, status in zip(
                            records, work, result["items"], strict=True
                        ):
                            status["status"] = "checking"
                            if record._plugin is not None:
                                with Plugin.cleanup_services(record):
                                    if item["action"] == "unload":
                                        await record._plugin.pre_unload()
                                    elif item["action"] == "reload":
                                        await record._plugin.pre_reload()
                            status["status"] = "pending"
                        for record, item, status in zip(
                            records, work, result["items"], strict=True
                        ):
                            status["status"] = "started"
                            _save(receipt, result)
                            with Plugin.cleanup_services(record):
                                await _execute_item(record, item["action"], op)
                            status["status"] = "done"
                            _save(receipt, result)
                        await config_manager.flush()
                        result["success"] = True
                    except Exception as exc:
                        result["error"] = str(exc)
                        result["cleanupErrors"] = list(getattr(exc, "__notes__", []))
                        if exc.__cause__:
                            result["cleanupErrors"].extend(
                                getattr(exc.__cause__, "__notes__", [])
                            )
                        for row in result["items"]:
                            if row["status"] in ("started", "checking"):
                                row["status"] = "failed"
                    _save(receipt, result)
                    if snapshot and result["success"]:
                        _pending_snapshots.clear()
                        _pending_snapshots[root.resolve()] = (op, snapshot)
                    return result
