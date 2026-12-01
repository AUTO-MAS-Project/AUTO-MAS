"""事务资源回调守护外部资源的撤销与提交后释放，不延长失效事务的生命。"""

import asyncio

import pytest
from pydantic import Field

from app.config import ConfigEntry, ConfigGroup, config_manager


class CallbackConfig(ConfigEntry):
    class Info(ConfigGroup):
        value: int = 0

    info: Info = Field(default_factory=Info)


@pytest.mark.asyncio
async def test_nested_resource_rollback_restores_config_before_reverse_cleanup():
    config = CallbackConfig()
    await config.activate()
    resources = ["original"]
    observed = []

    async def replace(value):
        previous = resources[-1]

        async def undo():
            observed.append((value, config.info.value))
            resources[-1] = previous

        config_manager.on_rollback(undo)
        resources[-1] = value
        config.info.value = value
        await config.commit()

    with pytest.raises(ValueError, match="outer"):
        async with config_manager.transaction():
            await replace(1)
            async with config_manager.transaction(new_boundary=True):
                await replace(2)
            raise ValueError("outer")
    assert resources == ["original"]
    assert observed == [(2, 0), (1, 0)]


@pytest.mark.asyncio
async def test_child_failure_only_releases_child_and_root_success_cleans_old_resource():
    log = []
    async with config_manager.transaction():
        config_manager.on_rollback(lambda: log.append("parent undo"))
        config_manager.on_commit(lambda: log.append("parent committed"))
        with pytest.raises(ValueError):
            async with config_manager.transaction(new_boundary=True):
                config_manager.on_rollback(lambda: log.append("child undo"))
                config_manager.on_commit(lambda: log.append("child committed"))
                raise ValueError("child")
        assert log == ["child undo"]
    assert log == ["child undo", "parent committed"]


@pytest.mark.asyncio
async def test_child_cleanup_keeps_parent_view_without_registering_more_callbacks():
    config = CallbackConfig()
    await config.activate()
    observed = []

    async def cleanup():
        observed.append(("child", config.info.value))
        for register in (config_manager.on_commit, config_manager.on_rollback):
            with pytest.raises(RuntimeError, match="活动事务"):
                register(lambda: None)
            async with config_manager.transaction(new_boundary=True):
                with pytest.raises(RuntimeError, match="活动事务"):
                    register(lambda: None)
        config.info.value = 3
        await config.commit()

    async with config_manager.transaction():
        config.info.value = 1
        await config.commit()
        config_manager.on_commit(lambda: observed.append(("parent", config.info.value)))
        with pytest.raises(ValueError, match="child"):
            async with config_manager.transaction(new_boundary=True):
                config.info.value = 2
                await config.commit()
                config_manager.on_rollback(cleanup)
                raise ValueError("child")
        assert config.info.value == 3

    assert observed == [("child", 1), ("parent", 3)]
    assert config.info.value == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit", [False, True])
async def test_success_cleanup_can_commit_independently_without_blocking_other_tasks(
    explicit,
):
    tasks = []
    observed = []
    config = CallbackConfig()
    await config.activate()

    async def later():
        async with config_manager.transaction():
            config_manager.on_commit(lambda: observed.append("later"))

    async def cleanup():
        for register in (config_manager.on_commit, config_manager.on_rollback):
            with pytest.raises(RuntimeError, match="活动事务"):
                register(lambda: None)
        async with config_manager.transaction():
            config_manager.on_commit(lambda: observed.append("independent"))
        tasks.append(asyncio.create_task(later()))
        await asyncio.wait_for(tasks[0], timeout=2)

    async def changed(sender, event):
        config_manager.on_commit(cleanup)

    CallbackConfig.connect(changed, phase="runtime", group="info", field="value")
    try:
        if explicit:
            async with config_manager.transaction():
                config.info.value = 1
                await config.commit()
        else:
            config.info.value = 1
            await config.commit()
    finally:
        CallbackConfig.disconnect(changed, phase="runtime", group="info", field="value")
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
    assert observed == ["independent", "later"]


@pytest.mark.asyncio
async def test_failed_cleanup_continues_once_and_preserves_original_exception():
    attempts = []

    async def broken():
        attempts.append("failed")
        raise OSError("resource unavailable")

    original = ValueError("business failure")
    with pytest.raises(ValueError) as caught:
        async with config_manager.transaction():
            config_manager.on_rollback(lambda: attempts.append("continued"))
            config_manager.on_rollback(broken)
            raise original
    assert caught.value is original
    assert attempts == ["failed", "continued"]


@pytest.mark.asyncio
async def test_cancellation_waits_for_cleanup_before_releasing_config_entry():
    entered, cleaned = asyncio.Event(), asyncio.Event()

    async def cleanup():
        await asyncio.sleep(0)
        cleaned.set()

    async def operation():
        async with config_manager.transaction():
            config_manager.on_rollback(cleanup)
            entered.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(operation())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cleaned.is_set()
    async with config_manager.transaction():
        pass


@pytest.mark.asyncio
async def test_child_task_cannot_register_to_inherited_transaction():
    async def child():
        with pytest.raises(RuntimeError, match="活动事务"):
            config_manager.on_rollback(lambda: None)

    async with config_manager.transaction():
        await asyncio.create_task(child())


def test_sync_transaction_supports_sync_cleanup_and_rejects_async_registration():
    log = []

    async def cleanup():
        log.append("async")

    def check_registration():
        for register in (config_manager.on_commit, config_manager.on_rollback):
            with pytest.raises(RuntimeError, match="活动事务"):
                register(lambda: None)
            with config_manager.transaction_sync(new_boundary=True):
                with pytest.raises(RuntimeError, match="活动事务"):
                    register(lambda: None)
        log.append("checked")

    with pytest.raises(ValueError):
        with config_manager.transaction_sync():
            config_manager.on_rollback(lambda: log.append("sync"))
            with pytest.raises(ValueError, match="child"):
                with config_manager.transaction_sync(new_boundary=True):
                    config_manager.on_rollback(check_registration)
                    raise ValueError("child")
            with pytest.raises(TypeError, match="同步事务"):
                config_manager.on_rollback(cleanup)
            raise ValueError("rollback")
    assert log == ["checked", "sync"]

    def committed():
        assert not config_manager.in_transaction
        with config_manager.transaction_sync():
            config_manager.on_commit(lambda: log.append("fresh"))

    with config_manager.transaction_sync():
        config_manager.on_commit(committed)
        config_manager.on_commit(lambda: log.append("next"))
    assert log == ["checked", "sync", "fresh", "next"]
