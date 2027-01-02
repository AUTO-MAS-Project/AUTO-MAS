"""通过 Task Scheduler 启动子会话执行器，并核验跨会话通道。"""

import ctypes as C
import json
import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from ctypes import wintypes as W
from pathlib import Path
from typing import Any
from uuid import uuid4

import pywintypes
import win32api
import win32con
import win32file
import win32pipe
import win32security

from ..types import ReadySession
from .diagnostics import DesktopLog, error_fields
from .native import (
    bind,
    checked,
    child_session,
    handle_scope,
    kernel32,
    process_session,
    session_state,
)

_PIPE_CHUNK_SIZE = 32 * 1024


def message_chunks(data: dict) -> Iterator[bytes]:
    payload = json.dumps(data, ensure_ascii=False).encode("utf-8") + b"\n"
    for offset in range(0, len(payload), _PIPE_CHUNK_SIZE):
        yield payload[offset : offset + _PIPE_CHUNK_SIZE]


def write_chunk(pipe, chunk: bytes) -> bool:
    status, written = win32file.WriteFile(pipe, chunk)
    if status or written not in (0, len(chunk)):
        raise OSError("分身执行器管道写入不完整")
    return written != 0


def read_chunk(pipe) -> bytes:
    status, chunk = win32file.ReadFile(pipe, _PIPE_CHUNK_SIZE)
    if status or not chunk:
        raise OSError("分身执行器管道读取不完整")
    return chunk


def send(pipe, data: dict) -> None:
    for chunk in message_chunks(data):
        if not write_chunk(pipe, chunk):
            raise OSError("分身执行器管道无法写入")


def receive(pipe) -> dict:
    payload = bytearray()
    while True:
        chunk = read_chunk(pipe)
        payload.extend(chunk)
        if chunk.endswith(b"\n"):
            return json.loads(payload)


def connect_executor_pipe(name: str, parent_pid: int):
    pipe = win32file.CreateFile(
        name,
        win32con.GENERIC_READ | win32con.GENERIC_WRITE,
        0,
        None,
        win32con.OPEN_EXISTING,
        0,
        None,
    )
    try:
        get_pid = bind(
            kernel32,
            "GetNamedPipeServerProcessId",
            W.BOOL,
            W.HANDLE,
            C.POINTER(W.ULONG),
        )
        pid = W.ULONG()
        checked(get_pid(int(pipe), C.byref(pid)), "GetNamedPipeServerProcessId")
        # 从内核读取管道服务器 PID。子会话的低权限令牌可能无法查询父进程。
        if pid.value != parent_pid:
            raise RuntimeError("executor_parent_mismatch")
        win32pipe.SetNamedPipeHandleState(
            pipe, win32pipe.PIPE_READMODE_MESSAGE, None, None
        )
    except BaseException:
        pipe.Close()
        raise
    return pipe


def _is_local_admin_sid(sid: str) -> bool:
    from app.utils.windows.local_rdp.accounts import is_admin_sid

    return is_admin_sid(sid)


def run_executor(
    session_id: int,
    *,
    source: Path,
    root: Path,
    account: str,
    pipe_name: str,
    worker_module: str,
    log: DesktopLog,
    correlation: str | None = None,
    local_session: ReadySession | None = None,
    record_running: Callable[[Any], None] | None = None,
) -> tuple[Any, str]:
    """仅在计划任务线程中调用，返回的文件夹和运行实例必须在该线程释放。"""
    import pythoncom
    import win32com.client

    from app.utils.windows.host import IS_ELEVATED

    from .credentials import current_identity

    if local_session is None:
        if (
            session_id in (0, process_session(os.getpid()))
            or child_session() != session_id
            or session_state(session_id) != 0
        ):
            raise RuntimeError("session_changed")
        worker_sid = current_identity()[1]
    else:
        from ..windows_session import verify_local_login

        if (
            not IS_ELEVATED
            or account != local_session.user_sid
            or session_id != local_session.session_id
            or worker_module != "app.execution_session.worker_entry"
        ):
            raise RuntimeError("local_executor_account_unavailable")
        worker_sid = local_session.user_sid
        verify_local_login(local_session, worker_sid)
    log("target_session_verified", elevated=IS_ELEVATED)
    scheduler = win32com.client.Dispatch("Schedule.Service")
    scheduler.Connect()
    log("scheduler_connected")
    folder = scheduler.GetFolder("\\")
    task = scheduler.NewTask(0)
    task.Principal.UserId = account
    task.Principal.LogonType = 3  # TASK_LOGON_INTERACTIVE_TOKEN
    # 控制端已提权时，同用户分身与具备管理员权限的本地通道用户默认以最高权限启动执行器，
    # 避免被调起的脚本自行提权后无法 OpenProcess 或终止；标准用户仍以普通权限运行。
    task.Principal.RunLevel = int(
        IS_ELEVATED and (local_session is None or _is_local_admin_sid(worker_sid))
    )
    task.Settings.AllowDemandStart = True
    task.Settings.DisallowStartIfOnBatteries = False
    task.Settings.StopIfGoingOnBatteries = False
    task.Settings.ExecutionTimeLimit = "PT0S"
    task.Settings.Hidden = True
    action = task.Actions.Create(0)
    interpreter = Path(sys.executable).with_name("pythonw.exe")
    action.Path = str(interpreter) if interpreter.is_file() else sys.executable
    action.WorkingDirectory = str(source)
    executor_module = "app.execution_session.child_session.process_worker"
    handler_args = (
        ["--handler-module", worker_module] if worker_module != executor_module else []
    )
    if worker_module == "app.execution_session.worker_entry":
        executor_module = worker_module
        handler_args = ["--execution-worker"]
        if correlation is not None:
            handler_args.extend(["--correlation", correlation])
    action.Arguments = subprocess.list2cmdline(
        [
            "-m",
            executor_module,
            *handler_args,
            "--session-id",
            str(session_id),
            "--pipe",
            pipe_name,
            "--parent-pid",
            str(os.getpid()),
            "--diagnostics",
            str(root / "debug" / "desktop-session" / "executor-start.log"),
        ]
    )
    name = f"AUTO-MAS-DesktopSession-{uuid4().hex}"
    registration = folder.RegisterTaskDefinition(
        name, task, 2, account, pythoncom.Empty, 3, pythoncom.Empty
    )
    try:
        log("scheduled_task_registered")
        # TASK_RUN_USE_SESSION_ID | TASK_RUN_USER_SID
        if local_session is not None:
            verify_local_login(local_session, worker_sid)
        running = registration.RunEx(None, 4 | 8, session_id, worker_sid)
        if record_running is not None:
            record_running(running)
        log("scheduled_task_started")
    except BaseException:
        try:
            folder.DeleteTask(name, 0)
        except Exception as cleanup_error:
            log(
                "scheduler_cleanup_failed",
                stage="scheduler_cleanup",
                launchStage="task_scheduler",
                **error_fields(cleanup_error),
            )
        raise
    return folder, name


def create_executor_pipe(worker_sid: str | None = None):
    from .credentials import current_identity

    _, sid = current_identity()
    if worker_sid is not None:
        # Canonicalize via Windows before assembling a descriptor, never trust raw settings.
        worker_sid = win32security.ConvertSidToStringSid(
            win32security.ConvertStringSidToSid(worker_sid)
        )
    acl = f"D:P(A;;GA;;;{sid})"
    if worker_sid is not None and worker_sid != sid:
        acl += f"(A;;GRGW;;;{worker_sid})"
    attributes = pywintypes.SECURITY_ATTRIBUTES()
    attributes.SECURITY_DESCRIPTOR = (
        win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
            acl,
            1,
        )
    )
    name = rf"\\.\pipe\AUTO-MAS-DesktopSession-{uuid4().hex}"
    pipe = win32pipe.CreateNamedPipe(
        name,
        win32pipe.PIPE_ACCESS_DUPLEX | 0x00080000,  # FILE_FLAG_FIRST_PIPE_INSTANCE
        win32pipe.PIPE_TYPE_MESSAGE
        | win32pipe.PIPE_READMODE_MESSAGE
        | win32pipe.PIPE_NOWAIT
        | 8,
        1,
        65536,
        65536,
        0,
        attributes,  # PIPE_REJECT_REMOTE_CLIENTS
    )
    return name, pipe


def client_pid(pipe, expected_session: int, worker_sid: str | None = None) -> int:
    from .credentials import current_identity

    get_pid = bind(
        kernel32, "GetNamedPipeClientProcessId", W.BOOL, W.HANDLE, C.POINTER(W.ULONG)
    )
    pid = W.ULONG()
    checked(get_pid(int(pipe), C.byref(pid)), "GetNamedPipeClientProcessId")
    if process_session(pid.value) != expected_session:
        raise RuntimeError("executor_session_mismatch")
    with handle_scope(win32api.OpenProcess(0x1000, False, pid.value)) as process:
        with handle_scope(
            win32security.OpenProcessToken(process, win32con.TOKEN_QUERY)
        ) as token:
            sid = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
            if win32security.ConvertSidToStringSid(sid) != (
                worker_sid or current_identity()[1]
            ):
                raise RuntimeError("executor_account_mismatch")
    return pid.value
