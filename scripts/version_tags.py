"""主程序发行版本号（res/version.json）与 Git v* 标签的共享解析与推导工具。"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Iterable
from pathlib import Path
from typing import Optional

from packaging.version import Version

REPO_ROOT = Path(__file__).resolve().parent.parent
PRE_RELEASE_PATTERN = re.compile(r"^v(\d+)\.(\d+)\.(\d+)(?:-(alpha|beta|rc)\.(\d+))?$")


def version_key(version: str) -> Optional[Version]:
    """校验 tag 为 vX.Y.Z[-phase.N] 后返回 PEP 440 Version；不合形态返回 None。"""

    if PRE_RELEASE_PATTERN.match(version) is None:
        return None
    return Version(version)


def is_prerelease(version: str) -> bool:
    parsed = version_key(version)
    return parsed is not None and parsed.is_prerelease


def read_release_version(text: str) -> str:
    """从 res/version.json 文本读取当前发行版本号（唯一静态真源）。"""

    try:
        version = json.loads(text)["version"]
    except (json.JSONDecodeError, KeyError, TypeError) as error:
        raise ValueError(f"无法读取 res/version.json 中的 version：{error}") from error
    if not isinstance(version, str) or version_key(version) is None:
        raise ValueError(
            f"res/version.json 中的版本号无效：{version!r}，"
            "只支持 vX.Y.Z 与 vX.Y.Z-(alpha|beta|rc).N"
        )
    return version


def latest_version(versions: Iterable[str]) -> Optional[str]:
    """一组 tag 里最新的那个；不合形态的（如 v5.4.0-dev-xxx）忽略。"""

    parsed = [(version_key(v), v) for v in versions]
    valid = [(key, v) for key, v in parsed if key is not None]
    if not valid:
        return None
    return max(valid)[1]


def next_version(
    kind: str,
    latest: Optional[str],
    explicit: Optional[str] = None,
) -> str:
    """按发版类型从最新 tag 推出下一个版本号。

    - beta：最新是 beta 则 N+1；最新是正式版则下一个次版本的 beta.1。
    - stable：最新必须是 beta，转正同号。
    - patch：最新必须是正式版，Z+1。
    - explicit：用给定的版本号，但必须大于当前分支可达的最新 tag（在 release 线上打补丁时，
      dev 上更新的 tag 不算；与任何已有 tag 重号由 release 另行拒绝）。
    """

    if kind == "explicit":
        if not explicit:
            raise ValueError("--kind explicit 必须同时给 --version")
        if version_key(explicit) is None:
            raise ValueError(
                f"版本号 {explicit} 不合形态，应为 vX.Y.Z 或 vX.Y.Z-beta.N"
            )
        if latest is not None and version_key(explicit) <= version_key(latest):  # type: ignore[operator]
            raise ValueError(f"版本号 {explicit} 没有大于最新 tag {latest}")
        return explicit

    if latest is None:
        raise ValueError(
            "找不到任何形如 vX.Y.Z 的 tag，请用 --kind explicit 指定版本号"
        )

    latest_version_obj = version_key(latest)
    assert latest_version_obj is not None
    major, minor, patch = latest_version_obj.release
    latest_is_final = not latest_version_obj.is_prerelease
    latest_is_beta = (
        latest_version_obj.pre is not None and latest_version_obj.pre[0] == "b"
    )
    ordinal = latest_version_obj.pre[1] if latest_version_obj.pre is not None else 0

    if kind == "beta":
        if latest_is_beta:
            return f"v{major}.{minor}.{patch}-beta.{ordinal + 1}"
        if latest_is_final:
            return f"v{major}.{minor + 1}.0-beta.1"
        raise ValueError(
            f"最新 tag {latest} 既不是 beta 也不是正式版，请用 --kind explicit 指定版本号"
        )
    if kind == "stable":
        if latest_is_final:
            raise ValueError(
                f"最新 tag {latest} 已经是正式版；正式版的热修请用 --kind patch"
            )
        return f"v{major}.{minor}.{patch}"
    if kind == "patch":
        if not latest_is_final:
            raise ValueError(
                f"最新 tag {latest} 是预发布版，补丁版只能从正式版出；转正请用 --kind stable"
            )
        return f"v{major}.{minor}.{patch + 1}"
    raise ValueError(f"未知的发版类型 {kind}")


def _list_tags(args: tuple[str, ...], root: Path) -> list[str]:
    try:
        output = subprocess.check_output(
            ["git", *args],
            cwd=root,
            text=True,
            encoding="utf-8",
            errors="replace",
            stderr=subprocess.PIPE,
        )
    except FileNotFoundError as error:
        raise ValueError("找不到 git 命令") from error
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or error.stdout or "").strip()
        raise ValueError(f"git {' '.join(args)} 失败：{detail}") from error
    return [line.strip() for line in output.splitlines() if line.strip()]


def reachable_tags(ref: str = "HEAD", root: Path = REPO_ROOT) -> list[str]:
    """从 ref 可达的 v* tag。release 分支上只会看到自己这条线的 tag。"""

    return _list_tags(("tag", "--list", "v*", "--merged", ref), root)


def all_tags(root: Path = REPO_ROOT) -> list[str]:
    return _list_tags(("tag", "--list", "v*"), root)
