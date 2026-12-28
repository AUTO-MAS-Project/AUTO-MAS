"""主程序发行版本号（res/version.json）与 Git v* 标签的共享解析与推导工具。"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Optional

from packaging.version import Version

REPO_ROOT = Path(__file__).resolve().parent.parent
PRE_RELEASE_PATTERN = re.compile(r"^v(\d+)\.(\d+)\.(\d+)(?:-(alpha|beta|rc)\.(\d+))?$")


def version_key(version: str) -> Optional[Version]:
    """校验 tag 为 vX.Y.Z[-phase.N] 后返回 PEP 440 Version；不合形态返回 None。"""

    if PRE_RELEASE_PATTERN.fullmatch(version) is None:
        return None
    return Version(version)


def parsed_versions(tags: Iterable[str]) -> Iterator[tuple[str, Version]]:
    """按输入顺序返回合法标签及其排序键，跳过未发布段与非发行标签。"""
    for tag in tags:
        if (key := version_key(tag)) is not None:
            yield tag, key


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

    valid = ((key, tag) for tag, key in parsed_versions(versions))
    return max(valid, default=(None, None))[1]


def release_targets(latest: str | None) -> dict[str, str]:
    """准备发版和 SDK 修订分配共用的下一版候选。"""
    if latest is None:
        return {}
    version = Version(latest)
    major, minor, patch = version.release
    if not version.is_prerelease:
        return {
            "beta": f"v{major}.{minor + 1}.0-beta.1",
            "patch": f"v{major}.{minor}.{patch + 1}",
        }
    targets = {"stable": f"v{major}.{minor}.{patch}"}
    if version.pre and version.pre[0] == "b":
        targets["beta"] = f"v{major}.{minor}.{patch}-beta.{version.pre[1] + 1}"
    return targets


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
        if latest is not None and Version(explicit) <= Version(latest):
            raise ValueError(f"版本号 {explicit} 没有大于最新 tag {latest}")
        return explicit

    if latest is None:
        raise ValueError(
            "找不到任何形如 vX.Y.Z 的 tag，请用 --kind explicit 指定版本号"
        )

    targets = release_targets(latest)
    if kind in targets:
        return targets[kind]
    if kind == "beta":
        raise ValueError(
            f"最新 tag {latest} 既不是 beta 也不是正式版，请用 --kind explicit 指定版本号"
        )
    if kind == "stable":
        raise ValueError(
            f"最新 tag {latest} 已经是正式版；正式版的热修请用 --kind patch"
        )
    if kind == "patch":
        raise ValueError(
            f"最新 tag {latest} 是预发布版，补丁版只能从正式版出；转正请用 --kind stable"
        )
    raise ValueError(f"未知的发版类型 {kind}")


class GitError(ValueError):
    """版本脚本无法读取或更新 Git 仓库。"""


def git(root: Path, *args: str, input: str | None = None) -> str:
    try:
        return subprocess.check_output(
            ["git", "-C", str(root), *args],
            input=input,
            text=True,
            encoding="utf-8",
            errors="replace",
            stderr=subprocess.PIPE,
        ).rstrip("\r\n")
    except FileNotFoundError as error:
        raise GitError("找不到 git 命令") from error
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or error.stdout or "").strip()
        raise GitError(f"git {' '.join(args)} 失败：{detail}") from error


def reachable_tags(ref: str = "HEAD", root: Path = REPO_ROOT) -> list[str]:
    """从 ref 可达的 v* tag。release 分支上只会看到自己这条线的 tag。"""

    return git(root, "tag", "--list", "v*", "--merged", ref).splitlines()


def all_tags(root: Path = REPO_ROOT) -> list[str]:
    return git(root, "tag", "--list", "v*").splitlines()
