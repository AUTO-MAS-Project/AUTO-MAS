"""三月七自带多账号（v2026.11.28 起）的只读探测。

三月七把账号清单存在数据目录的 ``accounts/accounts.yaml``（旧布局在安装目录的
``settings/accounts``）。直控用户开着它时，MAS 用 ``main --account all`` 让三月七
自己轮流切号运行；这里只读清单，不改三月七的任何文件。
"""

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import yaml

from .m7a_paths import resolve_m7a_config_path

M7A_ROTATION_ARGS: tuple[str, ...] = ("--account", "all")


@dataclass(frozen=True)
class M7ARotation:
    index_path: Path
    accounts: tuple[str, ...]
    """参与轮流的账号显示名，顺序同三月七。"""


def resolve_m7a_accounts_index(root: str | Path) -> Path:
    root = Path(root)
    config_path = resolve_m7a_config_path(root)
    if config_path.parent == root:
        return root / "settings" / "accounts" / "accounts.yaml"
    return config_path.parent / "accounts" / "accounts.yaml"


def read_m7a_rotation(root: str | Path) -> M7ARotation | None:
    """三月七开了多账号且至少两个账号参与轮流时返回轮流清单，否则 None。

    只有一个账号参与轮流时不轮流，照旧单账号运行 ``main``。
    """

    index_path = resolve_m7a_accounts_index(root)
    try:
        data = yaml.safe_load(index_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return None
    if not isinstance(data, dict) or data.get("enabled") is not True:
        return None
    items = data.get("accounts")
    if not isinstance(items, list):
        return None
    names = tuple(
        str(item.get("name") or item.get("uid") or "")
        for item in items
        if isinstance(item, dict) and item.get("rotate", True) is True
    )
    if len(names) < 2:
        return None
    return M7ARotation(index_path=index_path, accounts=names)


_RUN_STATUS_LABELS = {
    "success": "成功",
    "failed": "失败",
    "partial": "失败",
    "skipped": "跳过",
    "stopped": "已停止",
    "running": "未结束",
}
# 三月七父进程的运行记录在 MAS 起进程之后才写，留点余量对齐两边的时钟精度。
_RUN_RECORD_SLACK = timedelta(seconds=5)


def _load_run_record(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _record_started_at(record: dict) -> datetime | None:
    try:
        started = datetime.fromisoformat(str(record.get("started_at")))
    except (TypeError, ValueError):
        return None
    return started if started.tzinfo else started.astimezone()


def summarize_m7a_rotation(root: str | Path, since: datetime) -> str | None:
    """从三月七本轮 ``main --account all`` 的运行记录里汇总各账号结果。

    运行记录在数据目录的 ``logs/runs``：父记录的 ``rotation.accounts`` 列出各账号
    状态和子记录 ``run_id``，子记录的 ``error`` 是失败原因。找不到或读不懂时返回
    None，调用方退回原来的笼统说明。
    """

    runs_dir = resolve_m7a_config_path(root).parent / "logs" / "runs"
    try:
        paths = list(runs_dir.glob("*.json"))
    except OSError:
        return None
    since = since if since.tzinfo else since.astimezone()
    parent: dict | None = None
    parent_started: datetime | None = None
    for path in paths:
        record = _load_run_record(path)
        if record is None or record.get("args") != ["main", *M7A_ROTATION_ARGS]:
            continue
        started = _record_started_at(record)
        if started is None or started < since - _RUN_RECORD_SLACK:
            continue
        if parent_started is None or started > parent_started:
            parent, parent_started = record, started
    rotation = parent.get("rotation") if parent else None
    accounts = rotation.get("accounts") if isinstance(rotation, dict) else None
    if not isinstance(accounts, list) or not accounts:
        return None

    parts: list[str] = []
    for account in accounts:
        if not isinstance(account, dict):
            continue
        name = str(account.get("name") or account.get("uid") or "未知账号")
        child = None
        run_id = account.get("run_id")
        if run_id:
            child = _load_run_record(runs_dir / f"{run_id}.json")
        status = str((child or {}).get("status") or account.get("status") or "")
        label = _RUN_STATUS_LABELS.get(status, status or "未知")
        error = str((child or {}).get("error") or "").strip()
        parts.append(
            f"{name} {label}（{error}）"
            if error and label != "成功"
            else f"{name} {label}"
        )
    if not parts:
        return None
    return "三月七多账号轮流：" + "，".join(parts)
