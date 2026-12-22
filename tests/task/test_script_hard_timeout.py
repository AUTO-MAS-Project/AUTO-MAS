import asyncio
from uuid import uuid4

import pytest

from app.models.config import GeneralConfig, GeneralUserConfig
from app.task.general.AutoProxy import AutoProxyTask
from app.task.general.manager import GeneralExpander
from tests.config_support import activate_config
from tests.support.scheduler import create_runtime_tree


class Proxy(AutoProxyTask):
    run_timeout_seconds = 0.1

    async def prepare(self):
        self.ticks = 0
        self.interrupted = self.finalized = False

    async def _run_attempts(self):
        try:
            while True:
                self.ticks += 1
                await asyncio.sleep(0.002)
        finally:
            self.interrupted = True

    async def finish(self):
        await asyncio.sleep(0.01)
        self.saved_status = self.cur_user_item.result
        self.finalized = True


@pytest.mark.asyncio
async def test_progress_cannot_extend_hard_timeout_or_skip_finalization():
    _, script, user = await create_runtime_tree(user_id=str(uuid4()))
    config = await activate_config(GeneralConfig())
    account = await activate_config(GeneralUserConfig())
    proxy = Proxy(GeneralExpander(script, config), user, account)
    await asyncio.wait_for(proxy.run(), 3)
    assert proxy.finalized and proxy.interrupted and proxy.accomplish.is_set()
    assert proxy.ticks > 1
    assert user.status == "异常"
    assert "已终止" in proxy.saved_status
    assert not proxy.stopped_manually and proxy.error is None
