"""从插件源码 AST 生成 ``api.pyi`` 所需的契约模型。

原则：只解析源码，不导入、不执行插件。服务名与方法的对应关系取自类体里
字面量的 ``provides_services``；签名取自对应方法的 ``ast`` 定义。
"""

from __future__ import annotations

import ast
import builtins
import copy
import pkgutil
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
    root_error: str = ""


@dataclass(frozen=True)
class _MethodInfo:
    node: ast.FunctionDef | ast.AsyncFunctionDef
    module: str


@dataclass(frozen=True)
class _Binding:
    """模块里一个名字的来源；用于把签名里的类型名解析成导入。"""

    kind: str  # "from"（from X import name）| "module"（import X）| "local"
    module: str
    attr: str | None = None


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
    # 与宿主本地插件发现保持一致：只认 src/ 下唯一的顶层导入包，不猜
    # setuptools 的 packages 配置形状（发行名与导入名可以不同）。
    src = project / "src"
    if not src.is_dir():
        return None
    tops = [name for _, name, _ in pkgutil.iter_modules([str(src)])]
    if len(tops) != 1:
        return None
    package = src / tops[0]
    return package if (package / "__init__.py").is_file() else None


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
    if source.root_error:
        return _empty_contract(
            source,
            package_dir,
            unresolved_export=True,
            warnings=(source.root_error,),
        )
    classes = _collect_classes(source)
    bindings = _module_bindings(source)
    if _has_lazy_plugin_export(source, bindings):
        return _empty_contract(
            source,
            package_dir,
            unresolved_export=True,
            warnings=(
                "PLUGIN 由 __all__ + 模块 __getattr__ 懒导出，静态生成无法看到实现；"
                "请保留并手写 api.pyi，或改成显式 PLUGIN 导出",
            ),
        )
    declared, class_info = _select_plugin_class(source, classes, bindings)
    if class_info is None:
        if declared:
            return _empty_contract(
                source,
                package_dir,
                unresolved_export=True,
                warnings=("PLUGIN 已声明，但无法解析到对应的插件类",),
            )
        return (
            _empty_contract(source, package_dir)
            if _has_generated_contract(package_dir)
            else None
        )
    provides = _effective_provides(class_info, classes, bindings)
    if not provides:
        # 最后一个服务被删掉时也要返回空契约，让 check 能发现旧 api.pyi 残留。
        return (
            _empty_contract(source, package_dir, class_info)
            if _has_generated_contract(package_dir)
            else None
        )
    warnings: list[str] = []
    literal_names, typing_modules = _literal_imports(bindings)
    overload_names, overload_modules = _overload_imports(bindings)
    used_by_module: dict[str, set[str]] = {}
    drafts: list[
        tuple[
            str,
            str,
            list[_MethodInfo],
            list[_MethodInfo],
            bool,
            str,
        ]
    ] = []
    for service_name, method_name in sorted(provides.items()):
        definitions = _find_methods(class_info, method_name, classes, bindings)
        if not definitions:
            warnings.append(f"{service_name}: 找不到方法 {method_name}，回退为 Any")
            drafts.append((service_name, method_name, [], [], False, ""))
            continue
        overloads = [
            item
            for item in definitions
            if _is_overload(
                item.node,
                overload_names.get(item.module, set()),
                overload_modules.get(item.module, set()),
            )
        ]
        selected = overloads if len(overloads) >= 2 else [definitions[-1]]
        is_overload = len(selected) >= 2
        # 重载的说明通常写在实现上，签名渲染仍只用 overload 定义。
        doc = ast.get_docstring(definitions[-1].node, clean=True) or ""
        for item in selected:
            used_by_module.setdefault(item.module, set()).update(
                _annotation_names(
                    item.node,
                    literal_names.get(item.module, set()),
                    typing_modules.get(item.module, set()),
                )
            )
        drafts.append(
            (service_name, method_name, definitions, selected, is_overload, doc)
        )

    imports, renames, import_warnings = _plan_imports(
        source, used_by_module, bindings=bindings
    )
    warnings.extend(import_warnings)

    services: list[ServiceContract] = []
    for service_name, method_name, _definitions, selected, is_overload, doc in drafts:
        if not selected:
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
        callables = tuple(
            _render_callable(
                item,
                renames.get(item.module, {}),
                literal_names.get(item.module, set()),
                typing_modules.get(item.module, set()),
            )
            for item in selected
        )
        services.append(
            ServiceContract(
                service=service_name,
                method=method_name,
                protocol=_service_protocol(service_name),
                callables=callables,
                is_async=any(
                    isinstance(item.node, ast.AsyncFunctionDef) for item in selected
                ),
                is_overload=is_overload,
                source_line=selected[0].node.lineno,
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
        imports=imports,
        warnings=tuple(warnings),
    )


def _empty_contract(
    source: _PackageSource,
    package_dir: Path,
    class_info: _ClassInfo | None = None,
    *,
    unresolved_export: bool = False,
    warnings: tuple[str, ...] = (),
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
        warnings=warnings,
        unresolved_export=unresolved_export,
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
    try:
        root_tree = ast.parse(init.read_bytes(), filename=str(init))
    except (OSError, SyntaxError, ValueError) as exc:
        return _PackageSource(
            package_dir,
            import_name,
            (),
            root_error=f"包根 __init__.py 无法读取或解析：{exc}",
        )
    modules: list[tuple[str, Path, ast.Module]] = [(import_name, init, root_tree)]
    for file in sorted(package_dir.rglob("*.py")):
        if file == init:
            continue
        relative = file.relative_to(package_dir)
        if any(part in _SKIP_DIRS for part in relative.parts):
            continue
        try:
            tree = ast.parse(file.read_bytes(), filename=str(file))
        except (OSError, SyntaxError, ValueError):
            continue
        parts = relative.with_suffix("").parts
        if parts and parts[-1] == "__init__":
            parts = parts[:-1]
        module = ".".join((import_name, *parts)) if parts else import_name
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
    source: _PackageSource,
    classes: dict[str, _ClassInfo],
    bindings: dict[str, dict[str, _Binding]],
) -> tuple[bool, _ClassInfo | None]:
    declared, exported = _exported_plugin(source, classes, bindings)
    if exported is not None:
        return declared, exported
    if declared:
        # 显式声明了 PLUGIN 却解析不到类：不能退回按裸名猜一个旁类。
        return True, None
    # 未导出 PLUGIN 时只认包根（或约定 plugin 模块）里的声明，不能在任意
    # 子包里捡一个带 provides_services 的类当成插件。
    allowed_modules = {source.import_name, f"{source.import_name}.plugin"}
    candidates = [
        info
        for info in classes.values()
        if _declared_provides(info.node) is not None and info.module in allowed_modules
    ]
    if candidates:
        return False, sorted(candidates, key=lambda info: info.node.lineno)[0]
    for info in classes.values():
        if info.bases and info.module in allowed_modules:
            return False, info
    return False, None


def _binding_class(
    binding: _Binding,
    classes: dict[str, _ClassInfo],
    bindings: dict[str, dict[str, _Binding]],
    seen: tuple[tuple[str, str], ...] = (),
) -> _ClassInfo | None:
    """沿模块导出链解析类；子包 ``__init__`` 转出的类要能追到定义模块。"""
    if binding.kind == "local" and binding.attr is not None:
        return classes.get(f"{binding.module}.{binding.attr}")
    if binding.kind == "from" and binding.attr is not None:
        candidate = classes.get(f"{binding.module}.{binding.attr}")
        if candidate is not None:
            return candidate
        key = (binding.module, binding.attr)
        if key in seen:
            return None
        exported = bindings.get(binding.module, {}).get(binding.attr)
        if exported is None:
            return None
        return _binding_class(exported, classes, bindings, (*seen, key))
    return None


def _exported_plugin(
    source: _PackageSource,
    classes: dict[str, _ClassInfo],
    bindings: dict[str, dict[str, _Binding]],
) -> tuple[bool, _ClassInfo | None]:
    declared = False
    last: _ClassInfo | None = None
    root_bindings = bindings.get(source.import_name, {})
    for module, _, tree in source.modules:
        if module != source.import_name:
            continue
        for stmt in tree.body:
            target: ast.expr | None = None
            value: ast.expr | None = None
            if isinstance(stmt, ast.Assign):
                for candidate in stmt.targets:
                    if isinstance(candidate, ast.Name) and candidate.id == "PLUGIN":
                        target = candidate
                        value = stmt.value
            elif isinstance(stmt, ast.AnnAssign):
                if isinstance(stmt.target, ast.Name) and stmt.target.id == "PLUGIN":
                    target = stmt.target
                    value = stmt.value
            if target is None or value is None:
                continue
            declared = True
            # 宿主 import 后读取的是最后一次绑定；多次赋值以最后一条为准。
            last = _resolve_base(value, module, classes, bindings)
    bound = root_bindings.get("PLUGIN")
    if bound is not None:
        declared = True
        last = _binding_class(bound, classes, bindings)
    return declared, last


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
        if node.func.id in {"dict", "MappingProxyType"}:
            if not node.args and not node.keywords:
                return {}
            if len(node.args) == 1 and not node.keywords:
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


def _merge_sequences(
    sequences: list[list[_ClassInfo | str]],
) -> list[_ClassInfo | str]:
    """C3 线性化合并；同名基类冲突时退回稳定顺序。"""
    result: list[_ClassInfo | str] = []
    while any(sequences):
        candidate: _ClassInfo | str | None = None
        for sequence in sequences:
            if not sequence:
                continue
            head = sequence[0]
            if all(head not in other[1:] for other in sequences if other):
                candidate = head
                break
        if candidate is None:
            candidate = next(sequence[0] for sequence in sequences if sequence)
        result.append(candidate)
        for sequence in sequences:
            if sequence and sequence[0] == candidate:
                sequence.pop(0)
    return result


def _resolve_base(
    node: ast.expr,
    module: str,
    classes: dict[str, _ClassInfo],
    bindings: dict[str, dict[str, _Binding]],
) -> _ClassInfo | None:
    """把基类表达式解析到本包内的类；支持 import 别名与模块限定名。"""
    table = bindings.get(module, {})
    if isinstance(node, ast.Name):
        bound = table.get(node.id)
        if bound is not None:
            candidate = _binding_class(bound, classes, bindings)
            if candidate is not None:
                return candidate
        return classes.get(f"{module}.{node.id}")
    if isinstance(node, ast.Attribute):
        full = ast.unparse(node)
        candidate = classes.get(full)
        if candidate is not None:
            return candidate
        if isinstance(node.value, ast.Name):
            bound = table.get(node.value.id)
            if bound is not None and bound.kind == "module":
                candidate = classes.get(f"{bound.module}.{node.attr}")
                if candidate is not None:
                    return candidate
                imported = _Binding("from", bound.module, node.attr)
                candidate = _binding_class(imported, classes, bindings)
                if candidate is not None:
                    return candidate
    return None


def _linearize(
    info: _ClassInfo,
    classes: dict[str, _ClassInfo],
    bindings: dict[str, dict[str, _Binding]],
    stack: tuple[tuple[str, str], ...] = (),
) -> list[_ClassInfo | str]:
    """按 Python C3 MRO 展开本包内的继承链；外部基类保留为终结点。

    防止同名类跨模块比较：同一类可能出现在两个包，只有 (module, name)
    才能唯一标识；否则第二个 ``Base`` 会被误认为递归跳过。
    """
    key = (info.module, info.name)
    if key in stack:
        return [info.name]
    direct: list[_ClassInfo | str] = []
    for base in info.node.bases:
        candidate = _resolve_base(base, info.module, classes, bindings)
        direct.append(candidate if candidate is not None else _base_name(base))
    sequences = [
        _linearize(item, classes, bindings, (*stack, key))
        if isinstance(item, _ClassInfo)
        else [item]
        for item in direct
    ]
    sequences.append(list(direct))
    return [info, *_merge_sequences(sequences)]


def _effective_provides(
    info: _ClassInfo,
    classes: dict[str, _ClassInfo],
    bindings: dict[str, dict[str, _Binding]],
) -> dict[str, str] | None:
    # 服务表与方法签名共用同一继承顺序：沿 MRO 找到第一处显式声明；
    # 空表也是声明，不能被右侧基类的非空表越过。
    for candidate in _linearize(info, classes, bindings):
        if isinstance(candidate, _ClassInfo):
            declared = _declared_provides(candidate.node)
            if declared is not None:
                return declared
    return None


def _find_methods(
    info: _ClassInfo,
    name: str,
    classes: dict[str, _ClassInfo],
    bindings: dict[str, dict[str, _Binding]],
) -> list[_MethodInfo]:
    # MRO 上第一个定义该方法的类就是 Python getattr 实际绑定的实现。
    for candidate in _linearize(info, classes, bindings):
        if not isinstance(candidate, _ClassInfo):
            continue
        matches = [
            _MethodInfo(stmt, candidate.module)
            for stmt in candidate.node.body
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef))
            and stmt.name == name
        ]
        if matches:
            # 返回全部定义：重载签名与实现分开交给 scan_package 选择；
            # 实现上的 docstring 不能因只取 overload 而丢失。
            return matches
    return []


def _is_overload(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    names: set[str],
    modules: set[str],
) -> bool:
    for item in node.decorator_list:
        target = item.func if isinstance(item, ast.Call) else item
        if isinstance(target, ast.Name) and target.id in names:
            return True
        if (
            isinstance(target, ast.Attribute)
            and isinstance(target.value, ast.Name)
            and target.value.id in modules
            and target.attr == "overload"
        ):
            return True
    return False


def _decorator_name(node: ast.expr) -> str:
    return ast.unparse(node.func if isinstance(node, ast.Call) else node).rsplit(
        ".", 1
    )[-1]


def _render_callable(
    info: _MethodInfo,
    renames: dict[str, str],
    literal_names: set[str],
    typing_modules: set[str],
) -> str:
    node = info.node
    decorators = {_decorator_name(item) for item in node.decorator_list}
    drop_first = "staticmethod" not in decorators
    args = _render_arguments(
        node.args,
        drop_first=drop_first,
        renames=renames,
        literal_names=literal_names,
        typing_modules=typing_modules,
    )
    returns = (
        _unparse_annotation(
            node.returns,
            renames,
            type_position=True,
            literal_names=literal_names,
            typing_modules=typing_modules,
        )
        if node.returns is not None
        else "Any"
    )
    head = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    # Protocol 上的 __call__ 始终要有协议实例这个 self；provider 实例方法的
    # self 已被丢弃，staticmethod 本来就没有 self，只补协议这一层。
    params = f"self, {args}" if args else "self"
    return f"{head} __call__({params}) -> {returns}: ..."


def _render_arguments(
    args: ast.arguments,
    *,
    drop_first: bool,
    renames: dict[str, str],
    literal_names: set[str],
    typing_modules: set[str],
) -> str:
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
            text += f": {_unparse_annotation(arg.annotation, renames, type_position=True, literal_names=literal_names, typing_modules=typing_modules)}"
        if default is not None:
            text += f" = {_unparse_annotation(default, renames, literal_names=literal_names, typing_modules=typing_modules)}"
        rendered.append(text)
        if posonly_count and index == posonly_count - 1:
            rendered.append("/")

    if args.vararg is not None:
        text = f"*{args.vararg.arg}"
        if args.vararg.annotation is not None:
            text += f": {_unparse_annotation(args.vararg.annotation, renames, type_position=True, literal_names=literal_names, typing_modules=typing_modules)}"
        rendered.append(text)
    elif args.kwonlyargs:
        rendered.append("*")

    for arg, default in zip(args.kwonlyargs, args.kw_defaults):
        text = arg.arg
        if arg.annotation is not None:
            text += f": {_unparse_annotation(arg.annotation, renames, type_position=True, literal_names=literal_names, typing_modules=typing_modules)}"
        if default is not None:
            text += f" = {_unparse_annotation(default, renames, literal_names=literal_names, typing_modules=typing_modules)}"
        rendered.append(text)

    if args.kwarg is not None:
        text = f"**{args.kwarg.arg}"
        if args.kwarg.annotation is not None:
            text += f": {_unparse_annotation(args.kwarg.annotation, renames, type_position=True, literal_names=literal_names, typing_modules=typing_modules)}"
        rendered.append(text)
    return ", ".join(rendered)


def _annotation_names(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    literal_names: set[str],
    typing_modules: set[str],
) -> set[str]:
    names: set[str] = set()
    for arg in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]:
        if arg.annotation is not None:
            names.update(_type_names(arg.annotation, literal_names, typing_modules))
    for arg in (node.args.vararg, node.args.kwarg):
        if arg is not None and arg.annotation is not None:
            names.update(_type_names(arg.annotation, literal_names, typing_modules))
    for default in [*node.args.defaults, *node.args.kw_defaults]:
        if default is not None:
            names.update(
                item.id for item in ast.walk(default) if isinstance(item, ast.Name)
            )
    if node.returns is not None:
        names.update(_type_names(node.returns, literal_names, typing_modules))
    return names


def _type_names(
    node: ast.expr,
    literal_names: set[str],
    typing_modules: set[str],
    *,
    in_literal: bool = False,
) -> set[str]:
    """注解里的类型名；字符串前向引用按类型表达式解析。"""
    names: set[str] = set()
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        if in_literal:
            # Literal 里的字符串是值，不是类型。
            return names
        try:
            parsed = ast.parse(node.value, mode="eval").body
        except SyntaxError:
            return names
        return _type_names(parsed, literal_names, typing_modules)
    if isinstance(node, ast.Name):
        names.add(node.id)
    if isinstance(node, ast.Subscript):
        names.update(_type_names(node.value, literal_names, typing_modules))
        names.update(
            _type_names(
                node.slice,
                literal_names,
                typing_modules,
                in_literal=_is_literal(node.value, literal_names, typing_modules),
            )
        )
        return names
    if isinstance(node, ast.Tuple):
        for item in node.elts:
            names.update(
                _type_names(item, literal_names, typing_modules, in_literal=in_literal)
            )
        return names
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.expr):
            names.update(
                _type_names(child, literal_names, typing_modules, in_literal=in_literal)
            )
    return names


_LITERAL_MODULES = {"typing", "typing_extensions"}


def _literal_imports(
    bindings: dict[str, dict[str, _Binding]],
) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """每个模块里可直接使用的 Literal 名与 typing 模块别名。"""
    literal_names: dict[str, set[str]] = {}
    typing_modules: dict[str, set[str]] = {}
    for module, table in bindings.items():
        literals: set[str] = set()
        typing_aliases: set[str] = set()
        for name, binding in table.items():
            if (
                binding.kind == "from"
                and binding.module in _LITERAL_MODULES
                and binding.attr == "Literal"
            ):
                literals.add(name)
            elif binding.kind == "module" and binding.module in _LITERAL_MODULES:
                typing_aliases.add(name)
        literal_names[module] = literals
        typing_modules[module] = typing_aliases
    return literal_names, typing_modules


def _overload_imports(
    bindings: dict[str, dict[str, _Binding]],
) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """每个模块里 typing.overload 的直接名与 typing 模块别名。"""
    names: dict[str, set[str]] = {}
    modules: dict[str, set[str]] = {}
    for module, table in bindings.items():
        direct: set[str] = set()
        aliases: set[str] = set()
        for name, binding in table.items():
            if (
                binding.kind == "from"
                and binding.module in _LITERAL_MODULES
                and binding.attr == "overload"
            ):
                direct.add(name)
            elif binding.kind == "module" and binding.module in _LITERAL_MODULES:
                aliases.add(name)
        names[module] = direct
        modules[module] = aliases
    return names, modules


def _is_literal(
    node: ast.expr, literal_names: set[str], typing_modules: set[str]
) -> bool:
    if isinstance(node, ast.Name):
        return node.id in literal_names
    if isinstance(node, ast.Attribute) and node.attr == "Literal":
        return isinstance(node.value, ast.Name) and node.value.id in typing_modules
    return ast.unparse(node).rsplit(".", 1)[-1] == "Literal"


_TYPING_PREIMPORTED = {"Any", "Literal", "Protocol", "overload"}


class _RenameNames(ast.NodeTransformer):
    """只改注解里引用的名字；保留其余 AST 结构供 ``ast.unparse``。"""

    def __init__(
        self,
        renames: dict[str, str],
        *,
        expand_forward_refs: bool,
        literal_names: set[str],
        typing_modules: set[str],
    ) -> None:
        self.renames = renames
        self.expand_forward_refs = expand_forward_refs
        self.literal_names = literal_names
        self.typing_modules = typing_modules

    def visit_Name(self, node: ast.Name) -> ast.expr:
        replacement = self.renames.get(node.id)
        if replacement is None:
            return node
        return ast.copy_location(ast.Name(id=replacement, ctx=node.ctx), node)

    def visit_Constant(self, node: ast.Constant) -> ast.expr:
        if not self.expand_forward_refs or not isinstance(node.value, str):
            return node
        try:
            parsed = ast.parse(node.value, mode="eval").body
        except SyntaxError:
            return node
        # 展开后的表达式仍要走改名，否则跨模块同名类型会退回第一个绑定。
        return self.visit(copy.deepcopy(parsed))

    def visit_Subscript(self, node: ast.Subscript) -> ast.expr:
        if _is_literal(node.value, self.literal_names, self.typing_modules):
            # 保留 Literal 的字符串值；成员引用（如 Mode.Fast）仍要改名。
            node.value = self.visit(node.value)
            node.slice = _RenameNames(
                self.renames,
                expand_forward_refs=False,
                literal_names=self.literal_names,
                typing_modules=self.typing_modules,
            ).visit(copy.deepcopy(node.slice))
            return node
        return self.generic_visit(node)


def _unparse_annotation(
    node: ast.expr,
    renames: dict[str, str],
    *,
    type_position: bool = False,
    literal_names: set[str] = frozenset(),
    typing_modules: set[str] = frozenset(),
) -> str:
    if not type_position and not renames and not literal_names:
        return ast.unparse(node)
    clone = copy.deepcopy(node)
    clone = _RenameNames(
        renames,
        expand_forward_refs=type_position,
        literal_names=literal_names,
        typing_modules=typing_modules,
    ).visit(clone)
    ast.fix_missing_locations(clone)
    return ast.unparse(clone)


def _is_type_checking_test(node: ast.expr) -> bool:
    if isinstance(node, ast.Name):
        return node.id == "TYPE_CHECKING"
    if isinstance(node, ast.Attribute):
        return node.attr == "TYPE_CHECKING"
    return False


def _iter_module_scope(statements: list[ast.stmt]) -> list[ast.stmt]:
    """收集模块层语句，不进类/函数体。

    ``TYPE_CHECKING`` 是明确的类型检查分支：按检查器视角只取 body；
    ``else`` 是运行时回退，若也摊平会把前向引用绑定到错误的类型。
    """
    result: list[ast.stmt] = []
    for statement in statements:
        result.append(statement)
        if isinstance(statement, ast.If):
            result.extend(_iter_module_scope(statement.body))
            if not _is_type_checking_test(statement.test):
                result.extend(_iter_module_scope(statement.orelse))
        elif isinstance(statement, ast.Try):
            result.extend(_iter_module_scope(statement.body))
            result.extend(_iter_module_scope(statement.orelse))
            result.extend(_iter_module_scope(statement.finalbody))
            for handler in statement.handlers:
                result.extend(_iter_module_scope(handler.body))
    return result


def _resolve_import_module(
    module: str,
    level: int,
    target: str | None,
    import_name: str,
    *,
    is_package: bool,
) -> str | None:
    if level == 0:
        return target
    base = module if is_package else module.rsplit(".", 1)[0]
    parts = base.split(".")
    keep = len(parts) - (level - 1)
    if keep < 1:
        return None
    base = ".".join(parts[:keep])
    return f"{base}.{target}" if target else base


def _expression_binding(value: ast.expr, table: dict[str, _Binding]) -> _Binding | None:
    """模块级 ``Provider = Real`` / ``Provider = mod.Real`` 的绑定来源。"""
    if isinstance(value, ast.Name):
        return table.get(value.id)
    if isinstance(value, ast.Attribute) and isinstance(value.value, ast.Name):
        bound = table.get(value.value.id)
        if bound is not None and bound.kind == "module":
            return _Binding("from", bound.module, value.attr)
    return None


def _declared_all(tree: ast.Module) -> set[str]:
    """收集模块所有显式 ``__all__`` 声明，含增量拼接与最终重赋值。"""
    declared: set[str] = set()
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            targets = [tgt for tgt in stmt.targets if isinstance(tgt, ast.Name)]
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            targets = [stmt.target]
        else:
            targets = []
        if not any(tgt.id == "__all__" for tgt in targets) or stmt.value is None:
            continue
        declared |= _all_names(stmt.value, declared)
        if not isinstance(stmt.value, (ast.Tuple, ast.List)):
            continue
        if not any(isinstance(item, ast.Starred) for item in stmt.value.elts):
            declared = _all_names(stmt.value, set())
        for item in stmt.value.elts:
            if isinstance(item, ast.Starred) and isinstance(item.value, ast.Name):
                if item.value.id == "__all__":
                    declared |= _all_names(stmt.value, declared)
    for stmt in tree.body:
        if not isinstance(stmt, ast.AugAssign) or not isinstance(stmt.target, ast.Name):
            continue
        if stmt.target.id != "__all__" or not isinstance(stmt.op, ast.Add):
            continue
        declared |= _all_names(stmt.value, declared)
    return declared


def _all_names(value: ast.expr, previous: set[str]) -> set[str]:
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        return {value.value}
    if not isinstance(value, (ast.Tuple, ast.List)):
        return set(previous)
    names: set[str] = set()
    for item in value.elts:
        if isinstance(item, ast.Constant) and isinstance(item.value, str):
            names.add(item.value)
        elif isinstance(item, ast.Starred) and isinstance(item.value, ast.Name):
            names |= previous
    return names


def _has_lazy_plugin_export(
    source: _PackageSource, bindings: dict[str, dict[str, _Binding]]
) -> bool:
    """宿主接受 ``__all__ + __getattr__`` 懒导出；静态生成器无法看到实现。"""
    root = next(
        (tree for module, _, tree in source.modules if module == source.import_name),
        None,
    )
    if root is None:
        return False
    has_getattr = any(
        isinstance(stmt, ast.FunctionDef) and stmt.name == "__getattr__"
        for stmt in root.body
    )
    if not has_getattr or "PLUGIN" not in _declared_all(root):
        return False
    table = bindings.get(source.import_name, {})
    if "PLUGIN" in table:
        return False
    return not any(
        isinstance(stmt, ast.ClassDef) and stmt.name == "PLUGIN" for stmt in root.body
    )


def _module_bindings(source: _PackageSource) -> dict[str, dict[str, _Binding]]:
    module_names = {module for module, _, _ in source.modules}
    bindings: dict[str, dict[str, _Binding]] = {}
    local_classes: dict[str, str] = {}
    for module, path, tree in source.modules:
        table: dict[str, _Binding] = {}
        for statement in _iter_module_scope(tree.body):
            if isinstance(statement, ast.ClassDef):
                local_classes.setdefault(statement.name, module)
                table.setdefault(
                    statement.name, _Binding("local", module, statement.name)
                )
            elif isinstance(statement, ast.ImportFrom):
                if statement.module == "__future__":
                    continue
                resolved = _resolve_import_module(
                    module,
                    statement.level,
                    statement.module,
                    source.import_name,
                    is_package=path.name == "__init__.py",
                )
                if resolved is None:
                    continue
                for alias in statement.names:
                    if alias.name == "*":
                        continue
                    bound = alias.asname or alias.name
                    full = f"{resolved}.{alias.name}"
                    if full in module_names:
                        table[bound] = _Binding("module", full)
                    else:
                        table[bound] = _Binding("from", resolved, alias.name)
            elif isinstance(statement, ast.Import):
                for alias in statement.names:
                    if alias.asname:
                        table[alias.asname] = _Binding("module", alias.name)
                    else:
                        root = alias.name.split(".")[0]
                        table[root] = _Binding("module", root)
            elif isinstance(statement, (ast.Assign, ast.AnnAssign)):
                value = statement.value
                if value is None:
                    continue
                targets = (
                    statement.targets
                    if isinstance(statement, ast.Assign)
                    else [statement.target]
                )
                bound = _expression_binding(value, table)
                if bound is not None:
                    for target in targets:
                        if isinstance(target, ast.Name):
                            table[target.id] = bound
        bindings[module] = table
    for module, _, tree in source.modules:
        for statement in tree.body:
            if isinstance(statement, ast.ClassDef):
                local_classes.setdefault(statement.name, module)
                bindings[module].setdefault(
                    statement.name, _Binding("local", module, statement.name)
                )
    return bindings


def _plan_imports(
    source: _PackageSource,
    used_by_module: dict[str, set[str]],
    *,
    bindings: dict[str, dict[str, _Binding]] | None = None,
) -> tuple[tuple[str, ...], dict[str, dict[str, str]], list[str]]:
    """按方法所在模块解析注解类型，同名不同类型分配稳定别名。"""
    if bindings is None:
        bindings = _module_bindings(source)
    local_classes = {
        name: binding.module
        for table in bindings.values()
        for name, binding in table.items()
        if binding.kind == "local"
    }
    aliases: dict[str, tuple[str, str, str | None]] = {}
    lines: list[str] = []
    renames: dict[str, dict[str, str]] = {}
    warnings: list[str] = []
    for module, names in sorted(used_by_module.items()):
        table = bindings.get(module, {})
        for name in sorted(names):
            if name in _TYPING_PREIMPORTED or hasattr(builtins, name):
                continue
            binding = table.get(name)
            if binding is None:
                owner = local_classes.get(name)
                if owner is not None:
                    binding = _Binding("local", owner, name)
            if binding is None:
                warnings.append(f"{module}: 无法解析注解类型 {name}")
                continue
            if (
                binding.kind == "local"
                and binding.module == f"{source.import_name}.api"
            ):
                # 生成物就是该模块的 stub，不能再从自身导入。
                continue
            key = (binding.kind, binding.module, binding.attr)
            alias = name
            if alias in aliases and aliases[alias] != key:
                alias = _unique_alias(name, binding, aliases)
            if alias != name:
                renames.setdefault(module, {})[name] = alias
            aliases[alias] = key
            line = _import_line(binding, alias, source.import_name)
            if line is not None and line not in lines:
                lines.append(line)
    return tuple(sorted(lines)), renames, warnings


def _unique_alias(
    name: str,
    binding: _Binding,
    aliases: dict[str, tuple[str, str, str | None]],
) -> str:
    hint = binding.module.rsplit(".", 1)[-1] or binding.attr or "type"
    hint = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in hint)
    base = f"{name}_{hint}"
    candidate = base
    index = 2
    while candidate in aliases:
        candidate = f"{base}_{index}"
        index += 1
    return candidate


def _import_line(binding: _Binding, alias: str, import_name: str) -> str | None:
    suffix = f" as {alias}" if alias else ""
    if binding.kind == "from":
        name = binding.attr
        if not name:
            return None
        bound = alias
        if binding.module == import_name:
            return f"from . import {name}{' as ' + bound if bound != name else ''}"
        if binding.module.startswith(f"{import_name}."):
            relative = binding.module.removeprefix(f"{import_name}.")
            return (
                f"from .{relative} import {name}"
                f"{' as ' + bound if bound != name else ''}"
            )
        return f"from {binding.module} import {name}{' as ' + bound if bound != name else ''}"
    if binding.kind == "module":
        return f"import {binding.module}{suffix if alias != binding.module else ''}"
    # local class 从声明模块导入：api.pyi 是另一个文件，不能靠原模块可见性。
    name = binding.attr or alias
    suffix = f" as {alias}" if alias != name else ""
    if binding.module.startswith(f"{import_name}."):
        relative = binding.module.removeprefix(f"{import_name}.")
        return f"from .{relative} import {name}{suffix}"
    if binding.module == import_name:
        return f"from . import {name}{suffix}"
    return None


def _service_protocol(service: str) -> str:
    return f"{_camel(service)}Call"
