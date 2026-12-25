"""记录 Windows 上 RDP 事务修改前的状态。"""

import winreg
from hashlib import file_digest
from pathlib import Path

import win32service as scm
from pydantic import BaseModel, Field

from . import system
from .recovery import StepBlocked, inspect_path

POLICY = r"SOFTWARE\Policies\Microsoft\Windows NT\Terminal Services"
DLL = (system.SERVICE_PARAMETERS, "ServiceDll")
SETTINGS = {
    (system.TERM_SERVER, "fDenyTSConnections"): 0,
    (system.TERM_SERVER, "fSingleSessionPerUser"): 1,
}
POLICY_KEYS = {(POLICY, name) for _, name in SETTINGS}
ADDINS = system.TERM_SERVER + r"\AddIns"
ADDIN_SETTINGS = {
    (ADDINS + r"\Clip Redirector", "Name"): "RDPClip",
    (ADDINS + r"\Clip Redirector", "Type"): 3,
    (ADDINS + r"\DND Redirector", "Name"): "RDPDND",
    (ADDINS + r"\DND Redirector", "Type"): 3,
    (ADDINS + r"\Dynamic VC", "Type"): 0xFFFFFFFF,
}
ADDIN_KEYS = {ADDINS, *(key for key, _ in ADDIN_SETTINGS)}
LICENSING = system.TERM_SERVER + r"\Licensing Core"
INSTALLER_KEYS = {LICENSING, *ADDIN_KEYS}
INSTALLER_SETTINGS = {
    (LICENSING, "EnableConcurrentSessions"): 1,
    (
        r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon",
        "AllowMultipleTSSessions",
    ): 1,
    **ADDIN_SETTINGS,
}
INSTALLER_SERVICES = ("SessionEnv", "CertPropSvc")
FIREWALL_RULES = r"SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters\FirewallPolicy\FirewallRules"
BASE_REGISTRY = {DLL, *SETTINGS, *POLICY_KEYS}
STABLE = (scm.SERVICE_RUNNING, scm.SERVICE_STOPPED)

RegistryValue = tuple[str | int, int] | None
RegistrySnapshot = dict[tuple[str, str], RegistryValue]


class ServiceSnapshot(BaseModel, strict=True, extra="forbid"):
    start: int = Field(ge=scm.SERVICE_AUTO_START, le=scm.SERVICE_DISABLED)
    state: int


class InstallerSnapshot(BaseModel, strict=True, extra="forbid"):
    services: dict[str, ServiceSnapshot]
    cohosted_running: list[str]
    registry_keys: dict[str, bool]
    firewall_rules: dict[str, str]
    wrapper_files: dict[str, str] | None


class Snapshot(BaseModel, strict=True, extra="ignore"):
    version: list[str] = Field(min_length=1)
    registry: list[tuple[str, str, RegistryValue]]
    service_start_type: int = Field(ge=scm.SERVICE_AUTO_START, le=scm.SERVICE_DISABLED)
    service_state: int
    service_dependents: list[str]
    installed_before: bool = False
    kind: str | None = None
    policySingleSessionPresent: bool = False
    iniSha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    appliedIniSha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    installer: InstallerSnapshot | None = None


def registry_key_exists(path: str) -> bool:
    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, path, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY
        ):
            return True
    except FileNotFoundError:
        return False


def firewall_rules() -> dict[str, str]:
    """读取本机持久规则的 ID 和完整值，以便逐项确认厂商同名规则。"""
    rules = {}
    with winreg.OpenKey(
        winreg.HKEY_LOCAL_MACHINE,
        FIREWALL_RULES,
        0,
        winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
    ) as key:
        for index in range(winreg.QueryInfoKey(key)[1]):
            name, value, kind = winreg.EnumValue(key, index)
            if kind != winreg.REG_SZ or not isinstance(value, str):
                raise StepBlocked("firewall_snapshot_unreadable")
            if "name=remote desktop" in {
                field.casefold() for field in value.split("|")
            }:
                rules[name] = value
    return rules


def wrapper_files(path: Path) -> dict[str, str] | None:
    try:
        inspect_path(path, directory=True)
    except FileNotFoundError:
        return None
    files = {}
    for entry in path.iterdir():
        inspect_path(entry, directory=False)
        if len(files) >= 64 or entry.stat().st_size > 64 * 1024 * 1024:
            raise StepBlocked("wrapper_snapshot_size")
        with entry.open("rb") as stream:
            files[entry.name.casefold()] = file_digest(stream, "sha256").hexdigest()
    return files


def read_service(service) -> ServiceSnapshot:
    state = scm.QueryServiceStatus(service)[1]
    if state not in STABLE:
        raise StepBlocked("service_snapshot_transitional")
    return ServiceSnapshot(start=scm.QueryServiceConfig(service)[1], state=state)


def cohosted_services(service) -> list[str]:
    pid = scm.QueryServiceStatusEx(service)["ProcessId"]
    if not pid:
        return []
    manager = scm.OpenSCManager(None, None, scm.SC_MANAGER_ENUMERATE_SERVICE)
    try:
        services = scm.EnumServicesStatusEx(manager)
    finally:
        scm.CloseServiceHandle(manager)
    return sorted(
        row["ServiceName"]
        for row in services
        if row["ProcessId"] == pid
        and row["ServiceName"].casefold() != system.SERVICE.casefold()
    )


def capture_installer(wrapper: Path, service) -> InstallerSnapshot:
    cohosted = cohosted_services(service)
    services = {}
    for name in dict.fromkeys([*INSTALLER_SERVICES, *cohosted]):
        with system._service(
            scm.SERVICE_QUERY_STATUS | scm.SERVICE_QUERY_CONFIG, name
        ) as handle:
            services[name] = read_service(handle)
    return InstallerSnapshot(
        services=services,
        cohosted_running=[
            name for name in cohosted if services[name].state == scm.SERVICE_RUNNING
        ],
        registry_keys={key: registry_key_exists(key) for key in sorted(INSTALLER_KEYS)},
        firewall_rules=firewall_rules(),
        wrapper_files=wrapper_files(wrapper),
    )
