"""在已核对的分身会话内按请求读取整个桌面。"""

import base64
import os
import sys

from PIL import ImageGrab

from app.utils.common.thumbnail import encode_thumbnail
from app.utils.windows.desktop_session.native import process_session, session_state


def main(session_id: int) -> None:
    if session_id <= 0 or process_session(os.getpid()) != session_id:
        raise RuntimeError("session_changed")
    for request in sys.stdin.buffer:
        if request != b"frame\n" or session_state(session_id) != 0:
            return
        with ImageGrab.grab(all_screens=True) as image:
            data = encode_thumbnail(image)
        sys.stdout.buffer.write(base64.b64encode(data) + b"\n")
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    main(int(sys.argv[1]))
