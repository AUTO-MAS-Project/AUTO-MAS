"""宿主和插件验收共用的跨线程配置通信夹具。"""

import asyncio
from functools import partial

import pytest
from anyio.from_thread import start_blocking_portal


@pytest.fixture
def config_loopback(monkeypatch):
    """同进程测试也将配置服务放在独立循环，允许专项同步调用真实的宿主方法。"""
    with start_blocking_portal() as portal:
        loop = portal.call(asyncio.get_running_loop)
        sessions = set()

        def on_host(method):
            async def dispatch(*args):
                if asyncio.get_running_loop() is loop:
                    return await method(*args)
                return await asyncio.wrap_future(portal.start_task_soon(method, *args))

            return dispatch

        def connect(bridge, runner):
            service = runner.config
            if service not in sessions:
                sessions.add(service)
                for name in ("dispatch", "detach", "close"):
                    monkeypatch.setattr(service, name, on_host(getattr(service, name)))

            def call_sync(method, data):
                return portal.call(partial(bridge.call, method, **data))

            bridge.call_sync = call_sync
            return bridge

        yield connect
        for service in sessions:
            portal.call(service.close)
