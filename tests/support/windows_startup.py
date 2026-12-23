"""让连接分身、启动恢复和自启对账只看到本次测试的 Windows 状态。"""

import sys
from contextlib import ExitStack, contextmanager
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch


@contextmanager
def isolated_windows_startup(monkeypatch=None):
    if sys.platform != "win32":
        yield
        return

    import winreg

    import win32api
    import win32com.client

    from app.execution_session.child_session import startup_guard
    from app.utils.common.process.runner import ProcessRunner
    from app.utils.windows import startup

    # 分身会先恢复旧备份，再备份并禁用自启。只替换系统边界，保留这两步。
    registry = {}

    def write(hive, path, name, data):
        key = hive, path, name
        if data is None:
            registry.pop(key, None)
        else:
            registry[key] = data

    tasks = set()

    async def register(name, definition):
        tasks.add(name)

    async def delete(name):
        tasks.remove(name)

    async def exists(name):
        return name in tasks

    async def list_tasks(prefix):
        return {name for name in tasks if name.startswith(prefix)}

    # 防止遗漏的真实写入被业务层捕获后只留下日志。
    unexpected = []

    def forbidden(operation, *args, **kwargs):
        unexpected.append(operation)
        raise AssertionError(f"测试不应调用 Windows 系统接口：{operation}")

    original_dispatch = win32com.client.Dispatch

    def checked_dispatch(dispatch, *args, **kwargs):
        if str(dispatch).casefold() == "schedule.service":
            forbidden("Schedule.Service")
        return original_dispatch(dispatch, *args, **kwargs)

    run_process = ProcessRunner.run_process

    async def checked_process(program, *args, **kwargs):
        if Path(program).stem.casefold() == "schtasks":
            forbidden("schtasks")
        return await run_process(program, *args, **kwargs)

    with ExitStack() as stack:

        def replace(module, name, value):
            # 与用例自身的补丁按同一顺序撤销，独立解释器没有 pytest 夹具。
            if monkeypatch is None:
                stack.enter_context(patch.object(module, name, value))
            else:
                monkeypatch.setattr(module, name, value)

        for name in (
            "CreateKey",
            "CreateKeyEx",
            "DeleteKey",
            "DeleteKeyEx",
            "DeleteValue",
            "SetValue",
            "SetValueEx",
        ):
            replace(winreg, name, partial(forbidden, f"winreg.{name}"))
        for name in dir(win32api):
            if name.startswith(("RegCreate", "RegSet", "RegDelete")):
                replace(win32api, name, partial(forbidden, f"win32api.{name}"))
        replace(win32com.client, "Dispatch", checked_dispatch)
        replace(ProcessRunner, "run_process", staticmethod(checked_process))
        folder = stack.enter_context(TemporaryDirectory())
        replace(
            startup_guard, "shell", SimpleNamespace(SHGetFolderPath=lambda *_: folder)
        )
        replace(startup_guard, "current_identity", lambda: ("test", "test-sid"))
        replace(startup_guard, "_read", lambda *key: registry.get(key))
        replace(startup_guard, "_write", write)
        replace(startup_guard, "_tasks", lambda: {})
        replace(startup, "register_task", register)
        replace(startup, "delete_task", delete)
        replace(startup, "task_exists", exists)
        replace(startup, "list_tasks", list_tasks)
        yield
        assert not unexpected, f"测试尝试访问真实 Windows 系统接口：{unexpected}"
