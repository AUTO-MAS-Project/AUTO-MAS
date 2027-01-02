"""M9A 迁移、补救与受管任务整理共用的规则、快照与界面索引。"""

from __future__ import annotations

import importlib.util
import json
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import TYPE_CHECKING, Any

from app.config.fields.encrypted import EncryptedValue
from app.utils import get_logger

if TYPE_CHECKING:
    pass

logger = get_logger("数据升级")


STARTUP_ENTRY = "StartUp"
SWITCH_ACCOUNT_ENTRY = "SwitchAccount"
CLOSE_ENTRY = "Close1999"
#: 由 MAS 控制、不许留在账号队列里的三类任务（按 entry）。
MANAGED_ENTRIES = frozenset({STARTUP_ENTRY, SWITCH_ACCOUNT_ENTRY, CLOSE_ENTRY})
OFFICIAL_RESOURCE_NAME = "官服"
#: ``Run.LoginMode`` 的两种取值；``Mas`` 表示 B 服登录由 MAS 完成（见 ``login.py``）。
LOGIN_MODE_PROJECT = "Project"
LOGIN_MODE_MAS = "Mas"
#: 写进用户备注的前缀，备注里有同一句就不再追加（启动整理幂等靠它）。
NOTE_TAG = "[M9A]"
_EMPTY_NOTES = ("", "无")


def supports_account_switch(
    resource: str | None, *, login_mode: str | None = None
) -> bool:
    """这个资源下 M9A 的切号任务能不能跑。

    官服沿用原有规则；``Run.LoginMode`` 为 ``Mas`` 时登录（含选号）由 MAS 完成，
    切号任务不再下发，队列里残留的切号按「资源不支持切号」的既有规则处理。
    """

    if str(login_mode or "").strip() == LOGIN_MODE_MAS:
        return False
    return str(resource or "").strip() == OFFICIAL_RESOURCE_NAME


class M9ASplitRequiredError(ValueError):
    """账号队列里有多个有效切号：M9A 一个账号对应一个账号，要先拆成多个账号。"""


def split_message(accounts: list[str]) -> str:
    """多个切号要拆用户的那句话；用户备注、启动通知、运行日志都用它。"""

    count = len(accounts)
    return (
        f"该账号队列里有 {count} 个切换账号（账号 {'、'.join(accounts)}），"
        f"M9A 一个账号对应一个账号，请拆成 {count} 个账号"
        "（每个账号在上方「账号」填一个）后才能正常运行"
    )


def replaced_account_note(old: str, new: str) -> str:
    return f"{NOTE_TAG} 原「账号」{old} 已换成队列里切换账号的目标账号 {new}"


def append_note(notes: str, message: str) -> str:
    """备注里追加一句；原来是空或「无」就直接换成这句。"""

    text = str(notes or "").strip()
    return message if text in _EMPTY_NOTES else f"{text} {message}"


@dataclass
class Settlement:
    """一份快照按规则整理后的结果。"""

    snapshot: dict[str, Any]
    changed: bool = False
    #: 移除的任务实例 id（队列顺序）。
    removed: list[str] = dataclass_field(default_factory=list)
    #: 恰好一个有效切号时要进 ``Info.Id`` 的账号；否则为空。
    account: str = ""
    #: 有效切号 ≥ 2 且保留在队列里时，各自的账号（队列顺序）。
    split_accounts: list[str] = dataclass_field(default_factory=list)


def settle_snapshot(
    snapshot: dict[str, Any],
    *,
    entry_of: Callable[[str], str],
    account_of: Callable[[str, Any], str],
    supports_switch: bool,
) -> Settlement:
    """按模块说明的规则整理一份 ``{taskOrder, taskChecked, taskOptions}``，不改入参。

    ``entry_of(task_id)`` 给出实例的 entry（重复实例 id 由调用方还原成任务名）；
    ``account_of(task_id, 该实例的选项)`` 给出切号实例的目标账号；
    ``supports_switch`` 见 :func:`supports_account_switch`。
    """

    order = [str(task_id) for task_id in snapshot.get("taskOrder") or []]
    raw_checked = snapshot.get("taskChecked")
    checked = raw_checked if isinstance(raw_checked, dict) else {}
    raw_options = snapshot.get("taskOptions")
    options = raw_options if isinstance(raw_options, dict) else {}

    switches: list[tuple[str, str]] = []  # (实例 id, 账号) —— 只收有效切号
    for task_id in order:
        if entry_of(task_id) != SWITCH_ACCOUNT_ENTRY:
            continue
        if not checked.get(task_id, False):
            continue  # 与运行期同一口径：taskChecked 里没有的算没勾
        account = str(account_of(task_id, options.get(task_id)) or "").strip()
        if account:
            switches.append((task_id, account))

    keep_switches = supports_switch and len(switches) >= 2
    removed = [
        task_id
        for task_id in order
        if entry_of(task_id) in MANAGED_ENTRIES
        and not (keep_switches and entry_of(task_id) == SWITCH_ACCOUNT_ENTRY)
    ]
    removed_set = set(removed)
    kept_order = [task_id for task_id in order if task_id not in removed_set]
    kept_set = set(kept_order)

    def keep_key(task_id: Any) -> bool:
        key = str(task_id)
        if key in removed_set:
            return False
        # 不在队列里的孤儿键：受管任务的一并清掉（保留态的切号都在队列里）
        return key in kept_set or entry_of(key) not in MANAGED_ENTRIES

    new_checked = {key: value for key, value in checked.items() if keep_key(key)}
    new_options = {key: value for key, value in options.items() if keep_key(key)}
    raw_schedules = snapshot.get("taskSchedules")
    schedules = raw_schedules if isinstance(raw_schedules, dict) else {}
    # 运行日只认整理后队列里的实例，每次都剪：实例 id 以后可能被重新入队（首份就是裸任务名），
    # 不在队列里的旧限制不能跟着回来
    new_schedules = {
        key: value for key, value in schedules.items() if str(key) in kept_set
    }
    changed = (
        bool(removed)
        or new_checked != checked
        or new_options != options
        or new_schedules != schedules
    )

    settled = dict(snapshot)
    if changed:
        settled["taskOrder"] = kept_order
        settled["taskChecked"] = new_checked
        settled["taskOptions"] = new_options
        # 实例显示名跟着实例走：移出队列的受管任务连同它一起清掉，其余原样保留；
        # 清完一条不剩就不写这个键（与前端一致，没有显示名 / 运行日的快照不带空表）
        raw_labels = snapshot.get("taskLabels")
        if isinstance(raw_labels, dict):
            kept_labels = {
                key: value
                for key, value in raw_labels.items()
                if str(key) not in removed_set
            }
            if kept_labels:
                settled["taskLabels"] = kept_labels
            else:
                settled.pop("taskLabels", None)
        if new_schedules:
            settled["taskSchedules"] = new_schedules
        else:
            settled.pop("taskSchedules", None)
    return Settlement(
        snapshot=settled,
        changed=changed,
        removed=removed,
        account=switches[0][1] if len(switches) == 1 else "",
        split_accounts=[account for _, account in switches] if keep_switches else [],
    )


@dataclass
class InfoChange:
    """整理结果落到账号 ``Info`` 上的改动。"""

    account: str | None = None
    notes: str | None = None
    #: 被队列里的切号账号取代的原「账号」（没有取代就是空串）。
    replaced_account: str = ""
    #: 这次新写进备注的拆分提示（备注里已经有同一句就是空串）。
    split_note: str = ""

    def updates(self) -> dict[str, str]:
        result: dict[str, str] = {}
        if self.account is not None:
            result["Id"] = self.account
        if self.notes is not None:
            result["Notes"] = self.notes
        return result


def settle_user_info(
    settlement: Settlement,
    *,
    account: str,
    notes: str,
    note_split: bool,
) -> InfoChange:
    """整理结果对 ``Info.Id`` / ``Info.Notes`` 的改动；``note_split`` 为假时不写拆分提示。"""

    change = InfoChange()
    current_account = str(account or "").strip()
    current_notes = str(notes or "")
    if settlement.account and settlement.account != current_account:
        change.account = settlement.account
        if current_account:
            change.replaced_account = current_account
            current_notes = append_note(
                current_notes,
                replaced_account_note(current_account, settlement.account),
            )
            change.notes = current_notes
    if settlement.split_accounts and note_split:
        message = f"{NOTE_TAG} {split_message(settlement.split_accounts)}"
        if message not in current_notes:
            change.split_note = message
            change.notes = append_note(current_notes, message)
    return change


def effective_switch_accounts(
    task_ids: Iterable[str],
    task_options: dict[str, Any],
    *,
    entry_of: Callable[[str], str],
    account_of: Callable[[str, Any], str],
) -> list[str]:
    """运行期的勾选列表里有效切号的账号（队列顺序）。"""

    accounts: list[str] = []
    for task_id in task_ids:
        if entry_of(task_id) != SWITCH_ACCOUNT_ENTRY:
            continue
        account = str(account_of(task_id, task_options.get(task_id)) or "").strip()
        if account:
            accounts.append(account)
    return accounts


def first_text_value(value: Any) -> str:
    """input 选项的值里第一个非空字符串（找不到约定字段时的兜底）。"""

    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        for item in value.values():
            text = first_text_value(item)
            if text:
                return text
    return ""


# ── 旧 M9A 配置迁移与修复 ──

# 宿主启动时（``app.core.config.manager``）就导入本模块；MFW 解析库只在真的要迁移 / 整理
# M9A 托管时才在函数里现导入，没有 M9A 托管的启动不碰它（解析库以后不在宿主里）。

m9a_logger = get_logger("M9A 迁移")


def mfw_interface_missing(stage: str) -> bool:
    """MFW 解析库（``maafw_interface``，随 MFW 插件装进插件环境）不在时记一条提示，调用方这次跳过。"""

    if importlib.util.find_spec("maafw_interface") is not None:
        return False
    m9a_logger.warning(
        f"{stage}这次跳过：没找到 MFW 解析库 maafw_interface（随 M9A 插件一起安装），"
        "装好插件后重启会再做"
    )
    return True


# 旧版 M9A 专项按名字记任务；名字随版本变过（「每日心相」→「每日心相（意志解析）」），
# 迁移时按 entry 反查。这张表只服务迁移与无 interface 降级，运行期不用。
LEGACY_ENTRY_ALIASES: dict[str, str] = {
    "每日心相（意志解析）": "Psychube",
    "每日心相": "Psychube",
    "自动深眠": "Limbo",
    "自动醒梦": "Lucidscape",
    "启动游戏": STARTUP_ENTRY,
    "关闭游戏": CLOSE_ENTRY,
    "切换账号": SWITCH_ACCOUNT_ENTRY,
}
# 没有 interface 可查时（迁移的降级路径）按 v4.9 的名字兜底。
FALLBACK_TASK_NAMES: dict[str, str] = {
    "Psychube": "每日心相（意志解析）",
    "Limbo": "自动深眠",
    "Lucidscape": "自动醒梦",
    STARTUP_ENTRY: "启动游戏",
    CLOSE_ENTRY: "关闭游戏",
    SWITCH_ACCOUNT_ENTRY: "切换账号",
}


def resolve_task_instance_name(task_id: str, valid_task_names: Collection[str]) -> str:
    """解析库同名函数（重复实例 id 还原成任务名），用到时才导入。"""

    from maafw_interface.interface.models import (
        resolve_task_instance_name as resolve,
    )

    return resolve(task_id, valid_task_names)


def _account_of(info: dict) -> str:
    """读取账号：旧版存 ``Account``，新版存加密的 ``Id``，两种都认。"""

    raw = info.get("Id") or info.get("Account") or ""
    text = raw.plaintext() if isinstance(raw, EncryptedValue) else str(raw)
    return text.strip()


class _InterfaceIndex:
    """迁移要问 interface 的几件事：entry → 任务名、任务名集合、选项定义、资源名。"""

    def __init__(self, interface: dict[str, Any] | None) -> None:
        self.available = bool(interface)
        self.task_by_name: dict[str, dict[str, Any]] = {}
        self.name_by_entry: dict[str, str] = {}
        self.options: dict[str, dict[str, Any]] = {}
        self.resources: list[str] = []
        self.adb_controller: str = ""
        if not interface:
            return
        for task in interface.get("task") or []:
            if not isinstance(task, dict) or not task.get("name"):
                continue
            name = str(task["name"])
            self.task_by_name[name] = task
            entry = str(task.get("entry") or "")
            if entry and entry not in self.name_by_entry:
                self.name_by_entry[entry] = name
        options = interface.get("option")
        if isinstance(options, dict):
            self.options = {
                str(key): value
                for key, value in options.items()
                if isinstance(value, dict)
            }
        for resource in interface.get("resource") or []:
            if isinstance(resource, dict) and resource.get("name"):
                self.resources.append(str(resource["name"]))
        for controller in interface.get("controller") or []:
            if isinstance(controller, dict) and controller.get("type") == "Adb":
                self.adb_controller = str(controller.get("name") or "")
                break

    def task_name_for_entry(self, entry: str) -> str | None:
        if self.available:
            return self.name_by_entry.get(entry)
        return FALLBACK_TASK_NAMES.get(entry)

    def resolve_task_name(self, raw_name: str) -> str | None:
        """旧队列里的名字 → 现在的任务名；先按名字，再按旧别名反查 entry。"""

        name = str(raw_name or "").strip()
        if not name:
            return None
        if not self.available:
            entry = LEGACY_ENTRY_ALIASES.get(name)
            return FALLBACK_TASK_NAMES.get(entry, name) if entry else name
        if name in self.task_by_name:
            return name
        entry = LEGACY_ENTRY_ALIASES.get(name)
        if entry:
            return self.name_by_entry.get(entry)
        return None

    def entry_of(self, task_name: str) -> str:
        task = self.task_by_name.get(task_name)
        if task is not None:
            return str(task.get("entry") or "")
        return LEGACY_ENTRY_ALIASES.get(task_name, "")

    def match_resource(self, raw_name: str) -> str | None:
        name = str(raw_name or "").strip()
        if not name:
            return None
        if not self.available:
            return name
        if name in self.resources:
            return name
        squeezed = name.replace(" ", "")
        for candidate in self.resources:
            if candidate.replace(" ", "") == squeezed:
                return candidate
        return None


def _load_snapshot(raw: Any) -> dict[str, Any] | None:
    """``Task.TaskSnapshot`` 的 JSON 串 → 字典；空串或坏数据返回 None。"""

    try:
        snapshot = json.loads(raw) if isinstance(raw, str) and raw.strip() else None
    except ValueError:
        return None
    return snapshot if isinstance(snapshot, dict) else None


def _login_mode(payload: dict[str, Any]) -> str:
    """脚本的 ``Run.LoginMode``（原始 JSON 版）；缺省按项目自登录处理。"""

    run = payload.get("Run") if isinstance(payload.get("Run"), dict) else {}
    return str(run.get("LoginMode") or "").strip()
