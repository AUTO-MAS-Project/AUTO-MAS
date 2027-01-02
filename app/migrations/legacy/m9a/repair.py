"""v5.6.0-beta.1 M9A 迁移缺失项的一次性补救。"""

from __future__ import annotations

import copy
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
    _ACCOUNT_NOW_SWITCHES,
    LEGACY_BACKUP_SUFFIX,
    MigrationReport,
    _has_switch_account,
    _input_defaults,
    _is_legacy_m9a_payload,
    _project_root_for_detection,
    _read_interface_dict,
    _script_label,
    _settle_with_index,
    _truthy,
    _user_data_of,
    managed_notice_lines,
    migrate_legacy_script,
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

REPAIR_MARKER_SUFFIX = ".m9a-repaired"

logger = get_logger("数据升级")

REPAIR_BACKUP_SUFFIX = ".m9a-repair-"


@dataclass
class RepairReport:
    """一次补救的结果，给启动通知与日志用。"""

    restored_inputs: list[str] = dataclass_field(default_factory=list)
    #: 实例文件里恰好一个切号：目标账号找回进了「账号」（``账号（账号 a）``）。
    restored_accounts: list[str] = dataclass_field(default_factory=list)
    #: 上一项里原「账号」非空且不同、被切号账号取代的（``账号（原 c → 现 a）``）。
    replaced_accounts: list[str] = dataclass_field(default_factory=list)
    #: 实例文件里有多个切号：原样补回任务队列，等用户拆分（拆分提示由启动整理写）。
    restored_switches: list[str] = dataclass_field(default_factory=list)
    #: 升级后改过任务列表或「账号」、切号不自动找回的账号（带原来的目标账号）。
    manual_switches: list[str] = dataclass_field(default_factory=list)
    account_switch_users: list[str] = dataclass_field(default_factory=list)
    #: 来源目录与内嵌副本都读不到 interface、没法按备份核对的脚本。
    unchecked_scripts: list[str] = dataclass_field(default_factory=list)
    backup_path: Path | None = None

    @property
    def needs_notice(self) -> bool:
        return bool(
            self.restored_inputs
            or self.restored_accounts
            or self.replaced_accounts
            or self.restored_switches
            or self.manual_switches
            or self.account_switch_users
            or self.unchecked_scripts
        )

    def summary_lines(self) -> list[str]:
        lines: list[str] = []
        if self.restored_inputs:
            lines.append(
                "升级时被清空的输入值（如自定义作战关卡的章节号、关卡号）已按迁移前的备份找回："
                + "、".join(self.restored_inputs)
            )
        if self.restored_accounts:
            lines.append(
                "升级时丢掉的「切换账号」（关闭快速配置时在 M9A 里配的）已找回，"
                "目标账号填进了上方「账号」，由 MAS 自动切换："
                + "、".join(self.restored_accounts)
            )
        lines.extend(
            managed_notice_lines(imported=(), replaced=self.replaced_accounts, split=())
        )
        if self.restored_switches:
            lines.append(
                "升级时丢掉的多个「切换账号」已原样补回任务队列，需要拆成多个账号才能运行"
                "（见「M9A 任务队列已按新规则整理」通知）："
                + "、".join(self.restored_switches)
            )
        if self.manual_switches:
            lines.append(
                "以下用户升级后改过任务列表或「账号」，「切换账号」的目标账号没有自动找回，"
                "需要的话请填进上方「账号」：" + "、".join(self.manual_switches)
            )
        if self.account_switch_users:
            lines.append(
                f"以下用户原先关闭了快速配置，{_ACCOUNT_NOW_SWITCHES}："
                + "、".join(self.account_switch_users)
            )
        if self.unchecked_scripts:
            lines.append(
                "以下脚本读不到项目文件，没能按迁移前的备份核对，请检查自定义作战关卡的"
                "章节号、关卡号与「切换账号」：" + "、".join(self.unchecked_scripts)
            )
        return lines

    def notice(self) -> dict[str, Any]:
        lines = self.summary_lines()
        if self.backup_path is not None:
            lines.append(f"补救前的配置已备份为 {self.backup_path.name}")
        return {
            "level": "warning"
            if self.manual_switches
            or self.account_switch_users
            or self.unchecked_scripts
            or self.replaced_accounts
            or self.restored_switches
            else "info",
            "title": "已找回 M9A 升级时丢掉的设置"
            if self.restored_inputs or self.restored_accounts or self.restored_switches
            else "M9A 升级后请确认设置",
            "lines": lines,
        }


def repair_m9a_migration_losses(
    script_config_path: Path,
    *,
    skip_uids: Collection[str] = (),
    now: datetime | None = None,
) -> RepairReport:
    """启动期入口：按迁移备份补回 v5.6.0-beta.1 迁移丢掉的东西，只做一次。

    那版迁移把等于 interface default 的输入值一律清空（自定义作战关卡的章节号 2、关卡号 6
    也在内），还把实例文件里勾选的「切换账号」当成首尾任务剔掉了。原料还在
    ``ScriptConfig.json.m9a-legacy-*.bak`` 里，补法见 ``repair_script_config_payload``。

    必须排在 ``migrate_legacy_m9a_scripts`` 之后、``ScriptConfig.connect()`` 之前；``skip_uids``
    传这次启动刚迁过的脚本，它们用的就是修好的迁移，通知也已经发过。没有迁移备份就什么都
    不做；看过备份就留标记，哪怕这次没东西可补。出错只记日志，下次启动再试。
    """

    report = RepairReport()
    path = Path(script_config_path)
    marker = path.with_name(f"{path.name}{REPAIR_MARKER_SUFFIX}")
    if marker.exists() or not path.is_file():
        return report
    failed_prefix = f"{path.name}{LEGACY_BACKUP_SUFFIX}failed-"
    backups = sorted(
        (
            item
            for item in path.parent.glob(f"{path.name}{LEGACY_BACKUP_SUFFIX}*.bak")
            if not item.name.startswith(failed_prefix)
        ),
        key=lambda item: item.name,
        reverse=True,
    )
    if not backups:
        return report
    if mfw_interface_missing("M9A 迁移补救"):
        return report

    tmp = path.with_name(f"{path.name}.m9a-repairing")
    try:
        data = json.loads(path.read_text(encoding="utf-8").removeprefix("\ufeff"))
        legacy_scripts = {
            uid: payload
            for uid, payload in _collect_legacy_scripts(backups).items()
            if uid not in skip_uids
        }
        changed = isinstance(data, dict) and repair_script_config_payload(
            data, legacy_scripts, report
        )
        stamp = now or datetime.now()
        if changed:
            backup = path.with_name(
                f"{path.name}{REPAIR_BACKUP_SUFFIX}{stamp.strftime('%Y%m%d%H%M%S')}.bak"
            )
            shutil.copyfile(path, backup)
            report.backup_path = backup
            tmp.write_text(
                json.dumps(data, ensure_ascii=False, indent=4), encoding="utf-8"
            )
            os.replace(tmp, path)
        marker.write_text(
            json.dumps(
                {
                    "repairedAt": stamp.isoformat(timespec="seconds"),
                    "lines": report.summary_lines(),
                },
                ensure_ascii=False,
                indent=4,
            ),
            encoding="utf-8",
        )
    except Exception as exc:  # noqa: BLE001 - 补救失败不该挡住启动
        m9a_logger.opt(exception=True).warning(f"M9A 迁移补救失败，下次启动再试：{exc}")
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return RepairReport()
    for line in report.summary_lines():
        m9a_logger.info(f"M9A 迁移补救：{line}")
    return report


def _collect_legacy_scripts(backups: list[Path]) -> dict[str, dict[str, Any]]:
    """从新到旧读迁移备份，每个 M9A 脚本取最新一份迁移前的旧数据块。"""

    legacy: dict[str, dict[str, Any]] = {}
    for backup in backups:
        try:
            content = json.loads(
                backup.read_text(encoding="utf-8").removeprefix("\ufeff")
            )
        except (OSError, ValueError):
            continue
        if not isinstance(content, dict):
            continue
        for instance in content.get("instances") or []:
            if not isinstance(instance, dict) or instance.get("type") != "M9AConfig":
                continue
            uid = str(instance.get("uid") or "")
            payload = content.get(uid)
            if (
                uid not in legacy
                and isinstance(payload, dict)
                and _is_legacy_m9a_payload(payload)
            ):
                legacy[uid] = payload
    return legacy


def repair_script_config_payload(
    data: dict[str, Any],
    legacy_scripts: dict[str, dict[str, Any]],
    report: RepairReport,
) -> bool:
    """按迁移前的旧数据块就地补 ``data``，返回有没有改动。

    用修好的迁移把旧数据块重算一遍当答案，逐个账号与现状比，只动两类地方：

    1. input 字段：答案里的值等于 interface default（beta.1 就是清的这种）、现状是空的 → 填回；
       用户升级后自己填过的不动。
    2. 「切换账号」：答案里有、现状一个都没有 → 按 ``managed.py`` 的规则落地：恰好一个有效切号
       就把目标账号填进「账号」（不回队列）；多个（官服）时现状的任务顺序恰好等于答案去掉切号，
       才按答案原位补回队列等用户拆分。用户升级后改过「账号」，或多个切号时调过顺序、增删过
       任务，就不猜，提醒用户自己填。
    """

    changed = False
    for instance in data.get("instances") or []:
        if not isinstance(instance, dict) or instance.get("type") != "M9AConfig":
            continue
        uid = str(instance.get("uid") or "")
        payload = data.get(uid)
        legacy = legacy_scripts.get(uid)
        user_data = _user_data_of(payload) if isinstance(payload, dict) else None
        if legacy is None or user_data is None:
            continue
        script_label = _script_label(payload, uid)
        # 用迁移当时读的来源目录重算，答案才和那版的输出逐项对得上；来源目录删了就退到副本
        # （副本里也有 interface 与原生来源用的 config/instances）
        root = _project_root_for_detection(legacy, uid, prefer_source=True)
        index = _InterfaceIndex(_read_interface_dict(root) if root else None)
        if root is None or not index.available:
            report.unchecked_scripts.append(script_label)  # 认不出 default 与切号，不猜
            continue
        answer_source = copy.deepcopy(legacy)
        if isinstance(answer_source.get("Info"), dict):
            answer_source["Info"]["Path"] = str(root)
        # 切号不在答案里落地：要拿「那版本该留下什么切号」和现状比
        answer = migrate_legacy_script(
            answer_source, MigrationReport(), script_uid=uid, settle_switches=False
        )
        answer_users = _user_data_of(answer) or {}
        legacy_users = _user_data_of(legacy) or {}
        supports_switch = supports_account_switch(
            (payload.get("Info") or {}).get("Resource"), login_mode=_login_mode(payload)
        )
        for user_uid, user in user_data.items():
            answer_user = answer_users.get(user_uid)
            if not isinstance(user, dict) or not isinstance(answer_user, dict):
                continue
            info = user.get("Info") if isinstance(user.get("Info"), dict) else {}
            legacy_info = (legacy_users.get(user_uid) or {}).get("Info") or {}
            label = f"{script_label} / {str(info.get('Name') or user_uid[:8])}"
            account = _account_of(info)
            # 升级后自己填了别的「账号」：补回实例文件里的切号会压过它，交给用户决定
            account_changed = account != _account_of(legacy_info)
            answer_snapshot = _load_snapshot(
                (answer_user.get("Task") or {}).get("TaskSnapshot")
            )
            if _repair_user_snapshot(
                user,
                answer_user,
                index,
                keep_account=bool(account and account_changed),
                supports_switch=supports_switch,
                label=label,
                report=report,
            ):
                changed = True

            # 旧版不读的「账号」beta.1 起被拿去切号了，补一句提醒（判据同迁移）；升级后
            # 自己改过账号的，是有意要切，不提醒；实例文件里本来就配了切号的，「账号」
            # 已经是（或该是）那个切号的目标账号，也不提醒
            if (
                supports_switch
                and _truthy(info.get("Status", True))
                and account
                and not account_changed
                and not _truthy(legacy_info.get("IfQuickConfig", True))
                and not _has_switch_account(
                    list((answer_snapshot or {}).get("taskOrder") or []), index
                )
            ):
                report.account_switch_users.append(label)
    return changed


def _repair_user_snapshot(
    user: dict[str, Any],
    answer_user: dict[str, Any],
    index: _InterfaceIndex,
    *,
    keep_account: bool,
    supports_switch: bool,
    label: str,
    report: RepairReport,
) -> bool:
    """单个账号的两类补救；队列有改动就写回 ``user`` 的 ``Task.TaskSnapshot``，账号写 ``Info``。

    ``keep_account`` 为真（用户升级后自己改了「账号」）时切号不自动找回，只提醒。
    """

    task = user.get("Task")
    current = (
        _load_snapshot(task.get("TaskSnapshot")) if isinstance(task, dict) else None
    )
    answer = _load_snapshot((answer_user.get("Task") or {}).get("TaskSnapshot"))
    if current is None or answer is None or not isinstance(task, dict):
        return False
    current_options = current.setdefault("taskOptions", {})
    answer_options = answer.get("taskOptions") or {}
    if not isinstance(current_options, dict) or not isinstance(answer_options, dict):
        return False

    # 一、被清空的 input 字段
    restored = False
    for task_id, answer_task_options in answer_options.items():
        current_task_options = current_options.get(task_id)
        if not isinstance(answer_task_options, dict) or not isinstance(
            current_task_options, dict
        ):
            continue
        for option_name, answer_value in answer_task_options.items():
            current_value = current_task_options.get(option_name)
            if not isinstance(answer_value, dict) or not isinstance(
                current_value, dict
            ):
                continue
            defaults = _input_defaults(index.options.get(option_name))
            for field_name, text in answer_value.items():
                if (
                    text
                    and text == defaults.get(field_name)
                    and not current_value.get(field_name)
                ):
                    current_value[field_name] = text
                    restored = True
    if restored:
        report.restored_inputs.append(label)

    # 二、被剔掉的切换账号：按 managed.py 落地——一个进「账号」，多个（官服）原样回队列
    switched = False
    account_restored = False
    answer_order = [str(task_id) for task_id in answer.get("taskOrder") or []]
    switch_ids = [
        task_id for task_id in answer_order if _has_switch_account([task_id], index)
    ]
    current_order = current.get("taskOrder")
    if (
        switch_ids
        and isinstance(current_order, list)
        and not _has_switch_account(current_order, index)
    ):
        settlement = _settle_with_index(answer, index, supports_switch=supports_switch)
        accounts = [
            str(value)
            for task_id in switch_ids
            for option_value in (answer_options.get(task_id) or {}).values()
            if isinstance(option_value, dict)
            for value in option_value.values()
            if str(value).strip()
        ]
        manual_line = (
            f"{label}（原目标账号：{'、'.join(accounts)}）" if accounts else label
        )
        if settlement.account:
            if keep_account:
                report.manual_switches.append(manual_line)
            else:
                info = user.get("Info")
                if not isinstance(info, dict):
                    info = user["Info"] = {}
                change = settle_user_info(
                    settlement,
                    account=_account_of(info),
                    notes=str(info.get("Notes") or ""),
                    note_split=False,
                )
                if change.account is not None:  # 「账号」已经是它就没什么可找回的
                    info.update(change.updates())
                    if change.replaced_account:
                        report.replaced_accounts.append(
                            f"{label}（原 {change.replaced_account} → 现 {settlement.account}）"
                        )
                    report.restored_accounts.append(
                        f"{label}（账号 {settlement.account}）"
                    )
                    account_restored = True
        elif settlement.split_accounts:
            if not keep_account and current_order == [
                task_id for task_id in answer_order if task_id not in switch_ids
            ]:
                current["taskOrder"] = answer_order
                checked = current.setdefault("taskChecked", {})
                for task_id in switch_ids:
                    checked[task_id] = True
                    if task_id in answer_options:
                        current_options[task_id] = answer_options[task_id]
                report.restored_switches.append(label)
                switched = True
            else:
                report.manual_switches.append(manual_line)
        # 没有有效切号（没勾或账号空）、或多个切号但资源不是官服（从来没生效过）：无可找回

    if restored or switched:
        task["TaskSnapshot"] = json.dumps(current, ensure_ascii=False)
    return restored or switched or account_restored
