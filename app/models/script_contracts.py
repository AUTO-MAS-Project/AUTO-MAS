"""旧专项经登记绑定的宿主内部配置回调。"""

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from app.config import ConfigEntry


class UserConfigDirectoryResolver(Protocol):
    def __call__(
        self,
        script: ConfigEntry,
        user: ConfigEntry,
        *,
        data_path: Path,
    ) -> Path: ...


@dataclass(frozen=True, kw_only=True)
class ScriptConfigHandler:
    """存量配置回调与设备字段映射。"""

    user_config_class: type[ConfigEntry] | None = None
    user_config_directory: UserConfigDirectoryResolver | None = None
    supports_mod_avd: bool = False
