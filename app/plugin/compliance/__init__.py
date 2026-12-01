"""AUTO-MAS 插件强制合规检查引擎（一期：基础插件 + 游戏适配 + Web v2 UI）。

双落点共用：
- PR CI 检查：静态零执行（Stage 1）+ 隔离动态边界（Stage 2）
- 开发端运行前环境校验：静态零执行（Stage 1）+ 来源追踪，阻断脏代码进入 import
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath

from .models import (
    ArtifactProvenance,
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
    check_batch_collisions,
    check_dependencies,
    extract_artifact,
)
from .static_ui import check_ui_manifest_and_assets

__all__ = [
    "ArtifactProvenance",
    "ComplianceReport",
    "DEFERRED_SLOTS",
    "Finding",
    "LegacyException",
    "RESERVED_PLUGIN_IDS",
    "inspect_artifact",
    "run_compliance_check",
]


def inspect_artifact(
    project: Path,
    peers: set[str] | None = None,
    *,
    manifest: SdkManifest | None = None,
    release_mode: bool = False,
    verify_index_with_uv: bool = False,
) -> list[Finding]:
    """对单个插件源码目录或 .whl 执行 Stage 1 静态零执行检查。"""
    sdk_manifest = manifest or load_sdk_manifest(ROOT)
    extracted = extract_artifact(project, release_mode=release_mode)
    findings = list(extracted.findings)
    findings.extend(
        check_dependencies(
            extracted,
            sdk_manifest,
            verify_index_with_uv=verify_index_with_uv,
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


def run_compliance_check(
    projects: list[Path],
    *,
    run_runtime: bool = False,
    enforcement: EnforcementMode = "enforce-new",
    trust_level: str = "dev_local_untrusted",
    release_mode: bool = False,
    verify_index_with_uv: bool = False,
    exceptions_file: Path | None = None,
    excluded_local_sources: list[str] | None = None,
    repo_root: Path = ROOT,
) -> ComplianceReport:
    """运行完整的一期合规检查并输出结构化 ComplianceReport。"""
    sdk_manifest = load_sdk_manifest(repo_root)
    extracted_list: list[ExtractedArtifact] = [
        extract_artifact(p, trust_level=trust_level, release_mode=release_mode)
        for p in projects
    ]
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

    has_static_blocker = any(f.severity == "BLOCKER" for f in all_findings)
    stage_status: dict[str, StageStatus] = {
        "static": "FAIL"
        if any(f.severity in {"BLOCKER", "ERROR"} for f in all_findings)
        else "PASS",
        "runtime": "NOT_RUN",
    }

    if run_runtime:
        if has_static_blocker:
            stage_status["runtime"] = "NOT_RUN"
        else:
            from .runtime_harness import run_runtime_checks

            rt_findings = run_runtime_checks(extracted_list)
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
        artifacts=[p.as_posix() for p in projects],
        provenance=[art.provenance for art in extracted_list],
        findings=final_findings,
        stage_status=stage_status,
        enforcement_mode=enforcement,
        blocked=blocked,
        host_commit=detect_host_commit(repo_root),
        deferred_slots=deferred_slot_statuses(),
        excluded_local_sources=list(excluded_local_sources or []),
    )
