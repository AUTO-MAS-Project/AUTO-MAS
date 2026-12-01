#!/usr/bin/env python3
"""AUTO-MAS 插件强制合规检查统一入口（PR CI 与开发端运行前环境校验共用）。

用法示例：
  开发端预检（零执行静态检查）：
    python scripts/plugin_compliance_check.py --dev --mode dev-preflight
  PR CI 检查（静态零执行 + 隔离动态边界契约）：
    python scripts/plugin_compliance_check.py path/to/plugin.whl --mode pr-ci --runtime
  影子校验（仅出报告不阻断）：
    python scripts/plugin_compliance_check.py path/to/plugin --shadow --json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.plugin.compliance import run_compliance_check  # noqa: E402
from app.plugin.compliance.models import EnforcementMode  # noqa: E402

DEFAULT_EXCEPTIONS = ROOT / "app" / "plugin" / "compliance" / "legacy_exceptions.toml"


def _selected_dev_plugins(repo_root: Path) -> set[str] | None:
    """读取显式选中的开发联调插件集合；未配置时返回 None 表示扫描全部本地插件。"""
    raw_env = os.environ.get("AUTO_MAS_DEV_PLUGINS", "").strip()
    if raw_env:
        return {item.strip() for item in raw_env.split(",") if item.strip()}
    selection_file = repo_root / ".automas-dev-plugins.toml"
    if selection_file.is_file():
        data = tomllib.loads(selection_file.read_text(encoding="utf-8"))
        selected = data.get("plugins")
        if isinstance(selected, list):
            return {str(item).strip() for item in selected if str(item).strip()}
    return None


def _discover_dev_projects(repo_root: Path) -> tuple[list[Path], list[str]]:
    plugins_dir = repo_root / "plugins"
    if not plugins_dir.is_dir():
        return [], []
    selected = _selected_dev_plugins(repo_root)
    included: list[Path] = []
    excluded: list[str] = []
    for meta in sorted(plugins_dir.glob("*/pyproject.toml")):
        folder = meta.parent
        if folder.name == "auto_mas_core" or folder.name.startswith("."):
            continue
        if selected is not None and folder.name not in selected:
            excluded.append(folder.name)
            continue
        included.append(folder)
    return included, excluded


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "artifacts", nargs="*", type=Path, help="候选插件源码目录或 .whl 文件"
    )
    parser.add_argument(
        "--dev", action="store_true", help="扫描当前工作树 plugins/ 下选中的本地插件"
    )
    parser.add_argument(
        "--mode",
        choices=("dev-preflight", "pr-ci"),
        default="dev-preflight",
        help="运行落点模式：dev-preflight（开发端运行前静态检查）或 pr-ci（PR CI 检查）",
    )
    parser.add_argument(
        "--runtime",
        action="store_true",
        help="在静态通过后执行 Stage 2 隔离动态边界契约检查",
    )
    parser.add_argument(
        "--verify-uv",
        action="store_true",
        help="调用真实 uv pip compile 校验外部依赖可达与无冲突",
    )
    parser.add_argument(
        "--release",
        action="store_true",
        help="按发布/上架口径将 README 市场头提升为 ERROR",
    )
    parser.add_argument(
        "--shadow", action="store_true", help="影子模式：完整输出诊断但退出码恒为 0"
    )
    parser.add_argument(
        "--enforcement",
        choices=("shadow", "enforce-new", "enforce-strict"),
        default=None,
        help="执行严格度档位（默认 enforce-new，--shadow 等价于 shadow）",
    )
    parser.add_argument(
        "--exceptions", type=Path, default=DEFAULT_EXCEPTIONS, help="存量豁免清单路径"
    )
    parser.add_argument("--json", action="store_true", help="输出结构化 JSON 报告")
    args = parser.parse_args(argv)

    projects = list(args.artifacts)
    excluded: list[str] = []
    if args.dev:
        dev_projects, excluded = _discover_dev_projects(ROOT)
        projects.extend(dev_projects)
    if not projects and not args.dev:
        parser.error("请指定候选插件源码目录或 .whl 文件，或使用 --dev 扫描本地插件")

    enforcement: EnforcementMode = (
        "shadow"
        if args.shadow
        else (
            args.enforcement
            or os.environ.get("AUTO_MAS_COMPLIANCE_MODE")
            or "enforce-new"
        )  # type: ignore[assignment]
    )
    trust_level = "pr_ci_advisory" if args.mode == "pr-ci" else "dev_local_untrusted"
    run_runtime = args.runtime or (args.mode == "pr-ci" and bool(projects))

    report = run_compliance_check(
        projects,
        run_runtime=run_runtime,
        enforcement=enforcement,
        trust_level=trust_level,
        release_mode=args.release or args.mode == "pr-ci",
        verify_index_with_uv=args.verify_uv,
        exceptions_file=args.exceptions,
        excluded_local_sources=excluded,
        repo_root=ROOT,
    )

    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        for finding in report.findings:
            print(finding)
        if report.excluded_local_sources:
            print(
                f"开发隔离：已排除未选中的本地源码 {', '.join(report.excluded_local_sources)}"
            )
        print(
            f"插件合规检查完成（模式={args.mode}，档位={report.enforcement_mode}，"
            f"候选={len(projects)}，诊断={len(report.findings)}，"
            f"静态={report.stage_status['static']}，动态={report.stage_status['runtime']}）。"
        )
    return 1 if report.blocked else 0


if __name__ == "__main__":
    raise SystemExit(main())
