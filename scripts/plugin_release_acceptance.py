"""从实际发行源验收配套 wheel：精确 SDK、同一制品摘要与已装版本升级。"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
for entry in (str(SCRIPTS), str(ROOT)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from plugin_acceptance.common import InputError, ToolError  # noqa: E402
from plugin_acceptance.inputs import (  # noqa: E402
    DEFAULT_SOURCE,
    load_context,
)
from plugin_acceptance.verify import verify  # noqa: E402
from plugin_acceptance.wheel_manifest import REQUIRED_PACKAGES  # noqa: E402


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host-root", type=Path, default=ROOT)
    parser.add_argument("--host-sha", help="宿主完整提交 SHA；默认取宿主检出 HEAD")
    parser.add_argument("--sdk", help="目标 SDK；传入时必须与宿主实际 SDK 一致")
    parser.add_argument(
        "--stage",
        choices=("candidate", "release"),
        default="candidate",
        help="candidate：开发修订；release：发版前源码宿主前置回归",
    )
    parser.add_argument("--source", default=DEFAULT_SOURCE, help="Simple 发行源地址")
    parser.add_argument("--manifest", type=Path, default=REQUIRED_PACKAGES)
    parser.add_argument("--download-dir", type=Path, help="必须为空的制品输出目录")
    parser.add_argument("--report", type=Path, help="验收报告 JSON 输出路径")
    parser.add_argument(
        "--expected-digests",
        type=Path,
        action="append",
        default=[],
        help="T04 plugin-compliance.json 文件或包含它的目录，可重复",
    )
    parser.add_argument(
        "--upgrade-baseline",
        action="append",
        default=[],
        help="已装版本基线 package==version，可重复",
    )
    parser.add_argument(
        "--require-complete",
        action="store_true",
        help="存在待验收包时也返回非零",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        ctx = load_context(args)
        report = asyncio.run(verify(ctx))
    except InputError as error:
        print(f"验收输入无效：{error}", file=sys.stderr)
        return 2
    except ToolError as error:
        print(f"验收无法完成：{error}", file=sys.stderr)
        return 2
    if ctx.report_path is not None:
        try:
            ctx.report_path.write_text(
                json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        except OSError as error:
            print(f"无法写入验收报告 {ctx.report_path}：{error}", file=sys.stderr)
            return 2
    summary = report["summary"]
    resolution = report["resolution"]["status"]
    print(
        f"配套验收（{report['stage']}）SDK {report['sdk']}："
        f"通过 {summary['passed']}，待验收 {summary['pending']}，"
        f"失败 {summary['failed']}，依赖求解 {resolution}"
    )
    if summary["failed"] or resolution in ("dependency_unresolved", "tool_error"):
        return 1
    if ctx.strict and summary["pending"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
