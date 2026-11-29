"""宿主调用插件扩展点的兼容桥。

插件化迁移分多个版本完成。这个模块让宿主先调用已经登记的插件服务，
在对应插件尚未安装时继续走旧的内置实现，保证升级和回退都能工作。
"""

from __future__ import annotations

import asyncio

from app.utils import get_logger

logger = get_logger("插件扩展点")

BEFORE_AUTO_PROXY_PREFIX = "task.before_auto_proxy:"
VIRTUAL_DISPLAY_HOOK = f"{BEFORE_AUTO_PROXY_PREFIX}virtual_display"
BEFORE_AUTO_PROXY_TIMEOUT = 10.0


async def run_before_auto_proxy_hooks(
    *, timeout: float = BEFORE_AUTO_PROXY_TIMEOUT
) -> None:
    """调用 AutoProxy 开跑前的插件钩子。

    钩子按服务名排序逐个调用。插件超时或抛错只记录日志，不改变任务结果。
    ``virtual_display`` 尚未安装时照旧直接调用宿主内置守卫（不限时、异常照旧上抛），
    安装后由插件接管，避免两套守卫同时巡检同一块显示器。
    """

    from app.core import Plugin

    hooks = tuple(Plugin.services.iter_prefix(BEFORE_AUTO_PROXY_PREFIX))
    if all(name != VIRTUAL_DISPLAY_HOOK for name, _ in hooks):
        from app.core.desktop_guard import ensure_desktop_available

        await ensure_desktop_available()
    for name, method in hooks:
        try:
            await asyncio.wait_for(method(), timeout=timeout)
        except Exception as exc:
            logger.warning(
                f"插件扩展点 {name} 执行失败，继续任务：{type(exc).__name__}: {exc}"
            )


__all__ = [
    "BEFORE_AUTO_PROXY_PREFIX",
    "BEFORE_AUTO_PROXY_TIMEOUT",
    "VIRTUAL_DISPLAY_HOOK",
    "run_before_auto_proxy_hooks",
]
