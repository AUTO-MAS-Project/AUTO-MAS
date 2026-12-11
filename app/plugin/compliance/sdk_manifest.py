"""从受信主仓源码静态提取 SDK 公开符号清单、宿主有效版本与锁定依赖。"""

from __future__ import annotations

import ast
import os
import re
import subprocess
import tomllib
from dataclasses import dataclass
from email.parser import Parser
from pathlib import Path

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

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
    """发行校验读取实际源码 SDK；本地开发沿用 effective_core_version()。"""
    is_prod = (
        production or os.environ.get("AUTO_MAS_ENV", "").strip().lower() == "production"
    )
    if is_prod:
        return str(source_core_version(repo_root))
    raw = _read_raw_host_version(repo_root)
    if raw is None:
        return None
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
    target_core_site: Path | None = None,
) -> SdkManifest:
    """静态扫描受信 SDK 源码，构建公开符号、子模块和宿主锁定约束表。"""
    sdk_root = repo_root / SDK_SOURCE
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


class CoreMetadataError(ValueError):
    """目标 Core 的元数据损坏或无法读取。"""


class CoreVersionConflict(ValueError):
    """目标环境存在多份 Core，无法确定实际版本。"""


def _read_repo_file_bytes(
    repo_root: Path, relative: Path, *, commit: str | None = None
) -> bytes | None:
    if commit is None:
        path = repo_root / relative
        if not path.is_file():
            return None
        return path.read_bytes()
    proc = subprocess.run(
        [
            "git",
            "-C",
            str(repo_root),
            "show",
            f"{commit}:{relative.as_posix()}",
        ],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        return None
    return proc.stdout


def _parse_static_pyproject_version(source: bytes, label: str) -> Version | None:
    try:
        data = tomllib.loads(source.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise CoreMetadataError(
            f"无法解析源码 SDK pyproject.toml（{label}）：{exc}"
        ) from exc
    project = data.get("project")
    if not isinstance(project, dict):
        return None
    dynamic = project.get("dynamic")
    if isinstance(dynamic, list) and "version" in dynamic:
        return None
    raw_version = project.get("version")
    if raw_version is None:
        return None
    if not isinstance(raw_version, str) or not raw_version.strip():
        raise CoreMetadataError(f"{label} 的静态 [project].version 无效")
    try:
        return Version(raw_version.strip())
    except ValueError as exc:
        raise CoreMetadataError(
            f"{label} 的静态 [project].version 不是合法版本：{exc}"
        ) from exc


def source_core_version(repo_root: Path, *, commit: str | None = None) -> Version:
    """从暂存源码目录或指定 Git 提交读取 SDK 版本，不导入目标代码。

    优先读取 ``plugins/auto_mas_core/pyproject.toml`` 的静态 ``[project].version``，
    若仍声明为动态版本（或精简目录无 pyproject.toml），再回退读取 ``_version.py``。
    """
    pyproject_bytes = _read_repo_file_bytes(repo_root, SDK_PYPROJECT, commit=commit)
    if pyproject_bytes is not None:
        static_version = _parse_static_pyproject_version(
            pyproject_bytes, str(commit or (repo_root / SDK_PYPROJECT))
        )
        if static_version is not None:
            return static_version

    relative = SDK_SOURCE / "_version.py"
    path = repo_root / relative
    try:
        source = (
            path.read_bytes()
            if commit is None
            else subprocess.check_output(
                [
                    "git",
                    "-C",
                    str(repo_root),
                    "show",
                    f"{commit}:{relative.as_posix()}",
                ],
                stderr=subprocess.DEVNULL,
            )
        )
        for stmt in ast.parse(source, filename=str(path)).body:
            if (
                isinstance(stmt, ast.Assign)
                and any(
                    isinstance(target, ast.Name) and target.id == "__version__"
                    for target in stmt.targets
                )
                and isinstance(stmt.value, ast.Constant)
                and isinstance(stmt.value.value, str)
            ):
                return Version(stmt.value.value)
    except (OSError, subprocess.CalledProcessError, SyntaxError, ValueError) as exc:
        raise CoreMetadataError(
            f"无法读取源码 SDK 版本 {commit or path}：{exc}"
        ) from exc
    raise CoreMetadataError(f"{commit or path} 缺少静态 SDK 版本声明")


def actual_core_version(site: Path) -> Version | None:
    """读取目标 Core，缺件返回 None，损坏和多件分别报告。"""
    try:
        candidates = [
            path
            for path in site.iterdir()
            if re.fullmatch(
                r"auto[-_.]+mas[-_.]+core(?:-.*)?\.dist-info", path.name, re.I
            )
        ]
    except FileNotFoundError:
        return None
    if len(candidates) > 1:
        raise CoreVersionConflict(f"{site} 中存在多份 auto-mas-core")
    if not candidates:
        return None
    path = candidates[0] / "METADATA"
    try:
        msg = Parser().parsestr(path.read_text(encoding="utf-8"), headersonly=True)
        names = msg.get_all("Name", [])
        versions = msg.get_all("Version", [])
        if msg.defects or len(names) != 1 or len(versions) != 1:
            raise ValueError("必须各声明一次 Name 和 Version")
        if canonicalize_name(names[0].strip()) != "auto-mas-core":
            raise ValueError("Name 必须为 auto-mas-core")
        return Version(versions[0].strip())
    except (FileNotFoundError, ValueError) as exc:
        raise CoreMetadataError(f"目标 Core 的 METADATA 无效（{path}）：{exc}") from exc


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
