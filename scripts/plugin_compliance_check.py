#!/usr/bin/env python3
"""AUTO-MAS 插件强制合规检查统一入口（PR CI 与开发端运行前环境校验共用）。

用法示例：
  开发端预检（零执行静态检查，与宿主共用 AUTO_MAS_DEV_PLUGINS 白名单）：
    python scripts/plugin_compliance_check.py --dev --mode dev-preflight
  PR CI 检查（静态零执行 → 构建实际 wheel → 完整依赖 → 子进程隔离动态契约）：
    python scripts/plugin_compliance_check.py path/to/plugin --mode pr-ci --build-wheels --candidate-origin official --runtime --require-non-empty
  影子校验（仅出报告不阻断，适合先用官方与社区样包校准误报）：
    python scripts/plugin_compliance_check.py path/to/plugin.whl --shadow --json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections import Counter
from pathlib import Path
from typing import cast

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.plugin.compliance import (  # noqa: E402
    run_compliance_check,
    select_platform_wheels,
)
from app.plugin.compliance.models import (  # noqa: E402
    ArtifactProvenance,
    CandidateOrigin,
    ComplianceReport,
    EnforcementMode,
    Finding,
    detect_host_commit,
)
from app.plugin.compliance.sdk_manifest import CoreMetadataError  # noqa: E402
from app.plugin.compliance.static_packaging import (  # noqa: E402
    TARGET_PLATFORM_SPECS,
    current_runner_platform,
)
from app.plugin.runtime.dev_selection import (  # noqa: E402
    is_local_source_selected,
    iter_local_project_dirs,
    selected_dev_plugins,
)
from app.plugin.types import CORE_PLUGIN_NAME  # noqa: E402

DEFAULT_EXCEPTIONS = ROOT / "app" / "plugin" / "compliance" / "legacy_exceptions.toml"
ENFORCEMENT_MODES = ("shadow", "enforce-new", "enforce-strict")


def _discover_dev_projects(repo_root: Path) -> tuple[list[Path], list[str]]:
    selected = selected_dev_plugins(repo_root)
    included: list[Path] = []
    excluded: list[str] = []
    for folder in sorted(iter_local_project_dirs([repo_root / "plugins"])):
        if folder.name == CORE_PLUGIN_NAME:
            continue
        if not is_local_source_selected(folder, selected):
            excluded.append(folder.name)
            continue
        included.append(folder)
    return included, excluded


def _wheel_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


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
        "--candidate-origin",
        choices=("official", "community"),
        default="community",
        help="候选来源：社区候选在容器强隔离就位前默认仅跑静态检查",
    )
    parser.add_argument(
        "--allow-community-runtime",
        action="store_true",
        help="仅在已具备独立容器/权限隔离的 CI runner 中显式允许社区候选运行 Stage 2 动态检查",
    )
    parser.add_argument(
        "--build-wheels",
        action="store_true",
        help="对源码候选在静态通过后构建实际 .whl 再校验（社区候选须另传 --allow-source-build）",
    )
    parser.add_argument(
        "--allow-source-build",
        action="store_true",
        help="显式允许在独立隔离构建作业中对社区源码候选执行 PEP 517 构建后端",
    )
    parser.add_argument(
        "--install-deps",
        action="store_true",
        help="将同一份 SHA-256 的受检 .whl 及其全部依赖用真实 uv 装入隔离目录（禁 --no-deps，强校 --only-binary :all:）",
    )
    parser.add_argument(
        "--python-version",
        default=None,
        help="目标宿主 Python 版本（默认使用当前解释器版本）",
    )
    parser.add_argument(
        "--target-platform",
        choices=sorted(TARGET_PLATFORM_SPECS),
        default=None,
        help="目标宿主平台与架构（显式指定时按该平台同时校验 wheel 标签与环境 marker 依赖）",
    )
    parser.add_argument(
        "--select-platform-wheels",
        action="store_true",
        help="当同一发行版本包含多个平台 .whl 时，按当前平台标签仅选取匹配本平台的最佳 wheel，跳过其余平台变体",
    )
    parser.add_argument(
        "--find-links",
        action="append",
        type=Path,
        default=[],
        help="附加离线/本地 wheel 查找目录（可重复传入）",
    )
    parser.add_argument(
        "--no-index",
        action="store_true",
        help="禁止访问远端包索引，仅从 --find-links 与合成 core 校验安装",
    )
    parser.add_argument(
        "--runtime",
        action="store_true",
        help="在静态全部通过后，于独立子进程执行 Stage 2 动态边界契约检查",
    )
    parser.add_argument(
        "--verify-uv",
        action="store_true",
        help="调用真实 uv pip compile 校验外部依赖可达与无冲突",
    )
    parser.add_argument(
        "--require-non-empty",
        action="store_true",
        help="候选数量为 0 时直接报错，防止 CI 空跑绿灯",
    )
    parser.add_argument(
        "--release",
        action="store_true",
        help="按生产/上架口径校验实际源码 SDK 与 README 市场头",
    )
    parser.add_argument(
        "--target-core-site",
        type=Path,
        help="含目标发行 Core dist-info 的目录，须与受信宿主源码 SDK 版本一致",
    )
    parser.add_argument(
        "--allow-artifact",
        action="append",
        nargs=2,
        metavar=("SHA256", "REASON"),
        default=[],
        help="维护者按 wheel 完整 SHA-256 豁免原生产物和明确加壳规则，可重复传入",
    )
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--shadow",
        action="store_true",
        help="影子模式：插件违规仅报告，工具错误仍返回非零",
    )
    modes.add_argument(
        "--enforcement",
        choices=ENFORCEMENT_MODES,
        default=None,
        help="执行严格度档位（默认 enforce-new，--shadow 等价于 shadow）",
    )
    parser.add_argument(
        "--exceptions", type=Path, default=DEFAULT_EXCEPTIONS, help="存量豁免清单路径"
    )
    parser.add_argument(
        "--expected-wheels",
        type=int,
        default=0,
        help="平台筛选前应收到的 wheel 数，0 表示不限",
    )
    parser.add_argument(
        "--input-error", action="append", default=[], help="记录候选准备失败"
    )
    parser.add_argument("--json", action="store_true", help="输出结构化 JSON 报告")
    parser.add_argument(
        "--emit-types",
        action="store_true",
        help="为源码候选生成 api.pyi / services.json 后再检查（开发与构建期使用）",
    )
    parser.add_argument(
        "--check-types",
        action="store_true",
        help="检查源码候选的 api.pyi / services.json 是否与实现同步（不同步给 WARN）",
    )
    args = parser.parse_args(argv)

    mode = (
        "shadow"
        if args.shadow
        else args.enforcement
        or os.environ.get("AUTO_MAS_COMPLIANCE_MODE", "enforce-new")
    )
    if mode not in ENFORCEMENT_MODES:
        parser.error(f"AUTO_MAS_COMPLIANCE_MODE 的档位无效：{mode!r}")
    enforcement = cast(EnforcementMode, mode)

    projects = list(args.artifacts)
    excluded: list[str] = []
    input_errors: list[str] = list(args.input_error)
    try:
        if args.dev:
            dev_projects, excluded = _discover_dev_projects(ROOT)
            projects.extend(dev_projects)
        resolved: set[Path] = set()
        for path in projects:
            key = path.resolve()
            if key in resolved:
                input_errors.append(f"候选路径重复：{path}")
            resolved.add(key)
    except (OSError, RuntimeError) as exc:
        input_errors.append(f"无法解析候选路径：{exc}")
    if not projects and not (args.dev or args.require_non_empty or input_errors):
        parser.error("请指定候选插件源码目录或 .whl 文件，或使用 --dev 扫描本地插件")
    if args.expected_wheels < 0:
        parser.error("--expected-wheels 必须非负")
    received: list[Path] = []
    wheels: list[Path] = []
    for path in projects:
        is_wheel = path.suffix.lower() == ".whl"
        try:
            exists = path.is_file() if is_wheel else path.is_dir()
        except OSError as exc:
            input_errors.append(f"无法访问候选 {path}：{exc}")
            continue
        if exists:
            received.append(path)
            if is_wheel:
                wheels.append(path)
        else:
            kind = "wheel" if is_wheel else "源码目录"
            input_errors.append(f"候选 {kind} 缺失：{path}")
    if args.expected_wheels and len(wheels) != args.expected_wheels:
        input_errors.append(
            f"预期收到 {args.expected_wheels} 个 wheel，实际收到 {len(wheels)} 个。"
        )
    if args.require_non_empty and not received:
        input_errors.append("--require-non-empty 已开启但候选插件数量为 0")
    counts = Counter(path.name.casefold() for path in wheels)
    duplicate_names = sorted(
        {path.name for path in wheels if counts[path.name.casefold()] > 1}
    )
    if duplicate_names:
        input_errors.append(f"候选中有重名 wheel：{', '.join(duplicate_names)}")
    projects = received
    if args.target_platform is not None and args.runtime:
        runner_platform = current_runner_platform()
        if args.target_platform != runner_platform:
            input_errors.append(
                f"动态检查（--runtime）不支持跨平台目标 `{args.target_platform}`"
                f"（当前运行器为 `{runner_platform or 'unknown'}`）"
            )
    skipped: list[dict[str, str]] = []
    if args.select_platform_wheels and projects and not input_errors:
        reasons: dict[Path, str] = {}
        try:
            projects, _ = select_platform_wheels(
                projects,
                target_python_version=args.python_version,
                target_platform=args.target_platform,
                skip_reasons=reasons,
            )
        except ValueError as exc:
            input_errors.append(f"无法按目标平台筛选 wheel：{exc}")
        for path, reason in reasons.items():
            item = {"path": path.as_posix(), "reason": reason}
            try:
                item["wheel_sha256"] = _wheel_sha256(path)
            except OSError as exc:
                input_errors.append(f"无法读取跳过的 wheel {path}: {exc}")
            skipped.append(item)

    origin: CandidateOrigin = args.candidate_origin
    trust_level = "pr_ci_advisory" if args.mode == "pr-ci" else "dev_local_untrusted"
    allowed_artifacts: dict[str, str] = {}
    for digest, reason in args.allow_artifact:
        digest, reason = digest.lower(), reason.strip()
        if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
            input_errors.append("--allow-artifact 须提供完整的 64 位十六进制 SHA-256")
        elif not reason or digest in allowed_artifacts:
            input_errors.append("--allow-artifact 须为每个不同的 SHA-256 提供豁免原因")
        else:
            allowed_artifacts[digest] = reason

    report = None
    if not input_errors:
        try:
            report = run_compliance_check(
                projects,
                run_runtime=args.runtime,
                build_wheels=args.build_wheels,
                allow_source_build=args.allow_source_build,
                install_deps=args.install_deps,
                candidate_origin=origin,
                allow_community_runtime=args.allow_community_runtime,
                enforcement=enforcement,
                trust_level=trust_level,
                release_mode=args.release,
                verify_index_with_uv=args.verify_uv,
                target_python_version=args.python_version,
                target_platform=args.target_platform,
                find_links=args.find_links or None,
                no_index=args.no_index,
                exceptions_file=args.exceptions,
                excluded_local_sources=excluded,
                repo_root=ROOT,
                target_core_site=args.target_core_site,
                allowed_artifacts=allowed_artifacts,
            )
        except (OSError, CoreMetadataError) as exc:
            input_errors.append(f"合规检查无法完成：{exc}")

    if report is None:
        provenance: list[ArtifactProvenance] = []
        for path in dict.fromkeys(projects):
            is_wheel = path.suffix.lower() == ".whl"
            sha = None
            if is_wheel:
                try:
                    sha = _wheel_sha256(path)
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    input_errors.append(f"无法读取候选 wheel {path}：{exc}")
            provenance.append(
                ArtifactProvenance(
                    path=path.as_posix(),
                    kind="local_wheel" if is_wheel else "local_source",
                    wheel_sha256=sha,
                    trust_level=trust_level,
                )
            )
        artifacts = [item.path for item in provenance]
        report = ComplianceReport(
            artifacts=artifacts,
            provenance=provenance,
            findings=[],
            stage_status={"static": "NOT_RUN", "runtime": "NOT_RUN"},
            artifact_coverage={path: {} for path in artifacts},
            candidate_origin=origin,
            enforcement_mode=enforcement,
            host_commit=detect_host_commit(ROOT),
            excluded_local_sources=excluded,
        )

    if args.install_deps:
        report.stage_status.setdefault("install", "NOT_RUN")
    if args.build_wheels:
        report.stage_status.setdefault("build", "NOT_RUN")
    if trust_level == "pr_ci_advisory" and report.host_commit == "unknown":
        input_errors.append("无法取得固定宿主的完整提交 SHA")
    report.skipped_wheels = skipped
    contracts_blocked = False
    if (args.emit_types or args.check_types) and not input_errors:
        from app.plugin.contracts import check as check_contracts
        from app.plugin.contracts import generate_contracts, write

        stale_contracts: list[str] = []
        unresolved_contracts: list[str] = []
        for path in projects:
            if not path.is_dir():
                continue
            try:
                generated = generate_contracts(path)
                unresolved = [
                    contract.provider
                    for contract in generated.contracts
                    if contract.provider.unresolved_export
                ]
                if unresolved:
                    for provider in unresolved:
                        unresolved_contracts.append(str(provider.package_dir))
                        if enforcement != "shadow":
                            contracts_blocked = True
                        report.findings.append(
                            Finding(
                                "BASE-S15",
                                "SERVICE_CONTRACT_UNRESOLVED",
                                str(provider.package_dir),
                                1,
                                "插件入口已声明但无法解析，不能生成服务契约",
                                "检查 PLUGIN / provides_services 的导入与赋值链，或改用手写 api.pyi",
                                severity="BLOCKER",
                                owner="plugin",
                            )
                        )
                    continue
                if args.emit_types:
                    write(generated)
                if args.check_types:
                    stale_contracts.extend(check_contracts(generated))
            except (OSError, ValueError) as exc:
                input_errors.append(f"契约生成失败 {path}：{exc}")
        if args.check_types or args.emit_types:
            failed = bool(stale_contracts or unresolved_contracts)
            report.stage_status["contracts"] = "FAIL" if failed else "PASS"
            for item in stale_contracts:
                report.findings.append(
                    Finding(
                        "BASE-S15",
                        "SERVICE_CONTRACTS",
                        item,
                        1,
                        "服务契约未生成或与实现不同步",
                        "运行 --emit-types 生成 api.pyi / services.json 后再提交",
                        severity="WARN",
                        owner="plugin",
                    )
                )
    for message in input_errors:
        report.findings.append(
            Finding(
                "INPUT",
                "TOOL_ERROR",
                "candidates",
                1,
                message,
                "检查候选路径和构建产物是否完整、唯一",
                owner="environment",
            )
        )
        report.tool_error = True

    report.blocked = report.blocked or contracts_blocked
    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        for finding in report.findings:
            print(finding)
        if report.excluded_local_sources:
            print(
                f"开发隔离：已排除未选中的本地源码 {', '.join(report.excluded_local_sources)}"
            )
        for item in skipped:
            print(f"平台筛选：{item['path']}：{item['reason']}")
        if report.runtime_note:
            print(f"动态说明：{report.runtime_note}")
        print(
            f"插件合规检查完成（模式={args.mode}，来源={report.candidate_origin}，"
            f"档位={report.enforcement_mode}，宿主core={report.host_core_version}，"
            f"候选={len(projects)}，诊断={len(report.findings)}，"
            f"静态={report.stage_status['static']}，动态={report.stage_status['runtime']}）。"
        )
    if report.tool_error:
        return 2
    return 1 if report.blocked else 0


if __name__ == "__main__":
    # GitHub Actions 在 Windows 上重定向输出时可能沿用系统代码页。
    # CLI 的日志和 JSON 管道统一用 UTF-8，交互终端保留自身编码。
    for stream in (sys.stdout, sys.stderr):
        if not stream.isatty():
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    raise SystemExit(main())
