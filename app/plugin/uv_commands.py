"""纯 stdlib 的 uv 命令行参数构造与失败分类（供运行时预检、静态合规与发行验收共用）。

严禁导入 ``app.core``、``app.utils`` 或 ``app.plugin.uv``，避免合规静态检查触发
``debug/`` 目录创建等运行期副作用。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

UvFailureKind = Literal["unavailable", "missing", "conflict", "tool_error"]

_DISK_ERROR_RE = re.compile(
    r"no space left|disk full|read-only file system|winerror 112|errno 28"
)
_ENVIRONMENT_ERROR_RE = re.compile(
    r"failed to (?:fetch|download|connect)|error sending request|"
    r"dns (?:error|lookup)|name resolution|failed to resolve host|"
    r"tls |certificate verify failed|"
    r"connection (?:refused|reset|aborted)|network is unreachable|"
    r"permission denied|access is denied|timed out|offline mode|"
    r"\b(?:http(?: status)?(?: [a-z]+){0,2}[ (:]+(?:429|500|502|503|504)|"
    r"(?:429|500|502|503|504) (?:too many requests|internal server error|"
    r"bad gateway|service unavailable|gateway time-?out))\b"
)
_MISSING_VERSION_HINTS = (
    "not found",
    "no version",
    "missing version",
    "no matching distribution",
    "only the following versions",
    "only versions",
    "all versions of ",
    "no wheels",
)


def is_uv_disk_error(diagnostic: str) -> bool:
    """判断 uv 诊断是否指向本地磁盘满或只读文件系统。"""
    return bool(_DISK_ERROR_RE.search(diagnostic.lower()))


def is_uv_environment_error(diagnostic: str) -> bool:
    """判断 uv 诊断是否指向网络、TLS、DNS、限流/5xx、权限或超时等环境异常。"""
    return bool(_ENVIRONMENT_ERROR_RE.search(diagnostic.lower()))


def classify_uv_failure(code: int, detail: str) -> UvFailureKind:
    """将 uv 非零退出归类为不可用/缺版本/依赖冲突/工具异常。

    网络与索引异常优先于同次的无解提示；非 1 退出码视为工具异常，不靠换源重试。
    """
    diagnostic = " ".join(detail.lower().split())
    if (
        is_uv_environment_error(diagnostic)
        or any(
            hint in diagnostic
            for hint in (
                "http status",
                "forbidden",
                "unauthorized",
                "invalid metadata",
                "failed to read metadata",
            )
        )
        or re.search(r"an index \(.+?\) returned (?:an? )?[45]\d\d\b", diagnostic)
    ):
        return "unavailable"
    if code != 1:
        return "tool_error"
    if "no solution found" not in diagnostic:
        return "unavailable"
    if (
        any(hint in diagnostic for hint in _MISSING_VERSION_HINTS)
        or re.search(r"\bonly [^ {}]+(\{[^{}]*\}[^ ]*)? is available\b", diagnostic)
        or ("all of:" in diagnostic and "depend on one of:" in diagnostic)
    ):
        return "missing"
    return "conflict"


def build_uv_compile_args(
    *,
    requirements: Path | str,
    output_file: Path | str,
    python: str,
    uv_bin: str | None = None,
    python_version: str | None = None,
    python_platform: str | None = None,
    only_binary: bool = False,
    find_links: Sequence[Path | str] = (),
    constraints: Sequence[Path | str] = (),
    index_url: str | None = None,
    no_index: bool = False,
    no_emit_packages: Sequence[str] = (),
    refresh: bool = False,
    quiet: bool = False,
    prerelease: str = "allow",
) -> list[str]:
    """构造统一的 ``uv pip compile`` 参数；传入 ``uv_bin`` 时 ``args[3]`` 固定为输入清单路径。"""
    args = [*([] if uv_bin is None else [uv_bin]), "pip", "compile", str(requirements)]
    if refresh:
        args.append("--refresh")
    args.extend(["--python", python])
    if python_version:
        args.extend(["--python-version", python_version])
    if python_platform:
        args.extend(["--python-platform", python_platform])
    args.extend(["--output-file", str(output_file), "--no-header", "--no-annotate"])
    if quiet:
        args.append("--quiet")
    if only_binary:
        args.extend(["--only-binary", ":all:"])
    for link in find_links:
        args.extend(["--find-links", str(link)])
    for constraint in constraints:
        args.extend(["--constraint", str(constraint)])
    if no_index:
        args.append("--no-index")
    elif index_url:
        args.extend(["--index-url", index_url])
    args.extend(["--prerelease", prerelease])
    for package in no_emit_packages:
        args.extend(["--no-emit-package", package])
    return args


def build_uv_install_args(
    *,
    python: str,
    target: Path | str,
    uv_bin: str | None = None,
    requirements: Path | str | None = None,
    packages: Sequence[str] = (),
    python_version: str | None = None,
    python_platform: str | None = None,
    no_deps: bool = False,
    only_binary: bool = False,
    offline: bool = False,
    upgrade: bool = False,
    find_links: Sequence[Path | str] = (),
    constraints: Sequence[Path | str] = (),
    index_url: str | None = None,
    no_index: bool = False,
    config_file: Path | str | None = None,
    quiet: bool = False,
    prerelease: str | None = "allow",
) -> list[str]:
    """构造统一的 ``uv pip install`` 参数。"""
    args = [
        *([] if uv_bin is None else [uv_bin]),
        "pip",
        "install",
        "--python",
        python,
        "--target",
        str(target),
    ]
    if no_deps:
        args.append("--no-deps")
    if offline:
        args.append("--offline")
    if upgrade:
        args.append("--upgrade")
    if only_binary:
        args.extend(["--only-binary", ":all:"])
    if requirements is not None:
        args.extend(["--requirements", str(requirements)])
    if python_version:
        args.extend(["--python-version", python_version])
    if python_platform:
        args.extend(["--python-platform", python_platform])
    for link in find_links:
        args.extend(["--find-links", str(link)])
    for constraint in constraints:
        args.extend(["--constraint", str(constraint)])
    if config_file is not None:
        args.extend(["--config-file", str(config_file)])
    if no_index:
        args.append("--no-index")
    elif index_url:
        args.extend(["--index-url", index_url])
    if prerelease is not None:
        args.extend(["--prerelease", prerelease])
    if quiet:
        args.append("--quiet")
    args.extend(packages)
    return args
