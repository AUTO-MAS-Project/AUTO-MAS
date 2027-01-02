"""桌面分身按实际专项注册状态判断可用性。"""

from whimbox_adapter.config import WhimboxConfig

from app.task.runtime.admission import query_task_reason


def test_unregistered_whimbox_is_unavailable():
    assert query_task_reason(WhimboxConfig.build()) == "plugin_unavailable"
