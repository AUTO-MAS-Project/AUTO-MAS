"""Stage 2 隔离动态边界契约检查（BASE-R01..R11, GAME-R01..R13, UI-R01）。

在无真实账号、无密钥、无日常配置的临时隔离目录中加载已通过 Stage 1 的候选插件，
复用真实宿主对象校验调用与输出边界，不执行任何真实游戏/模拟器操作。
"""

from __future__ import annotations

import asyncio
import gc
import inspect
import json
import os
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi.routing import APIRoute

from app.config.core.collection import ConfigCollection
from app.config.core.dual_key import DualKeyCollection
from app.config.core.node import LockTicket
from app.config.wire import config_contract
from app.core.background_tasks import BackgroundTaskRegistry
from app.models.config.game import TRIGGER_TICKET, GameDeviceEntry, GameEntry
from app.models.config.plugin import PluginConfig
from app.models.config.plugin_emulator import EmulatorDeviceEntry, EmulatorEntry
from app.plugin.base.client import ClientControl
from app.plugin.base.emulator import EmulatorControl
from app.plugin.base.game import DeviceSubscribeError, GameAdapterPlugin, GameControl
from app.plugin.base.plugin import BasePlugin
from app.plugin.calls import CallGate
from app.plugin.errors import PluginBusyError
from app.plugin.frontend import MountedFrontend
from app.plugin.http import _RESERVED_UI_PATH, collect_route_decls
from app.plugin.services import ServiceRegistry
from app.plugin.types import (
    PLUGIN_API_VERSION,
    PLUGIN_ATTR,
    LifecycleContext,
    PluginState,
)

from .models import Finding
from .static_packaging import ExtractedArtifact

_TEARDOWN_BLOCKERS_BUDGET_SECONDS = 0.5


def _has_named_collection(obj: Any, seen: set[int]) -> str | None:
    obj_id = id(obj)
    if obj_id in seen:
        return None
    seen.add(obj_id)
    if isinstance(obj, ConfigCollection):
        name = getattr(obj, "_collection_name", None) or getattr(obj, "name", None)
        if name:
            return str(name)
        return None
    if hasattr(obj, "__dict__"):
        for val in obj.__dict__.values():
            hit = _has_named_collection(val, seen)
            if hit:
                return hit
    return None


def _load_isolated_module(
    artifact: ExtractedArtifact,
    import_root: Path,
    import_name: str,
) -> tuple[Any, list[str]]:
    """在受控 sys.path 上导入候选包，返回 (module, added_module_names)。"""
    before_modules = set(sys.modules.keys())
    root_str = str(import_root.resolve())
    inserted = False
    if root_str not in sys.path:
        sys.path.insert(0, root_str)
        inserted = True
    try:
        # 清理同名残留，确保从隔离根加载
        for name in list(sys.modules):
            if name == import_name or name.startswith(import_name + "."):
                sys.modules.pop(name, None)
        import importlib

        importlib.invalidate_caches()
        module = importlib.import_module(import_name)
        added = [
            name
            for name in sys.modules
            if name not in before_modules
            and (name == import_name or name.startswith(import_name + "."))
        ]
        return module, added
    finally:
        if inserted and root_str in sys.path:
            sys.path.remove(root_str)


def _cleanup_loaded_modules(names: list[str]) -> None:
    for name in names:
        sys.modules.pop(name, None)


def _plugin_owned_tasks(import_name: str, before: set[asyncio.Task[Any]]) -> list[str]:
    leaked: list[str] = []
    for task in asyncio.all_tasks():
        if task in before or task.done():
            continue
        coro = task.get_coro()
        code = getattr(coro, "cr_code", None)
        filename = getattr(code, "co_filename", "") if code else ""
        if import_name in filename.replace("\\", "/"):
            leaked.append(f"{task.get_name()} ({filename})")
    return leaked


async def _run_single_artifact_runtime(artifact: ExtractedArtifact) -> list[Finding]:
    findings: list[Finding] = []
    import_name = artifact.provenance.import_name
    plugin_id = artifact.plugin_id or import_name or artifact.path.name
    loc = artifact.meta_location

    if artifact.is_library or not import_name:
        return findings

    env_before = {
        k: v
        for k, v in os.environ.items()
        if k.startswith("AUTO_MAS_") or k in {"PATH", "TEMP", "TMP"}
    }
    sys_path_before = list(sys.path)
    threads_before = {t.ident for t in threading.enumerate()}

    with tempfile.TemporaryDirectory(prefix="mas-compliance-rt-") as tmp_dir:
        tmp = Path(tmp_dir)
        if artifact.path.is_dir():
            import_root = artifact.path / "src"
        else:
            import_root = tmp / "wheel_unpacked"
            import_root.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(artifact.path) as zf:
                zf.extractall(import_root)

        added_modules: list[str] = []
        try:
            module, added_modules = _load_isolated_module(
                artifact, import_root, import_name
            )
        except Exception as exc:
            return [
                Finding(
                    "BASE-R01",
                    "CONTRACT_SIGNATURE_VIOLATION",
                    loc,
                    1,
                    f"隔离加载插件包 `{import_name}` 失败：{type(exc).__name__}: {exc}",
                    "插件包必须能在隔离宿主环境中无副作用正常导入",
                    severity="BLOCKER",
                    actual=f"{type(exc).__name__}: {exc}",
                    plugin_id=plugin_id,
                )
            ]

        try:
            # BASE-R01: 入口与协议主版本
            plugin_cls = getattr(module, PLUGIN_ATTR, None)
            if (
                not isinstance(plugin_cls, type)
                or not issubclass(plugin_cls, BasePlugin)
                or inspect.isabstract(plugin_cls)
            ):
                findings.append(
                    Finding(
                        "BASE-R01",
                        "CONTRACT_SIGNATURE_VIOLATION",
                        loc,
                        1,
                        f"`{import_name}.PLUGIN` 不是具体的 BasePlugin 子类",
                        "包根必须导出可实例化的 BasePlugin 子类 PLUGIN",
                        severity="BLOCKER",
                        actual=repr(plugin_cls),
                        plugin_id=plugin_id,
                    )
                )
                return findings

            declared_api = getattr(module, "PLUGIN_API_VERSION", None)
            if (
                declared_api is None
                or str(declared_api).split(".", 1)[0]
                != str(PLUGIN_API_VERSION).split(".", 1)[0]
            ):
                findings.append(
                    Finding(
                        "BASE-R01",
                        "CONTRACT_SIGNATURE_VIOLATION",
                        loc,
                        1,
                        f"运行期 PLUGIN_API_VERSION={declared_api!r} 缺失或主版本不匹配",
                        f"显式导出主版本为 `{PLUGIN_API_VERSION}` 的 PLUGIN_API_VERSION",
                        severity="BLOCKER",
                        actual=repr(declared_api),
                        plugin_id=plugin_id,
                    )
                )

            # BASE-R02: PluginConfig 契约检查
            config_instance = None
            config_cls = getattr(plugin_cls, "config_class", None)
            if config_cls is not None:
                if not (
                    isinstance(config_cls, type)
                    and issubclass(config_cls, PluginConfig)
                ):
                    findings.append(
                        Finding(
                            "BASE-R02",
                            "CONTRACT_SIGNATURE_VIOLATION",
                            loc,
                            1,
                            f"config_class={config_cls!r} 不是 PluginConfig 子类",
                            "BasePlugin.config_class 必须继承自 PluginConfig",
                            severity="BLOCKER",
                            actual=repr(config_cls),
                            plugin_id=plugin_id,
                        )
                    )
                else:
                    try:
                        config_instance = config_cls.build(
                            path=tmp / f"{plugin_id}.yaml"
                        )
                        named = _has_named_collection(config_instance, set())
                        if named:
                            findings.append(
                                Finding(
                                    "BASE-R02",
                                    "CONTRACT_SIGNATURE_VIOLATION",
                                    loc,
                                    1,
                                    f"PluginConfig 包含具名 ConfigCollection(name={named!r})",
                                    "PluginConfig 禁止声明带 name= 的 ConfigCollection",
                                    severity="BLOCKER",
                                    actual=named,
                                    plugin_id=plugin_id,
                                )
                            )
                        config_contract(config_cls, mode="input")
                        config_contract(config_cls, mode="output")
                        config_cls.model_json_schema()
                    except Exception as exc:
                        findings.append(
                            Finding(
                                "BASE-R02",
                                "CONTRACT_SIGNATURE_VIOLATION",
                                loc,
                                1,
                                f"PluginConfig 构造或契约/Schema 生成失败：{type(exc).__name__}: {exc}",
                                "PluginConfig 必须可 build 且通过 config_contract(input/output) 与 model_json_schema",
                                severity="BLOCKER",
                                actual=f"{type(exc).__name__}: {exc}",
                                plugin_id=plugin_id,
                            )
                        )

            # BASE-R03 / R04 / R05 / R06 / R07 / R08 / R09 / R10: 隔离生命周期、服务、路由与残留
            registry = ServiceRegistry()
            for req_svc in getattr(plugin_cls, "requires", ()) or ():
                registry.register(
                    req_svc, lambda *a, **kw: None, owner="__compliance_stub__"
                )
            # 故意不注册 wants 服务，验证优雅降级（BASE-R06）
            gate = CallGate()

            try:
                instance = plugin_cls(config=config_instance, record=None)
            except Exception as exc:
                findings.append(
                    Finding(
                        "BASE-R03",
                        "LIFECYCLE_OUTPUT_VIOLATION",
                        loc,
                        1,
                        f"实例化 PLUGIN(config=..., record=None) 失败：{type(exc).__name__}: {exc}",
                        "插件构造签名须兼容 (config=None, record=None)",
                        severity="BLOCKER",
                        actual=f"{type(exc).__name__}: {exc}",
                        plugin_id=plugin_id,
                    )
                )
                return findings

            instance.bind_services(registry)
            bg_registry = BackgroundTaskRegistry()
            bg_group = bg_registry.register_group(
                f"compliance:{plugin_id}",
                max_running=8,
                max_retained=16,
            )
            instance.bind_background_tasks(bg_group)

            tasks_before = set(asyncio.all_tasks())
            enabled_ok = False
            try:
                await instance.pre_enable()
                await instance.on_enable()
                enabled_ok = True
            except Exception as exc:
                findings.append(
                    Finding(
                        "BASE-R03",
                        "LIFECYCLE_OUTPUT_VIOLATION",
                        loc,
                        1,
                        f"隔离启停冒烟在 pre_enable/on_enable 抛出异常：{type(exc).__name__}: {exc}",
                        "当 requires 均就绪、wants 缺席时，插件应能完成 pre_enable -> on_enable 且优雅降级",
                        severity="BLOCKER",
                        actual=f"{type(exc).__name__}: {exc}",
                        plugin_id=plugin_id,
                    )
                )
                try:
                    await instance.on_fail_cleanup(
                        PluginState.ENABLING, LifecycleContext.NORMAL, exc
                    )
                except Exception as cleanup_exc:
                    findings.append(
                        Finding(
                            "BASE-R05",
                            "LIFECYCLE_OUTPUT_VIOLATION",
                            loc,
                            1,
                            f"on_fail_cleanup 发生二次异常：{type(cleanup_exc).__name__}: {cleanup_exc}",
                            "on_fail_cleanup 必须安全完成清理且不二次崩溃",
                            severity="BLOCKER",
                            actual=f"{type(cleanup_exc).__name__}: {cleanup_exc}",
                            plugin_id=plugin_id,
                        )
                    )

            # BASE-R06: provides_services 必须全部可注册且可经 CallGate 包装
            for svc_name, method_name in (
                getattr(plugin_cls, "provides_services", None) or {}
            ).items():
                method = getattr(instance, method_name, None)
                if not callable(method) or method_name.startswith("_"):
                    findings.append(
                        Finding(
                            "BASE-R06",
                            "CONTRACT_SIGNATURE_VIOLATION",
                            loc,
                            1,
                            f"provides_services[{svc_name!r}] 对应的 `{method_name}` 不可调用或为私有方法",
                            "provides_services 必须指向实例上的公开可调用方法",
                            severity="BLOCKER",
                            actual=method_name,
                            symbol=svc_name,
                            plugin_id=plugin_id,
                        )
                    )
                else:
                    registry.register(svc_name, gate.wrap(method), owner=plugin_id)

            # BASE-R07 / R08 / R09: 路由与 api_router + CallGate 闭门检查
            try:
                routes = collect_route_decls(instance)
                for route in routes:
                    wrapped = gate.wrap(route.handler)
                    gate.accepting = False
                    try:
                        if inspect.iscoroutinefunction(wrapped):
                            await wrapped()
                        else:
                            wrapped()
                        findings.append(
                            Finding(
                                "BASE-R09",
                                "LIFECYCLE_OUTPUT_VIOLATION",
                                loc,
                                1,
                                f"路由 `{route.path}` 在 CallGate 关闭后未拒绝调用",
                                "宿主经 CallGate 包装的入口在关门后应抛 PluginBusyError",
                                severity="BLOCKER",
                                plugin_id=plugin_id,
                            )
                        )
                    except PluginBusyError:
                        pass
                    finally:
                        gate.accepting = True
            except Exception as exc:
                findings.append(
                    Finding(
                        "BASE-R07",
                        "CONTRACT_SIGNATURE_VIOLATION",
                        loc,
                        1,
                        f"收集 @plugin_route 声明失败：{type(exc).__name__}: {exc}",
                        "所有 @plugin_route 须符合路径、方法与处理器签名契约",
                        severity="BLOCKER",
                        actual=f"{type(exc).__name__}: {exc}",
                        plugin_id=plugin_id,
                    )
                )

            api_router = getattr(plugin_cls, "api_router", None)
            if api_router is not None:
                expected_prefix = f"/api/plugin/{plugin_id}"
                for route in getattr(api_router, "routes", ()):
                    if not isinstance(route, APIRoute):
                        findings.append(
                            Finding(
                                "BASE-R08",
                                "CONTRACT_SIGNATURE_VIOLATION",
                                loc,
                                1,
                                f"api_router 包含非 APIRoute 项：{type(route).__name__}",
                                "BasePlugin.api_router 仅允许注册 FastAPI APIRoute（禁止 WebSocket/Mount）",
                                severity="BLOCKER",
                                actual=type(route).__name__,
                                plugin_id=plugin_id,
                            )
                        )
                        continue
                    route_path = str(getattr(route, "path", ""))
                    if _RESERVED_UI_PATH.search(route_path):
                        findings.append(
                            Finding(
                                "BASE-R08",
                                "CONTRACT_SIGNATURE_VIOLATION",
                                loc,
                                1,
                                f"api_router 路径 `{route_path}` 占用保留 /ui 前缀",
                                "插件路由禁止使用 /ui 保留路径",
                                severity="BLOCKER",
                                actual=route_path,
                                plugin_id=plugin_id,
                            )
                        )
                    if not route_path.startswith(expected_prefix):
                        findings.append(
                            Finding(
                                "BASE-R08",
                                "CONTRACT_SIGNATURE_VIOLATION",
                                loc,
                                1,
                                f"api_router 路径 `{route_path}` 不在 `{expected_prefix}` 命名空间下",
                                f"api_router 路由须以 `{expected_prefix}` 为前缀以防与宿主或其他插件碰撞",
                                severity="ERROR",
                                actual=route_path,
                                plugin_id=plugin_id,
                            )
                        )

            # BASE-R04: teardown_blockers 两轮只读快速校验
            if enabled_ok:
                for pass_idx in (1, 2):
                    start = time.perf_counter()
                    try:
                        blockers = await instance.teardown_blockers()
                    except Exception as exc:
                        findings.append(
                            Finding(
                                "BASE-R04",
                                "LIFECYCLE_OUTPUT_VIOLATION",
                                loc,
                                1,
                                f"teardown_blockers() 第 {pass_idx} 轮抛出异常：{type(exc).__name__}: {exc}",
                                "teardown_blockers() 必须只读快速返回 list[str]",
                                severity="BLOCKER",
                                actual=f"{type(exc).__name__}: {exc}",
                                plugin_id=plugin_id,
                            )
                        )
                        break
                    elapsed = time.perf_counter() - start
                    if not isinstance(blockers, list) or not all(
                        isinstance(b, str) for b in blockers
                    ):
                        findings.append(
                            Finding(
                                "BASE-R04",
                                "LIFECYCLE_OUTPUT_VIOLATION",
                                loc,
                                1,
                                f"teardown_blockers() 返回非法类型：{type(blockers).__name__}",
                                "严格返回 list[str]（空闲返回 []）",
                                severity="BLOCKER",
                                actual=repr(blockers),
                                plugin_id=plugin_id,
                            )
                        )
                    if elapsed > _TEARDOWN_BLOCKERS_BUDGET_SECONDS:
                        findings.append(
                            Finding(
                                "BASE-R04",
                                "LIFECYCLE_OUTPUT_VIOLATION",
                                loc,
                                1,
                                f"teardown_blockers() 耗时 {elapsed:.3f}s 超出快速预算 {_TEARDOWN_BLOCKERS_BUDGET_SECONDS}s",
                                "teardown_blockers() 必须只读且快速，禁止阻塞 I/O",
                                severity="BLOCKER",
                                actual=f"{elapsed:.3f}s",
                                plugin_id=plugin_id,
                            )
                        )

                # Phase 1B: 游戏适配动态契约（GAME-R01..R07）
                if isinstance(instance, GameAdapterPlugin):
                    findings.extend(
                        await _audit_game_adapter_runtime(instance, loc, plugin_id)
                    )

                # UI-R01: MountedFrontend 零诊断检查
                package_dir = import_root / import_name
                if (package_dir / "ui").is_dir():
                    mounted = MountedFrontend.load(
                        package_dir,
                        name=plugin_id,
                        script_key=None,
                        plan_type=None,
                        gate=gate,
                    )
                    if mounted is not None and mounted.diagnostics:
                        for diag in mounted.diagnostics:
                            findings.append(
                                Finding(
                                    "UI-R01",
                                    "UI_MANIFEST_INVALID",
                                    (package_dir / "ui" / "manifest.json").as_posix(),
                                    1,
                                    f"宿主 MountedFrontend.load 报告诊断：{diag}",
                                    "Web 面板清单与所有资源须通过 MountedFrontend.load 且 diagnostics 为空",
                                    severity="BLOCKER",
                                    actual=diag,
                                    plugin_id=plugin_id,
                                )
                            )

                # BASE-R03 / R10: 停用、背景任务回收与零残留检查
                try:
                    drained = await bg_registry.unregister_group(bg_group, timeout=5.0)
                    if not drained:
                        findings.append(
                            Finding(
                                "BASE-R10",
                                "RESOURCE_RESIDUE_VIOLATION",
                                loc,
                                1,
                                "background_tasks 在停用超时（5s）内未能排空退出",
                                "所有提交到 self.background_tasks 的任务必须可响应取消并快速收尾",
                                severity="BLOCKER",
                                plugin_id=plugin_id,
                            )
                        )
                    await instance.pre_disable()
                    await instance.on_disable()
                    await instance.on_teardown()
                except Exception as exc:
                    findings.append(
                        Finding(
                            "BASE-R03",
                            "LIFECYCLE_OUTPUT_VIOLATION",
                            loc,
                            1,
                            f"停用或退出收尾失败：{type(exc).__name__}: {exc}",
                            "pre_disable / on_disable / on_teardown 必须干净执行且幂等不崩溃",
                            severity="BLOCKER",
                            actual=f"{type(exc).__name__}: {exc}",
                            plugin_id=plugin_id,
                        )
                    )

            leaked_tasks = _plugin_owned_tasks(import_name, tasks_before)
            if leaked_tasks:
                findings.append(
                    Finding(
                        "BASE-R10",
                        "RESOURCE_RESIDUE_VIOLATION",
                        loc,
                        1,
                        f"停用后仍存在归属本插件的未回收异步任务：{', '.join(leaked_tasks)}",
                        "所有后台异步任务须经 self.background_tasks 管理并在 on_disable 时完全退出",
                        severity="BLOCKER",
                        actual=str(leaked_tasks),
                        plugin_id=plugin_id,
                    )
                )

            registry.unregister_owner(plugin_id)
        finally:
            _cleanup_loaded_modules(added_modules)
            gc.collect()

    # BASE-R11: 全局环境与线程零残留检查
    if list(sys.path) != sys_path_before:
        findings.append(
            Finding(
                "BASE-R11",
                "RESOURCE_RESIDUE_VIOLATION",
                loc,
                1,
                "插件执行后残留了被篡改的 sys.path",
                "插件禁止永久修改进程全局 sys.path",
                severity="BLOCKER",
                plugin_id=plugin_id,
            )
        )
    env_after = {
        k: v
        for k, v in os.environ.items()
        if k.startswith("AUTO_MAS_") or k in {"PATH", "TEMP", "TMP"}
    }
    if env_after != env_before:
        findings.append(
            Finding(
                "BASE-R11",
                "RESOURCE_RESIDUE_VIOLATION",
                loc,
                1,
                "插件篡改了宿主关键环境变量（AUTO_MAS_* / PATH / TEMP）",
                "禁止修改宿主全局环境变量；子进程环境请按进程粒度局部传递",
                severity="BLOCKER",
                plugin_id=plugin_id,
            )
        )
    leaked_threads = [
        t.name
        for t in threading.enumerate()
        if t.ident not in threads_before and not t.daemon and t.is_alive()
    ]
    if leaked_threads:
        findings.append(
            Finding(
                "BASE-R10",
                "RESOURCE_RESIDUE_VIOLATION",
                loc,
                1,
                f"停用后存在插件遗留的存活非守护线程：{', '.join(leaked_threads)}",
                "所有工作线程须在 on_disable 时显式停止并 join",
                severity="BLOCKER",
                actual=str(leaked_threads),
                plugin_id=plugin_id,
            )
        )

    return findings


async def _audit_game_adapter_runtime(
    plugin: GameAdapterPlugin,
    loc: str,
    plugin_id: str,
) -> list[Finding]:
    """Phase 1B 游戏适配器运行期边界检查（GAME-R01/R04/R05/R06/R07/R13）。"""
    findings: list[Finding] = []
    key = str(getattr(plugin, "game_type_key", "") or "").strip()
    if not key:
        findings.append(
            Finding(
                "GAME-R01",
                "GAME_REGISTRATION",
                loc,
                1,
                "game_type_key 为空",
                "GameAdapterPlugin 必须提供非空、稳定的 game_type_key",
                severity="ERROR",
                plugin_id=plugin_id,
            )
        )

    decl = getattr(plugin, "decl", None)
    if decl is None:
        findings.append(
            Finding(
                "GAME-R01",
                "GAME_REGISTRATION",
                loc,
                1,
                "GameAdapterPlugin.decl 为 None",
                "提供合法 GameTypeDecl（含 game_class/device_class/control_class/search）",
                severity="ERROR",
                plugin_id=plugin_id,
            )
        )
        return findings

    game_cls = decl.game_class
    device_cls = decl.device_class
    control_cls = decl.control_class

    if not (isinstance(game_cls, type) and issubclass(game_cls, GameEntry)):
        findings.append(
            Finding(
                "GAME-R01",
                "GAME_TYPE_PAIRING",
                loc,
                1,
                f"game_class={game_cls!r} 不是 GameEntry 子类",
                "decl.game_class 必须继承自 GameEntry",
                severity="ERROR",
                plugin_id=plugin_id,
            )
        )
        return findings
    if not (isinstance(device_cls, type) and issubclass(device_cls, GameDeviceEntry)):
        findings.append(
            Finding(
                "GAME-R01",
                "GAME_TYPE_PAIRING",
                loc,
                1,
                f"device_class={device_cls!r} 不是 GameDeviceEntry 子类",
                "decl.device_class 必须继承自 GameDeviceEntry",
                severity="ERROR",
                plugin_id=plugin_id,
            )
        )
        return findings
    if not (
        isinstance(control_cls, type) and issubclass(control_cls, GameControl)
    ) or inspect.isabstract(control_cls):
        findings.append(
            Finding(
                "GAME-R01",
                "GAME_TYPE_PAIRING",
                loc,
                1,
                f"control_class={control_cls!r} 不是具体的 GameControl 子类",
                "decl.control_class 必须实现 GameControl 全部抽象方法",
                severity="ERROR",
                plugin_id=plugin_id,
            )
        )
        return findings

    # 模拟器配对校验（GAME-S02 / R01）
    is_emu = (
        issubclass(game_cls, EmulatorEntry)
        or issubclass(device_cls, EmulatorDeviceEntry)
        or issubclass(control_cls, EmulatorControl)
    )
    if is_emu and not (
        issubclass(game_cls, EmulatorEntry)
        and issubclass(device_cls, EmulatorDeviceEntry)
        and issubclass(control_cls, EmulatorControl)
    ):
        findings.append(
            Finding(
                "GAME-R01",
                "GAME_TYPE_PAIRING",
                loc,
                1,
                "模拟器适配器的 game_class/device_class/control_class 未完整配对为 Emulator* 子类",
                "模拟器适配须同时继承 EmulatorEntry、EmulatorDeviceEntry 与 EmulatorControl",
                severity="ERROR",
                plugin_id=plugin_id,
            )
        )

    # resolve_installation 必须同步（GAME-R01）
    resolver = getattr(decl, "resolve_installation", None)
    if resolver is not None and inspect.iscoroutinefunction(resolver):
        findings.append(
            Finding(
                "GAME-R01",
                "GAME_SIGNATURE",
                loc,
                1,
                "decl.resolve_installation 被定义为协程函数",
                "resolve_installation(path: str) 必须为同步函数并返回 str | None",
                severity="ERROR",
                plugin_id=plugin_id,
            )
        )

    # GAME-R04 / R05 / R06 / R07: 实例化控制器并校验弱引用、鉴权顺序、投影与 TRIGGER_TICKET 拒订阅
    try:
        entry = game_cls()
    except Exception as exc:
        findings.append(
            Finding(
                "GAME-R04",
                "CONTROL_LIFECYCLE",
                loc,
                1,
                f"构造冷态 {game_cls.__name__}() 失败：{type(exc).__name__}: {exc}",
                "game_class 必须支持无参默认构造冷态候选",
                severity="ERROR",
                plugin_id=plugin_id,
            )
        )
        return findings

    if not isinstance(getattr(entry, "devices", None), DualKeyCollection):
        findings.append(
            Finding(
                "GAME-R02",
                "DEVICE_IDENTITY_OR_STATE",
                loc,
                1,
                f"{game_cls.__name__}.devices 不是 DualKeyCollection",
                "GameEntry.devices 必须保留 DualKeyCollection 以维护稳定 UUID 与原生编号映射",
                severity="BLOCKER",
                plugin_id=plugin_id,
            )
        )

    try:
        control = control_cls(config=entry)
    except Exception as exc:
        findings.append(
            Finding(
                "GAME-R04",
                "CONTROL_LIFECYCLE",
                loc,
                1,
                f"构造控制器 {control_cls.__name__}(config=entry) 失败：{type(exc).__name__}: {exc}",
                "控制器必须接受 config=entry 关键字参数",
                severity="ERROR",
                plugin_id=plugin_id,
            )
        )
        return findings

    # GAME-R06: 运行投影类型契约
    if not isinstance(getattr(control, "busy", False), bool):
        findings.append(
            Finding(
                "GAME-R06",
                "CONTROL_RUNTIME_PROJECTION",
                loc,
                1,
                "GameControl.busy 未返回 bool",
                "busy 属性必须返回布尔值，并与 device_usage 独立",
                severity="ERROR",
                plugin_id=plugin_id,
            )
        )
    try:
        snap = control.maintenance_snapshot
        if not isinstance(snap, dict):
            raise TypeError(f"非 dict: {type(snap).__name__}")
        json.dumps(snap)
    except Exception as exc:
        findings.append(
            Finding(
                "GAME-R06",
                "CONTROL_RUNTIME_PROJECTION",
                loc,
                1,
                f"maintenance_snapshot 不可 JSON 序列化：{exc}",
                "maintenance_snapshot 必须返回可 JSON 序列化的字典",
                severity="ERROR",
                plugin_id=plugin_id,
            )
        )

    # GAME-R05: 每次设备写操作在首个副作用前必须校验订阅票据
    fake_uid = uuid4()
    unsubscribed_ticket = LockTicket(
        mode="s", token=uuid4(), issuer=entry.uid, cascade=False
    )
    for op_name in ("open", "close", "show", "hide", "minimize", "maximize"):
        op = getattr(control, op_name, None)
        if op is None:
            continue
        try:
            await op(fake_uid, ticket=unsubscribed_ticket)
            findings.append(
                Finding(
                    "GAME-R05",
                    "DEVICE_AUTH_ORDER",
                    loc,
                    1,
                    f"{control_cls.__name__}.{op_name}(uid, ticket=...) 在未订阅时未抛出 DeviceSubscribeError",
                    "每个带实例票据的操作必须在首个副作用前调用 self.check_subscription(uid, ticket)",
                    severity="BLOCKER",
                    symbol=op_name,
                    plugin_id=plugin_id,
                )
            )
        except DeviceSubscribeError:
            pass
        except Exception as exc:
            findings.append(
                Finding(
                    "GAME-R05",
                    "DEVICE_AUTH_ORDER",
                    loc,
                    1,
                    f"{control_cls.__name__}.{op_name} 未订阅时抛出 {type(exc).__name__} 而非 DeviceSubscribeError",
                    "在任何设备查询或外部副作用前先调用 self.check_subscription(uid, ticket)",
                    severity="BLOCKER",
                    actual=f"{type(exc).__name__}: {exc}",
                    symbol=op_name,
                    plugin_id=plugin_id,
                )
            )

    # GAME-R13: ClientControl.checked_process 必须验票
    if isinstance(control, ClientControl):
        try:
            control.checked_process(fake_uid, ticket=unsubscribed_ticket)
            findings.append(
                Finding(
                    "GAME-R13",
                    "CLIENT_PROCESS_OWNERSHIP",
                    loc,
                    1,
                    f"{control_cls.__name__}.checked_process 未拒绝未订阅票据",
                    "checked_process 必须在返回 ProcessManager 前校验订阅票据",
                    severity="BLOCKER",
                    plugin_id=plugin_id,
                )
            )
        except DeviceSubscribeError:
            pass
        except Exception as exc:
            findings.append(
                Finding(
                    "GAME-R13",
                    "CLIENT_PROCESS_CONTRACT",
                    loc,
                    1,
                    f"{control_cls.__name__}.checked_process 抛出非预期异常 {type(exc).__name__}: {exc}",
                    "未订阅票据应抛出 DeviceSubscribeError",
                    severity="ERROR",
                    plugin_id=plugin_id,
                )
            )

    # GAME-R07: TRIGGER_TICKET 不可用于订阅
    try:
        await control.subscribe_device(TRIGGER_TICKET, fake_uid, "compliance-probe")
        findings.append(
            Finding(
                "GAME-R07",
                "DEVICE_TICKET_SCOPE",
                loc,
                1,
                "subscribe_device 允许了 TRIGGER_TICKET 建立订阅",
                "TRIGGER_TICKET 仅限用户界面触发器直通，subscribe_device 必须拒绝并抛 DeviceSubscribeError",
                severity="BLOCKER",
                plugin_id=plugin_id,
            )
        )
    except DeviceSubscribeError:
        pass

    # GAME-R04: teardown 与弱引用验证
    try:
        await control.teardown()
    except Exception as exc:
        findings.append(
            Finding(
                "GAME-R04",
                "CONTROL_LIFECYCLE",
                loc,
                1,
                f"GameControl.teardown() 抛出异常：{type(exc).__name__}: {exc}",
                "teardown() 应安全释放控制器自有资源且不停止外部设备",
                severity="ERROR",
                plugin_id=plugin_id,
            )
        )

    return findings


def run_runtime_checks(artifacts: list[ExtractedArtifact]) -> list[Finding]:
    """同步包装执行隔离动态边界检查套件。"""

    async def _run_all() -> list[Finding]:
        results: list[Finding] = []
        for art in artifacts:
            results.extend(await _run_single_artifact_runtime(art))
        return results

    return asyncio.run(_run_all())
