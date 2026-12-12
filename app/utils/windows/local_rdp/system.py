"""本机 RDP 环境检测和 RDP Wrapper 安装事务。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
import winreg
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID, uuid4

import pywintypes
import win32api
import win32con
import win32event
import win32file
import win32process
import win32security
import win32service
import win32serviceutil
import win32ts
from win32com.shell import shell, shellcon

TERM_SERVER = r"SYSTEM\CurrentControlSet\Control\Terminal Server"
SERVICE_PARAMETERS = r"SYSTEM\CurrentControlSet\Services\TermService\Parameters"
POLICY = r"SOFTWARE\Policies\Microsoft\Windows NT\Terminal Services"
RDP_TCP = TERM_SERVER + r"\WinStations\RDP-Tcp"
SERVICE = "TermService"
REGISTRY_CHANGES = (
    (SERVICE_PARAMETERS, "ServiceDll", None),
    (TERM_SERVER, "fDenyTSConnections", 0),
    (TERM_SERVER, "fSingleSessionPerUser", 1),
    (POLICY, "fDenyTSConnections", None),
    (POLICY, "fSingleSessionPerUser", None),
)

# 来自 Yomori RdpToolHashes.cs 的上游 v1.8.9.9 附件基线。
RELEASE = "https://github.com/sebaxakerhtc/rdpwrap/releases/download/v1.8.9.9/"
TOOLS = {
    "RDPW_Installer.exe": "932bcf6c68e34fb99ffafb5ae62a1473fe761d961034cb5630dc3a9ba9155ccb",
    "RDPW_Uninstaller.exe": "ab66ac087a6f0c825cd4c49b282de4ae77c362c73d7664611c995de8fea8f0f6",
}
INI_URL = (
    "https://raw.githubusercontent.com/sebaxakerhtc/rdpwrap.ini/master/rdpwrap.ini"
)


def _system_dll() -> Path:
    return Path(win32api.GetSystemDirectory()) / "termsrv.dll"


def _install_directory() -> Path:
    return Path(os.environ.get("ProgramW6432", r"C:\Program Files")) / "RDP Wrapper"


def _registry(key: str, name: str) -> tuple[str | int, int] | None:
    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, key, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY
        ) as handle:
            value, kind = winreg.QueryValueEx(handle, name)
    except FileNotFoundError:
        return None
    if not isinstance(value, (str, int)):
        raise RuntimeError(f"不支持的注册表值类型：{name}")
    return value, kind


def _write_registry(key: str, name: str, value: tuple[str | int, int] | None) -> None:
    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            key,
            0,
            winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY,
        ) as handle:
            if value is None:
                winreg.DeleteValue(handle, name)
            else:
                winreg.SetValueEx(handle, name, 0, value[1], value[0])
    except FileNotFoundError:
        if value is not None:
            raise


def _dll_path() -> Path | None:
    dll = _registry(SERVICE_PARAMETERS, "ServiceDll")
    if not dll or not isinstance(dll[0], str):
        return None
    return Path(win32api.ExpandEnvironmentStrings(dll[0].strip('"')))


@contextmanager
def _service(access: int, name: str = SERVICE):
    manager = win32service.OpenSCManager(None, None, win32service.SC_MANAGER_CONNECT)
    try:
        service = win32service.OpenService(manager, name, access)
        try:
            yield service
        finally:
            win32service.CloseServiceHandle(service)
    finally:
        win32service.CloseServiceHandle(manager)


def _versions() -> list[str]:
    path = str(_system_dll())
    fixed = win32api.GetFileVersionInfo(path, "\\")
    ms, ls = fixed["FileVersionMS"], fixed["FileVersionLS"]
    versions = [f"{ms >> 16}.{ms & 65535}.{ls >> 16}.{ls & 65535}"]
    try:
        translations = win32api.GetFileVersionInfo(path, r"\VarFileInfo\Translation")
        for language, codepage in translations:
            key = rf"\StringFileInfo\{language:04x}{codepage:04x}\FileVersion"
            text = win32api.GetFileVersionInfo(path, key)
            result = re.search(r"\d+\.\d+\.\d+\.\d+", text)
            if result and result[0] not in versions:
                versions.append(result[0])
    except pywintypes.error:
        pass
    return versions


def _ini_covers(data: bytes, versions: list[str]) -> bool:
    section = ""
    for raw in data.decode("utf-8-sig", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith((";", "#")):
            continue
        if line.startswith("["):
            section = line[1:].partition("]")[0].strip()
            continue
        key, delimiter, _ = line.partition("=")
        if (
            section in versions
            and delimiter
            and key.rstrip().casefold().endswith(".x64")
        ):
            return True
    return False


def _sessions():
    return win32ts.WTSEnumerateSessions(win32ts.WTS_CURRENT_SERVER_HANDLE, 1, 0)


def connection_port() -> int:
    value = _registry(RDP_TCP, "PortNumber")
    if value is None:
        return 3389
    port, kind = value
    if kind != winreg.REG_DWORD or not isinstance(port, int) or not 1 <= port <= 65535:
        raise RuntimeError("RDP 监听端口配置无效")
    return port


def detect() -> dict:
    checks: list[dict[str, str]] = []

    def add(key: str, ok: bool, detail: str) -> None:
        checks.append(
            {"key": key, "status": "ok" if ok else "warning", "detail": detail}
        )

    dll = None
    try:
        dll = _dll_path()
        installed = bool(dll and dll.name.casefold() == "rdpwrap.dll" and dll.is_file())
        add(
            "wrapper",
            installed,
            "RDP Wrapper 已安装" if installed else "未检测到可用的 RDP Wrapper",
        )
    except OSError:
        add("wrapper", False, "无法读取 RDP Wrapper 状态")
    try:
        with _service(win32service.SERVICE_QUERY_STATUS) as service:
            running = (
                win32service.QueryServiceStatus(service)[1]
                == win32service.SERVICE_RUNNING
            )
        add(
            "term_service",
            running,
            "TermService 正在运行" if running else "TermService 未运行",
        )
    except pywintypes.error:
        add("term_service", False, "无法读取 TermService 状态")
    try:
        listening = any(
            entry["WinStationName"].casefold() == "rdp-tcp"
            and entry["State"] == win32ts.WTSListen
            for entry in _sessions()
        )
        add(
            "listener",
            listening,
            "RDP-Tcp 正在监听" if listening else "未检测到 RDP-Tcp 监听",
        )
    except pywintypes.error:
        add("listener", False, "无法读取 RDP 监听状态")
    try:
        versions = _versions()
        ini = (
            dll.parent
            if dll and dll.name.casefold() == "rdpwrap.dll"
            else _install_directory()
        ) / "rdpwrap.ini"
        covered = ini.is_file() and _ini_covers(ini.read_bytes(), versions)
        suffix = "已被 INI 覆盖" if covered else "尚未被 INI 覆盖"
        add("version", covered, f"TermService {versions[0]} {suffix}")
    except (OSError, KeyError, pywintypes.error):
        add("version", False, "无法检测 TermService 版本或 INI 配置")
    return {"checks": checks}


def _require_idle() -> None:
    for entry in _sessions():
        name = entry["WinStationName"].casefold()
        if name in {"console", "services", "rdp-tcp"}:
            continue
        if entry["State"] in (win32ts.WTSActive, win32ts.WTSConnected):
            raise RuntimeError("存在活动的远程桌面会话，请先断开")


def _download(url: str, limit: int) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "AUTO-MAS local RDP"})
    with urllib.request.urlopen(request, timeout=32) as response:
        if not response.url.startswith("https://"):
            raise RuntimeError("RDP 组件下载地址不安全")
        data = response.read(limit + 1)
    if not data or len(data) > limit:
        raise RuntimeError("RDP 组件下载文件大小异常")
    return data


def _fetch_tool(work: Path, name: str) -> Path:
    data = _download(RELEASE + name, 40 * 1024 * 1024)
    if not data.startswith(b"MZ") or hashlib.sha256(data).hexdigest() != TOOLS[name]:
        raise RuntimeError(f"RDP 组件摘要校验失败：{name}")
    path = work / name
    path.write_bytes(data)
    return path


def _run_tool(path: Path, action: str) -> None:
    result = subprocess.run(
        [str(path), action],
        cwd=path.parent,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
        timeout=180,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(f"{path.name} 退出码为 {result.returncode}")


def _wait_service(service, target: int) -> None:
    deadline = time.monotonic() + 20
    while win32service.QueryServiceStatus(service)[1] != target:
        if time.monotonic() >= deadline:
            raise RuntimeError("等待 TermService 状态超时")
        time.sleep(0.25)


def _stop_service(service) -> None:
    state = win32service.QueryServiceStatus(service)[1]
    if state == win32service.SERVICE_STOPPED:
        return
    if state != win32service.SERVICE_STOP_PENDING:
        try:
            win32service.ControlService(service, win32service.SERVICE_CONTROL_STOP)
        except pywintypes.error as exc:
            if exc.winerror != 1051:
                raise
            win32serviceutil.StopServiceWithDeps(SERVICE, waitSecs=20)
    _wait_service(service, win32service.SERVICE_STOPPED)


def _start_service(service) -> None:
    state = win32service.QueryServiceStatus(service)[1]
    if state == win32service.SERVICE_RUNNING:
        return
    if state != win32service.SERVICE_START_PENDING:
        win32service.StartService(service, None)
    _wait_service(service, win32service.SERVICE_RUNNING)


def _service_start_type(service, start_type: int) -> None:
    no_change = win32service.SERVICE_NO_CHANGE
    win32service.ChangeServiceConfig(
        service, no_change, start_type, no_change, None, None, 0, None, None, None, None
    )


def _running_dependents(service) -> list[str]:
    names: list[str] = []
    for name, _, status in win32service.EnumDependentServices(
        service, win32service.SERVICE_ACTIVE
    ):
        if status[1] != win32service.SERVICE_RUNNING:
            continue
        names.append(name)
        with _service(win32service.SERVICE_ENUMERATE_DEPENDENTS, name) as dependent:
            names.extend(_running_dependents(dependent))
    return list(dict.fromkeys(names))


def _restart_dependents(names: list[str]) -> None:
    for name in names:
        with _service(
            win32service.SERVICE_START | win32service.SERVICE_QUERY_STATUS, name
        ) as dependent:
            _start_service(dependent)


def _ledger(work: Path, record: dict) -> None:
    stage = work / "transaction.tmp"
    with stage.open("w", encoding="utf-8") as output:
        json.dump(record, output, ensure_ascii=False, indent=2)
        output.flush()
        os.fsync(output.fileno())
    stage.replace(work / "transaction.json")


def _write_ini(path: Path, data: bytes) -> None:
    stage = path.with_name(f"{path.name}.{uuid4()}.tmp")
    try:
        with stage.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        stage.replace(path)
    finally:
        stage.unlink(missing_ok=True)


def _transaction_directory(transaction: str) -> Path:
    root = Path(os.environ.get("ProgramData", r"C:\ProgramData"))
    work = root / f"AUTO-MAS-RDP-{UUID(transaction)}"
    security = pywintypes.SECURITY_ATTRIBUTES()
    security.SECURITY_DESCRIPTOR = (
        win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
            "D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FR;;;AU)", 1
        )
    )
    win32file.CreateDirectory(str(work), security)
    return work


def _transaction(transaction: str) -> None:
    before = detect()
    if all(item["status"] == "ok" for item in before["checks"]):
        return
    original_dll = _dll_path()
    install_directory = _install_directory()
    expected_dll = install_directory / "rdpwrap.dll"
    if original_dll not in (_system_dll(), expected_dll):
        raise RuntimeError("当前 ServiceDll 来源不明，请先检查本机 RDP 组件")
    already_installed = original_dll == expected_dll
    if not already_installed and install_directory.exists():
        raise RuntimeError("RDP Wrapper 安装目录已存在，请先检查旧组件")
    if _registry(POLICY, "fDenyTSConnections") == (1, winreg.REG_DWORD):
        raise RuntimeError("Windows 策略禁止远程桌面连接")
    _require_idle()
    versions = _versions()
    ini = install_directory / "rdpwrap.ini"
    old_ini = ini.read_bytes() if ini.is_file() else None
    new_ini = (
        old_ini
        if old_ini is not None and _ini_covers(old_ini, versions)
        else _download(INI_URL, 4 * 1024 * 1024)
    )
    if not _ini_covers(new_ini, versions):
        raise RuntimeError(f"上游配置暂未覆盖 TermService {versions[0]}")

    work = _transaction_directory(transaction)
    installer = (
        _fetch_tool(work, "RDPW_Installer.exe") if not already_installed else None
    )
    uninstaller = _fetch_tool(work, "RDPW_Uninstaller.exe") if installer else None
    if old_ini is not None:
        (work / "rdpwrap.ini.bak").write_bytes(old_ini)
    registry = [(key, name, _registry(key, name)) for key, name, _ in REGISTRY_CHANGES]
    access = (
        win32service.SERVICE_QUERY_CONFIG
        | win32service.SERVICE_CHANGE_CONFIG
        | win32service.SERVICE_QUERY_STATUS
        | win32service.SERVICE_STOP
        | win32service.SERVICE_START
        | win32service.SERVICE_ENUMERATE_DEPENDENTS
    )
    with _service(access) as service:
        original_start_type = win32service.QueryServiceConfig(service)[1]
        original_state = win32service.QueryServiceStatus(service)[1]
        dependents = _running_dependents(service)
        record = {
            "state": "prepared",
            "version": versions,
            "registry": registry,
            "service_start_type": original_start_type,
            "service_state": original_state,
            "service_dependents": dependents,
            "installed_before": already_installed,
        }
        _ledger(work, record)
        _require_idle()
        if _dll_path() != original_dll:
            raise RuntimeError("RDP 环境已变化，请重新检测")
        record["state"] = "applying"
        _ledger(work, record)
        try:
            if installer:
                _run_tool(installer, "-i")
            if _dll_path() != expected_dll or not expected_dll.is_file():
                raise RuntimeError("RDP Wrapper 未注册到远程桌面服务")
            _stop_service(service)
            _write_ini(ini, new_ini)
            for key, name, target in REGISTRY_CHANGES:
                if target is not None:
                    _write_registry(key, name, (target, winreg.REG_DWORD))
            if (
                win32service.QueryServiceConfig(service)[1]
                == win32service.SERVICE_DISABLED
            ):
                _service_start_type(service, win32service.SERVICE_DEMAND_START)
            _start_service(service)
            _restart_dependents(dependents)
            deadline = time.monotonic() + 10
            while True:
                if all(item["status"] == "ok" for item in detect()["checks"]):
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeError("安装后未通过 RDP 复检")
                time.sleep(0.4)
            record["state"] = "completed"
            _ledger(work, record)
        except Exception as failure:
            try:
                if uninstaller and _dll_path() == expected_dll:
                    _run_tool(uninstaller, "-u")
                _stop_service(service)
                if already_installed:
                    if old_ini is None:
                        ini.unlink(missing_ok=True)
                    else:
                        _write_ini(ini, old_ini)
                for key, name, original in reversed(registry):
                    _write_registry(key, name, original)
                _service_start_type(service, original_start_type)
                if original_state == win32service.SERVICE_RUNNING:
                    _start_service(service)
                    _restart_dependents(dependents)
                record["state"] = "rolled_back"
                _ledger(work, record)
            except Exception as restore_failure:
                record["state"] = "recovery_required"
                _ledger(work, record)
                raise RuntimeError(
                    f"解锁失败，事务需要恢复：{transaction}"
                ) from restore_failure
            raise RuntimeError(
                f"{failure}。已恢复系统设置，事务：{transaction}"
            ) from failure


def unlock() -> dict:
    transaction = str(uuid4())
    if shell.IsUserAnAdmin():
        _transaction(transaction)
        return detect()
    try:
        launched = shell.ShellExecuteEx(
            fMask=shellcon.SEE_MASK_NOCLOSEPROCESS | shellcon.SEE_MASK_FLAG_DDEWAIT,
            lpVerb="runas",
            lpFile=sys.executable,
            lpParameters=subprocess.list2cmdline(
                ["-E", "-s", "-m", "app.utils.windows.local_rdp.system", transaction]
            ),
            lpDirectory=os.getcwd(),
            nShow=win32con.SW_HIDE,
        )
    except pywintypes.error as exc:
        if exc.winerror == 1223:
            raise RuntimeError("已取消管理员授权") from exc
        raise
    process = launched["hProcess"]
    try:
        win32event.WaitForSingleObject(process, win32event.INFINITE)
        status = win32process.GetExitCodeProcess(process)
    finally:
        process.Close()
    if status:
        raise RuntimeError(f"解锁未完成。请重新检测并查看事务 {transaction}")
    return detect()


if __name__ == "__main__":
    if not shell.IsUserAnAdmin() or len(sys.argv) != 2:
        raise SystemExit(1)
    _transaction(str(UUID(sys.argv[1])))
