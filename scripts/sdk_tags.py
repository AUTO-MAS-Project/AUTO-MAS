"""将已确认的 Core 版本映射到只创建一次的 sdk/v* 轻量标签。"""

from __future__ import annotations

import argparse
import subprocess
from pathlib import Path

from changelog import PRE_RELEASE_PATTERN, to_pep440
from sdk_version import git, parse_version, read_core_version

PREFIX = "refs/tags/sdk/v"
FIRST_RELEASE = parse_version("5.10.0b1")


def sdk_targets(root: Path, dev: str, releases: list[str]) -> dict[str, str]:
    """开发版只取分配回执，发行版只取已发布的主程序标签。"""
    targets: dict[str, str] = {}

    def register(version: str, commit: str) -> None:
        if read_core_version(root, ref=commit).value != version:
            raise ValueError(f"{commit} 的 Core 声明与 SDK {version} 不符")
        ref = PREFIX + version
        if targets.setdefault(ref, commit) != commit:
            raise ValueError(f"{ref} 对应多个提交，拒绝创建")

    # PR 里的版本只是申请值。批量分配时只有最终回写的版本有独立源码。
    receipts = git(
        root,
        "log",
        "--first-parent",
        "--committer=auto-mas-sdk-bot\\[bot\\]@users.noreply.github.com",
        "--grep=^SDK-Version-Checkpoint:",
        "--format=%H",
        dev,
    )
    for commit in receipts.splitlines():
        message = git(root, "show", "-s", "--format=%B", commit)
        subject, *body = message.splitlines()
        if not subject.startswith("ci(sdk): assign "):
            raise ValueError(f"{commit} 的 SDK 回写标题无效")
        version = parse_version(subject.removeprefix("ci(sdk): assign "))
        if (
            version.dev is None
            or f"SDK-Version-Checkpoint: {version.value}" not in body
        ):
            raise ValueError(f"{commit} 的 SDK 回执与开发版本不符")
        register(version.value, commit)

    for tag in releases:
        if not PRE_RELEASE_PATTERN.fullmatch(tag):
            continue
        version = parse_version(to_pep440(tag))
        if version.order_key < FIRST_RELEASE.order_key:
            continue
        commit = git(root, "rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}")
        register(version.value, commit)
    return targets


def sync_tags(root: Path, targets: dict[str, str], *, push: bool) -> None:
    """创建缺失的标签。既有标签冲突时，整批停止，不移动或删除任何引用。"""
    remote = git(root, "ls-remote", "--refs", "origin", PREFIX + "*")
    existing = {ref: sha for sha, ref in (line.split() for line in remote.splitlines())}
    missing = []
    for ref, commit in sorted(targets.items()):
        if ref in existing:
            if existing[ref] != commit:
                raise ValueError(f"{ref} 已指向 {existing[ref]}，预期 {commit}")
            continue
        print(f"{ref} -> {commit}")
        missing.append(f"{commit}:{ref}")

    if push and missing:
        git(root, "push", "--atomic", "origin", *missing)
    print(
        f"已核对 {len(targets)} 个 SDK 版本，{'创建' if push else '待创建'} {len(missing)} 个标签"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--push", action="store_true", help="用 SDK 机器人创建缺失的标签"
    )
    args = parser.parse_args()
    root = Path.cwd()
    releases = subprocess.check_output(
        [
            "gh",
            "api",
            "--paginate",
            "repos/AUTO-MAS-Project/AUTO-MAS/releases?per_page=100",
            "--jq",
            ".[] | select(.draft == false) | .tag_name",
        ],
        text=True,
        encoding="utf-8",
    ).splitlines()
    sync_tags(root, sdk_targets(root, "origin/dev", releases), push=args.push)


if __name__ == "__main__":
    main()
