"""插件合规检查数据模型、存量豁免与分级策略。"""

from __future__ import annotations

import platform
import re
import subprocess
import tomllib
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Literal

Severity = Literal["BLOCKER", "ERROR", "WARN"]
Owner = Literal["plugin", "host", "environment"]
StageStatus = Literal[
    "PASS",
    "FAIL",
    "tool_error",
    "NOT_APPLICABLE",
    "NOT_RUN",
    "NOT_VERIFIED",
    "SKIPPED_DEFERRED_PHASE",
]
EnforcementMode = Literal["shadow", "enforce-new", "enforce-strict"]
CandidateOrigin = Literal["official", "community"]
ARTIFACT_PAYLOAD_RULE = "BASE-S14"

NON_EXEMPTIBLE_RULES: frozenset[str] = frozenset(
    {
        "BASE-S01",
        "BASE-S02",
        "BASE-S05",
        "BASE-S08",
        "BASE-S13",
        ARTIFACT_PAYLOAD_RULE,
        "GAME-S03",
        "UI-S01",
        "UI-S03",
    }
)


@dataclass(frozen=True)
class Finding:
    """单条可定位、可行动的合规诊断记录。"""

    rule: str
    category: str
    file: str
    line: int
    error: str
    expected: str
    severity: Severity = "ERROR"
    owner: Owner = "plugin"
    actual: str | None = None
    plugin_id: str | None = None
    symbol: str | None = None
    exempted: bool = False

    @property
    def tool_error(self) -> bool:
        return self.category in {"TOOL_ERROR", "DEPENDENCY_CHECK_INCOMPLETE"}

    def __str__(self) -> str:
        tag = f"{self.severity} {self.rule}/{self.category}"
        if self.exempted:
            tag += " EXEMPTED"
        actual_part = f"（实测：{self.actual}）" if self.actual else ""
        return (
            f"{self.file}:{self.line} [{tag}] {self.error}{actual_part}"
            f"；标准规范：{self.expected}（归属：{self.owner}）"
        )


@dataclass(frozen=True)
class ArtifactProvenance:
    """候选插件来源与隔离信息（不签发公开市场凭据）。"""

    path: str
    kind: Literal["local_source", "local_wheel", "built_wheel", "installed_wheel"]
    plugin_id: str | None = None
    package_name: str | None = None
    version: str | None = None
    import_name: str | None = None
    wheel_sha256: str | None = None
    shadowed_installed_wheel: str | None = None
    trust_level: Literal["dev_local_untrusted", "pr_ci_advisory"] = (
        "dev_local_untrusted"
    )
    market_credential: None = None


@dataclass(frozen=True)
class LegacyException:
    """受限存量豁免项（按插件、规则、具体符号与到期日绑定）。"""

    plugin_id: str
    rule: str
    category: str
    symbol: str
    expires_at: date
    reason: str
    tracking_issue: str = ""
    location_hint: str = ""

    def matches(self, finding: Finding, today: date) -> bool:
        if today > self.expires_at:
            return False
        if finding.rule in NON_EXEMPTIBLE_RULES:
            return False
        if finding.plugin_id != self.plugin_id:
            return False
        if finding.rule != self.rule or finding.category != self.category:
            return False
        if not self.symbol or self.symbol == "*" or finding.symbol != self.symbol:
            return False
        if self.location_hint and self.location_hint not in finding.file.replace(
            "\\", "/"
        ):
            return False
        return True


def load_legacy_exceptions(path: Path | None) -> list[LegacyException]:
    """读取受限存量豁免清单；文件不存在时返回空列表。"""
    if path is None:
        return []
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    entries = raw.get("exception", [])
    if not isinstance(entries, list):
        raise ValueError("存量豁免清单的 exception 必须是 [[exception]] 表数组")
    result: list[LegacyException] = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        symbol = str(item.get("symbol") or "").strip()
        if not symbol or "*" in symbol:
            continue
        expires_raw = str(item.get("expires_at") or "").strip()
        if not expires_raw:
            continue
        result.append(
            LegacyException(
                plugin_id=str(item.get("plugin_id") or "").strip(),
                rule=str(item.get("rule_id") or item.get("rule") or "").strip(),
                category=str(
                    item.get("error_category") or item.get("category") or ""
                ).strip(),
                symbol=symbol,
                expires_at=date.fromisoformat(expires_raw),
                reason=str(item.get("reason") or "").strip(),
                tracking_issue=str(item.get("tracking_issue") or "").strip(),
                location_hint=str(item.get("location_hint") or "").strip(),
            )
        )
    return result


def apply_policy(
    findings: list[Finding],
    *,
    mode: EnforcementMode = "enforce-new",
    exceptions: list[LegacyException] | None = None,
    today: date | None = None,
) -> tuple[list[Finding], bool]:
    """按执行档位与存量豁免计算最终诊断与是否阻断。"""
    now = today or date.today()
    rules = exceptions or []
    adjusted: list[Finding] = []
    blocked = False
    for finding in findings:
        if finding.tool_error:
            adjusted.append(finding)
            continue
        matched = (
            mode == "enforce-new"
            and finding.severity == "ERROR"
            and any(exc.matches(finding, now) for exc in rules)
        )
        if matched:
            adjusted.append(
                Finding(
                    rule=finding.rule,
                    category=finding.category,
                    file=finding.file,
                    line=finding.line,
                    error=finding.error,
                    expected=finding.expected,
                    severity="WARN",
                    owner=finding.owner,
                    actual=finding.actual,
                    plugin_id=finding.plugin_id,
                    symbol=finding.symbol,
                    exempted=True,
                )
            )
            continue
        adjusted.append(finding)
        if mode != "shadow" and finding.severity in {"BLOCKER", "ERROR"}:
            blocked = True
    return adjusted, blocked


def platform_tag() -> str:
    """当前解释器与运行平台的规范标签，供验收脚本与合规报告共用。"""
    return (
        f"{platform.python_version()}-{platform.system().lower()}-"
        f"{platform.machine().lower()}"
    )


def detect_host_commit(repo_root: Path) -> str:
    """只读读取当前宿主的完整提交 SHA。"""
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    sha = proc.stdout.strip()
    return (
        sha
        if proc.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", sha)
        else "unknown"
    )


STATIC_RULES = tuple(
    f"{group}-S{i:02}"
    for group, count in (("BASE", 14), ("GAME", 3), ("UI", 4))
    for i in range(1, count + 1)
)

RUNTIME_RULES = (
    *(f"BASE-R{i:02}" for i in range(1, 12)),
    *(f"GAME-R{i:02}" for i in range(1, 14)),
    "UI-R01",
)


def merged_coverage(
    by_artifact: dict[str, dict[str, StageStatus]],
) -> dict[str, StageStatus]:
    """保留每条规则最严重的结果，未核验的候选不能由其他候选代为通过。"""
    order = (
        "NOT_APPLICABLE",
        "SKIPPED_DEFERRED_PHASE",
        "PASS",
        "NOT_VERIFIED",
        "NOT_RUN",
        "tool_error",
        "FAIL",
    )
    result: dict[str, StageStatus] = {}
    for coverage in by_artifact.values():
        for rule, status in coverage.items():
            if rule not in result or order.index(status) > order.index(result[rule]):
                result[rule] = status
    return result


@dataclass
class ComplianceReport:
    """一次合规检查的结构化输出（不含配置正文、密钥或完整环境变量）。"""

    artifacts: list[str]
    provenance: list[ArtifactProvenance]
    findings: list[Finding]
    stage_status: dict[str, StageStatus]
    rule_coverage: dict[str, StageStatus] = field(default_factory=dict)
    candidate_origin: CandidateOrigin = "community"
    enforcement_mode: EnforcementMode = "enforce-new"
    blocked: bool = False
    host_commit: str = "unknown"
    host_core_version: str | None = None
    platform_tag: str = field(default_factory=platform_tag)
    deferred_slots: dict[str, StageStatus] = field(default_factory=dict)
    excluded_local_sources: list[str] = field(default_factory=list)
    runtime_note: str | None = None
    market_credential: None = None

    artifact_coverage: dict[str, dict[str, StageStatus]] = field(default_factory=dict)
    runtime_skips: dict[str, str] = field(default_factory=dict)
    skipped_wheels: list[dict[str, str]] = field(default_factory=list)
    tool_error: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool_error": self.tool_error,
            "artifact_coverage": self.artifact_coverage,
            "skipped_wheels": self.skipped_wheels,
            "runtime_skips": self.runtime_skips,
            "artifacts": self.artifacts,
            "provenance": [asdict(item) for item in self.provenance],
            "findings": [
                {**asdict(item), "tool_error": item.tool_error}
                for item in self.findings
            ],
            "stage_status": dict(self.stage_status),
            "rule_coverage": dict(self.rule_coverage),
            "candidate_origin": self.candidate_origin,
            "enforcement_mode": self.enforcement_mode,
            "blocked": self.blocked,
            "host_commit": self.host_commit,
            "host_core_version": self.host_core_version,
            "platform": self.platform_tag,
            "deferred_slots": dict(self.deferred_slots),
            "excluded_local_sources": list(self.excluded_local_sources),
            "runtime_note": self.runtime_note,
            "market_credential": None,
        }
