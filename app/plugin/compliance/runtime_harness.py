"""Stage 2 子进程隔离调度器：以最小裁剪环境启动 runtime_worker 验证候选插件。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, get_args

from .models import (
    RUNTIME_RULES,
    EnforcementMode,
    Finding,
    LegacyException,
    StageStatus,
    apply_policy,
)
from .sdk_manifest import ROOT
from .static_packaging import ExtractedArtifact

_WORKER_TIMEOUT_SECONDS = 60
_ALLOWED_ENV_KEYS = {
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
}


def _sanitized_child_env(repo_root: Path, temp_root: Path) -> dict[str, str]:
    """构造最小裁剪子进程环境：剥离账号、密钥、用户配置与无关 AUTO_MAS_* 变量。"""
    env = {k: v for k, v in os.environ.items() if k.upper() in _ALLOWED_ENV_KEYS}
    sdk_src = str((repo_root / "plugins" / "auto_mas_core" / "src").resolve())
    env["PYTHONPATH"] = os.pathsep.join([str(repo_root.resolve()), sdk_src])
    env["AUTO_MAS_ENV"] = "development"
    env["PYTHONUTF8"] = "1"
    env["PYTHONNOUSERSITE"] = "1"
    env["TEMP"] = str(temp_root)
    env["TMP"] = str(temp_root)
    return env


def run_runtime_checks(
    artifacts: list[ExtractedArtifact],
    *,
    repo_root: Path = ROOT,
    extra_sites: dict[str, Path] | None = None,
    skip_reason: str | None = None,
    enforcement: EnforcementMode = "shadow",
    exceptions: list[LegacyException] | None = None,
) -> tuple[list[Finding], dict[str, dict[str, StageStatus]], dict[str, str]]:
    """逐包在独立子进程中执行 Stage 2 动态边界验证，保留逐候选覆盖与未运行原因。"""
    all_findings: list[Finding] = []
    by_artifact: dict[str, dict[str, StageStatus]] = {}
    skips: dict[str, str] = {}
    sites = extra_sites or {}

    for art in artifacts:
        path = art.path.as_posix()
        coverage: dict[str, StageStatus] = dict.fromkeys(RUNTIME_RULES, "NOT_RUN")
        by_artifact[path] = coverage
        reason = skip_reason
        if art.is_library:
            coverage.update(dict.fromkeys(RUNTIME_RULES, "NOT_APPLICABLE"))
            continue
        if not art.provenance.import_name:
            reason = "候选缺少导入名"
        if reason:
            skips[path] = reason
            continue
        plugin_id = art.plugin_id or art.provenance.import_name
        with tempfile.TemporaryDirectory(prefix="mas-compliance-sub-") as tmp_dir:
            tmp_path = Path(tmp_dir)
            payload: dict[str, Any] = {
                "artifact_path": str(art.path.resolve()),
                "plugin_id": plugin_id,
                "import_name": art.provenance.import_name,
                "meta_location": art.meta_location,
                "is_library": art.is_library,
                "extra_site": str(sites[art.path.as_posix()].resolve())
                if art.path.as_posix() in sites
                else None,
            }
            try:
                proc = subprocess.run(
                    [
                        sys.executable,
                        "-B",
                        "-s",
                        "-X",
                        "utf8",
                        "-m",
                        "app.plugin.compliance.runtime_worker",
                    ],
                    input=json.dumps(payload, ensure_ascii=False),
                    cwd=repo_root,
                    env=_sanitized_child_env(repo_root, tmp_path),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=_WORKER_TIMEOUT_SECONDS,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                all_findings.append(
                    Finding(
                        "BASE-R03",
                        "LIFECYCLE_OUTPUT_VIOLATION",
                        art.meta_location,
                        1,
                        f"隔离动态验证子进程超时（>{_WORKER_TIMEOUT_SECONDS}s）",
                        "插件加载与基础生命周期检查必须在限定时间内完成，禁止阻塞事件循环",
                        severity="BLOCKER",
                        plugin_id=plugin_id,
                    )
                )
                coverage["BASE-R03"] = "FAIL"
                continue

            except OSError as exc:
                all_findings.append(
                    Finding(
                        "BASE-R01",
                        "TOOL_ERROR",
                        art.meta_location,
                        1,
                        f"无法启动动态探针：{exc}",
                        "检查子进程环境后重试",
                        owner="environment",
                        plugin_id=plugin_id,
                    )
                )
                coverage["BASE-R01"] = "tool_error"
                continue

            if proc.returncode != 0:
                detail = " | ".join(
                    (proc.stderr or proc.stdout or "").strip().splitlines()[-6:]
                )
                all_findings.append(
                    Finding(
                        "BASE-R01",
                        "LIFECYCLE_OUTPUT_VIOLATION",
                        art.meta_location,
                        1,
                        f"隔离动态验证子进程异常退出（exit={proc.returncode}）：{detail}",
                        "插件在隔离动态边界套件中不得引发进程崩溃或未捕获退出",
                        severity="BLOCKER",
                        actual=detail,
                        plugin_id=plugin_id,
                    )
                )
                coverage["BASE-R01"] = "FAIL"
                continue

            try:
                raw_lines = [line for line in proc.stdout.splitlines() if line.strip()]
                parsed = json.loads(raw_lines[-1])
                results = parsed["rule_coverage"]
                if (
                    not isinstance(results, dict)
                    or not results
                    or any(
                        rule not in coverage or status not in get_args(StageStatus)
                        for rule, status in results.items()
                    )
                ):
                    raise ValueError("动态探针没有返回有效规则覆盖")
                findings = [Finding(**item) for item in parsed["findings"]]
            except (IndexError, KeyError, TypeError, ValueError) as exc:
                all_findings.append(
                    Finding(
                        "BASE-R01",
                        "LIFECYCLE_OUTPUT_VIOLATION",
                        art.meta_location,
                        1,
                        f"隔离动态验证输出被非预期污染，无法解析 JSON：{exc}",
                        "动态边界执行期间请使用宿主日志器而非向 stdout 输出杂乱内容",
                        severity="ERROR",
                        plugin_id=plugin_id,
                    )
                )
                coverage["BASE-R01"] = "FAIL"
                continue

            findings, _ = apply_policy(
                findings, mode=enforcement, exceptions=exceptions
            )
            coverage.update(results)
            failed = {f.rule for f in findings if f.severity != "WARN"}
            for finding in findings:
                if (
                    finding.exempted
                    and finding.rule not in failed
                    and coverage.get(finding.rule) == "FAIL"
                ):
                    coverage[finding.rule] = "PASS"
            all_findings.extend(findings)

    return all_findings, by_artifact, skips
