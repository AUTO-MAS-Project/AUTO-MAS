"""三月七自带多账号（v2026.11.28 起）的只读探测。

三月七把账号清单存在数据目录的 ``accounts/accounts.yaml``（旧布局在安装目录的
``settings/accounts``）。直控用户开着它时，MAS 用 ``main --account all`` 让三月七
自己轮流切号运行；这里只读清单，不改三月七的任何文件。
"""

from dataclasses import dataclass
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
