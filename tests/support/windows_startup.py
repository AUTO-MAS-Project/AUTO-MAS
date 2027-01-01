"""测试进程不触碰真实 Windows 自启任务与启动恢复状态。"""

import sys
from contextlib import ExitStack, contextmanager
from unittest.mock import patch


class DisabledStartupGuard:
    """Host 在测试中使用的空自启守卫；不读写注册表或计划任务。"""

    def __init__(self, *args, **kwargs):
        pass

    def begin(self):
        pass

    def on_connected(self):
        pass

    def tick(self):
        pass

    def restore_pending(self):
        return True


async def _noop_set_enabled(*args, **kwargs):
    pass


@contextmanager
def isolated_windows_startup(monkeypatch=None):
    """把自启注册、恢复和 Host 守卫替换成空操作，保留被测业务逻辑。"""
    if sys.platform != "win32":
        yield
        return

    from app.execution_session.child_session import host, startup_guard
    from app.utils.windows import startup as windows_startup

    targets = (
        (host, "StartupAppsLogonGuard", DisabledStartupGuard),
        (startup_guard, "recover_startup", lambda: "idle"),
        (startup_guard, "startup_status", lambda: "idle"),
        (windows_startup, "set_enabled", _noop_set_enabled),
    )
    if monkeypatch is None:
        with ExitStack() as stack:
            for module, name, value in targets:
                stack.enter_context(patch.object(module, name, value))
            yield
    else:
        for module, name, value in targets:
            monkeypatch.setattr(module, name, value)
        yield
