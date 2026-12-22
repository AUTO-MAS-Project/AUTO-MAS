"""AUTO-MAS 插件强制合规检查引擎（一期：基础插件 + 游戏适配 + Web v2 UI）。

双落点共用：
- PR CI 检查：静态零执行（Stage 1）→ 可选构建实际 wheel 与完整依赖安装 → 独立子进程动态边界（Stage 2）
- 开发端运行前环境校验：静态零执行（Stage 1）+ 统一开发白名单与来源追踪，坏候选只拦自己不拖死整个 dev
"""

from __future__ import annotations

import importlib.metadata as importlib_metadata
import tempfile
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path, PurePosixPath

from .models import (
    ARTIFACT_PAYLOAD_RULE,
    STATIC_RULES,
    ArtifactProvenance,
    CandidateOrigin,
    ComplianceReport,
    EnforcementMode,
    Finding,
    LegacyException,
    StageStatus,
    apply_policy,
    detect_host_commit,
    load_legacy_exceptions,
    merged_coverage,
)
from .placeholders import DEFERRED_SLOTS, deferred_slot_statuses
from .sdk_manifest import ROOT, SdkManifest, load_sdk_manifest
from .static_ast import GAME_RULES, check_python_file
from .static_packaging import (
    RESERVED_PLUGIN_IDS,
    TARGET_PLATFORM_SPECS,
    ExtractedArtifact,
    build_wheel_isolated,
    check_batch_collisions,
    check_dependencies,
    current_runner_platform,
    extract_artifact,
    extract_installed_distribution,
    install_wheel_isolated,
    select_platform_wheels,
)
from .static_ui import check_ui_manifest_and_assets

__all__ = [
    "ArtifactProvenance",
    "CandidateOrigin",
    "ComplianceReport",
    "DEFERRED_SLOTS",
    "Finding",
    "LegacyException",
    "RESERVED_PLUGIN_IDS",
    "inspect_artifact",
    "inspect_staged_distribution",
    "run_compliance_check",
    "select_platform_wheels",
]


def _record_finding(rules: dict[str, StageStatus], finding: Finding) -> None:
    if finding.tool_error and rules.get(finding.rule) != "FAIL":
        rules[finding.rule] = "tool_error"
    elif not finding.tool_error and finding.severity in {"BLOCKER", "ERROR"}:
        rules[finding.rule] = "FAIL"


def _stage_result(findings: list[Finding]) -> StageStatus:
    if any(f.tool_error for f in findings):
        return "tool_error"
    return (
        "FAIL" if any(f.severity in {"BLOCKER", "ERROR"} for f in findings) else "PASS"
    )


def _run_static_on_extracted(
    extracted_list: list[ExtractedArtifact],
    sdk_manifest: SdkManifest,
    *,
    verify_index_with_uv: bool = False,
    target_python_version: str | None = None,
    target_platform: str | None = None,
    find_links: list[Path] | None = None,
    no_index: bool = False,
    coverage: dict[str, dict[str, StageStatus]] | None = None,
    enforcement: EnforcementMode = "shadow",
    exceptions: list[LegacyException] | None = None,
    candidate_origin: CandidateOrigin = "community",
    allowed_artifacts: Mapping[str, str] | None = None,
) -> list[Finding]:
    plugin_roots = {
        r for art in extracted_list if not art.is_library for r in art.roots
    }
    all_findings: list[Finding] = []
    collisions, _ = apply_policy(
        check_batch_collisions(extracted_list), mode=enforcement, exceptions=exceptions
    )
    all_findings.extend(collisions)

    seen_game_keys: dict[str, str] = {}
    for art in extracted_list:
        checked = {"BASE-S01"}
        incomplete: set[str] = set()
        inapplicable: set[str] = set()
        has_ui = False
        if art.package_name or art.files:
            checked.update(("BASE-S02", "BASE-S03"))
        start = len(all_findings)
        all_findings.extend(art.findings)
        if art.payload_issues is not None:
            checked.add(ARTIFACT_PAYLOAD_RULE)
            digest = art.provenance.wheel_sha256
            exemption = (
                (allowed_artifacts or {}).get(digest, "").strip()
                if digest is not None
                else ""
            )
            if candidate_origin == "official":
                exemption = "官方插件"
            for path, issue in art.payload_issues.items():
                all_findings.append(
                    Finding(
                        ARTIFACT_PAYLOAD_RULE,
                        "RESTRICTED_ARTIFACT_PAYLOAD",
                        art.prefix + path,
                        1,
                        f"发现{issue}",
                        f"已豁免：{exemption}"
                        if exemption
                        else "提供可审查源码；仅官方插件或维护者明确批准的该 wheel 可豁免",
                        severity="WARN" if exemption else "BLOCKER",
                        plugin_id=art.plugin_id,
                        exempted=bool(exemption),
                    )
                )
        all_findings.extend(
            check_dependencies(
                art,
                sdk_manifest,
                verify_index_with_uv=verify_index_with_uv,
                target_python_version=target_python_version,
                target_platform=target_platform,
                find_links=find_links,
                no_index=no_index,
            )
        )
        peer_set = plugin_roots - art.roots
        for rel_name in sorted(art.files):
            if PurePosixPath(rel_name).suffix.lower() == ".py":
                is_root_init = len(
                    PurePosixPath(rel_name).parts
                ) == 2 and rel_name.endswith("/__init__.py")
                py_findings, game_keys = check_python_file(
                    art.prefix + rel_name,
                    art.files[rel_name],
                    is_package_root=is_root_init,
                    is_library=art.is_library,
                    manifest=sdk_manifest,
                    checked_rules=checked,
                    incomplete_rules=incomplete,
                    peers=peer_set,
                    plugin_id=art.plugin_id,
                )
                all_findings.extend(py_findings)
                for game_key, lineno in game_keys:
                    prev = seen_game_keys.get(game_key)
                    if prev is not None:
                        all_findings.append(
                            Finding(
                                "GAME-S01",
                                "GAME_TYPE_KEY_COLLISION",
                                art.prefix + rel_name,
                                lineno,
                                f"game_type_key `{game_key}` 与 `{prev}` 重复",
                                "同批次启用的游戏适配器 game_type_key 必须唯一",
                                severity="ERROR",
                                actual=game_key,
                                plugin_id=art.plugin_id,
                            )
                        )
                    else:
                        seen_game_keys[game_key] = f"{art.prefix}{rel_name}:{lineno}"
            elif PurePosixPath(rel_name).parts[1:] == ("ui", "manifest.json"):
                has_ui = True
                all_findings.extend(
                    check_ui_manifest_and_assets(
                        art.files,
                        rel_name,
                        checked_rules=checked,
                        inapplicable_rules=inapplicable,
                        prefix=art.prefix,
                        plugin_id=art.plugin_id,
                    )
                )
        all_findings[start:], _ = apply_policy(
            all_findings[start:], mode=enforcement, exceptions=exceptions
        )
        if coverage is not None:
            rules: dict[str, StageStatus] = dict.fromkeys(STATIC_RULES, "NOT_RUN")
            if art.files:
                inapplicable.update(GAME_RULES)
                if not has_ui:
                    inapplicable.update(
                        rule for rule in STATIC_RULES if rule.startswith("UI-")
                    )
            rules.update(dict.fromkeys(inapplicable, "NOT_APPLICABLE"))
            rules.update(dict.fromkeys(checked, "PASS"))
            rules.update(dict.fromkeys(incomplete, "NOT_VERIFIED"))
            for finding in all_findings[start:]:
                _record_finding(rules, finding)
            coverage[art.path.as_posix()] = rules
    if coverage is not None:
        for art in extracted_list:
            for finding in collisions:
                if finding.file == art.meta_location:
                    _record_finding(coverage[art.path.as_posix()], finding)
    return all_findings


def inspect_artifact(
    project: Path,
    peers: set[str] | None = None,
    *,
    manifest: SdkManifest | None = None,
    release_mode: bool = False,
    verify_index_with_uv: bool = False,
    target_python_version: str | None = None,
    target_platform: str | None = None,
) -> list[Finding]:
    """对单个插件源码目录或 .whl 执行 Stage 1 静态零执行检查。"""
    sdk_manifest = manifest or load_sdk_manifest(ROOT, production=release_mode)
    extracted = extract_artifact(project, release_mode=release_mode)
    return inspect_extracted(
        extracted,
        sdk_manifest,
        peers=peers,
        verify_index_with_uv=verify_index_with_uv,
        target_python_version=target_python_version,
        target_platform=target_platform,
    )


def inspect_extracted(
    extracted: ExtractedArtifact,
    sdk_manifest: SdkManifest,
    *,
    peers: set[str] | None = None,
    verify_index_with_uv: bool = False,
    target_python_version: str | None = None,
    target_platform: str | None = None,
) -> list[Finding]:
    """在同一个已读取的制品快照上完成检查，不因缓存判定再读一次文件。"""
    findings = list(extracted.findings)
    findings.extend(
        check_dependencies(
            extracted,
            sdk_manifest,
            verify_index_with_uv=verify_index_with_uv,
            target_python_version=target_python_version,
            target_platform=target_platform,
        )
    )
    peer_set = (peers or set()) - extracted.roots
    for rel_name in sorted(extracted.files):
        if PurePosixPath(rel_name).suffix.lower() == ".py":
            is_root_init = len(
                PurePosixPath(rel_name).parts
            ) == 2 and rel_name.endswith("/__init__.py")
            py_findings, _ = check_python_file(
                extracted.prefix + rel_name,
                extracted.files[rel_name],
                is_package_root=is_root_init,
                is_library=extracted.is_library,
                manifest=sdk_manifest,
                peers=peer_set,
                plugin_id=extracted.plugin_id,
            )
            findings.extend(py_findings)
        elif PurePosixPath(rel_name).parts[1:] == ("ui", "manifest.json"):
            findings.extend(
                check_ui_manifest_and_assets(
                    extracted.files,
                    rel_name,
                    prefix=extracted.prefix,
                    plugin_id=extracted.plugin_id,
                )
            )
    return findings


def inspect_staged_distribution(
    dist: importlib_metadata.Distribution,
    site_root: Path,
    *,
    enforcement: EnforcementMode = "enforce-new",
    release_mode: bool = False,
    exceptions_file: Path | None = None,
    repo_root: Path = ROOT,
    core_version: str | None = None,
) -> tuple[list[Finding], bool]:
    """对市场安装暂存目录中的已解包发行包执行零执行静态合规校验（发布至在线环境前调用）。"""
    sdk_manifest = load_sdk_manifest(
        repo_root, production=release_mode, core_version=core_version
    )
    extracted = extract_installed_distribution(
        dist,
        site_root,
        trust_level="pr_ci_advisory",
        release_mode=release_mode,
    )
    raw_findings = _run_static_on_extracted([extracted], sdk_manifest)
    exceptions = load_legacy_exceptions(exceptions_file)
    findings, blocked = apply_policy(
        raw_findings, mode=enforcement, exceptions=exceptions
    )
    if enforcement != "shadow" and any(f.tool_error for f in findings):
        blocked = True
    return findings, blocked


def run_compliance_check(
    projects: list[Path],
    *,
    run_runtime: bool = False,
    build_wheels: bool = False,
    allow_source_build: bool = False,
    install_deps: bool = False,
    candidate_origin: CandidateOrigin = "community",
    allow_community_runtime: bool = False,
    enforcement: EnforcementMode = "enforce-new",
    trust_level: str = "dev_local_untrusted",
    release_mode: bool = False,
    verify_index_with_uv: bool = False,
    target_python_version: str | None = None,
    target_platform: str | None = None,
    find_links: list[Path] | None = None,
    no_index: bool = False,
    exceptions_file: Path | None = None,
    repo_root: Path = ROOT,
    target_core_site: Path | None = None,
    allowed_artifacts: Mapping[str, str] | None = None,
) -> ComplianceReport:
    """运行完整的一期合规检查并输出结构化 ComplianceReport。"""
    sdk_manifest = load_sdk_manifest(
        repo_root, production=release_mode, target_core_site=target_core_site
    )
    input_findings: list[Finding] = []
    if target_platform is not None and target_platform not in TARGET_PLATFORM_SPECS:
        input_findings.append(
            Finding(
                "INPUT",
                "TOOL_ERROR",
                "cli",
                1,
                f"目标平台无效：{target_platform}",
                f"指定受支持的目标平台（{', '.join(sorted(TARGET_PLATFORM_SPECS))}）",
                owner="environment",
            )
        )
    elif target_platform is not None and run_runtime:
        runner_platform = current_runner_platform()
        if target_platform != runner_platform:
            input_findings.append(
                Finding(
                    "INPUT",
                    "TOOL_ERROR",
                    "cli",
                    1,
                    f"动态检查（--runtime）不支持跨平台目标 `{target_platform}`（当前运行器为 `{runner_platform or 'unknown'}`）",
                    "跨平台检查仅运行静态与依赖校验，或切换到与目标一致的运行器再执行 --runtime",
                    owner="environment",
                )
            )
    try:
        exceptions = load_legacy_exceptions(exceptions_file)
    except (OSError, ValueError) as exc:
        input_findings.append(
            Finding(
                "INPUT",
                "TOOL_ERROR",
                str(exceptions_file),
                1,
                f"无法读取存量豁免清单：{exc}",
                "提供可读取且格式正确的 TOML 豁免清单",
                owner="environment",
            )
        )
        exceptions = []
    extracted_list: list[ExtractedArtifact] = [
        extract_artifact(
            p, trust_level=trust_level, release_mode=release_mode, inspect_payload=True
        )
        for p in projects
    ]
    coverage: dict[str, dict[str, StageStatus]] = {}
    static_findings = _run_static_on_extracted(
        extracted_list,
        sdk_manifest,
        verify_index_with_uv=verify_index_with_uv,
        target_python_version=target_python_version,
        target_platform=target_platform,
        find_links=find_links,
        no_index=no_index,
        coverage=coverage,
        enforcement=enforcement,
        exceptions=exceptions,
        candidate_origin=candidate_origin,
        allowed_artifacts=allowed_artifacts,
    )

    all_findings = [*input_findings, *static_findings]
    static_status = _stage_result(static_findings) if projects else "NOT_RUN"
    prerequisite_failed = bool(input_findings) or static_status != "PASS"
    stage_status: dict[str, StageStatus] = {
        "static": static_status,
        "runtime": "NOT_RUN",
    }
    runtime_note: str | None = None
    skips: dict[str, str] = {}

    with tempfile.TemporaryDirectory(prefix="mas-compliance-wheels-") as build_tmp:
        build_root = Path(build_tmp)
        runtime_targets = extracted_list
        extra_sites: dict[str, Path] = {}

        # 只读扫描与隔离构建分离：社区源码默认禁止执行任意 PEP 517 构建后端，除非显式 --allow-source-build
        if build_wheels:
            stage_status["build"] = "NOT_RUN"
        if (
            build_wheels
            and not prerequisite_failed
            and any(art.path.is_dir() for art in extracted_list)
        ):
            build_findings_all: list[Finding] = []
            rebuilt: list[ExtractedArtifact] = []
            for idx, art in enumerate(extracted_list):
                if art.path.is_dir():
                    if candidate_origin == "community" and not allow_source_build:
                        build_findings_all.append(
                            Finding(
                                "BASE-S02",
                                "COMMUNITY_SOURCE_BUILD_FORBIDDEN",
                                art.meta_location,
                                1,
                                "社区候选禁止在只读扫描中直接运行源码构建后端（避免任意代码执行）",
                                "请直接提交已构建 .whl 进行零执行静态扫描与二进制安装校验，或在隔离构建作业显式传入 --allow-source-build",
                                severity="BLOCKER",
                                plugin_id=art.plugin_id,
                            )
                        )
                        rebuilt.append(art)
                        continue
                    whl_path, build_findings = build_wheel_isolated(
                        art.path, build_root / f"wheel_{idx}"
                    )
                    if build_findings or whl_path is None:
                        build_findings_all.extend(build_findings)
                        rebuilt.append(art)
                        continue
                    whl_art = extract_artifact(
                        whl_path,
                        trust_level=trust_level,
                        release_mode=release_mode,
                        inspect_payload=True,
                    )
                    whl_art.provenance = replace(whl_art.provenance, kind="built_wheel")
                    rebuilt.append(whl_art)
                else:
                    rebuilt.append(art)
            runtime_targets = rebuilt
            build_findings_all, _ = apply_policy(
                build_findings_all, mode=enforcement, exceptions=exceptions
            )
            all_findings.extend(build_findings_all)
            stage_status["build"] = _stage_result(build_findings_all)
            prerequisite_failed = stage_status["build"] != "PASS"
            if any(art.provenance.kind == "built_wheel" for art in rebuilt):
                coverage.clear()
                whl_findings = _run_static_on_extracted(
                    rebuilt,
                    sdk_manifest,
                    verify_index_with_uv=verify_index_with_uv,
                    target_python_version=target_python_version,
                    target_platform=target_platform,
                    find_links=find_links,
                    no_index=no_index,
                    coverage=coverage,
                    enforcement=enforcement,
                    exceptions=exceptions,
                    candidate_origin=candidate_origin,
                    allowed_artifacts=allowed_artifacts,
                )
                all_findings.extend(f for f in whl_findings if f not in all_findings)
                stage_status["static"] = _stage_result(
                    [*static_findings, *whl_findings]
                )
                prerequisite_failed |= stage_status["static"] != "PASS"

        # 真实 wheel 完整安装链校验（直接安装同一份 SHA-256 的受检 .whl，禁 --no-deps，强制 --only-binary :all:）
        if install_deps:
            stage_status["install"] = "NOT_RUN"
        if install_deps and runtime_targets and not prerequisite_failed:
            install_findings: list[Finding] = []
            for idx, art in enumerate(runtime_targets):
                site_dir = build_root / f"site_{idx}"
                try:
                    dep_findings = install_wheel_isolated(
                        art,
                        site_dir,
                        sdk_manifest,
                        target_python_version=target_python_version,
                        target_platform=target_platform,
                        find_links=find_links,
                        no_index=no_index,
                    )
                except OSError as exc:
                    dep_findings = [
                        Finding(
                            "BASE-S03",
                            "TOOL_ERROR",
                            art.meta_location,
                            1,
                            f"无法准备隔离安装：{exc}",
                            "检查候选文件和临时安装目录的访问权限",
                            severity="BLOCKER",
                            owner="environment",
                            plugin_id=art.plugin_id,
                        )
                    ]
                if dep_findings:
                    install_findings.extend(dep_findings)
                else:
                    extra_sites[art.path.as_posix()] = site_dir
            install_findings, _ = apply_policy(
                install_findings, mode=enforcement, exceptions=exceptions
            )
            all_findings.extend(install_findings)
            stage_status["install"] = _stage_result(install_findings)
            prerequisite_failed = stage_status["install"] != "PASS"

        # 硬门 #8：静态任何 BLOCKER/ERROR 失败均禁止进入动态阶段；社区候选在隔离沙箱就位前默认不跑动态
        if not run_runtime:
            runtime_note = "未请求动态检查"
        elif prerequisite_failed:
            runtime_note = "静态检查、构建或安装未通过，已阻断进入动态阶段。"
        elif candidate_origin == "community" and not allow_community_runtime:
            runtime_note = "社区候选未获显式动态执行许可"

        if run_runtime:
            from .runtime_harness import run_runtime_checks

            rt_findings, rt_coverage, skips = run_runtime_checks(
                runtime_targets,
                repo_root=repo_root,
                extra_sites=extra_sites,
                skip_reason=runtime_note,
                enforcement=enforcement,
                exceptions=exceptions,
            )
            for path, rules in rt_coverage.items():
                coverage[path].update(rules)
            all_findings.extend(rt_findings)
            if any(
                not art.is_library and art.path.as_posix() not in skips
                for art in runtime_targets
            ):
                stage_status["runtime"] = _stage_result(rt_findings)
                if skips and stage_status["runtime"] == "PASS":
                    stage_status["runtime"] = "NOT_VERIFIED"
            elif runtime_targets and not skips:
                stage_status["runtime"] = "NOT_APPLICABLE"

    final_findings, blocked = apply_policy(
        all_findings,
        mode=enforcement,
        exceptions=exceptions,
    )

    return ComplianceReport(
        artifacts=[art.path.as_posix() for art in runtime_targets],
        provenance=[art.provenance for art in runtime_targets],
        findings=final_findings,
        stage_status=stage_status,
        rule_coverage=merged_coverage(coverage),
        artifact_coverage=coverage,
        runtime_skips=skips,
        tool_error=any(f.tool_error for f in all_findings),
        candidate_origin=candidate_origin,
        enforcement_mode=enforcement,
        blocked=blocked,
        host_commit=detect_host_commit(repo_root),
        host_core_version=sdk_manifest.host_core_version,
        deferred_slots=deferred_slot_statuses(),
        runtime_note=runtime_note,
    )
