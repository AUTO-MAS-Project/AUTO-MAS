"""宿主内部的配置 CRUD 回调契约。

旧专项经登记绑定；插件仍通过 ``ScriptAdapterPlugin.import_config`` 接入导入。
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

from app.config import ConfigEntry


class ScriptConfigImporter(Protocol):
    """配置导入回调。"""

    def __call__(
        self,
        script: ConfigEntry,
        target_directory: Path,
        *,
        user_id: str | None = None,
    ) -> Awaitable[None] | None:
        """将配置导入目标目录，允许同步或异步处理。"""
        ...


class UserConfigDirectoryResolver(Protocol):
    def __call__(
        self,
        script: ConfigEntry,
        user: ConfigEntry,
        *,
        data_path: Path,
    ) -> Path: ...


class UserRemovalPreparer(Protocol):
    """用户删除准备回调。"""

    def __call__(
        self, script: ConfigEntry, user_id: UUID
    ) -> Callable[[], Awaitable[None]] | None:
        """捕获删除前信息；返回仅在公共层删除提交成功后执行的文件清理。"""
        ...


@dataclass(frozen=True, kw_only=True)
class ScriptConfigHandler:
    """存量配置回调与设备字段映射，不属于插件 SDK；插件钩子由宿主转接成它。"""

    prepare_script_removal: Callable[[ConfigEntry], Awaitable[None]] | None = None
    import_config: ScriptConfigImporter | None = None
    user_config_class: type[ConfigEntry] | None = None
    user_config_directory: UserConfigDirectoryResolver | None = None
    prepare_user_removal: UserRemovalPreparer | None = None
    supports_mod_avd: bool = False
    game_kinds: tuple[str, ...] = ("client",)
    expected_game_kind: Callable[[ConfigEntry, dict[str, Any]], str | None] | None = (
        None
    )
    supports_game_binding: Callable[[ConfigEntry, dict[str, Any]], bool] | None = None
    supports_account_game_override: bool = True


def game_management_enabled(script: Any, patch: dict[str, Any]) -> bool:
    """读取存量专项的 MAS 游戏托管开关，编辑时以传入值为准。"""
    return bool(patch.get("Game", {}).get("Enabled", script.Game.Enabled))
