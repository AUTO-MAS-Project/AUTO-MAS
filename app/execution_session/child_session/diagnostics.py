"""父会话、控制端和子执行器共用的本地诊断日志。"""

import json
import logging
import os
import sys
import time
from contextlib import closing
from logging.handlers import RotatingFileHandler
from pathlib import Path

import psutil

from app.utils.windows import file_lock
from app.utils.windows.host import IS_ELEVATED

from .native import primary_size, process_session, session_state


def error_fields(error: BaseException) -> dict:
    code = getattr(error, "winerror", None) or getattr(error, "hresult", None)
    fields: dict[str, str | int | None] = {
        "error": type(error).__name__,
        "nativeCode": code if type(code) is int else None,
    }
    excepinfo = getattr(error, "excepinfo", None)
    if (
        code == -2147352567
        and isinstance(excepinfo, tuple)
        and len(excepinfo) >= 6
        and type(excepinfo[5]) is int
        and excepinfo[5] != 0
    ):
        fields["comScode"] = excepinfo[5]
    return fields


class DesktopLog:
    """只接收显式选取的字段，禁止传入请求、命令行、异常正文或进程路径。"""

    def __init__(self, path: Path, **context) -> None:
        self.path = path
        self.context = {"pid": os.getpid(), **context}
        self.started = time.monotonic()

    def __call__(self, event: str, **fields) -> None:
        try:
            row = {
                **self.context,
                "event": event,
                "elapsedMs": round((time.monotonic() - self.started) * 1000),
                **fields,
            }
            record = logging.LogRecord(
                "desktop_session",
                logging.INFO,
                "",
                0,
                json.dumps(row, ensure_ascii=False),
                (),
                None,
            )
            # 三个进程共用导出白名单中的 host.log。轮转和写入共用锁，
            # 每次写完关闭文件，否则 Windows 上其他进程无法重命名。
            with self.path.with_suffix(".lock").open("a+b") as lock:
                deadline = time.monotonic() + 0.05
                while True:
                    try:
                        file_lock.acquire(lock)
                        break
                    except PermissionError:
                        if time.monotonic() >= deadline:
                            return
                        time.sleep(0.001)
                with closing(
                    RotatingFileHandler(
                        self.path,
                        maxBytes=2 * 1024 * 1024,
                        backupCount=4,
                        encoding="utf-8",
                    )
                ) as handler:
                    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
                    handler.emit(record)
        except Exception:
            # 诊断目录无权限、磁盘已满等均不影响控制管道和任务收尾。
            pass

    def environment(self, controller: int | None = None) -> None:
        try:
            session = process_session(os.getpid())
            self(
                "runtime",
                sessionId=session,
                parentPid=os.getppid(),
                elevated=IS_ELEVATED,
                pythonVersion=list(sys.version_info[:3]),
                pythonBits=64 if sys.maxsize > 2**32 else 32,
                pythonw=Path(sys.executable).name.lower() == "pythonw.exe",
                virtualEnv=sys.prefix != sys.base_prefix,
                profileSet=bool(os.getenv("USERPROFILE")),
                tempSet=bool(os.getenv("TEMP")),
                pathSet=bool(os.getenv("PATH")),
                systemRootSet=bool(os.getenv("SystemRoot")),
                size=primary_size(),
                sessionState=session_state(session),
            )
            self.process("parent", os.getppid())
            if controller is not None:
                self.process("controller", controller)
        except Exception as exc:
            self("runtime_unavailable", **error_fields(exc))

    def process(self, role: str, pid: int) -> None:
        fields = {}
        try:
            fields["sessionId"] = process_session(pid)
            process = psutil.Process(pid)
            fields["parentPid"] = process.ppid()
            fields["created"] = process.create_time()
            name = process.name().lower()
            fields["image"] = (
                name
                if name
                in {
                    "python.exe",
                    "pythonw.exe",
                    "svchost.exe",
                    "taskhostw.exe",
                    "taskeng.exe",
                    "explorer.exe",
                    "cmd.exe",
                    "powershell.exe",
                }
                else "other"
            )
        except Exception as exc:
            fields.update(error_fields(exc))
        self("process", processRole=role, processPid=pid, **fields)
