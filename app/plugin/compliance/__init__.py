"""AUTO-MAS 插件强制合规检查引擎（一期：基础插件 + 游戏适配 + Web v2 UI）。

双落点共用：
- PR CI 检查：静态零执行（Stage 1）→ 可选构建实际 wheel 与完整依赖安装 → 独立子进程动态边界（Stage 2）
- 开发端运行前环境校验：静态零执行（Stage 1）+ 统一开发白名单与来源追踪，坏候选只拦自己不拖死整个 dev
"""

from __future__ import annotations

import importlib.metadata as importlib_metadata
import tempfile
from pathlib import Path, PurePosixPath

from .models import (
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
)
from .placeholders import DEFERRED_SLOTS, deferred_slot_statuses
from .sdk_manifest import ROOT, SdkManifest, load_sdk_manifest
from .static_ast import check_python_file
from .static_packaging import (
    RESERVED_PLUGIN_IDS,
    ExtractedArtifact,
    build_wheel_isolated,
    check_batch_collisions,
    check_dependencies,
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


def _run_static_on_extracted(
    extracted_list: list[ExtractedArtifact],
    sdk_manifest: SdkManifest,
    *,
    verify_index_with_uv: bool = False,
    target_python_version: str | None = None,
    find_links: list[Path] | None = None,
    no_index: bool = False,
) -> list[Finding]:
    all_roots = {r for art in extracted_list for r in art.roots}
    all_findings: list[Finding] = []
    all_findings.extend(check_batch_collisions(extracted_list))

    seen_game_keys: dict[str, str] = {}
    for art in extracted_list:
        all_findings.extend(art.findings)
        all_findings.extend(
            check_dependencies(
                art,
                sdk_manifest,
                verify_index_with_uv=verify_index_with_uv,
                target_python_version=target_python_version,
                find_links=find_links,
                no_index=no_index,
            )
        )
        peer_set = all_roots - art.roots
        for rel_name in sorted(art.files):
            if rel_name.endswith(".py"):
                is_root_init = len(
                    PurePosixPath(rel_name).parts
                ) == 2 and rel_name.endswith("/__init__.py")
                py_findings, game_keys = check_python_file(
                    art.prefix + rel_name,
                    art.files[rel_name],
                    is_package_root=is_root_init,
                    is_library=art.is_library,
                    manifest=sdk_manifest,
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
                all_findings.extend(
                    check_ui_manifest_and_assets(
                        art.files,
                        rel_name,
                        prefix=art.prefix,
                        plugin_id=art.plugin_id,
                    )
                )
    return all_findings


def inspect_artifact(
    project: Path,
    peers: set[str] | None = None,
    *,
    manifest: SdkManifest | None = None,
    release_mode: bool = False,
    verify_index_with_uv: bool = False,
    target_python_version: str | None = None,
) -> list[Finding]:
    """对单个插件源码目录或 .whl 执行 Stage 1 静态零执行检查。"""
    sdk_manifest = manifest or load_sdk_manifest(ROOT, production=release_mode)
    extracted = extract_artifact(project, release_mode=release_mode)
    findings = list(extracted.findings)
    findings.extend(
        check_dependencies(
            extracted,
            sdk_manifest,
            verify_index_with_uv=verify_index_with_uv,
            target_python_version=target_python_version,
        )
    )
    peer_set = (peers or set()) - extracted.roots
    for rel_name in sorted(extracted.files):
        if rel_name.endswith(".py"):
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
    return apply_policy(raw_findings, mode=enforcement, exceptions=exceptions)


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
    find_links: list[Path] | None = None,
    no_index: bool = False,
    exceptions_file: Path | None = None,
    excluded_local_sources: list[str] | None = None,
    repo_root: Path = ROOT,
) -> ComplianceReport:
    """运行完整的一期合规检查并输出结构化 ComplianceReport。"""
    sdk_manifest = load_sdk_manifest(repo_root, production=release_mode)
    extracted_list: list[ExtractedArtifact] = [
        extract_artifact(p, trust_level=trust_level, release_mode=release_mode)
        for p in projects
    ]
    all_findings = _run_static_on_extracted(
        extracted_list,
        sdk_manifest,
        verify_index_with_uv=verify_index_with_uv,
        target_python_version=target_python_version,
        find_links=find_links,
        no_index=no_index,
    )

    static_failed = any(f.severity in {"BLOCKER", "ERROR"} for f in all_findings)
    stage_status: dict[str, StageStatus] = {
        "static": "FAIL" if static_failed else "PASS",
        "runtime": "NOT_RUN",
    }
    rule_coverage: dict[str, StageStatus] = {}
    runtime_note: str | None = None

    with tempfile.TemporaryDirectory(prefix="mas-compliance-wheels-") as build_tmp:
        build_root = Path(build_tmp)
        runtime_targets = extracted_list
        extra_sites: dict[str, Path] = {}

        # 只读扫描与隔离构建分离：社区源码默认禁止执行任意 PEP 517 构建后端，除非显式 --allow-source-build
        if build_wheels and not static_failed:
            rebuilt: list[ExtractedArtifact] = []
            for idx, art in enumerate(extracted_list):
                if art.path.is_dir():
                    if candidate_origin == "community" and not allow_source_build:
                        all_findings.append(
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
                        static_failed = True
                        rebuilt.append(art)
                        continue
                    whl_path, build_findings = build_wheel_isolated(
                        art.path, build_root / f"wheel_{idx}"
                    )
                    if build_findings or whl_path is None:
                        all_findings.extend(build_findings)
                        static_failed = True
                        rebuilt.append(art)
                        continue
                    whl_art = extract_artifact(
                        whl_path, trust_level=trust_level, release_mode=release_mode
                    )
                    whl_art.provenance = ArtifactProvenance(
                        path=whl_art.provenance.path,
                        kind="built_wheel",
                        plugin_id=whl_art.provenance.plugin_id,
                        package_name=whl_art.provenance.package_name,
                        version=whl_art.provenance.version,
                        import_name=whl_art.provenance.import_name,
                        wheel_sha256=whl_art.provenance.wheel_sha256,
                        trust_level=whl_art.provenance.trust_level,
                    )
                    rebuilt.append(whl_art)
                else:
                    rebuilt.append(art)
            if not static_failed:
                whl_findings = _run_static_on_extracted(
                    rebuilt,
                    sdk_manifest,
                    verify_index_with_uv=verify_index_with_uv,
                    target_python_version=target_python_version,
                    find_links=find_links,
                    no_index=no_index,
                )
                all_findings.extend(whl_findings)
                if any(f.severity in {"BLOCKER", "ERROR"} for f in whl_findings):
                    static_failed = True
                runtime_targets = rebuilt
            stage_status["static"] = "FAIL" if static_failed else "PASS"

        # 真实 wheel 完整安装链校验（直接安装同一份 SHA-256 的受检 .whl，禁 --no-deps，强制 --only-binary :all:）
        if install_deps and not static_failed:
            for idx, art in enumerate(runtime_targets):
                site_dir = build_root / f"site_{idx}"
                dep_findings = install_wheel_isolated(
                    art,
                    site_dir,
                    sdk_manifest,
                    target_python_version=target_python_version,
                    find_links=find_links,
                    no_index=no_index,
                )
                if dep_findings:
                    all_findings.extend(dep_findings)
                    static_failed = True
                else:
                    extra_sites[art.path.as_posix()] = site_dir
            stage_status["static"] = "FAIL" if static_failed else "PASS"

        # 硬门 #8：静态任何 BLOCKER/ERROR 失败均禁止进入动态阶段；社区候选在隔离沙箱就位前默认不跑动态
        if run_runtime:
            if static_failed:
                stage_status["runtime"] = "NOT_RUN"
                runtime_note = "静态检查或真实 wheel 安装未通过，已阻断进入动态阶段（禁止加载违约候选）。"
            elif candidate_origin == "community" and not allow_community_runtime:
                stage_status["runtime"] = "NOT_RUN"
                runtime_note = (
                    "社区候选在 OS/容器级强隔离沙箱就位前默认关闭动态执行；"
                    "仅已完成 Stage 1 静态检查与（若开启）二进制 wheel 安装校验。"
                )
            else:
                from .runtime_harness import run_runtime_checks

                rt_findings, rule_coverage = run_runtime_checks(
                    runtime_targets,
                    repo_root=repo_root,
                    extra_sites=extra_sites,
                )
                all_findings.extend(rt_findings)
                stage_status["runtime"] = (
                    "FAIL"
                    if any(f.severity in {"BLOCKER", "ERROR"} for f in rt_findings)
                    else "PASS"
                )

    exceptions = load_legacy_exceptions(exceptions_file)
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
        rule_coverage=rule_coverage,
        candidate_origin=candidate_origin,
        enforcement_mode=enforcement,
        blocked=blocked,
        host_commit=detect_host_commit(repo_root),
        host_core_version=sdk_manifest.host_core_version,
        deferred_slots=deferred_slot_statuses(),
        excluded_local_sources=list(excluded_local_sources or []),
        runtime_note=runtime_note,
    )
