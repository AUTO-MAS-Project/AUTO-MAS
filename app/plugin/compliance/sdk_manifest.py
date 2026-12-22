"""从受信主仓源码静态提取 SDK 公开符号清单、宿主有效版本与锁定依赖。"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

# 兼容再导出：旧调用方迁移至 runtime.core_version 后移除。
from app.plugin.runtime.core_version import (
    CoreMetadataError as CoreMetadataError,
)
from app.plugin.runtime.core_version import (
    CoreVersionConflict as CoreVersionConflict,
)
from app.plugin.runtime.core_version import (
    actual_core_version as actual_core_version,
)
from app.plugin.runtime.core_version import (
    source_core_version as source_core_version,
)

from .models import StageStatus

ROOT = Path(__file__).resolve().parents[3]
SDK_PYPROJECT = Path("plugins/auto_mas_core/pyproject.toml")
SDK_SOURCE = Path("plugins/auto_mas_core/src/auto_mas_core")
HOST_DEPENDENCIES_FILE = ROOT / "plugins" / "auto_mas_core" / "host-dependencies.txt"

# 宿主明确允许插件子类覆写的保护钩子（只授权覆写定义，不授权外部主动调用）。
AUTHORIZED_OVERRIDE_HOOKS: frozenset[str] = frozenset(
    {
        "_on_device_subscribed",
        "_on_device_unsubscribed",
    }
)

# 仅极窄的宿主专有内部字段名：当接收者类型未知时仅发 WARN（不阻断），
# 绝不纳入 _config / _cache / _state 等常见私有属性名以避免误伤插件自身实现。
UNRESOLVED_HOST_PRIVATE_MEMBERS: frozenset[str] = frozenset(
    {
        "_cfg_group_fields",
        "_extension_runtime",
        "_degraded_wants",
        "_plugin_cls",
    }
)


@dataclass(frozen=True)
class SdkManifest:
    """目标宿主的受信 SDK 符号表与约束快照。"""

    root_exports: frozenset[str]
    submodule_exports: dict[str, frozenset[str]]
    known_submodules: frozenset[str]
    host_pins: dict[str, Requirement]
    host_core_version: str | None


@lru_cache(maxsize=256)
def _source_exports(source: bytes) -> tuple[frozenset[str] | None, frozenset[str]]:
    """缓存纯 AST 结果而非文件名/时间戳；磁盘读取失败不作为有效清单缓存。"""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return None, frozenset()
    public: set[str] = set()
    for stmt in tree.body:
        if isinstance(stmt, ast.ImportFrom):
            public.update(
                name
                for alias in stmt.names
                if (name := alias.asname or alias.name) != "*"
                and not name.startswith("_")
            )
        elif isinstance(stmt, ast.Assign):
            public.update(
                target.id
                for target in stmt.targets
                if isinstance(target, ast.Name) and not target.id.startswith("_")
            )
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "__all__"
            for target in node.targets
        ):
            try:
                value = ast.literal_eval(node.value)
            except (SyntaxError, ValueError):
                break
            if isinstance(value, (list, tuple, set, frozenset)) and all(
                isinstance(item, str) for item in value
            ):
                return frozenset(value), frozenset(public)
    return None, frozenset(public)


def _read_exports(path: Path) -> tuple[frozenset[str] | None, frozenset[str]]:
    try:
        return _source_exports(path.read_bytes())
    except OSError:
        return None, frozenset()


def _read_host_pins(path: Path = HOST_DEPENDENCIES_FILE) -> dict[str, Requirement]:
    pins: dict[str, Requirement] = {}
    if not path.is_file():
        return pins
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        try:
            req = Requirement(line)
        except InvalidRequirement:
            continue
        pins[canonicalize_name(req.name)] = req
    return pins


def resolve_host_core_version(
    repo_root: Path = ROOT, *, production: bool = False
) -> str:
    """兼容入口：读取实际源码 SDK 声明。

    新代码应直接调用 ``source_core_version``；待旧合规调用方迁移后移除。
    ``production`` 仅为兼容既有调用签名保留，不改变版本来源。
    """
    return str(source_core_version(repo_root))


def load_sdk_manifest(
    repo_root: Path = ROOT,
    *,
    production: bool = False,
    core_version: str | None = None,
    target_core_site: Path | None = None,
) -> SdkManifest:
    """静态扫描受信 SDK 源码，构建公开符号、子模块和宿主锁定约束表。"""
    sdk_root = repo_root / SDK_SOURCE
    root_init = sdk_root / "__init__.py"
    root_exports = _read_exports(root_init)[0]
    if root_exports is None:
        raise RuntimeError(f"{root_init}: SDK 缺少公开导出清单 __all__")

    submodule_exports: dict[str, frozenset[str]] = {"auto_mas_core": root_exports}
    known_submodules: set[str] = {"auto_mas_core"}

    for py_file in sdk_root.rglob("*.py"):
        if "__pycache__" in py_file.parts:
            continue
        rel = py_file.relative_to(sdk_root)
        if rel.name == "__init__.py":
            parts = rel.parts[:-1]
            mod_name = "auto_mas_core" + ("." + ".".join(parts) if parts else "")
        else:
            mod_name = "auto_mas_core." + ".".join(rel.with_suffix("").parts)
        known_submodules.add(mod_name)
        exports = _read_exports(py_file)[0]
        if exports is not None:
            submodule_exports[mod_name] = exports

    # auto_mas_core.utils 通过 __getattr__ 再导出宿主 app.utils 的公开符号与子模块。
    host_utils_dir = repo_root / "app" / "utils"
    if host_utils_dir.is_dir():
        extra_utils: set[str] = set(submodule_exports.get("auto_mas_core.utils", ()))
        host_utils_init = host_utils_dir / "__init__.py"
        if host_utils_init.is_file():
            explicit, public = _read_exports(host_utils_init)
            extra_utils.update(explicit or ())
            extra_utils.update(public)
        for child in host_utils_dir.iterdir():
            if child.name.startswith("_") or child.name == "__pycache__":
                continue
            if child.is_dir() and (child / "__init__.py").is_file():
                extra_utils.add(child.name)
            elif child.suffix == ".py":
                extra_utils.add(child.stem)
        for common_mod in ("io.py", "security.py", "tools.py"):
            common_file = host_utils_dir / "common" / common_mod
            if common_file.is_file():
                extra_utils.update(_read_exports(common_file)[0] or ())
        submodule_exports["auto_mas_core.utils"] = frozenset(extra_utils)

    host_core_version: str | None
    if target_core_site is not None:
        try:
            target_version = actual_core_version(target_core_site)
        except CoreVersionConflict as exc:
            raise CoreMetadataError(str(exc)) from exc
        if target_version is None:
            raise CoreMetadataError(
                f"目标环境缺少 auto-mas-core 元数据：{target_core_site}"
            )
        checkout_version = source_core_version(repo_root)
        if target_version != checkout_version:
            raise CoreMetadataError(
                f"目标发行 SDK {target_version} 与受信宿主源码 SDK {checkout_version} 不一致"
            )
        host_core_version = str(target_version)
    elif core_version is None:
        host_core_version = resolve_host_core_version(repo_root, production=production)
    else:
        from app.utils.common.tools import to_pep440

        host_core_version = to_pep440(core_version)

    return SdkManifest(
        root_exports=root_exports,
        submodule_exports=submodule_exports,
        known_submodules=frozenset(known_submodules),
        host_pins=_read_host_pins(
            repo_root / "plugins" / "auto_mas_core" / "host-dependencies.txt"
        ),
        host_core_version=host_core_version,
    )


def sdk_revision_status(
    before: Version, after: Version, *, contract_changed: bool
) -> StageStatus:
    """禁止降级和复用已变化的契约版本；同开发线的变更必须推进 .devM。"""
    if after < before or (after == before and contract_changed):
        return "FAIL"
    if (
        before.dev is not None
        and after.dev is not None
        and before.public.rsplit(".dev", 1)[0] == after.public.rsplit(".dev", 1)[0]
        and after.dev > before.dev
    ):
        return "PASS"
    return "NOT_APPLICABLE"
