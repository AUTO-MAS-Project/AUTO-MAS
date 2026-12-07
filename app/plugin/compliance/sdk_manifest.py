"""从受信主仓源码静态提取 SDK 公开符号清单、宿主有效版本与锁定依赖。"""

from __future__ import annotations

import ast
import importlib.metadata as metadata
import os
import re
from dataclasses import dataclass
from pathlib import Path

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

from .models import StageStatus

ROOT = Path(__file__).resolve().parents[3]
SDK_ROOT = ROOT / "plugins" / "auto_mas_core" / "src" / "auto_mas_core"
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
        "_adapter_runtime",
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


def _normalize_pep440(raw: str) -> str:
    cleaned = raw.strip().lstrip("vV")
    cleaned = re.sub(r"-?beta\.?(\d+)", r"b\1", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"-?alpha\.?(\d+)", r"a\1", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"-?rc\.?(\d+)", r"rc\1", cleaned, flags=re.IGNORECASE)
    return cleaned


def _read_raw_host_version(repo_root: Path = ROOT) -> str | None:
    """只读读取主仓声明的原始宿主版本号，不导入应用配置。"""
    config_manager = repo_root / "app" / "core" / "config" / "manager.py"
    if config_manager.is_file():
        text = config_manager.read_text(encoding="utf-8", errors="replace")
        match = re.search(r'\bVERSION\s*[:=][^"\n]*["\']([^"\']+)["\']', text)
        if match:
            return match.group(1)
    version_json = repo_root / "res" / "version.json"
    if version_json.is_file():
        text = version_json.read_text(encoding="utf-8", errors="replace")
        match = re.search(r'"version"\s*:\s*"([^"]+)"', text)
        if match:
            return match.group(1)
    return None


def resolve_host_core_version(
    repo_root: Path = ROOT,
    *,
    production: bool = False,
) -> str | None:
    """按 #2322 effective_core_version() 同一口径解析宿主 SDK 的 PEP 440 版本。

    - 生产/发布口径（production=True 或 AUTO_MAS_ENV=production）：严格沿用实际 Config.VERSION。
    - 开发源码口径：优先读取 AUTO_MAS_DEV_CORE_VERSION；否则与宿主一致将预发布号顺延一版。
    """
    raw = _read_raw_host_version(repo_root)
    if raw is None:
        return None
    is_prod = (
        production or os.environ.get("AUTO_MAS_ENV", "").strip().lower() == "production"
    )
    if is_prod:
        return _normalize_pep440(raw)
    override = os.environ.get("AUTO_MAS_DEV_CORE_VERSION", "").strip()
    if override:
        return _normalize_pep440(override)
    beta = re.fullmatch(r"(v?\d+\.\d+\.\d+)-beta\.(\d+)", raw)
    if beta:
        return _normalize_pep440(f"{beta.group(1)}-beta.{int(beta.group(2)) + 1}")
    release = re.fullmatch(r"(v?)(\d+)\.(\d+)\.(\d+)", raw)
    if release:
        return _normalize_pep440(
            f"{release.group(1)}{release.group(2)}.{int(release.group(3)) + 1}.0-beta.1"
        )
    return _normalize_pep440(raw)


def load_sdk_manifest(
    repo_root: Path = ROOT,
    *,
    production: bool = False,
    core_version: str | None = None,
) -> SdkManifest:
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

    # auto_mas_core.utils 通过 __getattr__ 再导出宿主 app.utils 的公开符号与子模块。
    host_utils_dir = repo_root / "app" / "utils"
    if host_utils_dir.is_dir():
        extra_utils: set[str] = set(submodule_exports.get("auto_mas_core.utils", ()))
        host_utils_init = host_utils_dir / "__init__.py"
        if host_utils_init.is_file():
            extra_utils.update(_parse_all_list(host_utils_init) or ())
            try:
                tree = ast.parse(
                    host_utils_init.read_bytes(), filename=str(host_utils_init)
                )
            except (OSError, SyntaxError, ValueError):
                tree = None
            if tree is not None:
                for stmt in tree.body:
                    if isinstance(stmt, ast.ImportFrom):
                        for alias in stmt.names:
                            sym = alias.asname or alias.name
                            if sym != "*" and not sym.startswith("_"):
                                extra_utils.add(sym)
                    elif isinstance(stmt, ast.Assign):
                        for tgt in stmt.targets:
                            if isinstance(tgt, ast.Name) and not tgt.id.startswith("_"):
                                extra_utils.add(tgt.id)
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
                extra_utils.update(_parse_all_list(common_file) or ())
        submodule_exports["auto_mas_core.utils"] = frozenset(extra_utils)

    if core_version is None:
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


def sdk_export_diff(
    before: SdkManifest, after: SdkManifest
) -> tuple[set[str], set[str]]:
    """返回新增和移除的公开限定名（包括子模块）。"""

    def names(snapshot: SdkManifest) -> set[str]:
        public_modules = {
            module
            for module in snapshot.known_submodules
            if all(not part.startswith("_") for part in module.split("."))
        }
        return public_modules | {
            f"{module}.{name}"
            for module, exports in snapshot.submodule_exports.items()
            if module in public_modules
            for name in exports
        }

    old, new = names(before), names(after)
    return new - old, old - new


def actual_core_version(site: Path) -> Version | None:
    """只读取指定目标内的 Core METADATA。缺件返回 None，多件或身份损坏报错。"""
    versions = [
        Version(dist.version or "")
        for dist in metadata.distributions(path=[str(site)])
        if canonicalize_name(dist.metadata.get("Name") or "") == "auto-mas-core"
    ]
    if len(versions) > 1:
        raise ValueError(f"{site} 中存在多份 auto-mas-core")
    return versions[0] if versions else None


def dev_revision_advanced(before: Version, after: Version) -> bool:
    """同一 PEP 440 开发目标内，比较实际 .devM 数字。"""
    return (
        before.dev is not None
        and after.dev is not None
        and Version(before.public.split(".dev")[0])
        == Version(after.public.split(".dev")[0])
        and after.dev > before.dev
    )


@dataclass(frozen=True)
class SdkCalibration:
    identity: StageStatus
    revision: StageStatus
    same_sdk_hot_update: bool
    guidance: str
    failed_samples: dict[str, str]


def calibrate_sdk_change(
    before: Version | None, after: Version | None, failed_samples: dict[str, str]
) -> SdkCalibration:
    """比较实际两端 SDK 和成对契约样例的结果，仅给出发行路径建议。"""
    if before is None or after is None:
        return SdkCalibration(
            "NOT_VERIFIED",
            "NOT_RUN",
            False,
            "缺少实际 Core，补齐发行件后复核",
            failed_samples,
        )
    if before == after and not failed_samples:
        return SdkCalibration("PASS", "NOT_APPLICABLE", True, "沿用现行 SDK", {})
    if dev_revision_advanced(before, after):
        revision: StageStatus = "PASS"
    elif failed_samples or (before.dev is not None and after.dev is not None):
        revision = "FAIL"
    else:
        revision = "NOT_APPLICABLE"
    guidance = (
        "推进开发目标 .devM 并改走整包升级" if revision == "FAIL" else "改走整包升级"
    )
    return SdkCalibration("PASS", revision, False, guidance, failed_samples)
