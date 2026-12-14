"""进程级服务装配。子执行器在导入宿主服务及插件前一次性提供代理。"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, cast


@dataclass(frozen=True)
class WorkerServices:
    config: object
    publisher: object
    history: object
    notify: object
    game_manager: object
    game_maintenance: object
    downloads: object


_worker: WorkerServices | None = None


def install_worker_services(services: WorkerServices) -> None:
    global _worker
    if _worker is not None:
        raise RuntimeError("子执行器已完成服务装配")
    _worker = services


def service[T](
    name: Literal[
        "config",
        "publisher",
        "history",
        "notify",
        "game_manager",
        "game_maintenance",
        "downloads",
    ],
    local: Callable[[], T],
) -> T:
    """主进程按原时机创建本地服务，子执行器使用同一份预装配服务。"""
    if _worker is None or (name == "game_manager" and _worker.game_manager is None):
        return local()
    return cast(T, getattr(_worker, name))


def require_service(name: str) -> None:
    if _worker is not None and name not in {
        "Config",
        "Publisher",
        "History",
        "Notify",
        "GameManager",
        "GameMaintenance",
        "Downloads",
        "BackgroundTaskManager",
    }:
        from .errors import SessionUnsupported

        raise SessionUnsupported(f"执行器不能访问宿主服务 {name}")


def is_worker() -> bool:
    return _worker is not None
