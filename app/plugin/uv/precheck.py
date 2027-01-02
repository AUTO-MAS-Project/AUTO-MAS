"""宿主、全部保留插件和拟新增插件的联合依赖解析。"""

from __future__ import annotations

import hashlib
import importlib.metadata as importlib_metadata
import json
import os
import platform
import re
import site
import sys
import tempfile
import time
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast
from zipfile import ZIP_DEFLATED, ZipFile

from packaging.markers import default_environment
from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from app.plugin.package_indexes import DEFAULT_MIRRORS, index_candidates
from app.plugin.requirements import (
    without_yanked_pin_exemption,
)
from app.plugin.requirements import (
    write_core_metadata_wheel as write_core_metadata,
)
from app.plugin.runtime.solver_input import extract_host_deps_from_lock
from app.plugin.uv_commands import (
    build_uv_compile_args,
)
from app.plugin.uv_commands import (
    classify_uv_failure as classify_uv_failure,
)
from app.utils import ProcessRunner, get_logger
from app.utils.common.environment import is_development_environment
from app.utils.common.proxy_env import proxy_environment

from ..errors import PluginError, PluginPrecheckError, VersionConflict
from ..types import (
    CORE_DISTRIBUTION_NAME,
    CORE_PLUGIN_NAME,
    PluginCodeDrift,
)
from .ops import ensure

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


_MAX_CONFLICTS = 8
_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_RESOLUTION_CACHE_VERSION = 1
_RESOLUTION_CACHE_TTL = 24 * 60 * 60
_RESOLUTION_CACHE_MAX_ENTRIES = 64
_RESOLUTION_CACHE_FILE = "plugin-dependencies-cache.json"

# 与 Runtime 的 candidate solve 保持相同预算，单源允许多次索引请求。
_COMPILE_SOURCE_TIMEOUT = 90


def _dependency_proxy_environment() -> dict[str, str]:
    """uv 的联网操作使用当前配置，而非后端启动时的代理快照。"""
    from app.core import Config

    environment = proxy_environment(Config.proxy) or os.environ.copy()
    bypass = [
        host.strip()
        for key in ("NO_PROXY", "no_proxy")
        for host in environment.get(key, "").split(",")
        if host.strip()
    ]
    environment["NO_PROXY"] = environment["no_proxy"] = ",".join(
        dict.fromkeys([*bypass, "127.0.0.1", "localhost", "::1"])
    )
    # 不能让用户环境的额外索引或配置文件绕过本轮单源约束。
    for key in (
        "UV_INDEX",
        "UV_INDEX_URL",
        "UV_NO_INDEX",
        "UV_DEFAULT_INDEX",
        "UV_EXTRA_INDEX_URL",
        "UV_FIND_LINKS",
        "UV_CONFIG_FILE",
    ):
        environment.pop(key, None)
    environment["UV_HTTP_TIMEOUT"] = "30"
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

    return Config.cache_path / _RESOLUTION_CACHE_FILE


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


def _resolution_cache_key(
    *,
    version: str,
    targets: Sequence[str],
    dependencies: Sequence[str],
    constraints: Sequence[str],
    python_version: str | None,
    host_metadata: Mapping[str, tuple[str, str]] | None,
    only_binary: bool,
    indexes: Sequence[str],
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
        # 内置镜像间的测速重排不改变可用源集合。含自定义源时保留优先级语义。
        "indexes": sorted(indexes)
        if all(url in DEFAULT_MIRRORS for url in indexes)
        else list(indexes),
        "dependencies": list(dependencies),
        "constraints": list(constraints),
        "host_metadata": host_digest,
        "targets": normalized_targets,
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _uv_failure(
    code: int, detail: str
) -> Literal["unavailable", "missing", "conflict"]:
    failure = classify_uv_failure(code, detail)
    if failure == "tool_error":
        raise PluginPrecheckError("依赖解析工具执行失败，请检查环境或参数")
    return failure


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


def _resolved_names(text: str) -> tuple[str, ...]:
    """从 uv pip compile 结果或缓存中读取发行包名。"""
    names: list[str] = []
    for line in text.splitlines():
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
    """导出目标主程序的锁定运行依赖，复用求解输入内核的纯 Python 锁解析。"""
    environment = cast(dict[str, str], default_environment())
    environment.update(
        python_full_version=python_version,
        python_version=".".join(python_version.split(".")[:2]),
        implementation_version=python_version,
    )
    _, constraints = extract_host_deps_from_lock(
        pyproject_text=project,
        lock_text=lockfile,
        python_version=python_version,
        marker_env=environment,
    )
    return constraints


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
    constraints: Sequence[str] = (),
    host_metadata: Mapping[str, tuple[str, str]] | None = None,
    python_version: str | None = None,
) -> CoreCompat:
    """只求解依赖，固定并排除主程序已有依赖与自带 SDK。镜像未查清时不判定冲突。"""
    version = str(Version(core_version))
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
        mirrors = index_candidates()
        if not mirrors:
            raise PluginPrecheckError("兼容性检查未完成，没有可用的发行源")
        cache_key = _resolution_cache_key(
            indexes=mirrors,
            version=version,
            targets=checked_targets,
            dependencies=dependencies,
            constraints=constraints,
            python_version=python_version,
            host_metadata=host_metadata,
            only_binary=only_binary,
        )
        cached_requirements = _read_resolution_cache(cache_key)
        if cached_requirements is not None:
            logger.info("插件依赖解析命中缓存")
            return CoreCompat(ok=True, resolved=_resolved_names(cached_requirements))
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

        for index, mirror in enumerate(mirrors):
            # 每次求解都使用新的输出文件，避免 uv 把旧锁定结果当作版本偏好。
            resolved = root / f"requirements-{index + 1}.txt"
            args = build_uv_compile_args(
                uv_bin=ensure(),
                requirements=requirements,
                output_file=resolved,
                python=sys.executable,
                python_version=python_version or platform.python_version(),
                only_binary=only_binary,
                find_links=(links,),
                index_url=mirror,
                no_emit_packages=excluded,
            )
            try:
                result = await ProcessRunner.run_process(
                    *args,
                    "--no-config",
                    "--cache-dir",
                    str(root / f"cache-{index}"),
                    timeout=_COMPILE_SOURCE_TIMEOUT,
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
                break
            resolved_text = (
                resolved.read_text(encoding="utf-8") if resolved.is_file() else ""
            )
            _store_resolution_cache(cache_key, resolved_text)
            return CoreCompat(ok=True, resolved=_resolved_names(resolved_text))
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
        )
        if incomplete:
            # 只得到缺包提示且部分源未查清，不能判定为确定冲突。
            raise PluginPrecheckError(incomplete_message(result))
        return result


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
