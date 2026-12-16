"""从插件源码 AST 生成 ``api.pyi`` 所需的契约模型。

原则：只解析源码，不导入、不执行插件。服务名与方法的对应关系取自类体里
字面量的 ``provides_services``；签名取自对应方法的 ``ast`` 定义。
"""

from __future__ import annotations

import ast
import tomllib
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
    """返回 root 下所有可能提供服务的包目录（含 ``__init__.py``）。

    先按 ``pyproject.toml`` 确定实际发行包根，避免把同一插件内部的普通子包
    也当成第二个 provider；没有工程文件的测试夹具才退回目录扫描。
    """
    if root.is_file():
        return []
    if (root / "__init__.py").is_file():
        return [root]

    project_packages = _project_package_dirs(root)
    if project_packages:
        return project_packages

    found: list[Path] = []
    seen: list[Path] = []
    for child in sorted(root.rglob("__init__.py")):
        if any(part in _SKIP_DIRS for part in child.parts):
            continue
        package_dir = child.parent
        if not (
            _has_service_declaration(package_dir)
            or _has_generated_contract(package_dir)
        ):
            continue
        # 同一棵包树里只保留最外层候选：子包应通过父包的一次扫描覆盖。
        if any(parent in package_dir.parents for parent in seen):
            continue
        found.append(package_dir)
        seen.append(package_dir)
    return found


def _project_package_dirs(root: Path) -> list[Path]:
    found: list[Path] = []
    for pyproject in sorted(root.rglob("pyproject.toml")):
        if any(part in _SKIP_DIRS for part in pyproject.parts):
            continue
        project = pyproject.parent
        package = _project_package(project)
        if package is not None and package not in found:
            found.append(package)
    return found


def _project_package(project: Path) -> Path | None:
    """从插件工程的 pyproject 解析唯一包根；没有插件标记时返回 None。"""
    try:
        data = tomllib.loads((project / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    metadata = data.get("tool", {}).get("auto-mas", {}).get("plugin", {})
    keywords = data.get("project", {}).get("keywords", [])
    markers = {str(item) for item in keywords} if isinstance(keywords, list) else set()
    if not (
        "auto-mas-plugin" in markers
        or any(item.startswith("auto-mas-id:") for item in markers)
        or (isinstance(metadata, dict) and metadata.get("id"))
    ):
        return None
    name = str(data.get("project", {}).get("name", project.name))
    normalized = name.replace("-", "_")
    candidates = [project / "src" / normalized, project / normalized]
    for candidate in candidates:
        if (candidate / "__init__.py").is_file():
            return candidate
    where = (
        data.get("tool", {})
        .get("setuptools", {})
        .get("packages", {})
        .get("find", {})
        .get("where", [])
    )
    for directory in where if isinstance(where, list) else []:
        base = project / str(directory)
        for child in sorted(base.iterdir()) if base.is_dir() else []:
            if child.is_dir() and (child / "__init__.py").is_file():
                return child
    for fallback in (project / "src", project):
        children = sorted(fallback.iterdir()) if fallback.is_dir() else []
        for child in children:
            if child.is_dir() and (child / "__init__.py").is_file():
                return child
    return None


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
    # 未导出 PLUGIN 时只认包根（或约定 plugin 模块）里的声明，不能在任意
    # 子包里捡一个带 provides_services 的类当成插件。
    allowed_modules = {source.import_name, f"{source.import_name}.plugin"}
    candidates = [
        info
        for info in classes.values()
        if _declared_provides(info.node) is not None and info.module in allowed_modules
    ]
    if candidates:
        return sorted(candidates, key=lambda info: info.node.lineno)[0]
    for info in classes.values():
        if info.bases and info.module in allowed_modules:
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
    if not node.keys:
        # 显式空映射不是“未声明”：子类清空服务时不能再继承父类。
        return {}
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
    # declared == {} 是“明确不提供”，必须阻断继承；None 才是未声明。
    if declared is not None:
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
                text = _render_import_from(node, module, source.import_name) or text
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


def _render_import_from(
    node: ast.ImportFrom, module: str, import_name: str
) -> str | None:
    """把子包里的相对导入换算成 ``api.pyi``（位于包根）可用的路径。"""
    if node.level == 0:
        target = node.module or ""
    else:
        if module == import_name:
            base = import_name
        else:
            base = module.rsplit(".", 1)[0]
        parts = base.split(".")
        keep = len(parts) - (node.level - 1)
        if keep < 1:
            return None
        base = ".".join(parts[:keep])
        target = f"{base}.{node.module}" if node.module else base

    names = ", ".join(
        f"{alias.name} as {alias.asname}" if alias.asname else alias.name
        for alias in node.names
    )
    if target == import_name:
        return f"from . import {names}"
    if target.startswith(f"{import_name}."):
        relative = target.removeprefix(f"{import_name}.")
        return f"from .{relative} import {names}"
    return None


def _service_protocol(service: str) -> str:
    return f"{_camel(service)}Call"
