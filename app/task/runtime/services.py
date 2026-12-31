"""进程级服务装配。子执行器在导入宿主服务及插件前一次性提供代理。"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, cast

if TYPE_CHECKING:
    from contextlib import ExitStack

    from app.models.config.game import GameEntry
    from app.plugin.services import ServiceRegistry
    from app.task.runtime.clients import Accounts
    from app.utils.common.log_flow.runtime_env import PluginImportCatalog


class _WorkerServiceView:
    """子执行器只读服务视图：仅开放查询接口，拒绝注册、注销与密封。"""

    def __init__(self, registry: ServiceRegistry | None = None) -> None:
        self._registry = registry

    def _require_registry(self) -> ServiceRegistry:
        if self._registry is None:
            from app.execution_session.errors import SessionUnsupported

            raise SessionUnsupported("执行器插件服务尚未装配")
        return self._registry

    @property
    def accepting(self) -> bool:
        return self._registry is not None and self._registry.accepting

    def get(self, name: str, default: Any = None) -> Any:
        if self._registry is None:
            return default
        return self._registry.get(name, default)

    def require(self, name: str) -> Any:
        return self._require_registry().require(name)

    def list_services(self) -> dict[str, str]:
        if self._registry is None:
            return {}
        return self._registry.list_services()

    def __getattr__(self, name: str) -> Any:
        from app.execution_session.errors import SessionUnsupported

        raise SessionUnsupported(f"执行器不支持插件服务管理操作 Plugin.services.{name}")


class WorkerPlugin:
    """子执行器最小只读 Plugin 代理；宿主的安装、启停、重载与卸载操作一律拒绝。"""

    def __init__(self, registry: ServiceRegistry | None = None) -> None:
        self.services = _WorkerServiceView(registry)
        self._script_decls: dict[type, Any] = {}
        self._game_controls: dict[str, Any] = {}
        self._game_leases: dict[object, tuple[GameEntry, str | None]] = {}

    def bind_registry(self, registry: ServiceRegistry) -> None:
        self.services._registry = registry

    def register_script_decl(self, decl: Any) -> None:
        self._script_decls[decl.script_type] = decl

    def script_decl(self, config: object) -> Any:
        return self._script_decls.get(type(config))

    def _bind_game(
        self, entry: GameEntry, type_key: str | None, *, scope: ExitStack
    ) -> None:
        # 托管与账号可能同时持有同一游戏的不同设备，按每次授权独立撤销。
        lease = object()
        self._game_leases[lease] = entry, type_key
        scope.callback(self._game_leases.pop, lease)

    def _has_game_lease(self, entry: GameEntry) -> bool:
        return any(game is entry for game, _ in self._game_leases.values())

    def game_type_key(self, entry: GameEntry) -> str | None:
        """只匹配仍在授权期的配置实例，同类型或已释放的快照不继承授权。"""
        return next(
            (key for game, key in self._game_leases.values() if game is entry), None
        )

    def __getattr__(self, name: str) -> Any:
        from app.execution_session.errors import SessionUnsupported

        raise SessionUnsupported(f"执行器不支持插件宿主操作 Plugin.{name}")


# 账号、成组账号和设备的租约只在本轮运行上下文内有效。
account_leases: ContextVar[Accounts | None] = ContextVar("account_leases", default=None)


@contextmanager
def bind_account_leases(accounts: Accounts):
    token = account_leases.set(accounts)
    try:
        yield
    finally:
        account_leases.reset(token)


# 绑定 L4 的运行节点，子任务继承此上下文。主进程仍对每次写入复核租约。
history_user_uid: ContextVar[str | None] = ContextVar("history_user_uid", default=None)


@dataclass(frozen=True)
class WorkerServices:
    config: object
    publisher: object
    history: object
    notify: object
    game_manager: object
    game_maintenance: object
    downloads: object
    plugin: object = None
    plugin_imports: PluginImportCatalog | None = None


_worker: WorkerServices | None = None


def install_worker_services(services: WorkerServices) -> None:
    global _worker
    if _worker is not None:
        raise RuntimeError("子执行器已完成服务装配")
    _worker = services


def plugin_imports(
    names: frozenset[str] | None = None,
) -> PluginImportCatalog | None:
    if _worker is not None:
        return _worker.plugin_imports
    from app.utils.common.log_flow.runtime_env import host_catalog

    return host_catalog(names)


def service[T](
    name: Literal[
        "config",
        "publisher",
        "history",
        "notify",
        "game_manager",
        "game_maintenance",
        "downloads",
        "plugin",
    ],
    local: Callable[[], T],
) -> T:
    """主进程按原时机创建本地服务，子执行器使用同一份预装配服务。"""
    if _worker is None or (name == "game_manager" and _worker.game_manager is None):
        return local()
    value = getattr(_worker, name)
    if name == "plugin" and value is None:
        from app.execution_session.errors import SessionUnsupported

        raise SessionUnsupported("执行器不能访问宿主服务 Plugin")
    return cast(T, value)


def require_service(name: str) -> None:
    if _worker is None:
        return
    allowed = {
        "Config",
        "Publisher",
        "History",
        "Notify",
        "GameManager",
        "GameMaintenance",
        "Downloads",
        "BackgroundTaskManager",
    }
    if _worker.plugin is not None:
        allowed.add("Plugin")
    if name not in allowed:
        from app.execution_session.errors import SessionUnsupported

        raise SessionUnsupported(f"执行器不能访问宿主服务 {name}")


def is_worker() -> bool:
    return _worker is not None
