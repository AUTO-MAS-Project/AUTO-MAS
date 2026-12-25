import asyncio
from uuid import uuid4

import pytest

from app.models.config import GeneralConfig, GeneralUserConfig
from app.task.general.AutoProxy import AutoProxyTask
from app.task.general.manager import GeneralExpander
from tests.config_support import activate_config
from tests.support.scheduler import create_runtime_tree


class Proxy(AutoProxyTask):
    run_timeout_seconds = 3

    async def prepare(self):
        self.ticks = 0
        self.elapsed = 0

    async def _run_attempts(self):
        try:
            # 时间只推到配置的截止点；若超时被延长，循环会正常结束而不是挂住。
            for second in range(1, self.run_timeout_seconds + 1):
                self.elapsed = second
                # 给到期回调和它投递的取消各留一轮，不依赖真实机器速度。
                for _ in range(2):
                    self.ticks += 1
                    await asyncio.sleep(0)
        except asyncio.CancelledError:
            self.interrupted = True
            raise

    async def finish(self):
        await asyncio.sleep(0)
        self.saved_status = self.cur_user_item.result
        self.finalized = True


@pytest.mark.asyncio
async def test_progress_cannot_extend_hard_timeout_or_skip_finalization(monkeypatch):
    _, script, user = await create_runtime_tree(user_id=str(uuid4()))
    config = await activate_config(GeneralConfig())
    account = await activate_config(GeneralUserConfig())
    proxy = Proxy(GeneralExpander(script, config), user, account)
    proxy.elapsed = 0
    with monkeypatch.context() as clock:
        clock.setattr(asyncio.get_running_loop(), "time", lambda: proxy.elapsed)
        await proxy.run()
    assert proxy.elapsed == proxy.run_timeout_seconds
    assert proxy.finalized and proxy.interrupted and proxy.accomplish.is_set()
    assert proxy.ticks > 1
    assert user.status == "异常"
    assert "已终止" in proxy.saved_status
    assert not proxy.stopped_manually and proxy.error is None
