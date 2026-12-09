"""Electron 主进程通过本机子进程管道调用 RDP 操作。"""

import json
import sys


def _reply(*, ok: bool, result=None, error: str | None = None) -> None:
    response = {"ok": ok, "result": result} if ok else {"ok": False, "error": error}
    sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _lease() -> None:
    import win32event

    from . import MUTEX_NAME

    handle = win32event.CreateMutex(None, False, MUTEX_NAME)
    try:
        outcome = win32event.WaitForSingleObject(handle, 1000)
        if outcome not in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED):
            raise RuntimeError("另一实例正在使用桌面分身或本地多用户")
        try:
            _reply(ok=True)
            while sys.stdin.buffer.read(4096):
                pass
        finally:
            win32event.ReleaseMutex(handle)
    finally:
        handle.Close()


def main() -> None:
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        if sys.platform != "win32":
            raise RuntimeError("本地多用户仅支持 Windows")
        request = json.loads(sys.stdin.readline(8193))
        if not isinstance(request, dict):
            raise RuntimeError("无效的本地多用户请求")
        action = request.get("action")
        if action == "lease":
            _lease()
            return
        if action in ("scan", "add", "credential"):
            from . import accounts

            if action == "scan":
                result = accounts.scan()
            elif action == "add":
                result = accounts.add(request)
            else:
                result = accounts.credential(request)
        elif action in ("detect", "unlock"):
            from . import system

            result = system.detect() if action == "detect" else system.unlock()
        else:
            raise RuntimeError("未知的本地多用户操作")
        _reply(ok=True, result=result)
    except RuntimeError as exc:
        _reply(ok=False, error=str(exc))
    except Exception as exc:
        code = getattr(exc, "winerror", None)
        suffix = f"（Windows 错误 {code}）" if code is not None else ""
        _reply(ok=False, error="本地多用户操作失败" + suffix)


if __name__ == "__main__":
    main()
