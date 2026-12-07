"""Stage 1 静态零执行：Python AST 调用边界与声明契约检查（BASE-S04..S13, GAME-S01..S03）。"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from typing import Literal
from urllib.parse import urlsplit

from app.plugin.types import PLUGIN_API_VERSION

from .models import Finding
from .sdk_manifest import (
    AUTHORIZED_OVERRIDE_HOOKS,
    UNRESOLVED_HOST_PRIVATE_MEMBERS,
    SdkManifest,
)

PLUGIN_BASES = {
    "BasePlugin",
    "ExtensionPlugin",
    "GameAdapterPlugin",
    "ScriptAdapterPlugin",
}
GAME_PLUGIN_BASES = {"GameAdapterPlugin"}
GAME_CONTROL_BASES = {"GameControl", "EmulatorControl", "ClientControl"}

LIFECYCLE_HOOKS = {
    "pre_enable",
    "pre_reload",
    "pre_disable",
    "pre_unload",
    "on_enable",
    "on_reload",
    "on_disable",
    "on_unload",
    "on_teardown",
    "teardown_blockers",
    "on_fail_cleanup",
}
RESERVED_PLUGIN_METHODS = {
    "system_enable",
    "system_disable",
    "system_rollback",
    "bind_runtime",
    "precheck_locks",
    "instances",
    "bind_services",
    "bind_background_tasks",
    "bind_ws_relay",
}
SDK_SELF_MEMBERS = {
    "config",
    "record",
    "services",
    "background_tasks",
    "ws_relay",
    "script_config",
    "user_config",
    "script_info",
    "user_info",
    "task_info",
    "game_session",
    "emulator",
}
MANAGER_BYPASS_CALLS = {
    "auto_mas_core.plugin.services.register",
    "auto_mas_core.plugin.services.unregister",
    "auto_mas_core.plugin.services.unregister_owner",
    "auto_mas_core.plugin.services.seal",
    "auto_mas_core.plugin.http.mount",
    "auto_mas_core.plugin.http.unmount",
    "auto_mas_core.plugin.http.bind_app",
    "auto_mas_core.plugin.http.seal",
    *(
        f"auto_mas_core.Plugin.{op}"
        for op in (
            "enable",
            "disable",
            "reload",
            "unload",
            "install",
            "uninstall",
            "shutdown",
            "seal",
        )
    ),
}
TOP_LEVEL_HOST_SIDE_EFFECT_ROOTS = {
    "auto_mas_core.Plugin",
    "auto_mas_core.Publisher",
    "auto_mas_core.PluginWsRelay",
    "auto_mas_core.send_plugin_ws_message",
    "auto_mas_core.notify.Notify",
    "auto_mas_core.services.Downloads",
    "subprocess.run",
    "subprocess.Popen",
    "subprocess.check_output",
}
TOP_LEVEL_CONFIG_MUTATIONS = {
    "add",
    "remove",
    "update",
    "commit",
    "activate",
    "add_type",
    "remove_type",
    "reload_type",
    "replace_type",
    "set_order",
    "flush",
    "register_root",
    "unregister_root",
}
BLOCKING_IO_CALLS = {
    "time.sleep",
    "subprocess.run",
    "subprocess.Popen",
    "subprocess.check_output",
}
DIRECT_WS_ROOTS = {
    "websockets",
    "websocket",
    "websocket_client",
    "httpx_ws",
    "starlette.websockets",
    "tornado.websocket",
    "fastapi.WebSocket",
    "fastapi.websockets",
    "auto_mas_core.host.core_ws",
    "auto_mas_core.Publisher",
}
WS_ROUTE_METHODS = {"websocket", "add_api_websocket_route"}
WS_CLIENT_MODULES = ("aiohttp.", "websockets.", "websocket.", "httpx_ws.")
type ServiceBinding = Literal["callable", "non_callable", "unknown"]
_DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_NON_CALLABLE_EXPRESSIONS = (
    ast.Constant,
    ast.List,
    ast.Tuple,
    ast.Set,
    ast.Dict,
    ast.ListComp,
    ast.SetComp,
    ast.DictComp,
    ast.GeneratorExp,
    ast.JoinedStr,
    ast.BinOp,
    ast.UnaryOp,
    ast.BoolOp,
    ast.Compare,
)


def _assignment_targets(node: ast.AST) -> list[ast.expr]:
    if isinstance(node, ast.Assign):
        return node.targets
    if isinstance(node, ast.AnnAssign) and node.value is not None:
        return [node.target]
    return []


def _execution_nodes(node: ast.AST) -> Iterator[ast.AST]:
    """按求值顺序遍历当前作用域，跳过嵌套声明体。"""
    if isinstance(node, (*_DEFINITIONS, ast.Lambda)):
        return
    for child in ast.iter_child_nodes(node):
        yield from _execution_nodes(child)
    yield node


def _self_attribute(node: ast.AST) -> str | None:
    if (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "self"
    ):
        return node.attr
    return None


def _is_ws_url(node: ast.AST) -> bool:
    if isinstance(node, ast.JoinedStr) and node.values:
        node = node.values[0]
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value.strip().lower().startswith(("ws://", "wss://"))
    )


def _extract_string_tuple(node: ast.AST | None) -> set[str]:
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return {
            elt.value
            for elt in node.elts
            if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
        }
    return set()


def _extract_string_mapping(node: ast.AST | None) -> dict[str, str]:
    target = node
    if (
        isinstance(target, ast.Call)
        and isinstance(target.func, ast.Name)
        and target.func.id == "MappingProxyType"
        and target.args
    ):
        target = target.args[0]
    if not isinstance(target, ast.Dict):
        return {}
    mapping: dict[str, str] = {}
    for key, val in zip(target.keys, target.values, strict=False):
        if (
            isinstance(key, ast.Constant)
            and isinstance(key.value, str)
            and isinstance(val, ast.Constant)
            and isinstance(val.value, str)
        ):
            mapping[key.value] = val.value
    return mapping


def _normalize_route_path(raw: str) -> str:
    return "/" + raw.strip("/")


class BoundaryVisitor(ast.NodeVisitor):
    """作用域数据流 AST 检查器：严格约束边界调用与输出，绝不干涉插件内部实现。"""

    def __init__(
        self,
        path: str,
        manifest: SdkManifest,
        peers: set[str],
        *,
        plugin_id: str | None = None,
    ) -> None:
        self.path = path
        self.manifest = manifest
        self.peers = peers
        self.plugin_id = plugin_id
        self.names: dict[str, str] = {}
        self.type_only_bindings: set[str] = set()
        self.module_callable_names: set[str] = set()
        self.findings: list[Finding] = []
        self.class_bases: dict[str, set[str]] = {}
        self.bases: set[str] = set()
        self.current_class: str = ""
        self.function: str = ""
        self.type_only: bool = False
        self.depth: int = 0  # 0 表示模块顶层
        self.game_type_keys: list[tuple[str, int]] = []

    def issue(
        self,
        node: ast.AST,
        rule: str,
        category: str,
        error: str,
        expected: str,
        *,
        severity: str = "ERROR",
        actual: str | None = None,
        symbol: str | None = None,
    ) -> None:
        self.findings.append(
            Finding(
                rule=rule,
                category=category,
                file=self.path,
                line=getattr(node, "lineno", 1) or 1,
                error=error,
                expected=expected,
                severity=severity,  # type: ignore[arg-type]
                actual=actual,
                plugin_id=self.plugin_id,
                symbol=symbol,
            )
        )

    def resolve(self, node: ast.AST | None) -> str:
        if isinstance(node, ast.Name):
            return self.names.get(node.id, node.id)
        if isinstance(node, ast.Attribute):
            parent = self.resolve(node.value)
            if (
                parent == "self"
                and node.attr in SDK_SELF_MEMBERS
                and (self.bases & (PLUGIN_BASES | GAME_CONTROL_BASES))
            ):
                return f"auto_mas_core.instance.{node.attr}"
            return f"{parent}.{node.attr}" if parent else node.attr
        if isinstance(node, ast.Call):
            return self.resolve(node.func)
        if isinstance(node, ast.Subscript):
            return self.resolve(node.value)
        return ""

    def _is_sdk_derived(self, resolved: str) -> bool:
        return resolved.startswith("auto_mas_core.") or resolved == "auto_mas_core"

    def _report_ws_bypass(self, node: ast.AST, symbol: str) -> None:
        if self.type_only:
            return
        self.issue(
            node,
            "BASE-S13",
            "WS_DIRECT_BYPASS",
            f"检测到绕过框架的 WebSocket 接入：`{symbol}`",
            "通过 self.ws_relay 的 send_completed/send_failed/send_error/send "
            "或 auto_mas_core.send_plugin_ws_message 发送插件消息",
            severity="BLOCKER",
            symbol=symbol,
        )

    def _check_ws_import(self, node: ast.AST, module: str) -> bool:
        if self.type_only:
            return False
        for root in DIRECT_WS_ROOTS:
            if module == root or module.startswith(root + "."):
                self._report_ws_bypass(node, module)
                return True
        return False

    def _bind_name(self, name: str, resolved: str) -> None:
        self.names[name] = resolved
        if self.type_only:
            self.type_only_bindings.add(name)
        else:
            self.type_only_bindings.discard(name)

    def _check_module_import(self, node: ast.AST, module: str) -> None:
        top = module.split(".", 1)[0]
        if top == "app":
            self.issue(
                node,
                "BASE-S05",
                "HOST_INTERNAL_IMPORT",
                f"直接导入宿主内部模块 `{module}`",
                "所有宿主能力必须通过公开 SDK `auto_mas_core` 访问",
                severity="BLOCKER",
                actual=module,
                symbol=module,
            )
        elif top in self.peers:
            self.issue(
                node,
                "BASE-S05",
                "CROSS_PLUGIN_IMPLEMENTATION",
                f"直接导入其他运行时插件实现 `{module}`",
                "跨插件协作必须通过 `requires`/`wants` + `self.services` 服务契约调用",
                severity="BLOCKER",
                actual=module,
                symbol=module,
            )

    def _check_sdk_symbol(self, node: ast.AST, module: str, name: str) -> None:
        if name == "*":
            self.issue(
                node,
                "BASE-S06",
                "SDK_EXPORT_NOT_PUBLIC",
                f"从 `{module}` 使用通配符导入 `*`，无法逐项核验公开导出",
                "显式导入所使用的公开 SDK 符号",
                severity="WARN",
                actual=f"from {module} import *",
            )
            return
        if name.startswith("_"):
            self.issue(
                node,
                "BASE-S06",
                "SDK_EXPORT_NOT_PUBLIC",
                f"从 SDK `{module}` 导入私有符号 `{name}`",
                "只允许导入 SDK 公开导出符号（不以 `_` 开头）",
                severity="BLOCKER",
                actual=f"{module}.{name}",
                symbol=f"{module}.{name}",
            )
            return

        if module.startswith("auto_mas_core.host"):
            exports = self.manifest.submodule_exports.get(module)
            if exports is not None and name not in exports:
                self._report_missing_sdk_export(node, module, name)
            elif module not in self.manifest.known_submodules:
                self._report_missing_sdk_export(node, module, name)
            return

        exports = self.manifest.submodule_exports.get(module)
        sub_candidate = f"{module}.{name}"
        if sub_candidate in self.manifest.known_submodules:
            return
        if exports is not None and name not in exports:
            self._report_missing_sdk_export(node, module, name)

    def _report_missing_sdk_export(self, node: ast.AST, module: str, name: str) -> None:
        if self.type_only:
            self.issue(
                node,
                "BASE-S06",
                "SDK_TYPE_EXPORT_MISSING",
                f"在 TYPE_CHECKING 分支中引用了目标 SDK 未公开导出的类型 `{module}.{name}`",
                "确保类型注解引用的符号已由目标宿主 SDK 公开导出",
                severity="ERROR",
                actual=f"{module}.{name}",
                symbol=f"{module}.{name}",
            )
        else:
            self.issue(
                node,
                "BASE-S06",
                "SDK_RUNTIME_EXPORT_MISSING",
                f"运行期导入了目标 SDK 未公开导出的符号 `{module}.{name}`",
                "只导入目标宿主 SDK `__all__` 中已公开导出的符号",
                severity="BLOCKER",
                actual=f"{module}.{name}",
                symbol=f"{module}.{name}",
            )

    def _is_type_checking_guard(self, test: ast.AST) -> bool:
        resolved = self.resolve(test)
        if resolved in {"typing.TYPE_CHECKING", "TYPE_CHECKING"}:
            return True
        if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And):
            return any(self._is_type_checking_guard(v) for v in test.values)
        return False

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self._check_module_import(node, alias.name)
            self._check_ws_import(node, alias.name)
            bound = alias.asname or alias.name.split(".", 1)[0]
            self._bind_name(
                bound, alias.name if alias.asname else alias.name.split(".", 1)[0]
            )

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.level:
            return
        module = node.module or ""
        self._check_module_import(node, module)
        direct_ws_import = self._check_ws_import(node, module)
        for alias in node.names:
            bound = alias.asname or alias.name
            full = f"{module}.{alias.name}" if module else alias.name
            if not direct_ws_import:
                self._check_ws_import(node, full)
            self._bind_name(bound, full)
            if module == "auto_mas_core" or module.startswith("auto_mas_core."):
                self._check_sdk_symbol(node, module, alias.name)

    def visit_If(self, node: ast.If) -> None:
        if self._is_type_checking_guard(node.test):
            prev = self.type_only
            self.type_only = True
            for stmt in node.body:
                self.visit(stmt)
            self.type_only = prev
            for stmt in node.orelse:
                self.visit(stmt)
            return
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        if (
            self.type_only
            or not isinstance(node.ctx, ast.Load)
            or node.id not in self.type_only_bindings
        ):
            return
        resolved = self.resolve(node)
        self._check_ws_import(node, resolved)
        if resolved.startswith("auto_mas_core"):
            self.issue(
                node,
                "BASE-S06",
                "SDK_RUNTIME_TYPE_ONLY_REFERENCE",
                f"运行期直接求值了仅在 TYPE_CHECKING 中导入的 SDK 符号 `{node.id}`",
                "运行期需使用的 SDK 符号须在运行路径合法导出并导入，或使用字符串/延迟注解避免运行期求值",
                severity="BLOCKER",
                actual=self.names.get(node.id, node.id),
                symbol=self.names.get(node.id, node.id),
            )

    def visit_Module(self, node: ast.Module) -> None:
        # 生命周期在模块加载完毕后才执行，可以引用其后定义的模块级函数。
        for stmt in node.body:
            if isinstance(stmt, _DEFINITIONS):
                self.module_callable_names.add(stmt.name)
            for target in _assignment_targets(stmt):
                if isinstance(target, ast.Name):
                    self.module_callable_names.discard(target.id)
        self.generic_visit(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        prev_bases = self.bases
        prev_names = self.names.copy()
        prev_type_only_bindings = self.type_only_bindings.copy()
        prev_class = self.current_class
        prev_depth = self.depth

        bases: set[str] = set()
        for base in node.bases:
            resolved = self.resolve(base)
            if self._is_sdk_derived(resolved):
                bases.add(resolved.rsplit(".", 1)[-1])
            bases.update(self.class_bases.get(resolved, set()))
            if isinstance(base, ast.Name):
                bases.update(self.class_bases.get(base.id, set()))

        self.class_bases[node.name] = bases
        self.bases = bases
        self.current_class = node.name
        self.depth += 1

        if bases & PLUGIN_BASES:
            self._audit_plugin_class(node, bases)
        if bases & GAME_CONTROL_BASES:
            self._audit_game_control_class(node, bases)

        for stmt in node.body:
            self.visit(stmt)

        self.names = prev_names
        self.type_only_bindings = prev_type_only_bindings
        self.bases = prev_bases
        self.current_class = prev_class
        self.depth = prev_depth

    def _service_binding(
        self,
        value: ast.expr | None,
        names: set[str],
        instance_bindings: dict[str, ServiceBinding],
    ) -> ServiceBinding:
        if isinstance(value, _NON_CALLABLE_EXPRESSIONS):
            return "non_callable"
        if (
            isinstance(value, ast.Lambda)
            or (isinstance(value, ast.Name) and value.id in names)
            or (
                isinstance(value, ast.Call)
                and self.resolve(value.func) in {"partial", "functools.partial"}
            )
        ):
            return "callable"
        attr = _self_attribute(value) if value is not None else None
        return instance_bindings.get(attr, "unknown") if attr else "unknown"

    def _lifecycle_service_bindings(
        self,
        methods: dict[str, ast.FunctionDef | ast.AsyncFunctionDef],
        bindings: dict[str, ServiceBinding],
        provided_methods: set[str],
    ) -> None:
        """按宿主启用顺序记录服务属性最后一次赋值，分支内赋值交由运行期验证。"""

        def bind(node: ast.AST, *, conditional: bool) -> None:
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                state = (
                    "unknown"
                    if conditional
                    else self._service_binding(
                        node.value, self.module_callable_names, bindings
                    )
                )
                for target in _assignment_targets(node):
                    if (attr := _self_attribute(target)) is not None:
                        bindings[attr] = state
            if (
                isinstance(node, ast.Call)
                and self.resolve(node.func) in {"setattr", "builtins.setattr"}
                and len(node.args) >= 2
                and isinstance(node.args[0], ast.Name)
                and node.args[0].id == "self"
            ):
                name = node.args[1]
                if isinstance(name, ast.Constant) and isinstance(name.value, str):
                    bindings[name.value] = "unknown"
                else:
                    for attr in bindings.keys() | provided_methods:
                        bindings[attr] = "unknown"

        for name in ("__init__", "pre_enable", "on_enable"):
            method = methods.get(name)
            if method is not None:
                for stmt in method.body:
                    for child in _execution_nodes(stmt):
                        bind(child, conditional=child is not stmt)

    def _audit_plugin_class(self, node: ast.ClassDef, bases: set[str]) -> None:
        requires: set[str] = set()
        wants: set[str] = set()
        provides: dict[str, str] = {}
        provides_node: ast.AST | None = None
        methods: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
        bindings: dict[str, ServiceBinding] = {}
        class_callable_names = self.module_callable_names.copy()
        seen_routes: dict[tuple[str, str], int] = {}
        has_game_key = False
        has_game_decl = False

        for stmt in node.body:
            if isinstance(stmt, _DEFINITIONS):
                bindings[stmt.name] = "callable"
                class_callable_names.add(stmt.name)
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                methods[stmt.name] = stmt
                # 路由重复检查（BASE-S11）
                for dec in stmt.decorator_list:
                    dec_fn = dec.func if isinstance(dec, ast.Call) else dec
                    if self.resolve(dec_fn).endswith(".plugin_route") and isinstance(
                        dec, ast.Call
                    ):
                        if (
                            dec.args
                            and isinstance(dec.args[0], ast.Constant)
                            and isinstance(dec.args[0].value, str)
                        ):
                            norm_path = _normalize_route_path(dec.args[0].value)
                            route_methods = {"GET"}
                            for kw in dec.keywords:
                                if kw.arg == "methods":
                                    extracted = {
                                        m.upper()
                                        for m in _extract_string_tuple(kw.value)
                                    }
                                    if extracted:
                                        route_methods = extracted
                            for method_verb in sorted(route_methods):
                                key = (norm_path, method_verb)
                                if key in seen_routes:
                                    self.issue(
                                        dec,
                                        "BASE-S11",
                                        "CONTRACT_SIGNATURE_VIOLATION",
                                        f"重复声明插件路由 {method_verb} {norm_path}（与第 {seen_routes[key]} 行冲突）",
                                        "同插件内 (规范化路径, HTTP 方法) 必须唯一，避免静默覆盖",
                                        severity="BLOCKER",
                                        actual=f"{method_verb} {norm_path}",
                                    )
                                else:
                                    seen_routes[key] = dec.lineno
            elif isinstance(stmt, (ast.Assign, ast.AnnAssign)):
                state = self._service_binding(stmt.value, class_callable_names, {})
                for tgt in _assignment_targets(stmt):
                    if not isinstance(tgt, ast.Name):
                        continue
                    bindings[tgt.id] = state
                    if state == "callable":
                        class_callable_names.add(tgt.id)
                    else:
                        class_callable_names.discard(tgt.id)
                    if tgt.id == "requires":
                        requires = _extract_string_tuple(stmt.value)
                    elif tgt.id == "wants":
                        wants = _extract_string_tuple(stmt.value)
                    elif tgt.id == "provides_services":
                        provides = _extract_string_mapping(stmt.value)
                        provides_node = stmt
                    elif tgt.id == "game_type_key":
                        has_game_key = True
                        if isinstance(stmt.value, ast.Constant) and isinstance(
                            stmt.value.value, str
                        ):
                            if not stmt.value.value.strip():
                                self.issue(
                                    stmt,
                                    "GAME-S01",
                                    "GAME_DECLARATION",
                                    "game_type_key 不能为空字符串",
                                    "声明非空、稳定的 game_type_key",
                                )
                            else:
                                self.game_type_keys.append(
                                    (stmt.value.value.strip(), stmt.lineno)
                                )
                    elif tgt.id == "decl":
                        has_game_decl = True
            else:
                # 类体的分支也可能为实例提供属性，执行结果留给运行期验证。
                for child in _execution_nodes(stmt):
                    for target in _assignment_targets(child):
                        if isinstance(target, ast.Name):
                            bindings[target.id] = "unknown"
                            class_callable_names.discard(target.id)

        # BASE-S10: provides_services 方法存在性与公开性检查
        if provides_node is not None:
            self._lifecycle_service_bindings(methods, bindings, set(provides.values()))
            has_custom_base = any(
                not self._is_sdk_derived(base_name)
                and base_name
                not in {
                    "object",
                    "builtins.object",
                    "ABC",
                    "abc.ABC",
                    "Generic",
                    "typing.Generic",
                }
                for base_name in map(self.resolve, node.bases)
            )
            for svc_name, method_name in provides.items():
                state = bindings.get(method_name)
                if method_name.startswith("_"):
                    self.issue(
                        provides_node,
                        "BASE-S10",
                        "CONTRACT_SIGNATURE_VIOLATION",
                        f"provides_services[{svc_name!r}] 指向私有方法 `{method_name}`",
                        "对外服务必须映射到插件类的公开可调用方法（不以 `_` 开头）",
                        severity="BLOCKER",
                        actual=method_name,
                        symbol=svc_name,
                    )
                elif state != "callable":
                    label = (
                        f"provides_services[{svc_name!r}] 指向的属性 `{method_name}`"
                    )
                    uncertain = state == "unknown" or (
                        state is None and has_custom_base
                    )
                    if state == "non_callable":
                        error = f"{label} 在服务注册前绑定为不可调用的值"
                    elif uncertain:
                        error = f"无法静态确认 {label} 可调用，由运行期服务注册验收"
                    else:
                        error = f"{label} 未定义或未在启用前绑定"
                    self.issue(
                        provides_node,
                        "BASE-S10",
                        "CONTRACT_SIGNATURE_VIOLATION",
                        error,
                        "在插件类或基类上实现公开方法，或在 __init__、pre_enable、on_enable 中绑定公开可调用对象",
                        severity="WARN" if uncertain else "BLOCKER",
                        actual=method_name,
                        symbol=svc_name,
                    )

        # BASE-S10: 扫描方法内字面量 services.require / services.get 与 requires/wants 一致性
        for fn in methods.values():
            for sub in ast.walk(fn):
                if not isinstance(sub, ast.Call):
                    continue
                if isinstance(sub.func, ast.Attribute) and sub.func.attr in {
                    "require",
                    "get",
                }:
                    owner = sub.func.value
                    if (
                        isinstance(owner, ast.Attribute)
                        and owner.attr == "services"
                        and isinstance(owner.value, ast.Name)
                        and owner.value.id == "self"
                        and sub.args
                        and isinstance(sub.args[0], ast.Constant)
                        and isinstance(sub.args[0].value, str)
                    ):
                        svc = sub.args[0].value
                        if sub.func.attr == "require" and svc not in requires:
                            self.issue(
                                sub,
                                "BASE-S10",
                                "CONTRACT_SIGNATURE_VIOLATION",
                                f"调用了 self.services.require({svc!r}) 但未在 requires 中声明",
                                "所有硬依赖服务必须声明在类属性 requires 中以便宿主计算依赖与级联顺序",
                                severity="BLOCKER",
                                actual=svc,
                                symbol=svc,
                            )
                        elif (
                            sub.func.attr == "get"
                            and svc not in requires
                            and svc not in wants
                        ):
                            self.issue(
                                sub,
                                "BASE-S10",
                                "CONTRACT_SIGNATURE_VIOLATION",
                                f"调用了 self.services.get({svc!r}) 但未在 wants 或 requires 中声明",
                                "建议将可选服务声明在 wants 中，方便宿主展示降级状态与依赖图",
                                severity="WARN",
                                actual=svc,
                                symbol=svc,
                            )

        # GAME-S01: GameAdapterPlugin 声明检查
        if bases & GAME_PLUGIN_BASES and not node.name.startswith("_"):
            if not has_game_key:
                self.issue(
                    node,
                    "GAME-S01",
                    "GAME_DECLARATION",
                    f"GameAdapterPlugin 子类 `{node.name}` 未声明 game_type_key",
                    "声明非空且唯一的类属性 game_type_key",
                )
            if not has_game_decl and "decl" not in methods:
                self.issue(
                    node,
                    "GAME-S01",
                    "GAME_DECLARATION",
                    f"GameAdapterPlugin 子类 `{node.name}` 未声明 decl",
                    "提供 GameTypeDecl（含 game_class/device_class/control_class/search）",
                )

    def _audit_game_control_class(self, node: ast.ClassDef, bases: set[str]) -> None:
        for stmt in node.body:
            if not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if stmt.name == "__init__":
                pos_args = [*stmt.args.posonlyargs, *stmt.args.args]
                kw_names = {a.arg for a in [*pos_args, *stmt.args.kwonlyargs]}
                if (
                    "config" not in kw_names
                    and stmt.args.kwarg is None
                    and len(pos_args) < 2
                ):
                    self.issue(
                        stmt,
                        "GAME-S02",
                        "GAME_SIGNATURE",
                        f"控制器 `{node.name}.__init__` 无法接收宿主传入的 config 参数",
                        "支持 __init__(self, config=None) 或兼容 config=entry 关键字参数",
                    )

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        for expr in [*node.decorator_list, *node.args.defaults, *node.args.kw_defaults]:
            if expr is not None:
                self.visit(expr)
        prev_names = self.names.copy()
        prev_type_only_bindings = self.type_only_bindings.copy()
        prev_fn = self.function
        prev_depth = self.depth
        self.function = node.name
        self.depth += 1

        in_plugin = bool(self.bases & PLUGIN_BASES)
        if in_plugin:
            if node.name in LIFECYCLE_HOOKS and not isinstance(
                node, ast.AsyncFunctionDef
            ):
                self.issue(
                    node,
                    "BASE-S09",
                    "CONTRACT_SIGNATURE_VIOLATION",
                    f"生命周期钩子 `{node.name}` 被定义为同步函数",
                    "所有 BasePlugin 生命周期钩子必须使用 async def",
                    severity="BLOCKER",
                    symbol=node.name,
                )
            if node.name in RESERVED_PLUGIN_METHODS:
                self.issue(
                    node,
                    "BASE-S09",
                    "CONTRACT_SIGNATURE_VIOLATION",
                    f"覆写了宿主保留框架方法 `{node.name}`",
                    "仅通过业务钩子扩展功能，不得覆写 system_enable/system_disable/bind_runtime 等宿主接线方法",
                    severity="BLOCKER",
                    symbol=node.name,
                )
            if node.name == "on_fail_cleanup":
                param_names = {
                    arg.arg
                    for arg in [
                        *node.args.posonlyargs,
                        *node.args.args,
                        *node.args.kwonlyargs,
                    ]
                }
                if (
                    not {"during", "lifecycle_context", "exc"} <= param_names
                    and node.args.kwarg is None
                ):
                    self.issue(
                        node,
                        "BASE-S09",
                        "CONTRACT_SIGNATURE_VIOLATION",
                        "on_fail_cleanup 签名无法接收宿主的 (during, lifecycle_context, exc) 参数",
                        "声明 async def on_fail_cleanup(self, during, lifecycle_context, exc)",
                        severity="BLOCKER",
                        symbol="on_fail_cleanup",
                    )
            if node.name == "__init__":
                pos_all = [*node.args.posonlyargs, *node.args.args]
                # 宿主以关键字方式调用 cls(config=..., record=...)：
                # 1. `config`/`record` 必须能按关键字接收（位于 args[1:] 或 kwonlyargs，或存在 **kwargs）；
                # 2. 除 self / config / record 外，不得有其他缺少默认值的必填形参；
                # 3. 位置专用参数（posonlyargs[1:]）若无默认值同样无法被关键字调用满足。
                non_self_pos = pos_all[1:]
                pos_default_start = len(non_self_pos) - len(node.args.defaults)
                kw_accepts = node.args.kwarg is not None or {"config", "record"} <= {
                    a.arg for a in [*node.args.args[1:], *node.args.kwonlyargs]
                }
                posonly_names = {a.arg for a in node.args.posonlyargs[1:]}
                extra_required_pos = any(
                    idx < pos_default_start
                    and (
                        arg.arg in posonly_names or arg.arg not in {"config", "record"}
                    )
                    for idx, arg in enumerate(non_self_pos)
                )
                extra_required_kw = any(
                    default is None and arg.arg not in {"config", "record"}
                    for arg, default in zip(
                        node.args.kwonlyargs, node.args.kw_defaults, strict=False
                    )
                )
                if not kw_accepts or extra_required_pos or extra_required_kw:
                    self.issue(
                        node,
                        "BASE-S09",
                        "CONTRACT_SIGNATURE_VIOLATION",
                        "插件 __init__ 签名与宿主构造调用 (config=..., record=...) 不兼容",
                        "支持 def __init__(self, config=None, record=None) 并调用 super().__init__(config=config, record=record)",
                        severity="BLOCKER",
                        symbol="__init__",
                    )

            for dec in node.decorator_list:
                dec_fn = dec.func if isinstance(dec, ast.Call) else dec
                if self.resolve(dec_fn).endswith(".plugin_route"):
                    positional = [*node.args.posonlyargs, *node.args.args]
                    if (
                        node.name.startswith("_")
                        or len(positional) not in (1, 2)
                        or node.args.kwonlyargs
                        or node.args.vararg
                        or node.args.kwarg
                    ):
                        self.issue(
                            node,
                            "BASE-S11",
                            "CONTRACT_SIGNATURE_VIOLATION",
                            f"@plugin_route 处理器 `{node.name}` 名称或签名不合网关约定",
                            "使用非 `_` 公开方法，除 self 外仅接收 0 个参数或 1 个 request 参数",
                            severity="BLOCKER",
                            symbol=node.name,
                        )
                    if (
                        isinstance(dec, ast.Call)
                        and dec.args
                        and isinstance(dec.args[0], ast.Constant)
                    ):
                        raw_path = str(dec.args[0].value)
                        norm = _normalize_route_path(raw_path)
                        if (
                            norm == "/ui"
                            or norm.startswith("/ui/")
                            or "{" in raw_path
                            or "}" in raw_path
                        ):
                            self.issue(
                                dec,
                                "BASE-S11",
                                "CONTRACT_SIGNATURE_VIOLATION",
                                f"@plugin_route 路径 `{raw_path}` 使用了保留 /ui 前缀或参数模板",
                                "避开 /ui 前缀；如需路径参数请使用 BasePlugin.api_router",
                                severity="BLOCKER",
                                actual=raw_path,
                            )

        # 绑定参数类型注解，用于追踪传入的 SDK 对象（如 entry: ConfigEntry）
        for arg in [
            *node.args.posonlyargs,
            *node.args.args,
            *node.args.kwonlyargs,
            node.args.vararg,
            node.args.kwarg,
        ]:
            if arg is not None and arg.arg != "self":
                self._bind_name(arg.arg, self.resolve(arg.annotation) or arg.arg)

        for stmt in node.body:
            self.visit(stmt)

        self.names = prev_names
        self.type_only_bindings = prev_type_only_bindings
        self.function = prev_fn
        self.depth = prev_depth

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Assign(self, node: ast.Assign) -> None:
        self.visit(node.value)
        resolved = self.resolve(node.value)
        for target in node.targets:
            if isinstance(target, ast.Name):
                self._bind_name(target.id, resolved)
            elif isinstance(target, (ast.Attribute, ast.Subscript)):
                self.visit(target)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value is not None:
            self.visit(node.value)
        resolved = (
            self.resolve(node.value)
            if node.value is not None
            else self.resolve(node.annotation)
        )
        if isinstance(node.target, ast.Name):
            self._bind_name(node.target.id, resolved)
        elif isinstance(node.target, (ast.Attribute, ast.Subscript)):
            self.visit(node.target)

    def visit_With(self, node: ast.With | ast.AsyncWith) -> None:
        for item in node.items:
            self.visit(item.context_expr)
            if isinstance(item.optional_vars, ast.Name):
                self._bind_name(item.optional_vars.id, self.resolve(item.context_expr))
        for stmt in node.body:
            self.visit(stmt)

    visit_AsyncWith = visit_With

    def visit_Attribute(self, node: ast.Attribute) -> None:
        parent = self.resolve(node.value)
        attr = node.attr
        if f"{parent}.{attr}" in DIRECT_WS_ROOTS:
            self._report_ws_bypass(node, f"{parent}.{attr}")
        is_private = attr.startswith("_") and not (
            attr.startswith("__") and attr.endswith("__")
        )

        if is_private:
            if self._is_sdk_derived(parent) and attr not in AUTHORIZED_OVERRIDE_HOOKS:
                self.issue(
                    node,
                    "BASE-S07",
                    "HOST_PRIVATE_MEMBER",
                    f"经 SDK 对象访问宿主私有成员 `{parent}.{attr}`",
                    "仅通过 SDK 公开属性与方法访问宿主；插件自身私有成员与普通第三方库不受限制",
                    severity="BLOCKER",
                    actual=f"{parent}.{attr}",
                    symbol=f"{parent.rsplit('.', 1)[-1]}.{attr}",
                )
            elif attr in UNRESOLVED_HOST_PRIVATE_MEMBERS and parent != "self":
                # 无法静态确认对象来源时绝不硬拦，仅对极窄宿主专有签名给出告警线索
                self.issue(
                    node,
                    "BASE-S07",
                    "HOST_BOUNDARY_UNRESOLVED",
                    f"疑似访问宿主专有私有成员 `{attr}`（对象来源 `{parent or '<expr>'}` 无法静态确认）",
                    "请核对接收者是否为宿主/SDK 对象；若是插件自身对象则忽略，若是宿主对象请改用公开接口",
                    severity="WARN",
                    actual=f"{parent}.{attr}" if parent else attr,
                    symbol=attr,
                )

        if (
            self.function == "pre_enable"
            and parent == "self"
            and attr == "config"
            and (self.bases & PLUGIN_BASES)
        ):
            self.issue(
                node,
                "BASE-S12",
                "LIFECYCLE_OUTPUT_VIOLATION",
                "在 pre_enable() 中读取尚未激活的持久化 self.config",
                "pre_enable 阶段配置仍处于冷态，请在 on_enable() 中读取激活后的 config",
                severity="ERROR",
                symbol="self.config",
            )
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if self.type_only or not isinstance(node.value, str) or not _is_ws_url(node):
            return
        try:
            url = urlsplit(node.value.strip())
        except ValueError:
            return
        if "/api/core/ws" in url.path or (url.hostname or "").rstrip(".") in {
            "localhost",
            "127.0.0.1",
            "::1",
        }:
            self._report_ws_bypass(node, "MAS WebSocket URL")

    def visit_Call(self, node: ast.Call) -> None:
        fn = self.resolve(node.func)
        receiver, _, member = fn.rpartition(".")
        route_owner, _, route_attr = receiver.rpartition(".")
        if member in WS_ROUTE_METHODS and (
            receiver.startswith(("fastapi.", "starlette."))
            or (
                not self.function
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "api_router"
            )
            or (
                route_attr == "api_router"
                and (
                    (route_owner == "self" and self.bases & PLUGIN_BASES)
                    or self.class_bases.get(route_owner, set()) & PLUGIN_BASES
                )
            )
        ):
            self._report_ws_bypass(node, fn)
        if (
            member == "ws_connect"
            and (receiver or isinstance(node.func, ast.Attribute))
            and (
                receiver.startswith(WS_CLIENT_MODULES)
                or any(_is_ws_url(arg) for arg in node.args)
                or any(_is_ws_url(kw.value) for kw in node.keywords)
            )
        ):
            self._report_ws_bypass(node, fn)

        # BASE-S05: 动态导入
        if fn in {"importlib.import_module", "__import__"}:
            if (
                node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                self._check_module_import(node, node.args[0].value)
                self._check_ws_import(node, node.args[0].value)
            else:
                self.issue(
                    node,
                    "BASE-S05",
                    "HOST_INTERNAL_IMPORT",
                    f"动态导入 `{fn}(...)` 目标无法静态确认",
                    "优先使用显式静态导入；动态目标须在隔离动态阶段验证边界",
                    severity="WARN",
                )

        # BASE-S07: 反射访问宿主私有成员
        if fn in {"getattr", "setattr", "hasattr", "delattr"} and len(node.args) >= 2:
            target_obj = self.resolve(node.args[0])
            attr_arg = node.args[1]
            if isinstance(attr_arg, ast.Constant) and isinstance(attr_arg.value, str):
                attr_name = attr_arg.value
                if f"{target_obj}.{attr_name}" in DIRECT_WS_ROOTS:
                    self._report_ws_bypass(node, f"{target_obj}.{attr_name}")
                is_priv = attr_name.startswith("_") and not (
                    attr_name.startswith("__") and attr_name.endswith("__")
                )
                if is_priv and (
                    self._is_sdk_derived(target_obj)
                    and attr_name not in AUTHORIZED_OVERRIDE_HOOKS
                ):
                    self.issue(
                        node,
                        "BASE-S07",
                        "HOST_PRIVATE_MEMBER",
                        f"通过 `{fn}` 反射访问宿主私有成员 `{attr_name}`",
                        "禁止通过反射读写宿主/SDK 私有属性",
                        severity="BLOCKER",
                        actual=f"{fn}({target_obj}, {attr_name!r})",
                        symbol=attr_name,
                    )
                elif (
                    is_priv
                    and attr_name in UNRESOLVED_HOST_PRIVATE_MEMBERS
                    and target_obj != "self"
                ):
                    self.issue(
                        node,
                        "BASE-S07",
                        "HOST_BOUNDARY_UNRESOLVED",
                        f"疑似通过 `{fn}` 反射访问宿主专有私有成员 `{attr_name}`（来源无法静态确认）",
                        "请确认目标对象来源；禁止反射穿透宿主/SDK 私有成员",
                        severity="WARN",
                        actual=f"{fn}({target_obj}, {attr_name!r})",
                        symbol=attr_name,
                    )

        # BASE-S08: 绕过管理器 & 导入期副作用
        if fn in MANAGER_BYPASS_CALLS:
            self.issue(
                node,
                "BASE-S08",
                "HOST_BOUNDARY_BYPASS",
                f"直接调用宿主管理器写操作 `{fn}`",
                "通过声明式类属性与生命周期钩子向宿主注册服务、路由与状态",
                severity="BLOCKER",
                actual=fn,
                symbol=fn,
            )
        is_top_level_side_effect = self.depth == 0 and (
            any(
                fn == root or fn.startswith(root + ".")
                for root in TOP_LEVEL_HOST_SIDE_EFFECT_ROOTS
            )
            or (
                fn.startswith("auto_mas_core.Config.")
                and fn.rsplit(".", 1)[-1] in TOP_LEVEL_CONFIG_MUTATIONS
            )
        )
        if is_top_level_side_effect:
            self.issue(
                node,
                "BASE-S08",
                "LIFECYCLE_OUTPUT_VIOLATION",
                f"模块顶层（导入期）调用了带副作用的 `{fn}`",
                "load() 阶段不执行业务副作用，请移至 on_enable() 或具体业务方法中执行",
                severity="ERROR",
                actual=fn,
                symbol=fn,
            )

        # BASE-S12: 生命周期禁区与裸后台任务
        if (
            self.function == "pre_enable"
            and fn.endswith(".services.require")
            and (self.bases & PLUGIN_BASES)
        ):
            self.issue(
                node,
                "BASE-S12",
                "LIFECYCLE_OUTPUT_VIOLATION",
                "在 pre_enable() 中调用 self.services.require(...)",
                "上游 requires 依赖在 pre_enable 之后才级联启用，请移至 on_enable() 调用",
                severity="ERROR",
            )
        if self.function == "teardown_blockers" and (self.bases & PLUGIN_BASES):
            if fn in BLOCKING_IO_CALLS or fn in MANAGER_BYPASS_CALLS:
                self.issue(
                    node,
                    "BASE-S12",
                    "LIFECYCLE_OUTPUT_VIOLATION",
                    f"teardown_blockers() 中包含阻塞 I/O 或生命周期调用 `{fn}`",
                    "teardown_blockers() 必须只读且快速返回 list[str]，不得阻塞或重入生命周期",
                    severity="ERROR",
                    actual=fn,
                )
        if fn in {"asyncio.create_task", "threading.Thread.start"}:
            self.issue(
                node,
                "BASE-S12",
                "LIFECYCLE_OUTPUT_VIOLATION",
                f"创建了脱离 self.background_tasks 的并发任务 `{fn}`",
                "后台任务优先通过 self.background_tasks.spawn 提交，并确保停用后零残留",
                severity="WARN",
                actual=fn,
            )

        # GAME-S03: 票据伪造、TRIGGER_TICKET 订阅、按进程名全局强杀
        if fn == "auto_mas_core.LockTicket" or fn.endswith(".LockTicket"):
            self.issue(
                node,
                "GAME-S03",
                "TICKET_BYPASS",
                "插件尝试自行构造 LockTicket 获取设备/配置操作权",
                "LockTicket 只能由宿主配置节点与 GameManager.subscribe 签发并透传",
                severity="BLOCKER",
                symbol="LockTicket",
            )
        if fn.endswith(".subscribe_device"):
            for arg in [*node.args, *(kw.value for kw in node.keywords)]:
                if self.resolve(arg).endswith("TRIGGER_TICKET"):
                    self.issue(
                        node,
                        "GAME-S03",
                        "TICKET_BYPASS",
                        "尝试将 TRIGGER_TICKET 传入 subscribe_device",
                        "TRIGGER_TICKET 仅供用户界面触发器直通，不得用于建立设备订阅",
                        severity="BLOCKER",
                        symbol="TRIGGER_TICKET",
                    )
        if fn in {"subprocess.run", "subprocess.Popen", "os.system"}:
            cmd_text = " ".join(
                str(c.value)
                for c in ast.walk(node)
                if isinstance(c, ast.Constant) and isinstance(c.value, str)
            )
            if re.search(r"(?i)\btaskkill\b.*\s/im\b|\bpkill\b|\bkillall\b", cmd_text):
                self.issue(
                    node,
                    "GAME-S03",
                    "PROCESS_SCOPE_BYPASS",
                    "检测到按进程名全局终止命令（taskkill /IM / pkill / killall）",
                    "进程清理必须限定于当前会话与可区分归属的 PID/创建时间/路径，禁止按名称误杀外部进程",
                    severity="BLOCKER",
                    actual=cmd_text[:120],
                )

        self.generic_visit(node)


AST_RULES = {f"BASE-S{i:02}" for i in range(5, 14)}
GAME_RULES = {"GAME-S01", "GAME-S02", "GAME-S03"}


def check_python_file(
    path: str,
    data: bytes,
    *,
    is_package_root: bool,
    is_library: bool,
    manifest: SdkManifest,
    peers: set[str],
    plugin_id: str | None = None,
    checked_rules: set[str] | None = None,
    incomplete_rules: set[str] | None = None,
) -> tuple[list[Finding], list[tuple[str, int]]]:
    """静态检查单个 Python 文件，返回 (findings, discovered_game_type_keys)。"""
    findings: list[Finding] = []
    try:
        tree = ast.parse(data, filename=path)
        compile(tree, path, "exec")
    except (SyntaxError, ValueError) as exc:
        if incomplete_rules is not None:
            incomplete_rules.update(AST_RULES)
            if not is_library:
                incomplete_rules.update(GAME_RULES)
        return (
            [
                Finding(
                    "BASE-S04",
                    "CONTRACT_SIGNATURE_VIOLATION",
                    path,
                    getattr(exc, "lineno", 1) or 1,
                    f"Python 源码语法错误无法解析：{exc}",
                    "提交目标 Python 解释器可合法解析的源码",
                    severity="BLOCKER",
                    plugin_id=plugin_id,
                )
            ],
            [],
        )

    if is_package_root and not is_library:
        top_bindings: dict[str, ast.AST | None] = {}
        has_module_getattr = False
        declared_all: set[str] = set()
        for stmt in tree.body:
            if isinstance(stmt, ast.Assign):
                for tgt in stmt.targets:
                    if isinstance(tgt, ast.Name):
                        top_bindings[tgt.id] = stmt.value
                        if tgt.id == "__all__":
                            declared_all.update(_extract_string_tuple(stmt.value))
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                top_bindings[stmt.target.id] = stmt.value
                if stmt.target.id == "__all__":
                    declared_all.update(_extract_string_tuple(stmt.value))
            elif isinstance(stmt, ast.ImportFrom):
                for alias in stmt.names:
                    top_bindings[alias.asname or alias.name] = stmt
            elif isinstance(stmt, ast.ClassDef):
                top_bindings[stmt.name] = stmt
            elif isinstance(stmt, ast.FunctionDef) and stmt.name == "__getattr__":
                has_module_getattr = True

        for required in ("PLUGIN", "PLUGIN_API_VERSION"):
            lazy_exported = has_module_getattr and required in declared_all
            if required not in top_bindings and not lazy_exported:
                findings.append(
                    Finding(
                        "BASE-S04",
                        "CONTRACT_SIGNATURE_VIOLATION",
                        path,
                        1,
                        f"包根 __init__.py 缺少显式导出 `{required}`",
                        f"在包根显式定义或重导出 `{required}`（协议主版本 {PLUGIN_API_VERSION}）",
                        severity="BLOCKER",
                        symbol=required,
                        plugin_id=plugin_id,
                    )
                )
        api_node = top_bindings.get("PLUGIN_API_VERSION")
        if isinstance(api_node, ast.Constant):
            declared = str(api_node.value).split(".", 1)[0]
            if declared != str(PLUGIN_API_VERSION).split(".", 1)[0]:
                findings.append(
                    Finding(
                        "BASE-S04",
                        "CONTRACT_SIGNATURE_VIOLATION",
                        path,
                        api_node.lineno,
                        f"声明的 PLUGIN_API_VERSION={api_node.value!r} 与当前宿主主版本 {PLUGIN_API_VERSION} 不兼容",
                        f"将 PLUGIN_API_VERSION 对齐为宿主当前主版本 `{PLUGIN_API_VERSION}`",
                        severity="BLOCKER",
                        actual=str(api_node.value),
                        symbol="PLUGIN_API_VERSION",
                        plugin_id=plugin_id,
                    )
                )

    visitor = BoundaryVisitor(path, manifest, peers, plugin_id=plugin_id)
    visitor.visit(tree)
    if checked_rules is not None:
        checked_rules.add("BASE-S04")
        checked_rules.update(AST_RULES)
        if any(
            bases & (GAME_PLUGIN_BASES | GAME_CONTROL_BASES)
            for bases in visitor.class_bases.values()
        ):
            checked_rules.update(GAME_RULES)
    findings.extend(visitor.findings)
    return findings, visitor.game_type_keys
