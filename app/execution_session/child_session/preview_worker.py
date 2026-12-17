"""在已核对的分身会话内按请求读取整个桌面。"""

import os
import sys
from io import BytesIO

from PIL import Image, ImageGrab

from app.execution_session.child_session.native import process_session, session_state


def main(session_id: int) -> None:
    if session_id <= 0 or process_session(os.getpid()) != session_id:
        raise RuntimeError("session_changed")
    for request in sys.stdin.buffer:
        if request != b"frame\n" or session_state(session_id) != 0:
            return
        with ImageGrab.grab(all_screens=True) as image, BytesIO() as output:
            image.thumbnail((480, 320), Image.Resampling.BILINEAR)
            with image.convert("RGB") as rgb:
                rgb.save(output, "JPEG", quality=75)
            data = output.getvalue()
        sys.stdout.buffer.write(len(data).to_bytes(4, "big") + data)
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    main(int(sys.argv[1]))
