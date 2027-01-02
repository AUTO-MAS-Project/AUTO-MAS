"""主进程与任务执行器共用的插件服务、托管构造入口。"""

from collections.abc import Callable
from typing import Any

from .errors import PluginPrecheckError


def build_expander(decl, script, config, *, device=None):
    if (
        type(config) is not decl.script_type
        or script.task_info.info.mode not in decl.supported_modes
    ):
        raise PluginPrecheckError("插件声明与当前托管或执行模式不符")
    return decl.expander_class(script, config, device=device)


async def enable_services(
    plugin, registry, *, owner: str, wrap: Callable[[Callable], Any] | None = None
) -> None:
    """两种位置执行同一启用钩子和服务登记。可热重载的宿主另提供调用门。"""
    await plugin.on_enable()
    for name, attr in (getattr(plugin, "provides_services", None) or {}).items():
        method = getattr(plugin, attr, None)
        if callable(method):
            registry.register(name, wrap(method) if wrap else method, owner=owner)
