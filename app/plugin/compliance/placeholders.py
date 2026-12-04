"""Phase 2+ 延期合规检查占位插槽（默认关闭，不阻断一期准入）。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from .models import Finding, StageStatus

DeferredNamespace = Literal["I18N", "SCRIPT", "MIGRATION"]


class ComplianceModuleSlot(Protocol):
    """二期及以上扩展模块的统一挂接契约。"""

    namespace: DeferredNamespace
    default_enabled: bool
    summary: str

    def run_static(self, project: Path) -> list[Finding]: ...


@dataclass(frozen=True)
class DeferredSlot:
    """当前延期模块占位描述。"""

    namespace: DeferredNamespace
    default_enabled: bool
    summary: str

    def run_static(self, project: Path) -> list[Finding]:
        return []


DEFERRED_SLOTS: tuple[DeferredSlot, ...] = (
    DeferredSlot(
        namespace="I18N",
        default_enabled=False,
        summary="插件词表前缀与三语覆盖（待宿主 app/core/i18n.py 单插件异常隔离落地后启用）",
    ),
    DeferredSlot(
        namespace="SCRIPT",
        default_enabled=False,
        summary=(
            "托管脚本适配契约（允许彻底重写 L3/L4 基类，二期仅约束 TaskBase 生命周期、"
            "可取消不吞错、收尾不执行业务、以及宿主调用入口与结果输出契约）"
        ),
    ),
    DeferredSlot(
        namespace="MIGRATION",
        default_enabled=False,
        summary="存量接管专项迁移门禁（对齐 Dot 方案 B：按专项独立状态、脱敏演练、单写事务与可回退备份）",
    ),
)


def deferred_slot_statuses() -> dict[str, StageStatus]:
    """返回二期占位插槽状态字典，明确标记为 SKIPPED_DEFERRED_PHASE。"""
    return {slot.namespace: "SKIPPED_DEFERRED_PHASE" for slot in DEFERRED_SLOTS}
