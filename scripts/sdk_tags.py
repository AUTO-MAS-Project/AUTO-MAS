"""将已确认的 Core 版本映射到只创建一次的 sdk/v* 轻量标签。"""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

from changelog import PRE_RELEASE_PATTERN, to_pep440
from sdk_version import (
    development_receipts,
    git,
    merged_pull_request,
    parse_version,
    read_core_version,
)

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
    for commit, version in development_receipts(root, dev):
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


def release_commit(root: Path, tip: str, tag: str) -> str:
    """允许发版后补充纯发布流程改动，拒绝静默丢弃发行内容变更。"""
    if not PRE_RELEASE_PATTERN.fullmatch(tag):
        raise ValueError("须指定主程序发行版本")
    commit = git(
        root,
        "log",
        "-1",
        "--first-parent",
        "--format=%H",
        tip,
        "--",
        "res/version.json",
    )
    if (
        not commit
        or json.loads(git(root, "show", f"{commit}:res/version.json"))["version"] != tag
    ):
        raise ValueError("指定版本与当前发行快照不符")
    version = to_pep440(tag)
    if read_core_version(root, ref=commit).value != version:
        raise ValueError("发行提交的 Core 声明与目标版本不符")
    allowed = {
        ".github/workflows/ci-package.yml",
        ".github/workflows/build-app.yml",
        "scripts/sdk_tags.py",
        "tests/scripts/test_sdk_version.py",
        "docs/plugin/sdk-version-ci.md",
    }
    changed = set(
        git(root, "diff", "--no-renames", "--name-only", commit, tip).splitlines()
    )
    if changed - allowed:
        raise ValueError(f"发行快照后还有其他改动：{sorted(changed - allowed)}")
    return commit


def prepared_target(root: Path, dev: str, tag: str) -> tuple[str, str]:
    """只认 dev 第一父链上准备发版工作流创建并合入的发行 PR。"""
    commit = release_commit(root, dev, tag)
    repo = "AUTO-MAS-Project/AUTO-MAS"
    pr = merged_pull_request(repo, commit)
    if not (
        pr
        and pr["title"] == f"Release {tag}"
        and pr["head"]["ref"] == f"chore/release-dev-{tag}"
        and pr["head"]["repo"]["full_name"] == repo
        and pr["user"]["login"] == "github-actions[bot]"
    ):
        raise ValueError("找不到与当前版本匹配的已合并自动发行 PR")
    return PREFIX + to_pep440(tag), commit


def build_ref(root: Path, tag: str) -> str:
    """没有提前同步时沿用原提交，否则构建与 SDK 标签一致的发行快照。"""
    ref = PREFIX + to_pep440(tag)
    if not git(root, "tag", "--list", ref.removeprefix("refs/tags/")):
        return git(root, "rev-parse", "HEAD")
    commit = release_commit(root, "HEAD", tag)
    if git(root, "rev-parse", ref) != commit:
        raise ValueError("发行提交与 SDK 标签不一致")
    return commit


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
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--prepare-release", help="提前同步已合并发行 PR 的 SDK 标签")
    mode.add_argument("--build-ref", help="打印对应主程序版本应构建的提交")
    args = parser.parse_args()
    root = Path.cwd()
    if args.build_ref:
        print(build_ref(root, args.build_ref))
        return
    if args.prepare_release:
        ref, commit = prepared_target(root, "origin/dev", args.prepare_release)
        if git(root, "tag", "--list", args.prepare_release):
            raise ValueError("主程序标签已存在，请改用常规同步")
        sync_tags(root, {ref: commit}, push=args.push)
        return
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
