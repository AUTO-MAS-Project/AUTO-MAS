"""通过系统脚本服务发送通知，避免 plyer 在 macOS 上依赖 pyobjus。"""

import subprocess

from .contracts import NotificationSender

_SCRIPT = """on run argv
    display notification (item 2 of argv) with title (item 1 of argv)
end run"""


def prepare_sender() -> NotificationSender:
    def send(
        *,
        title: str,
        message: str,
        app_name: str,
        app_icon: str,
        timeout: int,
        ticker: str,
        toast: bool,
    ) -> None:
        # 从标准输入读取固定脚本，用户内容只作为参数传递。
        subprocess.run(
            ["/usr/bin/osascript", "-", title, message],
            input=_SCRIPT,
            text=True,
            check=True,
            timeout=10,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    return send
