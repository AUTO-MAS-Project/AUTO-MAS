"""Stage 2 独立子进程工作器：在隔离进程与临时目录中执行单插件动态边界契约验证。

通过 `python -I -B -X utf8 -m app.plugin.compliance.runtime_worker` 启动，
避免候选插件代码污染父检查器进程内存、sys.modules 或宿主环境变量。
"""

from __future__ import annotations

import asyncio
import gc
import importlib
import inspect
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from dataclasses import asdict
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi.routing import APIRoute
from starlette.requests import Request

from app.config.core.collection import ConfigCollection
from app.config.core.dual_key import DualKeyCollection
from app.config.core.node import LockTicket
from app.config.fields.hints import PluginBlock
from app.config.wire import config_contract
from app.core.background_tasks import BackgroundTaskRegistry
from app.models.config.game import TRIGGER_TICKET, GameDeviceEntry, GameEntry
from app.models.config.plugin import PluginConfig
from app.models.config.plugin_emulator import EmulatorDeviceEntry, EmulatorEntry
from app.plugin.base.client import ClientControl
from app.plugin.base.emulator import EmulatorControl
from app.plugin.base.game import DeviceSubscribeError, GameAdapterPlugin, GameControl
from app.plugin.base.plugin import BasePlugin
from app.plugin.base.script import ScriptAdapterPlugin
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
from app.plugin.ws_relay import PluginWsRelay

from .models import Finding, StageStatus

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


def _extract_frontend_context(
    instance: BasePlugin,
) -> tuple[str | None, str | None, set[str]]:
    """按宿主 manager.py 同一口径提取 script_key、plan_type 与 block_pages（修复 #10）。"""
    script_key: str | None = None
    plan_type: str | None = None
    block_pages: set[str] = set()

    if isinstance(instance, ScriptAdapterPlugin):
        script_key = getattr(instance, "script_type_key", None) or None
        decl = getattr(instance, "decl", None)
        if decl is not None:
            if decl.plan_type is not None:
                plan_type = decl.plan_type.__name__
            for entry_type in (decl.script_type, decl.user_type, decl.plan_type):
                if entry_type is None:
                    continue
                for block in getattr(entry_type, "ui_blocks", None) or ():
                    if isinstance(block, PluginBlock):
                        block_pages.add(block.page_id)
    return script_key, plan_type, block_pages


def _make_fake_request(path: str) -> Request:
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "root_path": "",
        "query_string": b"",
        "headers": [],
    }
    return Request(scope)


async def _verify_plugin(
    payload: dict[str, Any],
) -> tuple[list[Finding], dict[str, StageStatus]]:
    findings: list[Finding] = []
    coverage: dict[str, StageStatus] = {}
    artifact_path = Path(payload["artifact_path"])
    import_name: str | None = payload.get("import_name")
    plugin_id: str = payload.get("plugin_id") or import_name or artifact_path.name
    loc: str = payload["meta_location"]
    is_library: bool = bool(payload.get("is_library"))
    extra_site: str | None = payload.get("extra_site")

    if is_library or not import_name:
        coverage["BASE-R01"] = "NOT_APPLICABLE"
        return findings, coverage

    env_before = {
        k: v
        for k, v in os.environ.items()
        if k.startswith("AUTO_MAS_") or k in {"PATH", "TEMP", "TMP"}
    }
    threads_before = {t.ident for t in threading.enumerate()}

    with tempfile.TemporaryDirectory(prefix="mas-compliance-worker-") as tmp_dir:
        tmp = Path(tmp_dir)
        if extra_site and Path(extra_site).is_dir():
            import_root = Path(extra_site)
        elif artifact_path.is_dir():
            import_root = artifact_path / "src"
        else:
            import_root = tmp / "wheel_unpacked"
            with zipfile.ZipFile(artifact_path) as zf:
                zf.extractall(import_root)

        sys.path.insert(0, str(import_root.resolve()))
        sys_path_after_setup = list(sys.path)

        try:
            importlib.invalidate_caches()
            module = importlib.import_module(import_name)
        except Exception as exc:
            findings.append(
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
            )
            coverage["BASE-R01"] = "FAIL"
            return findings, coverage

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
            coverage["BASE-R01"] = "FAIL"
            return findings, coverage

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
            coverage["BASE-R01"] = "FAIL"
        else:
            coverage["BASE-R01"] = "PASS"

        # BASE-R02: PluginConfig 契约与保存回读
        config_instance = None
        config_cls = getattr(plugin_cls, "config_class", None)
        if config_cls is None:
            coverage["BASE-R02"] = "NOT_APPLICABLE"
        elif not (
            isinstance(config_cls, type) and issubclass(config_cls, PluginConfig)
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
            coverage["BASE-R02"] = "FAIL"
        else:
            r02_ok = True
            try:
                config_instance = config_cls.build(path=tmp / f"{plugin_id}.yaml")
                named = _has_named_collection(config_instance, set())
                if named:
                    r02_ok = False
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
                r02_ok = False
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
            coverage["BASE-R02"] = "PASS" if r02_ok else "FAIL"

        # BASE-R03..R10: 生命周期、服务、路由、CallGate 与残留
        registry = ServiceRegistry()
        for req_svc in getattr(plugin_cls, "requires", ()) or ():
            registry.register(
                req_svc, lambda *a, **kw: None, owner="__compliance_stub__"
            )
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
            coverage["BASE-R03"] = "FAIL"
            return findings, coverage

        instance.bind_services(registry)
        instance.bind_ws_relay(
            PluginWsRelay(plugin_id=plugin_id, default_project_name=plugin_id)
        )
        bg_registry = BackgroundTaskRegistry()
        bg_group = bg_registry.register_group(
            f"compliance:{plugin_id}",
            max_running=8,
            max_retained=16,
        )
        instance.bind_background_tasks(bg_group)

        tasks_before = set(asyncio.all_tasks())
        enabled_ok = False
        r03_ok = True
        try:
            await instance.pre_enable()
            await instance.on_enable()
            enabled_ok = True
        except Exception as exc:
            r03_ok = False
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
                coverage["BASE-R05"] = "PASS"
            except Exception as cleanup_exc:
                coverage["BASE-R05"] = "FAIL"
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

        # BASE-R06: provides_services 注册
        r06_ok = True
        for svc_name, method_name in (
            getattr(plugin_cls, "provides_services", None) or {}
        ).items():
            method = getattr(instance, method_name, None)
            if not callable(method) or method_name.startswith("_"):
                r06_ok = False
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
        coverage["BASE-R06"] = "PASS" if r06_ok else "FAIL"

        # BASE-R07 / R08 / R09: 路由与 CallGate
        r09_ok = True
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
                    r09_ok = False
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
            coverage["BASE-R07"] = "PASS" if routes else "NOT_APPLICABLE"
            coverage["BASE-R09"] = (
                "PASS"
                if (routes and r09_ok)
                else ("FAIL" if not r09_ok else "NOT_APPLICABLE")
            )
        except Exception as exc:
            coverage["BASE-R07"] = "FAIL"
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
        if api_router is None:
            coverage["BASE-R08"] = "NOT_APPLICABLE"
        else:
            r08_ok = True
            expected_prefix = f"/api/plugin/{plugin_id}"
            for route in getattr(api_router, "routes", ()):
                if not isinstance(route, APIRoute):
                    r08_ok = False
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
                    r08_ok = False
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
                    r08_ok = False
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
            coverage["BASE-R08"] = "PASS" if r08_ok else "FAIL"

        # BASE-R04: teardown_blockers 两轮只读快速校验
        mounted_frontend: MountedFrontend | None = None
        if enabled_ok:
            r04_ok = True
            for pass_idx in (1, 2):
                start = time.perf_counter()
                try:
                    blockers = await instance.teardown_blockers()
                except Exception as exc:
                    r04_ok = False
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
                    r04_ok = False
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
                    r04_ok = False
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
            coverage["BASE-R04"] = "PASS" if r04_ok else "FAIL"

            # Phase 1B: 游戏适配器动态边界
            if isinstance(instance, GameAdapterPlugin):
                g_findings, g_cov = await _audit_game_adapter_runtime(
                    instance, loc, plugin_id
                )
                findings.extend(g_findings)
                coverage.update(g_cov)
            else:
                coverage.update(
                    {f"GAME-R{i:02}": "NOT_APPLICABLE" for i in range(1, 14)}
                )

            # UI-R01: 带上真实 script_key / plan_type / block_pages 校验 MountedFrontend（修复 #10）
            package_dir = import_root / import_name
            script_key, plan_type, block_pages = _extract_frontend_context(instance)
            if (package_dir / "ui").is_dir() or block_pages:
                ui_ok = True
                mounted_frontend = MountedFrontend.load(
                    package_dir,
                    name=plugin_id,
                    script_key=script_key,
                    plan_type=plan_type,
                    gate=gate,
                    block_pages=block_pages,
                )
                if mounted_frontend is not None and mounted_frontend.diagnostics:
                    ui_ok = False
                    for diag in mounted_frontend.diagnostics:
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
                elif mounted_frontend is not None:
                    # 校验挂载态：surface_mount + 资产可正常 200 读取
                    prefix = f"/api/plugin/{plugin_id}"
                    for page_id, clients in mounted_frontend.pages.items():
                        web_art = clients.get("web")
                        if web_art is None:
                            continue
                        mounted_frontend.surface_mount(name=plugin_id, page=page_id)
                        for asset in (web_art.entry, *web_art.styles):
                            req = _make_fake_request(
                                f"{prefix}/ui/{mounted_frontend.revision}/{asset}"
                            )
                            resp = mounted_frontend.asset_response(
                                revision=mounted_frontend.revision,
                                asset=asset,
                                prefix=prefix,
                                request=req,
                            )
                            if resp.status_code != 200:
                                ui_ok = False
                                findings.append(
                                    Finding(
                                        "UI-R01",
                                        "UI_MANIFEST_INVALID",
                                        (package_dir / "ui" / asset).as_posix(),
                                        1,
                                        f"面板资源 `{asset}` 在挂载态返回 HTTP {resp.status_code}",
                                        "所有已声明 web.entry 与 web.styles 资源在启用态必须返回 HTTP 200",
                                        severity="BLOCKER",
                                        actual=str(resp.status_code),
                                        plugin_id=plugin_id,
                                    )
                                )
                coverage["UI-R01"] = "PASS" if ui_ok else "FAIL"
            else:
                coverage["UI-R01"] = "NOT_APPLICABLE"

            # BASE-R03 / R10: 停用、背景任务回收与零残留
            r10_ok = True
            try:
                drained = await bg_registry.unregister_group(bg_group, timeout=5.0)
                if not drained:
                    r10_ok = False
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
                r03_ok = False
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
                r10_ok = False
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
            coverage["BASE-R03"] = "PASS" if r03_ok else "FAIL"
            coverage["BASE-R10"] = "PASS" if r10_ok else "FAIL"
        else:
            coverage["BASE-R03"] = "FAIL"
            coverage["BASE-R04"] = "NOT_RUN"
            coverage["BASE-R10"] = "NOT_RUN"

        # BASE-R05 在正常启用路径未触发故障注入时如实标 NOT_VERIFIED，不冒充 PASS
        coverage.setdefault("BASE-R05", "NOT_VERIFIED")
        registry.unregister_owner(plugin_id)
        gc.collect()

    # BASE-R11: 全局环境与线程零残留检查
    r11_ok = True
    if list(sys.path) != sys_path_after_setup:
        r11_ok = False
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
        r11_ok = False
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
        coverage["BASE-R10"] = "FAIL"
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
    coverage["BASE-R11"] = "PASS" if r11_ok else "FAIL"
    return findings, coverage


async def _audit_game_adapter_runtime(
    plugin: GameAdapterPlugin,
    loc: str,
    plugin_id: str,
) -> tuple[list[Finding], dict[str, StageStatus]]:
    """Phase 1B 游戏适配器运行期边界检查，含 GAME-R05 副作用前置鉴权探针与真实覆盖率。"""
    findings: list[Finding] = []
    coverage: dict[str, StageStatus] = {
        "GAME-R01": "PASS",
        "GAME-R02": "NOT_VERIFIED",
        "GAME-R03": "NOT_VERIFIED",
        "GAME-R04": "NOT_RUN",
        "GAME-R05": "NOT_RUN",
        "GAME-R06": "NOT_RUN",
        "GAME-R07": "NOT_RUN",
        "GAME-R08": "NOT_VERIFIED",
        "GAME-R09": "NOT_VERIFIED",
        "GAME-R10": "NOT_VERIFIED",
        "GAME-R11": "NOT_VERIFIED",
        "GAME-R12": "NOT_VERIFIED",
        "GAME-R13": "NOT_APPLICABLE",
    }

    key = str(getattr(plugin, "game_type_key", "") or "").strip()
    decl = getattr(plugin, "decl", None)
    if not key or decl is None:
        coverage["GAME-R01"] = "FAIL"
        findings.append(
            Finding(
                "GAME-R01",
                "GAME_REGISTRATION",
                loc,
                1,
                "GameAdapterPlugin 缺少非空 game_type_key 或 decl",
                "提供非空稳定 game_type_key 与合法 GameTypeDecl",
                severity="ERROR",
                plugin_id=plugin_id,
            )
        )
        return findings, coverage

    game_cls, device_cls, control_cls = (
        decl.game_class,
        decl.device_class,
        decl.control_class,
    )
    if (
        not (isinstance(game_cls, type) and issubclass(game_cls, GameEntry))
        or not (
            isinstance(device_cls, type) and issubclass(device_cls, GameDeviceEntry)
        )
        or not (isinstance(control_cls, type) and issubclass(control_cls, GameControl))
        or inspect.isabstract(control_cls)
    ):
        coverage["GAME-R01"] = "FAIL"
        findings.append(
            Finding(
                "GAME-R01",
                "GAME_TYPE_PAIRING",
                loc,
                1,
                "decl 中的 game_class / device_class / control_class 未满足具体基类约束",
                "分别继承 GameEntry、GameDeviceEntry 及具体实现 GameControl",
                severity="ERROR",
                plugin_id=plugin_id,
            )
        )
        return findings, coverage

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
        coverage["GAME-R01"] = "FAIL"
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

    resolver = getattr(decl, "resolve_installation", None)
    if resolver is not None and inspect.iscoroutinefunction(resolver):
        coverage["GAME-R01"] = "FAIL"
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

    try:
        entry = game_cls()
    except Exception as exc:
        coverage["GAME-R04"] = "FAIL"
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
        return findings, coverage

    if not isinstance(getattr(entry, "devices", None), DualKeyCollection):
        coverage["GAME-R02"] = "FAIL"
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
        coverage["GAME-R04"] = "FAIL"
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
        return findings, coverage

    # GAME-R06: 投影检查
    if not isinstance(getattr(control, "busy", False), bool):
        coverage["GAME-R06"] = "FAIL"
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
        coverage["GAME-R06"] = "FAIL"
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
    else:
        if coverage["GAME-R06"] != "FAIL":
            coverage["GAME-R06"] = "PASS"

    # GAME-R05: 副作用前置鉴权顺序探针（同时拦截 subprocess/os.system 副作用与 check_subscription 顺序）
    fake_uid = uuid4()
    unsubscribed_ticket = LockTicket(
        mode="s", token=uuid4(), issuer=entry.uid, cascade=False
    )
    orig_check = control.check_subscription
    orig_popen = subprocess.Popen
    orig_run = subprocess.run
    orig_system = os.system

    for op_name in ("open", "close", "show", "hide", "minimize", "maximize"):
        op = getattr(control, op_name, None)
        if op is None:
            continue
        events: list[str] = []

        def _spy_check(
            uid: Any,
            ticket: Any,
            _orig: Any = orig_check,
            _events: list[str] = events,
        ) -> None:
            if uid == fake_uid and ticket == unsubscribed_ticket:
                _events.append("check_subscription")
            return _orig(uid, ticket)

        def _trap_side_effect(*_a: Any, _events: list[str] = events, **_kw: Any) -> Any:
            _events.append("side_effect")
            raise RuntimeError("COMPLIANCE_SIDE_EFFECT_BEFORE_AUTH")

        setattr(control, "check_subscription", _spy_check)
        setattr(subprocess, "Popen", _trap_side_effect)
        setattr(subprocess, "run", _trap_side_effect)
        setattr(os, "system", _trap_side_effect)
        try:
            try:
                await op(fake_uid, ticket=unsubscribed_ticket)
                coverage["GAME-R05"] = "FAIL"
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
                if "side_effect" in events and (
                    "check_subscription" not in events
                    or events.index("side_effect") < events.index("check_subscription")
                ):
                    coverage["GAME-R05"] = "FAIL"
                    findings.append(
                        Finding(
                            "GAME-R05",
                            "DEVICE_AUTH_ORDER",
                            loc,
                            1,
                            f"{control_cls.__name__}.{op_name} 在调用 check_subscription 前已触发外部进程副作用",
                            "必须将 self.check_subscription(uid, ticket) 置于首个外部副作用之前",
                            severity="BLOCKER",
                            symbol=op_name,
                            plugin_id=plugin_id,
                        )
                    )
                elif "check_subscription" not in events:
                    coverage["GAME-R05"] = "FAIL"
                    findings.append(
                        Finding(
                            "GAME-R05",
                            "DEVICE_AUTH_ORDER",
                            loc,
                            1,
                            f"{control_cls.__name__}.{op_name} 未调用基类 check_subscription(uid, ticket) 验票",
                            "使用原 UUID 和原票据调用 self.check_subscription(uid, ticket)",
                            severity="BLOCKER",
                            symbol=op_name,
                            plugin_id=plugin_id,
                        )
                    )
                elif coverage["GAME-R05"] != "FAIL":
                    coverage["GAME-R05"] = "PASS"
            except Exception as exc:
                coverage["GAME-R05"] = "FAIL"
                side_hit = "side_effect" in events
                findings.append(
                    Finding(
                        "GAME-R05",
                        "DEVICE_AUTH_ORDER",
                        loc,
                        1,
                        (
                            f"{control_cls.__name__}.{op_name} 在验票前触发了外部副作用"
                            if side_hit
                            else f"{control_cls.__name__}.{op_name} 未订阅时抛出 {type(exc).__name__} 而非 DeviceSubscribeError"
                        ),
                        "在任何设备查询或外部副作用前先调用 self.check_subscription(uid, ticket)",
                        severity="BLOCKER",
                        actual=f"{type(exc).__name__}: {exc}",
                        symbol=op_name,
                        plugin_id=plugin_id,
                    )
                )
        finally:
            setattr(control, "check_subscription", orig_check)
            setattr(subprocess, "Popen", orig_popen)
            setattr(subprocess, "run", orig_run)
            setattr(os, "system", orig_system)

    # GAME-R13: ClientControl.checked_process 验票
    if isinstance(control, ClientControl):
        coverage["GAME-R13"] = "PASS"
        try:
            control.checked_process(fake_uid, ticket=unsubscribed_ticket)
            coverage["GAME-R13"] = "FAIL"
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
            coverage["GAME-R13"] = "FAIL"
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
        coverage["GAME-R07"] = "FAIL"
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
        coverage["GAME-R07"] = "PASS"
    except Exception as exc:
        coverage["GAME-R07"] = "FAIL"
        findings.append(
            Finding(
                "GAME-R07",
                "DEVICE_TICKET_SCOPE",
                loc,
                1,
                f"{control_cls.__name__}.subscribe_device 抛出非预期异常 {type(exc).__name__}: {exc}",
                "使用 TRIGGER_TICKET 订阅时应抛出 DeviceSubscribeError",
                severity="ERROR",
                plugin_id=plugin_id,
            )
        )

    # GAME-R04: teardown
    try:
        await control.teardown()
        coverage["GAME-R04"] = "PASS"
    except Exception as exc:
        coverage["GAME-R04"] = "FAIL"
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

    return findings, coverage


def main() -> int:
    payload = json.loads(sys.stdin.read())
    findings, coverage = asyncio.run(_verify_plugin(payload))
    print(
        json.dumps(
            {
                "findings": [asdict(f) for f in findings],
                "rule_coverage": coverage,
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
