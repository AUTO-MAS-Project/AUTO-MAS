"""桌面分身按实际专项注册状态判断可用性。"""

import pytest
from whimbox_adapter.config import WhimboxConfig

from app.execution_session.temporary import query_task_reason


@pytest.mark.asyncio
async def test_unregistered_whimbox_is_unavailable():
    assert await query_task_reason(WhimboxConfig.build()) == "plugin_unavailable"
