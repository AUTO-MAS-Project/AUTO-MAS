"""宿主、全部保留插件和拟新增插件的联合依赖解析。"""

from __future__ import annotations

import hashlib
import importlib.metadata as importlib_metadata
import json
import platform
import re
import shutil
import site
import sys
import tempfile
import time
import tomllib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast
from zipfile import ZIP_DEFLATED, ZipFile

from packaging.markers import default_environment
from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from app.plugin.requirements import without_yanked_pin_exemption
from app.utils import ProcessRunner, get_logger
from app.utils.common.environment import is_development_environment
from app.utils.common.proxy_env import proxy_environment
from app.utils.common.tools import to_pep440

from ..errors import PluginError, PluginPrecheckError, VersionConflict
from ..types import (
    CORE_DISTRIBUTION_NAME,
    CORE_PLUGIN_NAME,
    PluginCodeDrift,
)
from .ops import candidates, ensure, mark_ok

logger = get_logger("插件依赖预检")


@dataclass(frozen=True)
class CoreCompat:
    ok: bool
    required: str = ""
    detail: str = ""
    # 无解时 uv 诊断里出现的已知包名（规范化后，按出现顺序）；取不到时为空。
    conflicts: tuple[str, ...] = ()
    # 其中由主程序钉住的那部分：只能等插件放宽范围。
    host_conflicts: tuple[str, ...] = ()
    # 求解成功时解出的插件侧发行包（规范化包名，不含主程序钉住的包和本地工程）。
    resolved: tuple[str, ...] = ()
    # 无解只来自部分镜像、其余镜像没给出结论；仅 ``partial=True`` 时会返回这种结果。
    incomplete: bool = False


_MAX_CONFLICTS = 8
_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_RESOLUTION_CACHE_VERSION = 1
_RESOLUTION_CACHE_TTL = 24 * 60 * 60
_RESOLUTION_CACHE_MAX_ENTRIES = 64
_RESOLUTION_CACHE_FILE = "plugin-dependencies-cache.json"


def _dependency_proxy_environment() -> dict[str, str] | None:
    """uv 的联网操作使用当前配置，而非后端启动时的代理快照。"""
    from app.core import Config

    environment = proxy_environment(Config.proxy)
    if environment is not None:
        environment["no_proxy"] = "127.0.0.1,localhost,::1"
    return environment


def _resolution_cache_enabled() -> bool:
    """配置尚未加载或单独跑解析函数时保持关闭，不影响无配置的测试与调用。"""
    try:
        from app.core import Config

        uv = getattr(getattr(Config, "setting", None), "uv", None)
        if uv is None:
            return False
        return bool(getattr(uv, "resolution_cache", True))
    except Exception:
        return False


def _resolution_cache_path() -> Path:
    from app.core import Config

    return Config.data_path / _RESOLUTION_CACHE_FILE


def _read_resolution_cache(key: str) -> str | None:
    """读取未过期的成功解析结果；关闭缓存或文件损坏时按未命中处理。"""
    if not _resolution_cache_enabled():
        return None
    path = _resolution_cache_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict) or raw.get("version") != _RESOLUTION_CACHE_VERSION:
        return None
    entries = raw.get("entries")
    if not isinstance(entries, dict):
        return None
    entry = entries.get(key)
    if not isinstance(entry, dict):
        return None
    try:
        created = float(entry.get("created", 0))
    except (TypeError, ValueError):
        return None
    if time.time() - created > _RESOLUTION_CACHE_TTL:
        return None
    requirements = entry.get("requirements")
    if not isinstance(requirements, str):
        return None
    return requirements


def _store_resolution_cache(key: str, requirements: str) -> None:
    """记录成功的解析结果，清理过期条目并限制总条数。"""
    if not _resolution_cache_enabled():
        return
    path = _resolution_cache_path()
    now = time.time()
    entries: dict[str, dict] = {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if (
            isinstance(raw, dict)
            and raw.get("version") == _RESOLUTION_CACHE_VERSION
            and isinstance(raw.get("entries"), dict)
        ):
            entries = raw["entries"]
    except (OSError, ValueError):
        pass
    fresh: dict[str, dict] = {}
    for old_key, entry in entries.items():
        if not isinstance(entry, dict):
            continue
        try:
            if now - float(entry.get("created", 0)) <= _RESOLUTION_CACHE_TTL:
                fresh[old_key] = entry
        except (TypeError, ValueError):
            continue
    fresh[key] = {"created": now, "requirements": requirements}
    if len(fresh) > _RESOLUTION_CACHE_MAX_ENTRIES:
        fresh = dict(
            sorted(
                fresh.items(),
                key=lambda item: float(item[1].get("created", 0)),
                reverse=True,
            )[:_RESOLUTION_CACHE_MAX_ENTRIES]
        )
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        pending = path.with_suffix(path.suffix + ".tmp")
        pending.write_text(
            json.dumps(
                {"version": _RESOLUTION_CACHE_VERSION, "entries": fresh},
                ensure_ascii=False,
                separators=(",", ":"),
            ),
            encoding="utf-8",
        )
        pending.replace(path)
    except OSError as error:
        logger.warning("写入依赖解析缓存失败：{}", error)


def _drop_resolution_cache(key: str) -> None:
    if not _resolution_cache_enabled():
        return
    path = _resolution_cache_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or raw.get("version") != _RESOLUTION_CACHE_VERSION:
            return
        entries = raw.get("entries")
        if not isinstance(entries, dict) or key not in entries:
            return
        entries.pop(key, None)
        pending = path.with_suffix(path.suffix + ".tmp")
        pending.write_text(
            json.dumps(raw, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
        pending.replace(path)
    except (OSError, ValueError):
        return


def _resolution_cache_key(
    *,
    version: str,
    targets: Sequence[str],
    dependencies: Sequence[str],
    constraints: Sequence[str],
    python_version: str | None,
    preserved_dists: Mapping[str, importlib_metadata.Distribution] | None,
    host_metadata: Mapping[str, tuple[str, str]] | None,
    only_binary: bool,
) -> str:
    """缓存键覆盖所有会影响解析结果的条件；本地工程包含 pyproject 内容摘要。"""
    normalized_targets = []
    for target in targets:
        path = Path(target)
        project = path / "pyproject.toml"
        if path.is_dir() and project.is_file():
            try:
                digest = hashlib.sha256(project.read_bytes()).hexdigest()
            except OSError:
                digest = ""
            normalized_targets.append(
                {"kind": "local", "path": str(path.resolve()), "pyproject": digest}
            )
        else:
            normalized_targets.append({"kind": "requirement", "value": str(target)})
    preserved = sorted(
        (canonicalize_name(name), str(dist.version))
        for name, dist in (preserved_dists or {}).items()
    )
    host_digest = None
    if host_metadata:
        host_digest = hashlib.sha256(
            json.dumps(
                [
                    [canonicalize_name(name), ver, raw]
                    for name, (ver, raw) in sorted(host_metadata.items())
                ],
                ensure_ascii=False,
            ).encode("utf-8")
        ).hexdigest()
    payload = {
        "schema": 1,
        "core": version,
        "python": python_version or platform.python_version(),
        "platform": sys.platform,
        "machine": platform.machine(),
        "only_binary": only_binary,
        "dependencies": list(dependencies),
        "constraints": list(constraints),
        "preserved": preserved,
        "host_metadata": host_digest,
        "targets": normalized_targets,
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _write_install_requirements(resolved: Path) -> Path:
    """把锁定行改写为等值范围，避免 uv 把精确 pin 当作已撤回版本的豁免。

    缓存命中会跳过 ``uv pip compile``；安装阶段仍需由 uv 按当前索引重新核对
    版本可用性，因此统一把 ``==`` 改成等值的 ``>=,<=`` 再交给 ``pip install``。
    """
    lines: list[str] = []
    for line in resolved.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "-")):
            lines.append(line)
            continue
        try:
            requirement = Requirement(stripped)
        except InvalidRequirement:
            lines.append(line)
            continue
        requirement.specifier = without_yanked_pin_exemption(requirement.specifier)
        lines.append(str(requirement))
    install_file = resolved.with_name(f"{resolved.stem}.install.txt")
    install_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return install_file


def classify_uv_failure(
    code: int, detail: str
) -> Literal["unavailable", "missing", "conflict", "tool_error"]:
    """网络诊断优先于同次的无解提示。参数等工具错误不能靠换源修复。"""
    diagnostic = " ".join(detail.lower().split())
    if any(
        hint in diagnostic
        for hint in (
            "failed to fetch",
            "failed to download",
            "failed to connect",
            "timed out",
            "http status",
            "forbidden",
            "unauthorized",
            "invalid metadata",
            "failed to read metadata",
            "certificate verify failed",
            "dns error",
            "connection refused",
            "connection reset",
            "network is unreachable",
            "error sending request",
        )
    ) or re.search(r"an index \(.+?\) returned (?:an? )?[45]\d\d\b", diagnostic):
        return "unavailable"
    if code != 1:
        return "tool_error"
    if "no solution found" not in diagnostic:
        return "unavailable"
    if (
        any(
            hint in diagnostic
            for hint in (
                "not found",
                "no version",
                "missing version",
                "no matching distribution",
                "only the following versions",
                "only versions",
                "all versions of ",
                "no wheels",
            )
        )
        or re.search(r"\bonly [^ {}]+(\{[^{}]*\}[^ ]*)? is available\b", diagnostic)
        or ("all of:" in diagnostic and "depend on one of:" in diagnostic)
    ):
        return "missing"
    return "conflict"


def _uv_failure(
    code: int, detail: str
) -> Literal["unavailable", "missing", "conflict"]:
    failure = classify_uv_failure(code, detail)
    if failure == "tool_error":
        raise PluginPrecheckError("依赖解析工具执行失败，请检查环境或参数")
    return failure


class _LockedConflict(PluginPrecheckError):
    """锁定版本已不可安装；若来自缓存，仍可用原始要求重新求解。"""


async def _install_resolved(
    resolved: Path,
    destination: Path,
    *,
    mirror: str,
    only_binary: bool,
) -> tuple[bool, bool]:
    """用指定镜像把已求出的锁定依赖安装到目标目录，返回 (成功, 是否超时)。"""
    requirements = _write_install_requirements(resolved)
    shutil.rmtree(destination, ignore_errors=True)
    destination.mkdir(parents=True, exist_ok=True)
    try:
        result = await ProcessRunner.run_process(
            ensure(),
            "pip",
            "install",
            "--python",
            sys.executable,
            "--target",
            str(destination),
            "--no-deps",
            *(("--only-binary", ":all:") if only_binary else ()),
            "--requirements",
            str(requirements),
            "--index-url",
            mirror,
            "--prerelease",
            "allow",
            timeout=600,
            env=_dependency_proxy_environment(),
            kill_tree_on_cancel=True,
        )
    except TimeoutError:
        logger.warning("插件依赖安装超时（{}），换下一个镜像", mirror)
        shutil.rmtree(destination, ignore_errors=True)
        return False, True
    if result.returncode != 0:
        detail = str(result.stderr or result.stdout or "")
        logger.warning("插件依赖安装失败（{}）：{}", mirror, detail[-2000:])
        if _uv_failure(result.returncode, detail) == "conflict":
            raise _LockedConflict("锁定的插件依赖无法同时满足，请重新检查版本")
        return False, False
    installed = {
        name: dist.version
        for dist in importlib_metadata.distributions(path=[str(destination)])
        if (name := _distribution_name(dist)) is not None
    }
    for line in resolved.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        requirement = Requirement(line)
        if requirement.marker and not requirement.marker.evaluate():
            continue
        actual = installed.get(canonicalize_name(requirement.name))
        if actual is None or not requirement.specifier.contains(
            actual, prereleases=True
        ):
            raise PluginError(f"插件安装结果与求解版本不一致：{requirement}")
    await mark_ok(mirror)
    return True, False


def _requirement_name(item: str) -> str | None:
    """取目标、约束或依赖声明的发行包名；本地工程读 pyproject，解析不了时忽略。"""
    project = Path(item) / "pyproject.toml"
    try:
        if project.is_file():
            return canonicalize_name(
                tomllib.loads(project.read_text(encoding="utf-8"))["project"]["name"]
            )
        return canonicalize_name(Requirement(item).name)
    except (OSError, ValueError, KeyError, tomllib.TOMLDecodeError):
        return None


def _conflict_names(output: str, candidates: Iterable[str]) -> tuple[str, ...]:
    """从 uv 无解诊断里挑出已知包名，不解析句式：uv 改了措辞最坏只是取不到名字。"""
    known = set(candidates)
    found: list[str] = []
    for word in _WORD.findall(output):
        name = canonicalize_name(word.rstrip("._-"))
        if name in known and name not in found:
            found.append(name)
            if len(found) >= _MAX_CONFLICTS:
                break
    return tuple(found)


def conflict_summary(result: CoreCompat) -> str:
    """把涉及的包拼成一句给用户看的话，主程序钉住的包加注；没取到名字时为空串。"""
    host = set(result.host_conflicts)
    return "、".join(
        f"{name}（主程序依赖）" if name in host else name for name in result.conflicts
    )


def incomplete_message(result: CoreCompat) -> str:
    """部分镜像判定无解、其余镜像没给出结论时的提示；镜像可能只是还没同步，不算确定无解。"""
    summary = conflict_summary(result)
    return (
        "兼容性检查未完成：部分镜像判定依赖无法同时满足"
        + (f"（涉及 {summary}）" if summary else "")
        + "，其余镜像没有给出结论，请稍后重试"
    )


def _resolved_names(path: Path) -> tuple[str, ...]:
    """读 ``uv pip compile`` 输出里的发行包名；读不懂的行跳过，没有输出文件时为空。"""
    names: list[str] = []
    if not path.is_file():
        return ()
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith(("#", "-")):
            continue
        try:
            name = canonicalize_name(Requirement(line.rstrip("\\").strip()).name)
        except ValueError:
            continue
        if name not in names:
            names.append(name)
    return tuple(names)


def _distribution_name(dist: importlib_metadata.Distribution) -> str | None:
    """规范化的发行名；缺/损坏 METADATA 或版本非法的 dist-info 记一条警告后跳过。"""
    try:
        name = dist.name
        version = dist.version
        if name is None or version is None:
            raise ValueError("缺少 Name 或 Version")
        canon = canonicalize_name(name)
        Requirement(canon)
        Version(version)
    except (
        OSError,
        UnicodeError,
        ValueError,
        InvalidVersion,
        InvalidRequirement,
    ) as error:
        logger.warning(
            "跳过元数据损坏或版本非法的发行包 {}：{}",
            getattr(dist, "_path", "<unknown>"),
            error,
        )
        return None
    return canon


def host_dependencies() -> list[str]:
    """从宿主项目元数据读取运行依赖，作为当前 core 兼容性预检的依赖基线。"""
    from app.core import Config

    with (Config.source_path / "pyproject.toml").open("rb") as file:
        return tomllib.load(file)["project"]["dependencies"]


def host_constraints() -> list[str]:
    """沿主程序运行依赖收集实际安装版本，插件不得覆盖这部分环境。"""
    installed = {
        name: dist
        for dist in importlib_metadata.distributions(path=site.getsitepackages())
        if (name := _distribution_name(dist)) is not None
    }
    pending = [Requirement(dep) for dep in host_dependencies()]
    visited: set[tuple[str, str]] = set()
    versions: dict[str, str] = {}
    while pending:
        requirement = pending.pop()
        if requirement.marker and not requirement.marker.evaluate():
            continue
        name = canonicalize_name(requirement.name)
        if name not in installed:
            raise PluginError(f"主程序运行依赖缺失：{name}")
        dist = installed[name]
        if not requirement.specifier.contains(dist.version, prereleases=True):
            raise PluginError(f"主程序运行依赖不满足声明：{requirement}")
        versions[name] = dist.version
        for extra in {"", *requirement.extras}:
            if (name, extra) in visited:
                continue
            visited.add((name, extra))
            for raw in dist.requires or []:
                child = Requirement(raw)
                if child.marker and not child.marker.evaluate({"extra": extra}):
                    continue
                child.marker = None
                pending.append(child)
    return [f"{name}=={version}" for name, version in sorted(versions.items())]


async def locked_dependencies(
    *, project: str, lockfile: str, python_version: str
) -> list[str]:
    """导出目标主程序的锁定运行依赖，并按目标 Python 和当前平台筛选条件。"""
    declaration = tomllib.loads(project)["project"]
    lock = tomllib.loads(lockfile)
    if not SpecifierSet(lock["requires-python"]).contains(python_version):
        raise ValueError("目标 Python 版本不满足锁文件声明")
    root_package = next(
        (
            item
            for item in lock["package"]
            if canonicalize_name(item["name"]) == canonicalize_name(declaration["name"])
        ),
        None,
    )
    if root_package is None or root_package["version"] != declaration["version"]:
        raise ValueError("目标锁文件与主程序版本不一致")
    declared = [Requirement(raw) for raw in declaration["dependencies"]]
    locked = []
    for item in root_package["metadata"]["requires-dist"]:
        extras = f"[{','.join(item['extras'])}]" if item.get("extras") else ""
        requirement = f"{item['name']}{extras}{item.get('specifier', '')}"
        if item.get("marker"):
            requirement += f"; {item['marker']}"
        locked.append(Requirement(requirement))
    for requirements in (declared, locked):
        for requirement in requirements:
            requirement.name = canonicalize_name(requirement.name)
    if {str(item) for item in declared} != {str(item) for item in locked}:
        raise ValueError("目标锁文件与主程序依赖声明不一致")
    with tempfile.TemporaryDirectory(prefix="auto-mas-host-lock-") as temporary:
        root = Path(temporary)
        (root / "pyproject.toml").write_text(project, encoding="utf-8")
        (root / "uv.lock").write_text(lockfile, encoding="utf-8")
        result = await ProcessRunner.run_process(
            ensure(),
            "export",
            "--project",
            str(root),
            "--frozen",
            "--no-default-groups",
            "--no-emit-workspace",
            "--no-hashes",
            "--no-header",
            "--no-annotate",
            "--offline",
            timeout=60,
            kill_tree_on_cancel=True,
        )
        if result.returncode != 0:
            logger.warning("目标锁定依赖导出失败：{}", str(result.stderr)[-2000:])
            raise PluginError(
                "无法读取目标主程序锁定依赖", payload={"detail": result.stderr}
            )
        environment = cast(dict[str, str], default_environment())
        environment.update(
            python_full_version=python_version,
            python_version=".".join(python_version.split(".")[:2]),
            implementation_version=python_version,
        )
        dependencies = []
        for line in str(result.stdout).splitlines():
            if not line.strip() or line.startswith("#"):
                continue
            requirement = Requirement(line)
            if requirement.marker and not requirement.marker.evaluate(environment):
                continue
            requirement.marker = None
            dependencies.append(str(requirement))
        return dependencies


def plugin_targets(
    plugins: Iterable,
    *,
    replacing: str | None = None,
    upgrade: bool = False,
    installed_path: Path | None = None,
    retry_specs: Mapping[str, str] | None = None,
) -> list[str]:
    """禁用插件仍保留安装，和启用插件同样参与共享依赖解析。"""
    from .environment import scan_distributions

    valid_installed: dict[str, importlib_metadata.Distribution] | None = None
    unreadable_installed: dict[str, str] = {}
    if installed_path is not None:
        valid_installed, unreadable_installed = scan_distributions(installed_path)

    targets = []
    for record in plugins:
        if record.info.plugin_name == CORE_PLUGIN_NAME:
            continue
        package = record.info.package_name
        if (
            package
            and replacing
            and canonicalize_name(package) == canonicalize_name(replacing)
        ):
            continue
        if record.info.source == "local":
            from app.plugin.runtime.dev_selection import (
                check_local_source_compliance,
                dev_compliance_enabled,
            )

            # 源码移除后只保留展示记录，不能将未发布的本地工程转成远端发行包。
            if record._project_dir is None:
                if record.info.code_drift == PluginCodeDrift.PACKAGE_REMOVED:
                    continue
                if dev_compliance_enabled():
                    logger.warning(
                        "本地开发插件 {} 缺少源码路径，已从本轮依赖求解中隔离",
                        record.info.plugin_name,
                    )
                    continue
                raise PluginError(f"插件缺少本地源码：{record.info.plugin_name}")
            path = record._project_dir
            if not (path / "pyproject.toml").is_file():
                path = path.parent
            if not (path / "pyproject.toml").is_file():
                if dev_compliance_enabled():
                    logger.warning(
                        "本地开发插件 {} 缺少 pyproject.toml，已从本轮依赖求解中隔离",
                        record.info.plugin_name,
                    )
                    continue
                raise PluginError(f"插件缺少发行元数据：{record.info.plugin_name}")
            if dev_compliance_enabled():
                violations = check_local_source_compliance(path)
                if violations:
                    logger.warning(
                        "本地开发插件 {} 未通过求解前静态合规检查，已暂停并隔离本候选（不影响其他插件）：{}",
                        record.info.plugin_name,
                        "；".join(str(v) for v in violations[:3]),
                    )
                    continue
            project = tomllib.loads(
                (path / "pyproject.toml").read_text(encoding="utf-8")
            )["project"]
            requirements = project.get("dependencies", [])
            if not any(
                canonicalize_name(Requirement(dep).name)
                == canonicalize_name(CORE_DISTRIBUTION_NAME)
                for dep in requirements
            ):
                raise PluginError(f"插件未声明 SDK 依赖：{record.info.plugin_name}")
            targets.append(str(path.resolve()))
        elif package:
            canon_pkg = canonicalize_name(package)
            if retry_specs and (spec := retry_specs.get(canon_pkg)):
                targets.append(spec)
                continue
            if canon_pkg in unreadable_installed:
                logger.warning(
                    "跳过元数据损坏或版本非法的已装插件，不纳入本轮依赖约束：{}（{}）",
                    package,
                    unreadable_installed[canon_pkg],
                )
                continue
            # 导入失败不代表已经卸载，以已通过 PEP 440 校验的发行元数据确认保留版本。
            try:
                if valid_installed is not None:
                    dist = valid_installed.get(canon_pkg)
                    if dist is None:
                        dist = next(
                            (
                                d
                                for d in importlib_metadata.distributions(
                                    path=site.getsitepackages()
                                )
                                if _distribution_name(d) == canon_pkg
                            ),
                            None,
                        )
                    if dist is None:
                        raise importlib_metadata.PackageNotFoundError(package)
                    version = str(Version(dist.version))
                else:
                    raw_version = importlib_metadata.version(package)
                    version = str(Version(raw_version))
            except (
                importlib_metadata.PackageNotFoundError,
                InvalidVersion,
                OSError,
                UnicodeError,
                ValueError,
            ) as error:
                if isinstance(error, importlib_metadata.PackageNotFoundError):
                    if record.info.code_drift == PluginCodeDrift.PACKAGE_REMOVED:
                        continue
                    raise PluginError(
                        f"插件缺少已安装的发行元数据：{package}"
                    ) from error
                logger.warning(
                    "跳过版本非法或元数据不可读的已装插件，不纳入本轮依赖约束：{}（{}）",
                    package,
                    error,
                )
                continue
            targets.append(
                f"{package}>={version}" if upgrade else f"{package}=={version}"
            )
        elif record.info.code_drift != PluginCodeDrift.PACKAGE_REMOVED:
            raise PluginError(f"插件无法确定保留的发行版本：{record.info.plugin_name}")
    # 本地源码库以目录参与求解：依赖它的插件由它满足，它自己的包不装进共享环境。
    from app.plugin.runtime.discover import local_libraries

    for library in local_libraries():
        if str(library) not in targets:
            targets.append(str(library))
    return targets


def write_core_metadata(
    directory: Path, version: str, dependencies: Sequence[str]
) -> Path:
    """生成仅携带目标 core 版本和依赖声明的临时 wheel，供解析器联合求解而不安装实际程序。"""
    safe = CORE_DISTRIBUTION_NAME.replace("-", "_")
    info = f"{safe}-{version}.dist-info"
    path = directory / f"{safe}-{version}-py3-none-any.whl"
    with ZipFile(path, "w", ZIP_DEFLATED) as wheel:
        wheel.writestr(
            f"{info}/METADATA",
            "\n".join(
                [
                    "Metadata-Version: 2.1",
                    f"Name: {CORE_DISTRIBUTION_NAME}",
                    f"Version: {version}",
                    "Summary: Bundled AUTO-MAS SDK dependency contract",
                    *(f"Requires-Dist: {Requirement(dep)}" for dep in dependencies),
                    "",
                    "",
                ]
            ),
        )
        wheel.writestr(
            f"{info}/WHEEL",
            "Wheel-Version: 1.0\nGenerator: auto-mas\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        wheel.writestr(f"{info}/RECORD", "")
    return path


def write_raw_metadata_wheel(
    directory: Path, name: str, version: str, raw_meta: str
) -> Path:
    """将已验证的包元数据写成纯元数据 wheel，供 uv 按目标版本参与求解。"""
    safe = re.sub(r"[-_.]+", "_", canonicalize_name(name))
    ver = str(Version(version))
    info = f"{safe}-{ver}.dist-info"
    path = directory / f"{safe}-{ver}-py3-none-any.whl"
    with ZipFile(path, "w", ZIP_DEFLATED) as wheel:
        wheel.writestr(f"{info}/METADATA", raw_meta)
        wheel.writestr(
            f"{info}/WHEEL",
            "Wheel-Version: 1.0\nGenerator: auto-mas\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        wheel.writestr(f"{info}/RECORD", "")
    return path


def _write_distribution_metadata(
    directory: Path, name: str, distribution: importlib_metadata.Distribution
) -> Path:
    """将已验证兼容的本地发行包元数据写成纯元数据 wheel，供 uv 按既有版本求解。"""
    raw_meta = distribution.read_text("METADATA")
    if not raw_meta:
        raw_meta = str(distribution.metadata)
    return write_raw_metadata_wheel(directory, name, distribution.version, raw_meta)


def locked_host_metadata(
    lockfile: str, *, dependencies: Sequence[str]
) -> dict[str, tuple[str, str]]:
    """从目标发行版已校验的 uv.lock 提取锁定宿主依赖元数据，与当前 Runtime 解耦。"""
    lock = tomllib.loads(lockfile)
    pinned: dict[str, Version] = {}
    for raw in dependencies:
        try:
            req = Requirement(raw)
        except InvalidRequirement:
            continue
        for spec in req.specifier:
            if spec.operator == "==":
                try:
                    pinned[canonicalize_name(req.name)] = Version(spec.version)
                except InvalidVersion:
                    continue
                break
    metadata_map: dict[str, tuple[str, str]] = {}
    for pkg in lock.get("package", []):
        raw_name = pkg.get("name")
        raw_ver = pkg.get("version")
        if not isinstance(raw_name, str) or not isinstance(raw_ver, str):
            continue
        canon = canonicalize_name(raw_name)
        target_ver = pinned.get(canon)
        if target_ver is None:
            continue
        try:
            if Version(raw_ver) != target_ver:
                continue
        except InvalidVersion:
            continue
        lines = [
            "Metadata-Version: 2.1",
            f"Name: {raw_name}",
            f"Version: {raw_ver}",
        ]
        for dep in pkg.get("dependencies", ()):
            dep_name = dep.get("name")
            if not isinstance(dep_name, str):
                continue
            extras = dep.get("extra")
            extra_part = f"[{','.join(extras)}]" if extras else ""
            spec_part = dep.get("specifier", "")
            marker_part = f"; {dep['marker']}" if dep.get("marker") else ""
            lines.append(
                f"Requires-Dist: {dep_name}{extra_part}{spec_part}{marker_part}"
            )
        for opt_name, opt_deps in (pkg.get("optional-dependencies") or {}).items():
            lines.append(f"Provides-Extra: {opt_name}")
            for dep in opt_deps:
                dep_name = dep.get("name")
                if not isinstance(dep_name, str):
                    continue
                spec_part = dep.get("specifier", "")
                base_marker = dep.get("marker")
                extra_marker = f'extra == "{opt_name}"'
                marker_part = (
                    f"; ({base_marker}) and {extra_marker}"
                    if base_marker
                    else f"; {extra_marker}"
                )
                lines.append(f"Requires-Dist: {dep_name}{spec_part}{marker_part}")
        metadata_map[canon] = (raw_ver, "\n".join(lines) + "\n\n")
    return metadata_map


async def resolve_environment(
    *,
    targets: Sequence[str],
    core_version: str,
    dependencies: Sequence[str],
    destination: Path | None = None,
    constraints: Sequence[str] = (),
    preserved_dists: Mapping[str, importlib_metadata.Distribution] | None = None,
    host_metadata: Mapping[str, tuple[str, str]] | None = None,
    python_version: str | None = None,
    partial: bool = False,
    retry_note: str | None = None,
) -> CoreCompat:
    """联合求解后仅安装插件侧发行包，固定并排除主程序已有依赖与自带 SDK。

    部分镜像无解、其余镜像未完成时默认抛 ``PluginPrecheckError``；``partial=True`` 时
    改为返回 ``incomplete=True`` 的无解结果，由调用方决定是否换一组目标再试。

    ``retry_note``：调用方预期可能无解、无解后会换一组目标再求解时给出（写进日志）；
    这时镜像判定无解只记 INFO，别的失败照旧 WARNING。
    """
    version = to_pep440(core_version)
    only_binary = not is_development_environment()
    with tempfile.TemporaryDirectory(prefix="auto-mas-resolve-") as temporary:
        root = Path(temporary)
        links = root / "links"
        links.mkdir()
        sdk = write_core_metadata(links, version, dependencies)
        requirements = root / "requirements.in"
        checked_targets = []
        for target in targets:
            if Path(target).is_dir():
                checked_targets.append(target)
                continue
            requirement = Requirement(target)
            requirement.specifier = without_yanked_pin_exemption(requirement.specifier)
            checked_targets.append(str(requirement))
        requirements.write_text(
            "\n".join(
                [
                    f"{CORE_DISTRIBUTION_NAME} @ {sdk.as_uri()}",
                    *constraints,
                    *checked_targets,
                ]
            ),
            encoding="utf-8",
        )
        cache_key = _resolution_cache_key(
            version=version,
            targets=checked_targets,
            dependencies=dependencies,
            constraints=constraints,
            python_version=python_version,
            preserved_dists=preserved_dists,
            host_metadata=host_metadata,
            only_binary=only_binary,
        )
        mirrors = list(candidates())
        cached_requirements = _read_resolution_cache(cache_key)
        if cached_requirements is not None:
            cached = root / "cached-requirements.txt"
            cached.write_text(cached_requirements, encoding="utf-8")
            cached_names = _resolved_names(cached)
            if destination is None:
                logger.info("插件依赖解析命中缓存")
                return CoreCompat(ok=True, resolved=cached_names)
            destination.mkdir(parents=True, exist_ok=True)
            if not cached_names:
                logger.info("插件依赖解析命中缓存")
                return CoreCompat(ok=True, resolved=())
            for mirror in mirrors:
                try:
                    installed, _ = await _install_resolved(
                        cached, destination, mirror=mirror, only_binary=only_binary
                    )
                except _LockedConflict:
                    # 当前源已确认缓存锁失效（如撤包），只在该源重新求解，避免旧镜像复活撤包。
                    mirrors = [mirror]
                    break
                if installed:
                    logger.info("插件依赖解析命中缓存")
                    return CoreCompat(ok=True, resolved=cached_names)
            logger.warning("缓存的依赖解析结果安装失败，重新解析依赖")
            shutil.rmtree(destination, ignore_errors=True)
            _drop_resolution_cache(cache_key)
        excluded = [
            CORE_DISTRIBUTION_NAME,
            *(Requirement(dep).name for dep in constraints),
        ]
        # 优先使用目标发行物（uv.lock）的受信宿主依赖元数据，否则在当前 Runtime 版本一致时
        # 复用 Runtime 已安装并验证过的宿主依赖，避免 PyAutoGUI 等仅发 sdist 的宿主依赖卡死求解，
        written_links: set[str] = {canonicalize_name(CORE_DISTRIBUTION_NAME)}
        if host_metadata:
            for pkg_name, (pkg_ver, raw_meta) in sorted(host_metadata.items()):
                canon = canonicalize_name(pkg_name)
                if canon in written_links:
                    continue
                try:
                    write_raw_metadata_wheel(links, canon, pkg_ver, raw_meta)
                    written_links.add(canon)
                except (OSError, InvalidVersion):
                    continue
        elif constraints and (
            python_version is None or python_version == platform.python_version()
        ):
            runtime_dists: dict[str, importlib_metadata.Distribution] = {}
            for dist in importlib_metadata.distributions(path=site.getsitepackages()):
                name = _distribution_name(dist)
                if name is not None:
                    runtime_dists[name] = dist
            for raw_pin in constraints:
                try:
                    req = Requirement(raw_pin)
                except InvalidRequirement:
                    continue
                canon = canonicalize_name(req.name)
                if canon in written_links:
                    continue
                dist = runtime_dists.get(canon)
                if dist is None:
                    continue
                try:
                    if req.specifier and not req.specifier.contains(
                        dist.version, prereleases=True
                    ):
                        continue
                    _write_distribution_metadata(links, canon, dist)
                    written_links.add(canon)
                except (OSError, UnicodeError, InvalidVersion):
                    continue
        preserved_constraint_file: Path | None = None
        if preserved_dists:
            preserved_lines: list[str] = []
            for pkg_name, dist in sorted(preserved_dists.items()):
                canon = canonicalize_name(pkg_name)
                if canon not in written_links:
                    _write_distribution_metadata(links, canon, dist)
                    written_links.add(canon)
                preserved_lines.append(f"{canon}=={Version(dist.version)}")
                excluded.append(canon)
            preserved_constraint_file = root / "preserved-constraints.txt"
            preserved_constraint_file.write_text(
                "\n".join(preserved_lines) + "\n", encoding="utf-8"
            )
        for target in targets:
            project = Path(target) / "pyproject.toml"
            if project.is_file():
                excluded.append(
                    tomllib.loads(project.read_text(encoding="utf-8"))["project"][
                        "name"
                    ]
                )
        incomplete = False
        unsolvable = ""
        # 超时没给出结论的镜像，全部镜像都没结论时写进提示。
        timed_out: list[str] = []

        def record_timeout(mirror: str) -> None:
            if mirror not in timed_out:
                timed_out.append(mirror)

        # 插件安装在当前宿主，交给 uv 读取实际平台及系统版本。
        for index, mirror in enumerate(mirrors):
            # 每次求解都使用新的输出文件，避免 uv 把旧锁定结果当作版本偏好。
            resolved = root / f"requirements-{index + 1}.txt"
            args = [
                ensure(),
                "pip",
                "compile",
                str(requirements),
                "--refresh",
                "--python",
                sys.executable,
                "--python-version",
                python_version or platform.python_version(),
                "--output-file",
                str(resolved),
                "--no-header",
                "--no-annotate",
                *(("--only-binary", ":all:") if only_binary else ()),
                "--find-links",
                str(links),
                "--index-url",
                mirror,
                "--prerelease",
                "allow",
            ]
            if preserved_constraint_file is not None:
                args.extend(["--constraint", str(preserved_constraint_file)])
            for package in excluded:
                args.extend(["--no-emit-package", package])
            try:
                result = await ProcessRunner.run_process(
                    *args,
                    timeout=600,
                    env=_dependency_proxy_environment(),
                    kill_tree_on_cancel=True,
                )
            except TimeoutError:
                # 单个镜像卡住只算它没给出结论，换下一个镜像。
                logger.warning("插件依赖解析超时（{}），换下一个镜像", mirror)
                incomplete = True
                record_timeout(mirror)
                continue
            if result.returncode != 0:
                # 镜像未收录目标版本时继续尝试，不能提前判定永久冲突。
                detail = str(result.stderr or result.stdout or "")
                no_solution = result.returncode == 1 and "No solution found" in detail
                if no_solution and retry_note:
                    logger.info(
                        "插件依赖解析无解（{}），{}：{}",
                        mirror,
                        retry_note,
                        detail[-2000:],
                    )
                else:
                    logger.warning("插件依赖解析失败（{}）：{}", mirror, detail[-2000:])
                failure = _uv_failure(result.returncode, detail)
                if failure == "unavailable":
                    incomplete = True
                    continue
                if failure == "missing":
                    # 所有源均缺版本时保留首个提示，查询未完成时不据此移除插件。
                    unsolvable = unsolvable or detail
                    continue
                unsolvable = detail
                incomplete = False
                await mark_ok(mirror)
                break
            resolved_names = _resolved_names(resolved)
            resolved_text = (
                resolved.read_text(encoding="utf-8") if resolved.is_file() else ""
            )
            if destination is None:
                await mark_ok(mirror)
                _store_resolution_cache(cache_key, resolved_text)
                return CoreCompat(ok=True, resolved=resolved_names)

            destination.mkdir(parents=True, exist_ok=True)
            if not resolved_names:
                await mark_ok(mirror)
                _store_resolution_cache(cache_key, resolved_text)
                return CoreCompat(ok=True, resolved=())

            installed_ok, install_timed_out = await _install_resolved(
                resolved,
                destination,
                mirror=mirror,
                only_binary=only_binary,
            )
            if install_timed_out:
                record_timeout(mirror)
            if installed_ok:
                _store_resolution_cache(cache_key, resolved_text)
                return CoreCompat(ok=True, resolved=resolved_names)
            # 同一锁定方案可换下一个源快速重试一次下载；仍失败就继续用其余源重新求解。
            if index + 1 < len(mirrors):
                retry_mirror = mirrors[index + 1]
                logger.info(
                    "插件依赖安装失败，尝试用 {} 重试同一锁定方案", retry_mirror
                )
                retry_ok, retry_timed_out = await _install_resolved(
                    resolved,
                    destination,
                    mirror=retry_mirror,
                    only_binary=only_binary,
                )
                if retry_timed_out:
                    record_timeout(retry_mirror)
                if retry_ok:
                    _store_resolution_cache(cache_key, resolved_text)
                    return CoreCompat(ok=True, resolved=resolved_names)
            incomplete = True
        if incomplete and not unsolvable:
            if timed_out:
                raise PluginPrecheckError(
                    "兼容性检查未完成：镜像 "
                    + "、".join(timed_out)
                    + " 响应超时，其余镜像也没有给出结论，请检查网络或稍后重试"
                )
            raise PluginPrecheckError("兼容性检查未完成，请检查网络或稍后重试")
        host = {
            name
            for item in (*constraints, *dependencies)
            if (name := _requirement_name(item)) is not None
        }
        plugins = {
            name for item in targets if (name := _requirement_name(item)) is not None
        }
        core = canonicalize_name(CORE_DISTRIBUTION_NAME)
        conflicts = _conflict_names(unsolvable, (plugins | host) - {core})
        result = CoreCompat(
            ok=False,
            required="shared-environment",
            detail="目标主程序与插件的依赖无法同时满足，请调整插件版本后重试",
            conflicts=conflicts,
            host_conflicts=tuple(name for name in conflicts if name in host - plugins),
            incomplete=incomplete,
        )
        if incomplete and not partial:
            # 只得到缺包提示且部分源未查清，不能判定为确定冲突。
            raise PluginPrecheckError(incomplete_message(result))
        return result


@dataclass(frozen=True)
class StartupConflictDiagnosis:
    """启动联合求解失败的归因结果。"""

    conflicts: frozenset[str] = frozenset()
    unreinstallable: frozenset[str] = frozenset()


def active_requirements(
    requires: Iterable[str],
    extra: str = "",
) -> list[Requirement]:
    """返回指定 extra 上下文下生效的 PEP 508 依赖列表（extra="" 为基础依赖）。"""
    env = {"extra": extra}
    active: list[Requirement] = []
    for raw in requires:
        try:
            req = Requirement(raw)
        except InvalidRequirement:
            continue
        if req.marker is not None and not req.marker.evaluate(env):
            continue
        active.append(req)
    return active


def dependency_closure(
    roots: Iterable[str],
    requires: Callable[[str], Sequence[str]],
) -> set[str]:
    """展开声明的依赖（含显式 extras），无需解析版本或导入依赖。"""
    dependencies: set[str] = set()
    pending = [(name, "") for name in roots]
    visited: set[tuple[str, str]] = set()
    while pending:
        current, extra = pending.pop()
        if (current, extra) in visited:
            continue
        visited.add((current, extra))
        for requirement in active_requirements(requires(current), extra):
            name = canonicalize_name(requirement.name)
            dependencies.add(name)
            pending.append((name, ""))
            pending.extend(
                (name, canonicalize_name(value)) for value in requirement.extras
            )
    return dependencies


@dataclass(frozen=True)
class InstalledPackageAudit:
    """已安装发行包的兼容性核对结果：区分兼容、不兼容与元数据/清单不可读。"""

    status: Literal["compatible", "incompatible", "unreadable"]
    closure: set[str] | None = None
    error: str | None = None


@dataclass(frozen=True)
class _LocalLibrarySpec:
    """已发现本地源码库的静态元数据快照（来自 pyproject.toml）。"""

    name: str
    root_dir: Path
    version: Version
    requires_python: str
    dependencies: tuple[str, ...]
    optional_dependencies: Mapping[str, tuple[str, ...]]


def _local_library_specs() -> dict[str, _LocalLibrarySpec | str]:
    """读取已发现本地源码库（plugins/ 下）的名称、版本与依赖声明。

    导入优先级与 ``_mount_local_libraries`` 一致（本地源码库优先于共享环境同名发行包）；
    若本地库 ``pyproject.toml`` 不可读或版本非法，保留错误原因供调用方按 ``unreadable`` 处理。
    """
    from app.plugin.runtime.discover import local_libraries

    specs: dict[str, _LocalLibrarySpec | str] = {}
    for library in local_libraries():
        pyproject = library / "pyproject.toml"
        try:
            project = tomllib.loads(pyproject.read_text(encoding="utf-8")).get(
                "project"
            )
            if not isinstance(project, Mapping):
                raise ValueError("缺少 [project] 表")
            raw_name = project.get("name")
            raw_version = project.get("version")
            if not isinstance(raw_name, str) or not isinstance(raw_version, str):
                raise ValueError("缺少有效的 name 或 version")
            canon = canonicalize_name(raw_name)
            parsed_ver = Version(raw_version)
            raw_req_py = project.get("requires-python")
            req_py = raw_req_py.strip() if isinstance(raw_req_py, str) else ""
            raw_deps = project.get("dependencies")
            if raw_deps is None:
                raw_deps = []
            if not isinstance(raw_deps, list) or not all(
                isinstance(item, str) for item in raw_deps
            ):
                raise ValueError("dependencies 格式无效")
            raw_opt = project.get("optional-dependencies")
            if raw_opt is None:
                raw_opt = {}
            if not isinstance(raw_opt, Mapping):
                raise ValueError("optional-dependencies 格式无效")
            opt_deps: dict[str, tuple[str, ...]] = {}
            for extra_name, items in raw_opt.items():
                if not isinstance(extra_name, str) or not isinstance(items, list):
                    raise ValueError("optional-dependencies 项格式无效")
                if not all(isinstance(item, str) for item in items):
                    raise ValueError("optional-dependencies 依赖项必须为字符串")
                opt_deps[canonicalize_name(extra_name)] = tuple(items)
        except (OSError, UnicodeError, ValueError, InvalidVersion) as error:
            specs[canonicalize_name(library.name)] = (
                f"本地源码库 {library} 元数据不可读或版本非法：{error}"
            )
            continue
        specs[canon] = _LocalLibrarySpec(
            name=canon,
            root_dir=library,
            version=parsed_ver,
            requires_python=req_py,
            dependencies=tuple(raw_deps),
            optional_dependencies=opt_deps,
        )
    return specs


def audit_installed_package(
    package: str,
    installed_target: Mapping[str, importlib_metadata.Distribution],
    *,
    core_version: str,
    constraints: Sequence[str],
) -> InstalledPackageAudit:
    """核对在线目录中已安装版本及其完整依赖闭包（含显式请求的 extras）是否仍兼容当前宿主。

    返回 ``InstalledPackageAudit``，明确区分：
    - ``compatible``：完整闭包可读且兼容，``closure`` 为在线闭包包名集合；
    - ``incompatible``：元数据可读，但存在版本、宿主约束或缺失依赖等不兼容；
    - ``unreadable``：发行包 ``RECORD`` / ``METADATA`` 或本地源码库元数据读取/解析失败。
    """
    root = canonicalize_name(package)
    if root not in installed_target:
        return InstalledPackageAudit(status="incompatible")

    host_pins: dict[str, SpecifierSet] = {}
    for raw in constraints:
        try:
            pin = Requirement(raw)
        except InvalidRequirement:
            continue
        if pin.marker is not None and not pin.marker.evaluate():
            continue
        host_pins[canonicalize_name(pin.name)] = pin.specifier

    try:
        core_pep = Version(to_pep440(core_version))
        py_ver = Version(platform.python_version())
    except InvalidVersion as error:
        return InstalledPackageAudit(
            status="unreadable", error=f"宿主版本无法解析：{error}"
        )
    core_canon = canonicalize_name(CORE_DISTRIBUTION_NAME)
    local_libs = _local_library_specs()

    pending: list[tuple[str, str]] = [(root, "")]
    visited: set[tuple[str, str]] = set()
    validated: set[str] = set()
    closure: set[str] = set()
    while pending:
        current, extra = pending.pop()
        if (current, extra) in visited:
            continue
        visited.add((current, extra))

        # 实际导入优先级：本地源码库（_mount_local_libraries 置于 sys.path 最前）
        # 优先于共享环境同名发行包，再回退到宿主 Runtime 发行包。
        local_entry = local_libs.get(current) if current != root else None
        raw_requires: Sequence[str]
        if local_entry is not None:
            if isinstance(local_entry, str):
                return InstalledPackageAudit(status="unreadable", error=local_entry)
            if current not in validated:
                validated.add(current)
                if local_entry.requires_python:
                    try:
                        if not SpecifierSet(local_entry.requires_python).contains(
                            py_ver, prereleases=True
                        ):
                            return InstalledPackageAudit(status="incompatible")
                    except InvalidSpecifier as error:
                        return InstalledPackageAudit(
                            status="unreadable",
                            error=f"{current} Requires-Python 无法解析：{error}",
                        )
                pinned_spec = host_pins.get(current)
                if pinned_spec and not pinned_spec.contains(
                    local_entry.version, prereleases=True
                ):
                    return InstalledPackageAudit(status="incompatible")
            raw_requires = (
                local_entry.optional_dependencies.get(extra, ())
                if extra
                else local_entry.dependencies
            )
        else:
            dist = installed_target.get(current)
            if dist is not None:
                from .environment import read_record_files

                raw_dist_path = getattr(dist, "_path", None)
                if raw_dist_path is None:
                    return InstalledPackageAudit(
                        status="unreadable",
                        error=f"{current} 缺少元数据目录，无法读取文件清单（RECORD）",
                    )
                try:
                    read_record_files(
                        dist,
                        Path(str(raw_dist_path)).parent,
                        package_name=current,
                        verify_exists=True,
                    )
                except PluginError as error:
                    return InstalledPackageAudit(
                        status="unreadable",
                        error=str(error),
                    )
                closure.add(current)
            else:
                try:
                    dist = importlib_metadata.distribution(current)
                except importlib_metadata.PackageNotFoundError:
                    return InstalledPackageAudit(status="incompatible")

            if current not in validated:
                validated.add(current)
                try:
                    dist_ver = Version(dist.version)
                    req_py = str(dist.metadata.get("Requires-Python") or "").strip()
                except (OSError, UnicodeError, InvalidVersion) as error:
                    return InstalledPackageAudit(
                        status="unreadable",
                        error=f"{current} 元数据不可读或版本非法：{error}",
                    )

                if req_py:
                    try:
                        if not SpecifierSet(req_py).contains(py_ver, prereleases=True):
                            return InstalledPackageAudit(status="incompatible")
                    except InvalidSpecifier as error:
                        return InstalledPackageAudit(
                            status="unreadable",
                            error=f"{current} Requires-Python 无法解析：{error}",
                        )

                pinned_spec = host_pins.get(current)
                if pinned_spec and not pinned_spec.contains(dist_ver, prereleases=True):
                    return InstalledPackageAudit(status="incompatible")

            try:
                raw_requires = dist.requires or ()
            except (OSError, UnicodeError) as error:
                return InstalledPackageAudit(
                    status="unreadable",
                    error=f"{current} 依赖声明不可读：{error}",
                )

        env = {"extra": extra}
        for raw in raw_requires:
            try:
                req = Requirement(raw)
            except InvalidRequirement as error:
                return InstalledPackageAudit(
                    status="unreadable",
                    error=f"{current} 依赖声明无法解析：{error}",
                )
            if req.marker is not None and not req.marker.evaluate(env):
                continue
            dep = canonicalize_name(req.name)
            if dep == core_canon:
                if req.specifier and not req.specifier.contains(
                    core_pep, prereleases=True
                ):
                    return InstalledPackageAudit(status="incompatible")
                continue

            dep_local = local_libs.get(dep)
            if dep_local is not None:
                if isinstance(dep_local, str):
                    return InstalledPackageAudit(status="unreadable", error=dep_local)
                dep_ver = dep_local.version
            else:
                dep_dist = installed_target.get(dep)
                if dep_dist is None:
                    try:
                        dep_dist = importlib_metadata.distribution(dep)
                    except importlib_metadata.PackageNotFoundError:
                        return InstalledPackageAudit(status="incompatible")
                try:
                    dep_ver = Version(dep_dist.version)
                except (OSError, UnicodeError, InvalidVersion) as error:
                    return InstalledPackageAudit(
                        status="unreadable",
                        error=f"依赖 {dep} 元数据不可读或版本非法：{error}",
                    )
            if req.specifier and not req.specifier.contains(dep_ver, prereleases=True):
                return InstalledPackageAudit(status="incompatible")
            dep_pin = host_pins.get(dep)
            if dep_pin and not dep_pin.contains(dep_ver, prereleases=True):
                return InstalledPackageAudit(status="incompatible")
            if dep_local is not None or dep in installed_target:
                pending.append((dep, ""))
            for req_extra in req.extras:
                pending.append((dep, canonicalize_name(req_extra)))
    return InstalledPackageAudit(status="compatible", closure=closure)


def installed_package_closure(
    package: str,
    installed_target: Mapping[str, importlib_metadata.Distribution],
    *,
    core_version: str,
    constraints: Sequence[str],
) -> set[str] | None:
    """核对在线目录中已安装版本及其完整依赖闭包（含显式请求的 extras）是否仍兼容当前宿主。

    验证通过时返回属于 ``installed_target`` 的完整闭包包名集合；任意环节缺失、
    文件清单不可读或版本不兼容时返回 ``None``。
    """
    return audit_installed_package(
        package,
        installed_target,
        core_version=core_version,
        constraints=constraints,
    ).closure


def installed_package_compatible(
    package: str,
    installed_target: Mapping[str, importlib_metadata.Distribution],
    *,
    core_version: str,
    constraints: Sequence[str],
) -> bool:
    """核对在线目录中已安装版本及其完整依赖闭包是否仍兼容当前宿主。"""
    return (
        audit_installed_package(
            package,
            installed_target,
            core_version=core_version,
            constraints=constraints,
        ).status
        == "compatible"
    )


async def startup_conflicts(
    result: CoreCompat,
    targets: Sequence[str],
    packages: set[str],
    *,
    installed_target: Mapping[str, importlib_metadata.Distribution],
    retrying: set[str],
    core_version: str,
    constraints: Sequence[str],
    preserved_dists: Mapping[str, importlib_metadata.Distribution] | None = None,
) -> StartupConflictDiagnosis:
    """归因启动联合求解失败：区分单包不兼容、已装健康包源缺失与多包互冲。"""
    if result.incomplete:
        return StartupConflictDiagnosis()

    specs = {
        name: item
        for item in targets
        if not Path(item).is_dir()
        and (name := _requirement_name(item)) is not None
        and name in packages
    }
    other_targets = [
        item
        for item in targets
        if Path(item).is_dir()
        or (name := _requirement_name(item)) is None
        or name not in specs
    ]
    hinted = [name for name in result.conflicts if name in specs]

    def _is_protected_installed(name: str) -> bool:
        return name not in retrying and installed_package_compatible(
            name,
            installed_target,
            core_version=core_version,
            constraints=constraints,
        )

    # 快路径：uv 明确只指向单个非宿主插件且未涉及其他插件。
    if len(hinted) == 1 and set(result.conflicts) <= {*hinted, *result.host_conflicts}:
        only = hinted[0]
        if _is_protected_installed(only):
            return StartupConflictDiagnosis(unreinstallable=frozenset({only}))
        return StartupConflictDiagnosis(conflicts=frozenset({only}))

    from app.plugin.runtime.discover import local_libraries

    libraries = [str(path) for path in local_libraries()]

    async def _probe(probe_targets: Sequence[str], note: str) -> CoreCompat | None:
        try:
            return await resolve_environment(
                targets=list(dict.fromkeys([*probe_targets, *libraries])),
                core_version=core_version,
                dependencies=host_dependencies(),
                constraints=constraints,
                preserved_dists=preserved_dists,
                destination=None,
                partial=True,
                retry_note=note,
            )
        except PluginPrecheckError:
            return None

    # 阶段 1：单包探测，同时收齐「真正不兼容」与「在线已兼容但仓库暂缺 wheel」。
    solo_conflicts: set[str] = set()
    unreinstallable: set[str] = set()
    for name in dict.fromkeys([*hinted, *specs]):
        probe = await _probe([specs[name]], "正在定位启动时无法单独满足依赖的插件")
        if probe is not None and not probe.ok and not probe.incomplete:
            if _is_protected_installed(name):
                unreinstallable.add(name)
            else:
                solo_conflicts.add(name)

    if solo_conflicts or unreinstallable:
        return StartupConflictDiagnosis(
            conflicts=frozenset(solo_conflicts),
            unreinstallable=frozenset(unreinstallable),
        )

    # 阶段 2：所有候选单独均可解但联合无解 → 定位互冲冲突组（不牵连无关插件）。
    if len(specs) < 2:
        return StartupConflictDiagnosis()

    pool = hinted if len(hinted) >= 2 else list(specs)
    conflict_members: set[str] = set()
    for name in pool:
        without = [specs[other] for other in specs if other != name]
        probe = await _probe(
            [*without, *other_targets], "正在定位启动时相互冲突的插件组"
        )
        if probe is not None and probe.ok:
            conflict_members.add(name)

    if not conflict_members and len(hinted) >= 2:
        conflict_members = set(hinted)

    if not conflict_members:
        return StartupConflictDiagnosis()

    # 优先保留已验证兼容的在线组合；无法安全选边时仅暂停冲突组，放行其余无关插件。
    already_ok = {name for name in conflict_members if _is_protected_installed(name)}
    challengers = conflict_members - already_ok
    if already_ok and challengers:
        return StartupConflictDiagnosis(conflicts=frozenset(challengers))
    return StartupConflictDiagnosis(conflicts=frozenset(conflict_members))


async def check_core(
    *,
    package=None,
    version=None,
    path=None,
    core_version: str,
    dependencies: Sequence[str] | None = None,
) -> CoreCompat:
    """将指定包版本或本地源码与目标 core 依赖一起解析，返回安装或升级的兼容性结论。"""
    target = str(path.resolve()) if path is not None else f"{package}=={version}"
    return await resolve_environment(
        targets=[target],
        core_version=core_version,
        dependencies=dependencies if dependencies is not None else host_dependencies(),
        constraints=host_constraints(),
    )


async def precheck_core_bump(
    new_version: str,
    *,
    plugins: Iterable,
    dependencies: Sequence[str],
    python_version: str,
    lockfile: str | None = None,
) -> list[VersionConflict]:
    """联合解析目标 core 与插件，只将确定无解转换为冲突列表，检查故障交由调用方报告。"""
    targets = plugin_targets(plugins, upgrade=True)
    if not targets and lockfile is None:
        return []
    host_meta = (
        locked_host_metadata(lockfile, dependencies=dependencies)
        if lockfile is not None
        else None
    )
    result = await resolve_environment(
        targets=targets,
        core_version=new_version,
        dependencies=dependencies,
        constraints=dependencies,
        host_metadata=host_meta,
        python_version=python_version,
    )
    if result.ok:
        return []
    # 未提供目标 lockfile 且仅因宿主锁定依赖在目标 Python 下缺少 wheel 失败时，
    # 属于目标宿主元数据缺失而非插件冲突，交由调用方按预检未完成处理。
    if (
        host_meta is None
        and result.host_conflicts
        and set(result.conflicts) <= set(result.host_conflicts)
    ):
        raise PluginPrecheckError(
            f"目标宿主依赖元数据缺失，无法确认兼容：{'、'.join(result.host_conflicts)}",
            payload={"hostConflicts": list(result.host_conflicts)},
        )
    summary = conflict_summary(result)
    message = f"{result.detail}（涉及 {summary}）" if summary else result.detail
    return [
        VersionConflict(
            "", CORE_DISTRIBUTION_NAME, result.required, new_version, message
        )
    ]
