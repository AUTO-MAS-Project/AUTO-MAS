"""受保护的分身恢复日志及限时恢复助手。"""

# 部分自启动抑制和恢复机制参考 batvbs/DesktopTwin 项目 https://github.com/batvbs/DesktopTwin
# 参考 v0.6.1 StartupRecoveryCommand.cs 的进程代次核验与 StartupSnoozeJournal.cs
# 的恢复记录校验。独立实现为受保护的事务记录和短期任务，不从源码目录以 SYSTEM 启动解释器。

import hashlib
import json
import re
import time
import traceback
import winreg
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pythoncom
import win32api
import win32event
from win32com.client import Dispatch

from .pending_reboot import _assert_admin_key, _create

_KEY = r"Software\AUTO-MAS\DesktopSession\StartupTransaction"
_MUTEX = r"Global\AUTO-MAS.DesktopSession.StartupTransaction"
_PREFIX = "AUTO-MAS-StartupRecovery-"


@contextmanager
def serialized() -> Iterator[None]:
    mutex = win32event.CreateMutex(None, False, _MUTEX)
    try:
        status = win32event.WaitForSingleObject(mutex, 500)
        if status not in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED):
            raise TimeoutError
        try:
            yield
        finally:
            win32event.ReleaseMutex(mutex)
    finally:
        mutex.Close()


def _open(write: bool = False) -> Any:
    flags = winreg.KEY_READ | winreg.KEY_WOW64_64KEY
    if write:
        flags |= winreg.KEY_SET_VALUE
    key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _KEY, 0, flags)
    try:
        _assert_admin_key(key)
        return key
    except Exception:
        key.Close()
        raise


def _raw() -> str | None:
    try:
        with _open() as key:
            value, kind = winreg.QueryValueEx(key, "Pending")
            if (
                kind != winreg.REG_SZ
                or not isinstance(value, str)
                or len(value) > 262144
            ):
                raise ValueError
            return value
    except FileNotFoundError:
        return None


def load() -> dict[str, Any] | None:
    raw = _raw()
    if raw is None:
        return None
    data = json.loads(raw)
    if not isinstance(data, dict) or not re.fullmatch("[a-f0-9]{32}", data["id"]):
        raise ValueError
    return data


def save(data: dict[str, Any]) -> None:
    if _raw() is not None:
        raise ValueError
    raw = json.dumps(data, separators=(",", ":"))
    if len(raw) > 262144:
        raise ValueError
    try:
        key = _open(True)
    except FileNotFoundError:
        _create(_KEY, volatile=False).Close()
        key = _open(True)
    with key:
        winreg.SetValueEx(key, "Intent", 0, winreg.REG_SZ, "0" * len(data["rows"]))
        winreg.SetValueEx(key, "Pending", 0, winreg.REG_SZ, raw)
        winreg.FlushKey(key)
    if _raw() != raw:
        raise OSError("startup journal verification failed")


def intent(count: int) -> str:
    with _open() as key:
        mask, kind = winreg.QueryValueEx(key, "Intent")
    if kind != winreg.REG_SZ or len(mask) != count or not re.fullmatch("[01]+", mask):
        raise ValueError
    return mask


def mark(mask: str) -> None:
    # 恢复只能覆盖实际进入过写入阶段的值。若采集后被外部改成同一临时值，不能误恢复。
    with _open(True) as key:
        winreg.SetValueEx(key, "Intent", 0, winreg.REG_SZ, mask)
        winreg.FlushKey(key)
    if intent(len(mask)) != mask:
        raise OSError("startup intent verification failed")


def shorten(operation: str, seconds: float) -> None:
    with serialized():
        if (data := load()) is not None and data["id"] == operation:
            with _open(True) as key:
                winreg.SetValueEx(
                    key, "End", 0, winreg.REG_QWORD, int((time.time() + seconds) * 1000)
                )


# 任务只携带本次事务的标识和日志摘要。目录项名等用户数据始终作为数据处理，
# 不拼接为脚本；不加载用户配置文件，不启动工作树或用户目录下的任何文件。
# 启动后用户配置单元可能尚未加载，保留任务等待目标用户登录，不把 SYSTEM 的 HKCU 当用户。
_RECOVERY = r"""
$ErrorActionPreference = 'Stop'
$id = 'OPERATION_ID'
$root = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey('JOURNAL_KEY',$true)
$watch = [Diagnostics.Stopwatch]::StartNew()
function getRecord {
    $raw = $root.GetValue('Pending')
    if ($null -eq $raw) { return }
    $sha = [Security.Cryptography.SHA256]::Create()
    try { $hash = [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($raw))).Replace('-','') }
    finally { $sha.Dispose() }
    if ($hash -ne 'JOURNAL_HASH') { throw 'invalid recovery record' }
    $record = ConvertFrom-Json -InputObject $raw
    if ($record.id -ne $id) { throw 'invalid operation' }
    return $record
}
function ownerAlive($record) {
    if ($watch.Elapsed.TotalSeconds -ge 180) { return $false }
    $now = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
    if ($now -ge $record.until -or $now -ge $root.GetValue('End',$record.until)) { return $false }
    try {
        $process = [Diagnostics.Process]::GetProcessById($record.pid)
        return [Math]::Abs(([DateTimeOffset]$process.StartTime).ToUnixTimeMilliseconds() - $record.started) -lt 5
    } catch { return $false }
}
function matches($key,$row,$expected) {
    $actual = $key.GetValue($row.name,$null,'DoNotExpandEnvironmentNames')
    if ($null -eq $actual -or $null -eq $expected) { return $null -eq $actual -and $null -eq $expected }
    if ([int]$key.GetValueKind($row.name) -ne $expected[0]) { return $false }
    if ($expected[0] -eq 3) { return [Convert]::ToBase64String($actual) -ceq $expected[1] }
    return $actual -eq $expected[1]
}
function restore($record) {
    $done = $true
    $mask = $root.GetValue('Intent')
    if ($mask -notmatch '^[01]+$' -or $mask.Length -ne $record.rows.Count) { throw 'invalid write intent' }
    $i = -1
    foreach ($row in $record.rows) {
        $i++
        if ($mask[$i] -eq '0') { continue }
        if ($row.task) {
            try {
                $scheduler = New-Object -ComObject Schedule.Service
                $scheduler.Connect()
                $task = $scheduler.GetFolder('\').GetTask($row.task)
                $def = $task.Definition
                $def.Settings.Enabled = $true
                $hash = [Security.Cryptography.SHA256]::Create()
                $definition = $def.XmlText + $task.GetSecurityDescriptor(5)
                $signature = [BitConverter]::ToString($hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($definition))).Replace('-','')
                if ($task.Path -cne $row.task -or $signature -ne $row.definition) { throw 'task changed' }
                $target = $def.Actions.Item(1).Path
                if ($target -notmatch '^[A-Za-z]:\\.*\.exe$') { throw 'unsupported task target' }
                $stream = [IO.File]::OpenRead($target)
                try {
                    $binary = [BitConverter]::ToString($hash.ComputeHash($stream)).Replace('-','').ToLowerInvariant()
                    $inputText = $def.XmlText + $task.GetSecurityDescriptor(5) + $binary
                    $digest = [BitConverter]::ToString($hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($inputText))).Replace('-','')
                } finally { $stream.Dispose(); $hash.Dispose() }
                if ($task.Path -cne $row.task -or $digest -ne $row.identity) { throw 'task changed' }
                if (!$task.Enabled) { $task.Enabled = $true }
                if (!$task.Enabled) { throw 'task disabled' }
            } catch { $done = $false }
            continue
        }
        $base = [Microsoft.Win32.Registry]::LocalMachine
        $path = $row.path
        if ($row.hive -eq 'user') {
            $base = [Microsoft.Win32.Registry]::Users
            $hive = $record.sid
            if ($row.name -eq 'State' -and $path.StartsWith('Software\Classes\')) {
                $hive += '_Classes'
                $path = $path.Substring('Software\Classes\'.Length)
            }
            $profile = $base.OpenSubKey($hive)
            if ($null -eq $profile) { $done = $false; continue }
            $profile.Close()
            $path = $hive + '\' + $path
        }
        $key = $null
        try {
            $key = $base.OpenSubKey($path,$true)
            if (!$key -or !(matches $key $row $row.applied)) { continue }
            if ($null -eq $row.previous) { $key.DeleteValue($row.name,$false) }
            elseif ($row.previous[0] -eq 3) { $key.SetValue($row.name,[Convert]::FromBase64String($row.previous[1]),'Binary') }
            else { $key.SetValue($row.name,[int]$row.previous[1],'DWord') }
            $key.Flush()
            if (!(matches $key $row $row.previous)) { $done = $false }
        } catch { $done = $false }
        finally { if ($key) { $key.Close() } }
    }
    return $done
}
$record = getRecord
if ($record -and (ownerAlive $record)) {
    $root.SetValue('Ready',$id)
    while ((ownerAlive $record) -and $root.GetValue('Ready') -eq $id) { [Threading.Thread]::Sleep(200) }
}
$mutex = [Threading.Mutex]::new($false,'MUTEX_NAME')
for ($i = 0; $i -lt 90; $i++) {
    try { $held = $mutex.WaitOne(3000) } catch [Threading.AbandonedMutexException] { $held = $true }
    if ($held) {
        try {
            $record = getRecord
            if (!$record -or (restore $record)) {
                $scheduler = New-Object -ComObject Schedule.Service
                $scheduler.Connect()
                $folder = $scheduler.GetFolder('\')
                if ($record) {
                    $folder.DeleteTask('TASK_NAME',0)
                    foreach ($name in 'Ready','End','Pending','Intent') { $root.DeleteValue($name,$false) }
                    $root.Flush()
                }
                exit 0
            }
        } finally { $mutex.ReleaseMutex() }
    }
    [Threading.Thread]::Sleep(500)
}
exit 1
"""


def _args(operation: str, raw: str) -> str:
    command = (
        _RECOVERY.replace("OPERATION_ID", operation)
        .replace("JOURNAL_HASH", hashlib.sha256(raw.encode()).hexdigest())
        .replace("JOURNAL_KEY", _KEY)
        .replace("MUTEX_NAME", _MUTEX)
        .replace("TASK_NAME", _PREFIX + operation)
    )
    return '-NoProfile -NonInteractive -Command "' + command + '"'


@contextmanager
def apartment() -> Iterator[None]:
    # 最后一份 COM 代理要在 CoUninitialize 前释放。让调用栈先退出，再结束本次初始化。
    initialized = False
    try:
        try:
            pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
            initialized = True
        except pythoncom.com_error as exc:
            if exc.hresult & 0xFFFFFFFF != 0x80010106:  # RPC_E_CHANGED_MODE
                raise
        yield
    except Exception as exc:
        traceback.clear_frames(exc.__traceback__)
        raise
    finally:
        if initialized:
            pythoncom.CoUninitialize()


@contextmanager
def scheduler() -> Iterator[tuple[Any, Any]]:
    service = Dispatch("Schedule.Service")
    service.Connect()
    yield service, service.GetFolder(chr(92))


@apartment()
def arm(data: dict[str, Any]) -> None:
    raw = _raw()
    if raw is None or json.loads(raw) != data:
        raise ValueError
    operation = data["id"]
    name = _PREFIX + operation
    with scheduler() as (service, folder):
        task = service.NewTask(0)
        task.Principal.UserId = "SYSTEM"
        task.Principal.LogonType = 5  # TASK_LOGON_SERVICE_ACCOUNT
        task.Principal.RunLevel = 1
        task.Settings.AllowDemandStart = True
        task.Settings.ExecutionTimeLimit = "PT5M"
        task.Settings.DisallowStartIfOnBatteries = False
        task.Settings.StopIfGoingOnBatteries = False
        task.Settings.MultipleInstances = 2  # TASK_INSTANCES_IGNORE_NEW
        task.Triggers.Create(8)  # TASK_TRIGGER_BOOT
        task.Triggers.Create(9).UserId = data["sid"]
        action = task.Actions.Create(0)
        action.Path = str(
            Path(win32api.GetSystemDirectory())
            / "WindowsPowerShell/v1.0/powershell.exe"
        )
        action.Arguments = _args(operation, raw)
        registered = folder.RegisterTaskDefinition(
            name, task, 2, "SYSTEM", pythoncom.Empty, 5, "D:P(A;;FA;;;SY)(A;;FA;;;BA)"
        )
        registered.Run(None)
        limit = time.monotonic() + 10
        with _open() as key:
            while time.monotonic() < limit:
                try:
                    value, kind = winreg.QueryValueEx(key, "Ready")
                    if (
                        kind == winreg.REG_SZ
                        and value == operation
                        and registered.State == 4
                    ):
                        return
                except FileNotFoundError:
                    pass
                time.sleep(0.05)
    raise TimeoutError("recovery assistant not ready")


@apartment()
def alive(operation: str) -> bool:
    with scheduler() as (_, folder):
        return bool(folder.GetTask(_PREFIX + operation).State == 4)


@apartment()
def finish(operation: str) -> None:
    from pywintypes import com_error

    raw = _raw()
    if raw is None or json.loads(raw)["id"] != operation:
        raise ValueError
    name = _PREFIX + operation
    with scheduler() as (_, folder):
        try:
            task = folder.GetTask(name)
        except com_error as exc:
            if exc.hresult & 0xFFFFFFFF != 0x80070002:
                raise
        else:
            if task.Definition.Actions.Item(1).Arguments.replace("\r", "") != _args(
                operation, raw
            ):
                raise ValueError
            folder.DeleteTask(name, 0)
    with _open(True) as key:
        for field in ("Ready", "End", "Pending", "Intent"):
            try:
                winreg.DeleteValue(key, field)
            except FileNotFoundError:
                pass
        winreg.FlushKey(key)
