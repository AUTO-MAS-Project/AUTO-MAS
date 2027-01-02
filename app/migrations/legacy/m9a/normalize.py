"""M9A 受管任务的幂等整理入口。"""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Collection
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.utils import get_logger

if TYPE_CHECKING:
    pass

from .legacy import (
    _dump_interface,
    _has_switch_account,
    _iter_users,
    _project_root_for_detection,
    _read_interface_model,
    _record_settlement,
    _script_label,
    _settle_with_index,
    _user_data_of,
    managed_notice_lines,
)
from .rules import (
    _account_of,
    _InterfaceIndex,
    _load_snapshot,
    _login_mode,
    m9a_logger,
    mfw_interface_missing,
    settle_user_info,
    supports_account_switch,
)

MANAGED_BACKUP_SUFFIX = ".m9a-managed-"

logger = get_logger("数据升级")

MANAGED_BACKUP_KEEP = 3


@dataclass
class ManagedEntriesReport:
    """一次受管任务整理的结果，给启动通知与日志用。"""

    #: 队列里的受管任务被移除的用户。
    cleaned_users: list[str] = dataclass_field(default_factory=list)
    imported_accounts: list[str] = dataclass_field(default_factory=list)
    replaced_accounts: list[str] = dataclass_field(default_factory=list)
    #: 新写了拆分提示的账号（整行文案）。
    split_users: list[str] = dataclass_field(default_factory=list)
    backup_path: Path | None = None

    @property
    def needs_notice(self) -> bool:
        return bool(
            self.cleaned_users
            or self.imported_accounts
            or self.replaced_accounts
            or self.split_users
        )

    def summary_lines(self) -> list[str]:
        return managed_notice_lines(
            cleaned=self.cleaned_users,
            imported=self.imported_accounts,
            replaced=self.replaced_accounts,
            split=self.split_users,
        )

    def notice(self) -> dict[str, Any]:
        lines = self.summary_lines()
        if self.backup_path is not None:
            lines.append(f"整理前的配置已备份为 {self.backup_path.name}")
        return {
            "level": "warning"
            if self.split_users or self.replaced_accounts
            else "info",
            "title": "M9A 任务队列已按新规则整理",
            "lines": lines,
        }


def normalize_m9a_managed_entries(
    script_config_path: Path,
    *,
    registered_types: Collection[str],
    backup_dir: Path | None = None,
    now: datetime | None = None,
) -> ManagedEntriesReport:
    """启动期入口：全部 M9A 用户按 ``managed.py`` 的规则整理一遍，幂等，改了才写盘。

    排在迁移与补救之后、``ScriptConfig.connect()`` 之前（同样改原始 JSON）。读不到 interface
    的脚本这次跳过（视图还没建时下次启动再整理；运行期同一口径，不会跑错）。出错只记日志。
    """

    report = ManagedEntriesReport()
    path = Path(script_config_path)
    backup_dir = backup_dir or path.parent.parent / "backup/migrations"
    if "M9AConfig" not in registered_types or not path.is_file():
        return report
    tmp = path.with_name(f"{path.name}.m9a-normalizing")
    try:
        raw = path.read_bytes()
        if b"M9AConfig" not in raw:
            return report  # 没有 M9A 脚本就不读 interface
        if mfw_interface_missing("M9A 受管任务整理"):
            return report
        from app.utils import io as _utils_io

        data = _utils_io.read_dict_file(path)
        if not isinstance(data, dict) or not normalize_script_config_payload(
            data, report
        ):
            return report
        stamp = (now or datetime.now()).strftime("%Y%m%d%H%M%S")
        backup = backup_dir / f"{path.name}{MANAGED_BACKUP_SUFFIX}{stamp}.bak"
        backup_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, backup)
        report.backup_path = backup
        _prune_managed_backups(backup.parent / path.name)
        _utils_io.write_file(tmp, data, format=path.suffix)
        os.replace(tmp, path)
    except Exception as exc:  # noqa: BLE001 - 整理失败不该挡住启动，运行期照样按规则跑
        m9a_logger.opt(exception=True).warning(
            f"M9A 受管任务整理失败，下次启动再试：{exc}"
        )
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return ManagedEntriesReport()
    for line in report.summary_lines():
        m9a_logger.info(f"M9A 受管任务整理：{line}")
    return report


def _run_resource(model: Any, payload: dict[str, Any]) -> str | None:
    """脚本运行时实际生效的资源：与建运行计划同一个 ``resolve_run_selection``（原始 JSON 版）。"""

    from maafw_interface.runner.run_plan import (
        resolve_run_selection,
    )

    info = payload.get("Info") if isinstance(payload.get("Info"), dict) else {}
    emulator = (
        payload.get("Emulator") if isinstance(payload.get("Emulator"), dict) else {}
    )
    _, resource = resolve_run_selection(
        model,
        configured_controller=str(info.get("Controller") or ""),
        emulator_selected=str(emulator.get("Id") or "-") != "-",
        configured_resource=str(info.get("Resource") or ""),
    )
    return resource


def _prune_managed_backups(path: Path) -> None:
    backups = sorted(
        path.parent.glob(f"{path.name}{MANAGED_BACKUP_SUFFIX}*.bak"),
        key=lambda item: item.name,
    )
    for stale in backups[:-MANAGED_BACKUP_KEEP]:
        try:
            stale.unlink()
        except OSError:
            pass


def normalize_script_config_payload(
    data: dict[str, Any], report: ManagedEntriesReport
) -> bool:
    """对整份 ``ScriptConfig.json`` 字典就地整理全部 M9A 用户；返回有没有改动。"""

    changed = False
    for instance in data.get("order", data.get("instances")) or []:
        if not isinstance(instance, dict) or instance.get("type") != "M9AConfig":
            continue
        uid = str(instance.get("uid") or "")
        payload = data.get("data", data).get(uid)
        user_data = _user_data_of(payload) if isinstance(payload, dict) else None
        if not isinstance(payload, dict) or user_data is None:
            continue
        if not any(
            _load_snapshot((user.get("Task") or {}).get("TaskSnapshot"))
            for user in _iter_users(payload)
        ):
            continue  # 没有一个账号有队列：不必读 interface
        root = _project_root_for_detection(payload, uid)
        model = _read_interface_model(root) if root else None
        index = _InterfaceIndex(_dump_interface(model))
        if model is None or not index.available:
            m9a_logger.info(
                f"M9A 受管任务整理跳过「{_script_label(payload, uid)}」：读不到项目 interface"
            )
            continue
        script_label = _script_label(payload, uid)
        switch_supported = supports_account_switch(
            _run_resource(model, payload), login_mode=_login_mode(payload)
        )
        for user_uid in [
            str(item.get("uid") or "")
            for item in user_data.get("order", user_data.get("instances")) or []
            if isinstance(item, dict)
        ]:
            user = user_data.get("data", user_data).get(user_uid)
            if isinstance(user, dict) and _normalize_user(
                user,
                index,
                supports_switch=switch_supported,
                label=f"{script_label} / {str((user.get('Info') or {}).get('Name') or user_uid[:8])}",
                report=report,
            ):
                changed = True
    return changed


def _normalize_user(
    user: dict[str, Any],
    index: _InterfaceIndex,
    *,
    supports_switch: bool,
    label: str,
    report: ManagedEntriesReport,
) -> bool:
    task = user.get("Task")
    snapshot = (
        _load_snapshot(task.get("TaskSnapshot")) if isinstance(task, dict) else None
    )
    if snapshot is None or not isinstance(task, dict):
        return False
    info = user.get("Info")
    if not isinstance(info, dict):
        info = {}
    settlement = _settle_with_index(snapshot, index, supports_switch=supports_switch)
    change = settle_user_info(
        settlement,
        account=_account_of(info),
        notes=str(info.get("Notes") or ""),
        note_split=True,
    )
    updates = change.updates()
    if not settlement.changed and not updates:
        return False
    if settlement.changed:
        task["TaskSnapshot"] = json.dumps(settlement.snapshot, ensure_ascii=False)
        # 只移除了一个切号、账号已写进「账号」的，「已填进账号」那一行就说清了，不再重复
        only_absorbed_switch = change.account is not None and all(
            _has_switch_account([task_id], index) for task_id in settlement.removed
        )
        if settlement.removed and not only_absorbed_switch:
            report.cleaned_users.append(label)
    if updates:
        user["Info"] = {**info, **updates}
    _record_settlement(
        label,
        settlement,
        change,
        imported=report.imported_accounts,
        replaced=report.replaced_accounts,
        split=report.split_users,
    )
    return True
