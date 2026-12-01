"""从受信主仓源码静态提取 SDK 公开符号清单、宿主版本与锁定依赖。"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[3]
SDK_ROOT = ROOT / "plugins" / "auto_mas_core" / "src" / "auto_mas_core"
HOST_DEPENDENCIES_FILE = ROOT / "plugins" / "auto_mas_core" / "host-dependencies.txt"
VERSION_FILE = ROOT / "res" / "version.json"

# 宿主明确允许插件子类覆写的保护钩子（只授权覆写定义，不授权外部主动调用）。
AUTHORIZED_OVERRIDE_HOOKS: frozenset[str] = frozenset(
    {
        "_on_device_subscribed",
        "_on_device_unsubscribed",
    }
)

# 已知宿主/SDK 对象上的内部私有属性集合（用于精准捕获 Dot 负例，如 _cfg_group_fields）。
KNOWN_HOST_PRIVATE_MEMBERS: frozenset[str] = frozenset(
    {
        "_cfg_group_fields",
        "_cfg_fields",
        "_cfg_parent",
        "_cfg_lock",
        "_cfg_node",
        "_plugin",
        "_plugin_cls",
        "_config",
        "_project_dir",
        "_calls",
        "_services",
        "_owners",
        "_mounts",
        "_adapter_runtime",
        "_background_tasks",
        "_record_ref",
        "_subs",
        "_released",
        "_release_lock",
        "_game_control",
        "_degraded_wants",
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


def _parse_all_list(path: Path) -> frozenset[str] | None:
    try:
        tree = ast.parse(path.read_bytes(), filename=str(path))
    except (OSError, SyntaxError, ValueError):
        return None
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "__all__"
            for target in node.targets
        ):
            try:
                value = ast.literal_eval(node.value)
            except (SyntaxError, ValueError):
                return None
            if isinstance(value, (list, tuple, set, frozenset)) and all(
                isinstance(item, str) for item in value
            ):
                return frozenset(value)
    return None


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


def _read_host_core_version(repo_root: Path = ROOT) -> str | None:
    """读取宿主合成给 auto-mas-core 的 PEP 440 版本，不导入应用配置。"""
    config_manager = repo_root / "app" / "core" / "config" / "manager.py"
    if config_manager.is_file():
        text = config_manager.read_text(encoding="utf-8", errors="replace")
        match = re.search(r'\bVERSION\s*[:=][^"\n]*["\']([^"\']+)["\']', text)
        if match:
            return _normalize_pep440(match.group(1))
    version_json = repo_root / "res" / "version.json"
    if version_json.is_file():
        text = version_json.read_text(encoding="utf-8", errors="replace")
        match = re.search(r'"version"\s*:\s*"([^"]+)"', text)
        if match:
            return _normalize_pep440(match.group(1))
    return None


def _normalize_pep440(raw: str) -> str:
    cleaned = raw.strip().lstrip("vV")
    cleaned = re.sub(r"-?beta\.?(\d+)", r"b\1", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"-?alpha\.?(\d+)", r"a\1", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"-?rc\.?(\d+)", r"rc\1", cleaned, flags=re.IGNORECASE)
    return cleaned


@lru_cache(maxsize=4)
def load_sdk_manifest(repo_root: Path = ROOT) -> SdkManifest:
    """静态扫描受信 SDK 源码，构建公开符号、子模块和宿主锁定约束表。"""
    sdk_root = repo_root / "plugins" / "auto_mas_core" / "src" / "auto_mas_core"
    root_init = sdk_root / "__init__.py"
    root_exports = _parse_all_list(root_init)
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
        exports = _parse_all_list(py_file)
        if exports is not None:
            submodule_exports[mod_name] = exports

    return SdkManifest(
        root_exports=root_exports,
        submodule_exports=submodule_exports,
        known_submodules=frozenset(known_submodules),
        host_pins=_read_host_pins(
            repo_root / "plugins" / "auto_mas_core" / "host-dependencies.txt"
        ),
        host_core_version=_read_host_core_version(repo_root),
    )
