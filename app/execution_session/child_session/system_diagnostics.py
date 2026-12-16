"""只读采集分身相关的 Windows 事件和组件状态，独立于连接及修复判定。"""

import os
import queue
import stat
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from xml.etree import ElementTree

import win32evtlog

from .credentials import current_identity
from .diagnostics import DesktopLog, error_fields
from .logon_events import _NS, _local_address
from .native import handle_scope, session_state

_CHANNELS = {
    "Security": "(EventID=4624 or EventID=4625 or EventID=4634 or EventID=4647 or EventID=4778 or EventID=4779)",
    "System": "(Provider[@Name='Microsoft-Windows-TerminalServices-RemoteConnectionManager'] or Provider[@Name='Microsoft-Windows-TerminalServices-LocalSessionManager'] or Provider[@Name='Schannel'])",
    # 部分系统持续产生大量 59 信息事件，容易挤掉登录、断开和重连记录。
    "Microsoft-Windows-TerminalServices-LocalSessionManager/Operational": "(EventID != 59 or Level <= 3)",
    "Microsoft-Windows-TerminalServices-RemoteConnectionManager/Operational": "",
    "Microsoft-Windows-RemoteDesktopServices-RdpCoreTS/Operational": "",
    "Microsoft-Windows-TerminalServices-RDPClient/Operational": "",
    "Microsoft-Windows-Winlogon/Operational": "",
    "Microsoft-Windows-User Profile Service/Operational": "",
}

# 只保留有明确含义的数值字段。尤其不能写出 UserData、消息正文、SID 和客户端地址。
_NUMERIC = {
    name.lower(): name
    for name in (
        "Status",
        "SubStatus",
        "LogonType",
        "SessionID",
        "ErrorCode",
        "Error",
        "Result",
        "Reason",
        "DisconnectReason",
        "ExtendedDisconnectReason",
        "HResult",
        "FailureCode",
        "State",
        "Code",
        "ReturnCode",
    )
}


def event_summary(xml: str, identity: tuple[str, str] | None) -> dict | None:
    root = ElementTree.fromstring(xml)
    system = root.find("e:System", _NS)
    if system is None:
        return None
    event_id = int(system.findtext("e:EventID", namespaces=_NS) or "")
    data = {
        node.get("Name", ""): node.text or ""
        for node in root.findall("e:EventData/e:Data", _NS)
    }
    if identity is not None:
        account, sid = identity
        domain, _, user = account.rpartition("\\")
        target = data.get("TargetUserSid", data.get("SubjectUserSid", ""))
        if target != sid:
            if target not in {"", "-", "S-1-0-0"}:
                return None
            if (
                data.get("TargetUserName", data.get("AccountName", "")).casefold()
                != user.casefold()
            ):
                return None
            if data.get(
                "TargetDomainName", data.get("AccountDomain", "")
            ).casefold() not in {"", "-", ".", domain.casefold()}:
                return None
        if event_id in {4624, 4625, 4634}:
            if data.get("LogonType") not in {"2", "3", "7", "10", "11"}:
                return None
            if data.get("LogonType") == "3" and not _local_address(
                data.get("IpAddress", "")
            ):
                return None
    timestamp = system.find("e:TimeCreated", _NS)
    if timestamp is None:
        return None
    row = {
        "id": event_id,
        "time": datetime.fromisoformat(timestamp.attrib["SystemTime"]).isoformat(),
        "level": int(system.findtext("e:Level", "0", _NS)),
        "record": int(system.findtext("e:EventRecordID", "0", _NS)),
    }
    provider = system.find("e:Provider", _NS)
    if provider is not None and provider.get("Name") in {
        "Microsoft-Windows-TerminalServices-RemoteConnectionManager",
        "Microsoft-Windows-TerminalServices-LocalSessionManager",
        "Schannel",
    }:
        row["provider"] = provider.get("Name")
    execution = system.find("e:Execution", _NS)
    if execution is not None and "ProcessID" in execution.attrib:
        row["pid"] = int(execution.attrib["ProcessID"])
    for node in root.findall("e:UserData//*", _NS):
        data[node.tag.rsplit("}", 1)[-1]] = node.text or ""
    for key, value in data.items():
        field = _NUMERIC.get(key.lower())
        if field and len(value) <= 12:
            try:
                number = int(value, 16 if value.lower().startswith("0x") else 10)
            except ValueError:
                continue
            if -(2**31) <= number < 2**32:
                row[field] = (
                    f"0x{number & 0xFFFFFFFF:08X}"
                    if field in {"Status", "SubStatus", "HResult", "ErrorCode"}
                    else number
                )
    return row


def recent_events(channel: str, since: datetime) -> dict:
    identity = current_identity() if channel == "Security" else None
    start = since.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    condition = _CHANNELS[channel]
    if condition:
        condition += " and "
    query = f"*[System[{condition}TimeCreated[@SystemTime >= '{start}']]]"
    rows = []
    skipped = 0
    with handle_scope(
        win32evtlog.EvtQuery(
            channel,
            win32evtlog.EvtQueryChannelPath | win32evtlog.EvtQueryReverseDirection,
            query,
        )
    ) as results:
        events = win32evtlog.EvtNext(results, 64, 0, 0)
        for event in events:
            with handle_scope(event):
                try:
                    row = event_summary(
                        win32evtlog.EvtRender(event, win32evtlog.EvtRenderEventXml),
                        identity,
                    )
                except Exception:
                    skipped += 1
                    continue
                if row:
                    rows.append(row)
    return {
        "events": rows[::-1],
        "limitReached": len(events) == 64,
        "parseErrors": skipped,
    }


def certificate_status() -> dict:
    import win32crypt
    import win32cryptcon as flags

    # 仅检查证书有效期和私钥关联属性，不打开私钥，也不创建不存在的存储。
    store = win32crypt.CertOpenStore(
        flags.CERT_STORE_PROV_SYSTEM,
        0,
        None,
        flags.CERT_SYSTEM_STORE_LOCAL_MACHINE
        | flags.CERT_STORE_OPEN_EXISTING_FLAG
        | flags.CERT_STORE_READONLY_FLAG,
        "Remote Desktop",
    )
    try:
        now = datetime.now(UTC)
        total = valid = linked = 0
        for cert in store.CertEnumCertificatesInStore():
            try:
                total += 1
                if cert.NotBefore <= now <= cert.NotAfter:
                    valid += 1
                    if (
                        flags.CERT_KEY_PROV_INFO_PROP_ID
                        in cert.CertEnumCertificateContextProperties()
                    ):
                        linked += 1
            finally:
                cert.CertFreeCertificateContext()
        return {"total": total, "timeValid": valid, "timeValidWithKeyReference": linked}
    finally:
        store.CertCloseStore()


def service_status() -> dict:
    import win32service

    # 补充记录辅助服务的实际状态，按需启动的服务处于停止状态也属正常。
    services = {}
    manager = win32service.OpenSCManager(None, None, win32service.SC_MANAGER_CONNECT)
    try:
        for name in (
            "TermService",
            "SessionEnv",
            "UmRdpService",
            "Schedule",
            "ProfSvc",
            "CryptSvc",
            "KeyIso",
        ):
            try:
                service = win32service.OpenService(
                    manager, name, win32service.SERVICE_QUERY_STATUS
                )
                try:
                    status = win32service.QueryServiceStatus(service)
                    services[name] = {
                        "state": status[1],
                        "win32Exit": status[3],
                        "serviceExit": status[4],
                    }
                finally:
                    win32service.CloseServiceHandle(service)
            except Exception as exc:
                services[name] = {
                    "state": "missing"
                    if getattr(exc, "winerror", None) == 1060
                    else "unavailable",
                    **error_fields(exc),
                }
    finally:
        win32service.CloseServiceHandle(manager)
    return services


def components() -> dict:
    windows = Path(os.environ["SystemRoot"])
    system = windows / "System32"
    paths = {
        name: system / name
        for name in (
            "atl.dll",
            "mstscax.dll",
            "termsrv.dll",
            "rdpcorets.dll",
            "rdpbase.dll",
            "wtsapi32.dll",
            "ncrypt.dll",
            "credssp.dll",
            "schannel.dll",
            "taskschd.dll",
            "userinit.exe",
            "winlogon.exe",
            "dwm.exe",
            "sihost.exe",
            "rdpclip.exe",
            "drivers/rdpbus.sys",
        )
    }
    paths["explorer.exe"] = windows / "explorer.exe"
    crypto = Path(os.environ["ProgramData"]) / "Microsoft/Crypto"
    paths["MachineKeys"] = crypto / "RSA/MachineKeys"
    paths["Keys"] = crypto / "Keys"
    result: dict = {}
    for name, path in paths.items():
        try:
            info = path.stat()
            if name in {"MachineKeys", "Keys"}:
                result[name] = (
                    "present" if stat.S_ISDIR(info.st_mode) else "not_directory"
                )
            elif not stat.S_ISREG(info.st_mode):
                result[name] = "not_file"
            else:
                result[name] = "present" if info.st_size else "empty"
        except FileNotFoundError:
            result[name] = "missing"
        except OSError as exc:
            result[name] = error_fields(exc)
    try:
        result["services"] = service_status()
    except Exception as exc:
        result["services"] = error_fields(exc)
    try:
        result["rdpCertificates"] = certificate_status()
    except Exception as exc:
        result["rdpCertificates"] = {
            "state": "missing"
            if getattr(exc, "winerror", None) in {2, 3}
            else "unavailable",
            **error_fields(exc),
        }
    return result


def shell_status(session: int) -> dict:
    import win32ts

    shell: dict[str, list[int]] = {
        name: []
        for name in (
            "winlogon.exe",
            "userinit.exe",
            "explorer.exe",
            "sihost.exe",
            "dwm.exe",
            "rdpclip.exe",
        )
    }
    for sid, pid, name, _ in win32ts.WTSEnumerateProcesses(
        win32ts.WTS_CURRENT_SERVER_HANDLE, 1, 0
    ):
        if sid == session and name.lower() in shell:
            shell[name.lower()].append(pid)
    return {"sessionId": session, "state": session_state(session), "shell": shell}


class SystemDiagnostics:
    """在后台串行读取事件，避免在 ActiveX 消息循环中等待 Windows 日志服务。"""

    def __init__(self, log: DesktopLog) -> None:
        self.log = log
        self.pending: queue.Queue[tuple[str, int | None]] = queue.Queue(maxsize=8)
        self.worker: threading.Thread | None = None

    def request(self, reason: str, session: int | None) -> None:
        try:
            if self.worker is None or not self.worker.is_alive():
                self.worker = threading.Thread(target=self._collect, daemon=True)
                self.worker.start()
            self.pending.put_nowait((reason, session))
        except (RuntimeError, queue.Full) as exc:
            self.log("snapshot_skipped", **error_fields(exc))

    def _collect(self) -> None:
        last: dict[str, datetime] = {}
        previous_shell = None
        while True:
            reason, session = self.pending.get()
            periodic = reason == "sample"
            if not periodic:
                try:
                    self.log("components", reason=reason, items=components())
                except Exception as exc:
                    self.log("components_unavailable", **error_fields(exc))
            if session is not None:
                try:
                    shell = shell_status(session)
                    if shell != previous_shell or not periodic:
                        self.log("desktop_shell", reason=reason, **shell)
                    previous_shell = shell
                except Exception as exc:
                    self.log("shell_unavailable", **error_fields(exc))
            now = datetime.now(UTC)
            for channel in _CHANNELS:
                window = timedelta(minutes=30 if channel == "System" else 3)
                since = max(last.get(channel, now - window), now - window)
                try:
                    result = recent_events(channel, since)
                    if not periodic or result["events"] or result["parseErrors"]:
                        self.log(
                            "windows_events",
                            reason=reason,
                            channel=channel,
                            since=since.isoformat(),
                            **result,
                        )
                except Exception as exc:
                    if not periodic:
                        self.log(
                            "channel_unavailable", channel=channel, **error_fields(exc)
                        )
                else:
                    last[channel] = now
