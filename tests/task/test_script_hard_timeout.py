import asyncio
from datetime import datetime

from app.models.task import LogRecord, ScriptItem, UserItem
from app.task.base import ScriptAutoProxyBase


class Proxy(ScriptAutoProxyBase):
    run_timeout_seconds = 3

    def __init__(self):
        super().__init__()
        self.cur_user_item = UserItem("test", "测试账号", "运行")
        self.cur_user_item.log_record[datetime.now()] = LogRecord(status="运行中")
        self.script_info = ScriptItem("script", "测试脚本", "运行")
        self.crashes = []
        self.finalized = False
        self.cancelled = False
        self.ticks = 0
        self.elapsed = 0

    async def main_task(self):
        try:
            # 时间只推到配置的截止点；若超时被延长，循环会正常结束而不是挂住。
            for second in range(1, self.run_timeout_seconds + 1):
                self.elapsed = second
                # 给到期回调和它投递的取消各留一轮，不依赖真实机器速度。
                for _ in range(2):
                    self.ticks += 1
                    await asyncio.sleep(0)
        except asyncio.CancelledError:
            self.cancelled = True
            raise

    async def final_task(self):
        await asyncio.sleep(0)
        self.saved_status = self.cur_user_item.result
        self.finalized = True

    async def on_crash(self, error):
        self.crashes.append(error)


async def run(proxy):
    async with asyncio.TaskGroup() as group:
        await proxy._execute_task(group)


def test_progress_cannot_extend_hard_timeout_or_skip_finalization(monkeypatch):

    async def scenario():
        first = Proxy()
        monkeypatch.setattr(asyncio.get_running_loop(), "time", lambda: first.elapsed)
        await run(first)
        assert first.finalized and first.cancelled and first.accomplish.is_set()
        assert first.ticks > 1
        assert first.elapsed == first.run_timeout_seconds
        assert first.cur_user_item.status == "异常"
        assert "已终止" in first.saved_status
        assert not first.stopped_manually and (not first.crashes)

    asyncio.run(scenario())
