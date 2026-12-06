"""保护已发布版本的热更分支。"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys

HOTUPDATE_BRANCH = re.compile(r"release/v[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.]+)?")
SDK_PATHS = (
    "plugins/auto_mas_core/",
    "app/plugin/base/",
    "app/plugin/types.py",
    "docs/plugin/panel-sdk.d.ts",
    "res/version.json",
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--branch", required=True, help="目标分支")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--base", help="PR 目标分支的提交，与检出的合并结果比较")
    mode.add_argument(
        "--prepare-release", action="store_true", help="检查分支能否用于准备整包发布"
    )
    args = parser.parse_args()

    if not HOTUPDATE_BRANCH.fullmatch(args.branch):
        return 0

    if args.prepare_release:
        print(
            f"热更分支 {args.branch!r} 必须保留原 SDK。请在独立准备分支（如 release/v5.9-stable）上准备整包发布。",
            file=sys.stderr,
        )
        return 1

    try:
        changed = subprocess.check_output(
            [
                "git",
                "diff",
                "--name-only",
                "--no-renames",
                "-z",
                args.base,
                "HEAD",
                "--",
                *SDK_PATHS,
            ]
        )
    except subprocess.CalledProcessError:
        print("无法比较热更提交。请确认已检出目标分支和合并结果。", file=sys.stderr)
        return 2

    if not changed:
        return 0

    print(
        f"热更分支 {args.branch!r} 必须保留原 SDK 源码、契约及版本。请改走整包发布。",
        file=sys.stderr,
    )
    for path in changed.rstrip(b"\0").split(b"\0"):
        print(f"  {os.fsdecode(path)!r}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
