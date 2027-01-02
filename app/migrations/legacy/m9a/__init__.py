"""M9A 专项迁移子包。"""

from .legacy import (
    migrate_legacy_m9a_scripts,
    migrate_legacy_script,
    migrate_script_config_payload,
)
from .normalize import normalize_m9a_managed_entries, normalize_script_config_payload
from .repair import repair_m9a_migration_losses, repair_script_config_payload
from .rules import (
    M9ASplitRequiredError,
    settle_snapshot,
    settle_user_info,
    supports_account_switch,
)

__all__ = [
    "M9ASplitRequiredError",
    "migrate_legacy_m9a_scripts",
    "migrate_legacy_script",
    "migrate_script_config_payload",
    "normalize_m9a_managed_entries",
    "normalize_script_config_payload",
    "repair_m9a_migration_losses",
    "repair_script_config_payload",
    "settle_snapshot",
    "settle_user_info",
    "supports_account_switch",
]
