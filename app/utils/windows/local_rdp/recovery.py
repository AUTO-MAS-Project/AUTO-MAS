"""RDP 恢复记录与可重复执行的恢复步骤。"""

import json
import stat
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

DIRECTORY_PREFIX = "AUTO-MAS-RDP-"
TERMINAL_STATES = {"completed", "rolled_back"}
PENDING_STATES = {"applying", "rolling_back", "recovery_required"}
MAX_RECORD_BYTES = 1024 * 1024


class StepResult(BaseModel, extra="forbid"):
    status: str = Field(pattern=r"^(ok|failed|blocked)$")
    attempts: int = Field(ge=0)
    error: str | None = None


class RecoveryRecord(BaseModel, extra="ignore"):
    transactionId: UUID | None = None
    state: str = Field(
        pattern=r"^(prepared|applying|completed|rolling_back|recovery_required|rolled_back)$"
    )
    schemaVersion: int = Field(default=1, ge=1, le=4)
    recovery: dict[str, StepResult] = Field(default_factory=dict)

    @model_validator(mode="after")
    def identify_versioned_record(self):
        if self.schemaVersion >= 2 and self.transactionId is None:
            raise ValueError("版本化事务缺少编号")
        return self


def inspect_path(path: Path, *, directory: bool) -> None:
    info = path.lstat()
    attributes = getattr(info, "st_file_attributes", 0)
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (
        attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
        or not expected(info.st_mode)
        or (not directory and info.st_nlink != 1)
    ):
        raise ValueError("事务记录路径不是普通文件或目录")


def load_record(work: Path) -> tuple[UUID, dict, RecoveryRecord]:
    name = work.name.removeprefix(DIRECTORY_PREFIX)
    transaction = UUID(name)
    if work.name != DIRECTORY_PREFIX + str(transaction):
        raise ValueError("事务目录编号无效")
    inspect_path(work, directory=True)
    path = work / "transaction.json"
    inspect_path(path, directory=False)
    with path.open("rb") as stream:
        data = stream.read(MAX_RECORD_BYTES + 1)
    if len(data) > MAX_RECORD_BYTES:
        raise ValueError("事务记录大小超限")
    raw = json.loads(data)
    record = RecoveryRecord.model_validate(raw)
    if record.transactionId not in (None, transaction):
        raise ValueError("事务记录的编号与目录不一致")
    return transaction, raw, record


def pending_recovery(root: Path) -> dict | None:
    """只读发现未完成的旧版或当前事务。仅在唯一记录有效时返回编号。"""
    pending = []
    invalid = 0
    for work in root.iterdir():
        if not work.name.casefold().startswith(DIRECTORY_PREFIX.casefold()):
            continue
        try:
            transaction, _, record = load_record(work)
        except (OSError, ValueError):
            invalid += 1
            continue
        if record.state not in TERMINAL_STATES and record.state != "prepared":
            pending.append((transaction, record))
    if invalid or len(pending) > 1:
        return {
            "state": "manual_review",
            "reason": "invalid_records" if invalid else "multiple_transactions",
            "count": invalid + len(pending),
        }
    if pending:
        transaction, record = pending[0]
        return {
            "state": record.state,
            "transactionId": str(transaction),
            "steps": {
                name: step.model_dump(exclude_none=True)
                for name, step in record.recovery.items()
            },
        }
    return None


class StepBlocked(RuntimeError):
    """恢复条件尚未满足，系统状态需要保持原状。"""


@dataclass(frozen=True)
class RecoveryStep:
    name: str
    verify: Callable[[], bool]
    apply: Callable[[], None]
    requires: tuple[str, ...] = ()
    final_verify: Callable[[], bool] | None = None


def recover_steps(
    raw: dict,
    steps: Iterable[RecoveryStep],
    save: Callable[[dict], None],
    *,
    allow_completed: bool = False,
) -> RecoveryRecord:
    """在事务锁内恢复并复核。调用方预先验证快照、权限及可操作的系统项。"""
    record = RecoveryRecord.model_validate(raw)
    allowed = PENDING_STATES | ({"completed"} if allow_completed else set())
    if record.state not in allowed:
        raise ValueError("当前事务不处于可恢复状态")
    ordered = tuple(steps)
    names: set[str] = set()
    for step in ordered:
        if step.name in names or not names.issuperset(step.requires):
            raise ValueError("恢复步骤重复或依赖顺序无效")
        names.add(step.name)
    if not names or not names.issuperset(record.recovery):
        raise ValueError("恢复步骤不完整")

    def persist() -> None:
        # 保留原始快照和未识别的兼容字段，每一步完成后原子落盘。
        save({**raw, **record.model_dump(mode="json", exclude_none=True)})

    record.state = "rolling_back"
    persist()
    verified: set[str] = set()
    for step in ordered:
        last = record.recovery.get(step.name)
        attempts = last.attempts if last else 0
        try:
            if not step.verify():
                if not verified.issuperset(step.requires):
                    raise StepBlocked("prerequisite")
                attempts += 1
                step.apply()
                if not step.verify():
                    raise RuntimeError("readback")
        except StepBlocked as error:
            result = StepResult(status="blocked", attempts=attempts, error=str(error))
        except Exception as error:
            code = getattr(error, "winerror", None)
            result = StepResult(
                status="failed",
                attempts=attempts,
                error=f"windows_{code}"
                if isinstance(code, int)
                else type(error).__name__,
            )
        else:
            verified.add(step.name)
            result = StepResult(status="ok", attempts=attempts)
        record.recovery[step.name] = result
        persist()

    for step in ordered:
        if step.name not in verified or step.final_verify is None:
            continue
        try:
            confirmed = step.final_verify()
        except Exception:
            confirmed = False
        if not confirmed:
            verified.remove(step.name)
            record.recovery[step.name] = StepResult(
                status="failed",
                attempts=record.recovery[step.name].attempts,
                error="final_readback",
            )
            persist()

    record.state = "rolled_back" if verified == names else "recovery_required"
    persist()
    return record
