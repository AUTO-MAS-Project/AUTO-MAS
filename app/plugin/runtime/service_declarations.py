"""已安装 SDK 插件服务声明的静态读取。"""

from __future__ import annotations

import ast
from collections.abc import Iterable, Iterator, Mapping, Sequence
from importlib.util import resolve_name
from pathlib import Path

PLUGIN_BASES = {
    "BasePlugin",
    "ExtensionPlugin",
    "GameAdapterPlugin",
    "ScriptAdapterPlugin",
    "ToolPlugin",
}
DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def assignment_targets(node: ast.AST) -> list[ast.expr]:
    """返回赋值语句的目标表达式列表（仅含带初始值的 AnnAssign）。"""
    if isinstance(node, ast.Assign):
        return node.targets
    if isinstance(node, ast.AnnAssign) and node.value is not None:
        return [node.target]
    return []


def execution_nodes(node: ast.AST) -> Iterator[ast.AST]:
    """按求值顺序遍历当前作用域，跳过嵌套声明体。"""
    if isinstance(node, (*DEFINITIONS, ast.Lambda)):
        return
    for child in ast.iter_child_nodes(node):
        yield from execution_nodes(child)
    yield node


def _assignments(body: Iterable[ast.stmt]) -> Iterable[tuple[str, ast.expr]]:
    for stmt in body:
        if isinstance(stmt, ast.Assign):
            targets = stmt.targets
        elif isinstance(stmt, ast.AnnAssign):
            targets = [stmt.target]
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name) and stmt.value is not None:
                yield target.id, stmt.value


def _service_names(
    value: ast.expr, bindings: Mapping[str, ast.expr], *, providers: bool
) -> tuple[set[str], bool]:
    """读取字面量及同模块常量，标记需要执行插件才能解析的声明。"""
    if isinstance(value, ast.Name):
        value = bindings.get(value.id, value)
    if isinstance(value, ast.Call) and isinstance(value.func, ast.Name):
        wrappers = (
            {"dict", "MappingProxyType"}
            if providers
            else {"tuple", "list", "set", "frozenset"}
        )
        if value.func.id in wrappers and len(value.args) == 1 and not value.keywords:
            value = value.args[0]
            if isinstance(value, ast.Name):
                value = bindings.get(value.id, value)
    if providers and isinstance(value, ast.Dict):
        items = value.keys
    elif not providers and isinstance(value, (ast.Tuple, ast.List, ast.Set)):
        items = list(value.elts)
    else:
        return set(), True

    names = set()
    unresolved = False
    for item in items:
        if isinstance(item, ast.Name):
            item = bindings.get(item.id, item)
        if isinstance(item, ast.Constant) and isinstance(item.value, str):
            if item.value:
                names.add(item.value)
        else:
            unresolved = True
    return names, unresolved


def _module_imports(tree: ast.Module, package: str) -> dict[str, str]:
    imports = {}
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                imports[alias.asname or top] = alias.name if alias.asname else top
        elif isinstance(node, ast.ImportFrom):
            try:
                module = resolve_name("." * node.level + (node.module or ""), package)
            except ImportError:
                continue
            imports.update(
                {
                    alias.asname or alias.name: f"{module}.{alias.name}"
                    for alias in node.names
                }
            )
    return imports


def _qualified_name(
    node: ast.expr, module: str, imports: Mapping[str, str]
) -> str | None:
    if isinstance(node, ast.Subscript):
        node = node.value
    if not isinstance(node, (ast.Name, ast.Attribute)):
        return None
    head, sep, tail = ast.unparse(node).partition(".")
    return imports.get(head, f"{module}.{head}") + sep + tail


def _follow_alias(name: str, aliases: Mapping[str, str]) -> str:
    seen = set()
    while name in aliases and name not in seen:
        seen.add(name)
        name = aliases[name]
    return name


def scan_static_plugin_services(
    site_dirs: Sequence[Path], import_name: str
) -> tuple[set[str], set[str], bool, bool]:
    """沿已装包中的继承关系识别 SDK 插件类，跳过辅助类和方法体。"""
    provides: set[str] = set()
    requires: set[str] = set()
    if not import_name:
        return provides, requires, False, False

    candidates: dict[Path, tuple[str, str]] = {}
    for site_dir in site_dirs:
        root = site_dir / import_name
        if root.is_dir():
            for file in sorted(root.rglob("*.py")):
                if "__pycache__" in file.parts:
                    continue
                parts = file.relative_to(root).with_suffix("").parts
                package = ".".join((import_name, *parts[:-1]))
                module = (
                    package if file.name == "__init__.py" else f"{package}.{file.stem}"
                )
                candidates[file] = module, package
        elif (module_file := root.with_suffix(".py")).is_file():
            candidates[module_file] = import_name, ""
        if candidates:
            break

    classes: dict[str, tuple[ast.ClassDef, set[str], dict[str, ast.expr]]] = {}
    aliases: dict[str, str] = {}
    unreadable = False
    for file, (module, package) in candidates.items():
        try:
            tree = ast.parse(file.read_bytes(), filename=str(file))
        except (OSError, SyntaxError, ValueError):
            unreadable = True
            continue
        imports = _module_imports(tree, package)
        bindings = dict(_assignments(tree.body))
        aliases.update({f"{module}.{name}": value for name, value in imports.items()})
        for name, expr in bindings.items():
            if qualified := _qualified_name(expr, module, imports):
                aliases[f"{module}.{name}"] = qualified
        for cls in (node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)):
            bases = {
                ref
                for base in cls.bases
                if (ref := _qualified_name(base, module, imports))
            }
            classes[f"{module}.{cls.name}"] = cls, bases, bindings

    plugin_classes: set[str] = set()
    while True:
        found = {
            name
            for name, (_, bases, _) in classes.items()
            if any(
                base in plugin_classes
                or (
                    base.startswith(("auto_mas_core.", "app.plugin.base."))
                    and base.rsplit(".", 1)[-1] in PLUGIN_BASES
                )
                for ref in bases
                if (base := _follow_alias(ref, aliases))
            )
        }
        if found == plugin_classes:
            break
        plugin_classes = found

    unknown_providers = unknown_requirements = unreadable
    for name in sorted(plugin_classes):
        cls, _, module_bindings = classes[name]
        bindings = module_bindings.copy()
        for stmt in cls.body:
            if not isinstance(stmt, (ast.Assign, ast.AnnAssign)):
                conditional = {
                    target.id
                    for node in execution_nodes(stmt)
                    for target in assignment_targets(node)
                    if isinstance(target, ast.Name)
                }
                unknown_providers |= "provides_services" in conditional
                unknown_requirements |= "requires" in conditional
            for field, value in _assignments([stmt]):
                if field == "provides_services":
                    names, unresolved = _service_names(value, bindings, providers=True)
                    provides.update(names)
                    unknown_providers |= unresolved
                elif field == "requires":
                    names, unresolved = _service_names(value, bindings, providers=False)
                    requires.update(names)
                    unknown_requirements |= unresolved
                bindings[field] = value
    return provides, requires, unknown_providers, unknown_requirements
