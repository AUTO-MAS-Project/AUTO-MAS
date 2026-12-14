"""桌面分身按实际专项注册状态判断可用性。"""

from whimbox_adapter.config import WhimboxConfig

from app.core.desktop_session import lifecycle


def test_unregistered_whimbox_is_unavailable():
    assert (
        lifecycle.task_unavailable_reason(WhimboxConfig.build()) == "plugin_unavailable"
    )
