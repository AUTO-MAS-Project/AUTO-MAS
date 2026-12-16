"""从插件源码 AST 生成 ``api.pyi`` 所需的契约模型。

原则：只解析源码，不导入、不执行插件。服务名与方法的对应关系取自类体里
字面量的 ``provides_services``；签名取自对应方法的 ``ast`` 定义。
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

from .model import CONTRACT_HEADER, ProviderContract, ServiceContract, _camel

_SKIP_DIRS = {"__pycache__", ".venv", "venv", "build", "dist", ".git", "node_modules"}


@dataclass(frozen=True)
class _ClassInfo:
    name: str
    module: str
    path: Path
    node: ast.ClassDef
    bases: tuple[str, ...]


@dataclass(frozen=True)
class _PackageSource:
    package_dir: Path
    import_name: str
    modules: tuple[tuple[str, Path, ast.Module], ...]


def iter_packages(root: Path) -> list[Path]:
    """返回 root 下所有可能提供服务的包目录（含 ``__init__.py``）。"""
    if root.is_file():
        return []
    if (root / "__init__.py").is_file():
        return [root]
    found: list[Path] = []
    for child in sorted(root.rglob("__init__.py")):
        if any(part in _SKIP_DIRS for part in child.parts):
            continue
        package_dir = child.parent
        if _has_service_declaration(package_dir) or _has_generated_contract(
            package_dir
        ):
            found.append(package_dir)
    return found


def _has_generated_contract(package_dir: Path) -> bool:
    """包内是否已有本生成器写出的契约；用于发现“服务被删空”的旧产物。"""
    pyi = package_dir / "api.pyi"
    if not pyi.is_file():
        return False
    try:
        return pyi.read_text(encoding="utf-8").startswith(CONTRACT_HEADER)
    except OSError:
        return False


def _has_service_declaration(package_dir: Path) -> bool:
    for file in package_dir.rglob("*.py"):
        if "__pycache__" in file.parts:
            continue
        try:
            text = file.read_text(encoding="utf-8")
        except OSError:
            continue
        if "provides_services" in text:
            return True
    return False


def scan_package(
    package_dir: Path, import_name: str | None = None
) -> ProviderContract | None:
    """扫描一个包目录；没有 ``provides_services`` 时返回 None。"""
    source = _read_package(package_dir, import_name or package_dir.name)
    if source is None:
        return None
    classes = _collect_classes(source)
    class_info = _select_plugin_class(source, classes)
    if class_info is None:
        return (
            _empty_contract(source, package_dir)
            if _has_generated_contract(package_dir)
            else None
        )
    provides = _effective_provides(class_info, classes, set())
    if not provides:
        # 最后一个服务被删掉时也要返回空契约，让 check 能发现旧 api.pyi 残留。
        return (
            _empty_contract(source, package_dir, class_info)
            if _has_generated_contract(package_dir)
            else None
        )
    warnings: list[str] = []
    used_names: set[str] = set()
    services: list[ServiceContract] = []
    for service_name, method_name in sorted(provides.items()):
        definitions = _find_methods(class_info, method_name, classes, set())
        if not definitions:
            warnings.append(f"{service_name}: 找不到方法 {method_name}，回退为 Any")
            services.append(
                ServiceContract(
                    service=service_name,
                    method=method_name,
                    protocol=_service_protocol(service_name),
                    callables=(
                        "def __call__(self, *args: Any, **kwargs: Any) -> Any: ...",
                    ),
                    is_async=False,
                    is_overload=False,
                    source_line=class_info.node.lineno,
                )
            )
            continue
        overloads = [item for item in definitions if _is_overload(item)]
        selected = overloads if len(overloads) >= 2 else [definitions[-1]]
        is_overload = len(selected) >= 2
        # 重载的说明通常写在实现上，签名渲染仍只用 overload 定义。
        doc = ast.get_docstring(definitions[-1], clean=True) or ""
        callables = tuple(_render_callable(item) for item in selected)
        for item in selected:
            used_names |= _annotation_names(item)
        services.append(
            ServiceContract(
                service=service_name,
                method=method_name,
                protocol=_service_protocol(service_name),
                callables=callables,
                is_async=any(
                    isinstance(item, ast.AsyncFunctionDef) for item in selected
                ),
                is_overload=is_overload,
                source_line=selected[0].lineno,
                doc=doc,
            )
        )
    return ProviderContract(
        package_name=_distribution_name(package_dir),
        import_name=source.import_name,
        package_dir=package_dir,
        plugin_id=_plugin_id(package_dir),
        class_name=class_info.name,
        class_module=class_info.module,
        services=tuple(services),
        imports=_collect_imports(source, used_names),
        warnings=tuple(warnings),
    )


def _empty_contract(
    source: _PackageSource, package_dir: Path, class_info: _ClassInfo | None = None
) -> ProviderContract:
    """保留身份信息、服务为空；供检查旧契约残留。"""
    return ProviderContract(
        package_name=_distribution_name(package_dir),
        import_name=source.import_name,
        package_dir=package_dir,
        plugin_id=_plugin_id(package_dir),
        class_name=class_info.name if class_info is not None else "",
        class_module=class_info.module if class_info is not None else "",
        services=(),
    )


def _distribution_name(package_dir: Path) -> str:
    return package_dir.name


def _plugin_id(package_dir: Path) -> str:
    # 宿主按 auto-mas-id 识别插件；源码树里通常写在 pyproject.toml。
    candidates = [package_dir.parent]
    if package_dir.parent.name == "src":
        candidates.append(package_dir.parent.parent)
    for parent in candidates:
        pyproject = parent / "pyproject.toml"
        if not pyproject.is_file():
            continue
        try:
            import tomllib

            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        plugin = data.get("tool", {}).get("auto-mas", {}).get("plugin", {})
        if isinstance(plugin, dict) and isinstance(plugin.get("id"), str):
            return str(plugin["id"])
        project = data.get("project", {})
        if isinstance(project, dict):
            keywords = project.get("keywords", [])
            if isinstance(keywords, list):
                for keyword in keywords:
                    if isinstance(keyword, str) and keyword.startswith("auto-mas-id:"):
                        return keyword.removeprefix("auto-mas-id:")
            if isinstance(project.get("name"), str):
                return str(project["name"])
    return package_dir.name


def _read_package(package_dir: Path, import_name: str) -> _PackageSource | None:
    init = package_dir / "__init__.py"
    if not init.is_file():
        return None
    modules: list[tuple[str, Path, ast.Module]] = []
    for file in sorted(package_dir.rglob("*.py")):
        relative = file.relative_to(package_dir)
        if any(part in _SKIP_DIRS for part in relative.parts):
            continue
        try:
            tree = ast.parse(file.read_bytes(), filename=str(file))
        except (OSError, SyntaxError, ValueError):
            continue
        parts = relative.with_suffix("").parts
        module = (
            import_name if parts == ("__init__",) else ".".join((import_name, *parts))
        )
        modules.append((module, file, tree))
    return _PackageSource(package_dir, import_name, tuple(modules))


def _collect_classes(source: _PackageSource) -> dict[str, _ClassInfo]:
    classes: dict[str, _ClassInfo] = {}
    for module, path, tree in source.modules:
        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            classes[f"{module}.{node.name}"] = _ClassInfo(
                name=node.name,
                module=module,
                path=path,
                node=node,
                bases=tuple(_base_name(base) for base in node.bases),
            )
    return classes


def _base_name(node: ast.expr) -> str:
    return ast.unparse(node).rsplit(".", 1)[-1]


def _select_plugin_class(
    source: _PackageSource, classes: dict[str, _ClassInfo]
) -> _ClassInfo | None:
    exported = _exported_plugin(source)
    if exported is not None:
        for info in classes.values():
            if info.name == exported:
                return info
    candidates = [
        info for info in classes.values() if _declared_provides(info.node) is not None
    ]
    if candidates:
        return sorted(candidates, key=lambda info: info.node.lineno)[0]
    for info in classes.values():
        if info.bases:
            return info
    return None


def _exported_plugin(source: _PackageSource) -> str | None:
    for module, _, tree in source.modules:
        if not module.endswith("__init__") and module != source.import_name:
            continue
        for stmt in tree.body:
            if isinstance(stmt, ast.Assign):
                for target in stmt.targets:
                    if isinstance(target, ast.Name) and target.id == "PLUGIN":
                        return _base_name(stmt.value)
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                if stmt.target.id == "PLUGIN" and stmt.value is not None:
                    return _base_name(stmt.value)
    return None


def _declared_provides(node: ast.ClassDef) -> dict[str, str] | None:
    value: ast.expr | None = None
    for stmt in node.body:
        if isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if isinstance(target, ast.Name) and target.id == "provides_services":
                    value = stmt.value
        elif isinstance(stmt, ast.AnnAssign):
            if (
                isinstance(stmt.target, ast.Name)
                and stmt.target.id == "provides_services"
            ):
                value = stmt.value
    if value is None:
        return None
    return _literal_mapping(value)


def _literal_mapping(node: ast.expr | None) -> dict[str, str] | None:
    if node is None:
        return None
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        if node.func.id in {"dict", "MappingProxyType"} and len(node.args) == 1:
            node = node.args[0]
    if not isinstance(node, ast.Dict):
        return None
    result: dict[str, str] = {}
    for key, value in zip(node.keys, node.values):
        if isinstance(key, ast.Constant) and isinstance(key.value, str):
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                result[key.value] = value.value
    return result or None


def _effective_provides(
    info: _ClassInfo, classes: dict[str, _ClassInfo], seen: set[str]
) -> dict[str, str]:
    if info.name in seen:
        return {}
    seen.add(info.name)
    declared = _declared_provides(info.node)
    if declared:
        return declared
    for base in info.bases:
        for candidate in classes.values():
            if candidate.name == base:
                inherited = _effective_provides(candidate, classes, seen)
                if inherited:
                    return inherited
    return {}


def _find_methods(
    info: _ClassInfo, name: str, classes: dict[str, _ClassInfo], seen: set[str]
) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    if info.name in seen:
        return []
    seen.add(info.name)
    matches = [
        stmt
        for stmt in info.node.body
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef))
        and stmt.name == name
    ]
    if matches:
        # 返回全部定义：重载签名与实现分开交给 scan_package 选择；
        # 实现上的 docstring 不能因只取 overload 而丢失。
        return matches
    for base in info.bases:
        for candidate in classes.values():
            if candidate.name == base:
                found = _find_methods(candidate, name, classes, seen)
                if found:
                    return found
    return []


def _is_overload(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return any(_decorator_name(item) == "overload" for item in node.decorator_list)


def _decorator_name(node: ast.expr) -> str:
    return ast.unparse(node.func if isinstance(node, ast.Call) else node).rsplit(
        ".", 1
    )[-1]


def _render_callable(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    decorators = {_decorator_name(item) for item in node.decorator_list}
    drop_first = "staticmethod" not in decorators
    args = _render_arguments(node.args, drop_first=drop_first)
    returns = ast.unparse(node.returns) if node.returns is not None else "Any"
    head = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    # Protocol 上的 __call__ 始终要有协议实例这个 self；provider 实例方法的
    # self 已被丢弃，staticmethod 本来就没有 self，只补协议这一层。
    params = f"self, {args}" if args else "self"
    return f"{head} __call__({params}) -> {returns}: ..."


def _render_arguments(args: ast.arguments, *, drop_first: bool) -> str:
    pos = [*args.posonlyargs, *args.args]
    defaults = [None] * (len(pos) - len(args.defaults)) + list(args.defaults)
    entries = list(zip(pos, defaults))
    posonly_count = len(args.posonlyargs)
    if drop_first and entries:
        entries.pop(0)
        posonly_count = max(0, posonly_count - 1)

    rendered: list[str] = []
    for index, (arg, default) in enumerate(entries):
        text = arg.arg
        if arg.annotation is not None:
            text += f": {ast.unparse(arg.annotation)}"
        if default is not None:
            text += f" = {ast.unparse(default)}"
        rendered.append(text)
        if posonly_count and index == posonly_count - 1:
            rendered.append("/")

    if args.vararg is not None:
        text = f"*{args.vararg.arg}"
        if args.vararg.annotation is not None:
            text += f": {ast.unparse(args.vararg.annotation)}"
        rendered.append(text)
    elif args.kwonlyargs:
        rendered.append("*")

    for arg, default in zip(args.kwonlyargs, args.kw_defaults):
        text = arg.arg
        if arg.annotation is not None:
            text += f": {ast.unparse(arg.annotation)}"
        if default is not None:
            text += f" = {ast.unparse(default)}"
        rendered.append(text)

    if args.kwarg is not None:
        text = f"**{args.kwarg.arg}"
        if args.kwarg.annotation is not None:
            text += f": {ast.unparse(args.kwarg.annotation)}"
        rendered.append(text)
    return ", ".join(rendered)


def _annotation_names(node: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    names: set[str] = set()
    for arg in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]:
        if arg.annotation is not None:
            names.update(
                item.id
                for item in ast.walk(arg.annotation)
                if isinstance(item, ast.Name)
            )
    for arg in (node.args.vararg, node.args.kwarg):
        if arg is not None and arg.annotation is not None:
            names.update(
                item.id
                for item in ast.walk(arg.annotation)
                if isinstance(item, ast.Name)
            )
    for default in [*node.args.defaults, *node.args.kw_defaults]:
        if default is not None:
            names.update(
                item.id for item in ast.walk(default) if isinstance(item, ast.Name)
            )
    if node.returns is not None:
        names.update(
            item.id for item in ast.walk(node.returns) if isinstance(item, ast.Name)
        )
    return names


def _collect_imports(source: _PackageSource, used: set[str]) -> tuple[str, ...]:
    lines: list[str] = []
    bound_all: set[str] = set()
    local_classes: dict[str, str] = {}
    for module, _, tree in source.modules:
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                local_classes.setdefault(node.name, module)
            if isinstance(node, ast.ImportFrom) and node.module == "__future__":
                continue
            if not isinstance(node, (ast.Import, ast.ImportFrom)):
                continue
            bound: set[str] = set()
            text = ast.unparse(node)
            if isinstance(node, ast.Import):
                for alias in node.names:
                    bound.add(alias.asname or alias.name.split(".")[0])
            else:
                for alias in node.names:
                    bound.add(alias.asname or alias.name)
            bound_all |= bound
            if bound & used and text not in lines:
                lines.append(text)
    for name in sorted(used - bound_all):
        module = local_classes.get(name)
        if module is None or module == source.import_name:
            continue
        relative = module.removeprefix(f"{source.import_name}.")
        text = f"from .{relative} import {name}"
        if text not in lines:
            lines.append(text)
    return tuple(sorted(lines))


def _service_protocol(service: str) -> str:
    return f"{_camel(service)}Call"
