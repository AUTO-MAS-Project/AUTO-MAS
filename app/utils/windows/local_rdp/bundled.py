"""随包 RDP Wrapper 的校验、直接部署与事务式服务切换。"""

from __future__ import annotations

import json
import os
import shutil
import struct
import time
from contextlib import contextmanager
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path
from uuid import UUID

import psutil
import pywintypes
import win32event
import win32service as scm
import win32ts

from . import snapshot as inventory
from . import system
from .recovery import StepBlocked

ROOT_NAME = "AUTO-MAS RDP Wrapper"
WAIT_SECONDS = 45
MAX_COMPONENT_BYTES = 16 * 1024 * 1024
CUSTOM_INI_NAME = "rdpwrap-custom.ini"
MAX_CUSTOM_INI_BYTES = 2 * 1024 * 1024


@dataclass(frozen=True)
class WrapperPackage:
    directory: Path
    dll: Path
    ini: Path
    dll_sha256: str
    ini_sha256: str
    manifest: dict
    ini_override: bytes | None = None

    @property
    def ini_bytes(self) -> bytes:
        return (
            self.ini_override
            if self.ini_override is not None
            else self.ini.read_bytes()
        )


def root_directory() -> Path:
    return Path(os.environ.get("ProgramW6432", r"C:\Program Files")) / ROOT_NAME


def package_directory() -> Path:
    from app.core import Config

    # 桌面端通过 Runtime 显式透传组件根目录，避免未打包源码复用发行目录时前后端分叉。
    explicit_root = os.getenv("AUTO_MAS_LOCAL_RDP_ROOT", "").strip()
    if explicit_root:
        return Path(explicit_root) / "rdp-wrapper"

    # 源码运行时原生组件由 CI/本地构建或按需下载输出到 frontend/build-native。
    dev_native = (
        Path(__file__).resolve().parents[4]
        / "frontend"
        / "build-native"
        / "rdp-wrapper"
    )
    resource_candidates: list[Path] = []
    app_root = os.getenv("AUTO_MAS_APP_ROOT")
    if app_root:
        resource_candidates.append(Path(app_root) / "resources" / "rdp-wrapper")
    resource_candidates.append(Path(Config.install_path) / "resources" / "rdp-wrapper")
    # 安装布局中源码位于 <安装目录>/repo，资源与 repo 同级放在 <安装目录>/resources。
    resource_candidates.append(
        Path(__file__).resolve().parents[5] / "resources" / "rdp-wrapper"
    )
    if os.getenv("AUTO_MAS_ENV") == "production":
        candidates = resource_candidates
    else:
        candidates = [dev_native, *resource_candidates]
    for candidate in candidates:
        if (candidate / "manifest.json").is_file():
            return candidate
    return (
        resource_candidates[0]
        if os.getenv("AUTO_MAS_ENV") == "production"
        else dev_native
    )


def custom_ini_path() -> Path:
    from app.core import Config

    return Config.config_path / CUSTOM_INI_NAME


def read_custom_ini() -> bytes | None:
    path = custom_ini_path()
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError:
        raise StepBlocked("rdp_custom_ini_unreadable") from None
    if len(data) > MAX_CUSTOM_INI_BYTES:
        raise StepBlocked("rdp_custom_ini_too_large")
    return data


def _split_ini(data: bytes) -> tuple[list[str], list[tuple[str, list[str]]]]:
    lines = data.decode("utf-8-sig", errors="replace").splitlines()
    preamble: list[str] = []
    sections: list[tuple[str, list[str]]] = []
    current: list[str] | None = None
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            current = [line]
            sections.append((stripped[1:-1], current))
        elif current is None:
            preamble.append(line)
        else:
            current.append(line)
    return preamble, sections


def merge_ini(base: bytes, custom: bytes) -> bytes:
    """合并随包与自定义 INI；同名节由自定义内容覆盖，其余节保持原样。"""
    preamble, base_sections = _split_ini(base)
    _, custom_sections = _split_ini(custom)
    overrides = {name: lines for name, lines in custom_sections}
    merged: list[tuple[str, list[str]]] = []
    seen: set[str] = set()
    for name, lines in base_sections:
        merged.append((name, overrides.get(name, lines)))
        if name in overrides:
            seen.add(name)
    for name, lines in overrides.items():
        if name not in seen:
            merged.append((name, lines))
    output = [*preamble]
    for _, lines in merged:
        output.extend(lines)
    return ("\r\n".join(output).rstrip("\r\n") + "\r\n").encode("utf-8")


def with_custom_ini(
    package: WrapperPackage, custom: bytes | None = None
) -> WrapperPackage:
    if custom is None:
        custom = read_custom_ini()
    if custom is None:
        return package
    merged = merge_ini(package.ini_bytes, custom)
    return replace(
        package,
        ini_sha256=sha256(merged).hexdigest(),
        ini_override=merged,
    )


def read_effective_package(directory: Path | None = None) -> WrapperPackage:
    return with_custom_ini(read_package(directory))


def effective_ini_bytes() -> bytes:
    return read_effective_package().ini_bytes


def save_custom_ini(content: str) -> None:
    text = content.lstrip("\ufeff")
    if not text.strip() or "\x00" in text:
        raise StepBlocked("rdp_custom_ini_invalid")
    encoded = text.encode("utf-8")
    if len(encoded) > MAX_CUSTOM_INI_BYTES:
        raise StepBlocked("rdp_custom_ini_too_large")
    try:
        versions = system._versions()
    except (OSError, KeyError, RuntimeError, pywintypes.error):
        raise StepBlocked("rdp_custom_ini_invalid") from None
    if not system._ini_covers(encoded, versions):
        raise StepBlocked("rdp_custom_ini_uncovered")
    normalized = ("\r\n".join(text.splitlines()) + "\r\n").encode("utf-8")
    from app.utils.common.io import atomic_write

    try:
        path = custom_ini_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, normalized)
    except OSError:
        raise StepBlocked("rdp_custom_ini_write_failed") from None


def _hash(path: Path) -> str:
    with path.open("rb") as stream:
        digest = sha256()
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def read_package(directory: Path | None = None) -> WrapperPackage:
    directory = directory or package_directory()
    manifest_path = directory / "manifest.json"
    if not manifest_path.is_file():
        raise StepBlocked("rdp_wrapper_package_missing")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise StepBlocked("rdp_wrapper_manifest_invalid") from None
    if (
        manifest.get("architecture") != "x64"
        or manifest.get("upstream_sha") != "a5c64a43319e4e375b391ad42c41504bcb349b4a"
    ):
        raise StepBlocked("rdp_wrapper_manifest_invalid")
    dll = directory / "rdpwrap.dll"
    if not _is_x64_pe(dll):
        raise StepBlocked("rdp_wrapper_architecture_invalid")
    hashes = manifest.get("sha256")
    if not isinstance(hashes, dict):
        raise StepBlocked("rdp_wrapper_manifest_invalid")
    ini = directory / "rdpwrap.ini"
    for name, path in (("rdpwrap.dll", dll), ("rdpwrap.ini", ini)):
        if not path.is_file() or path.stat().st_size > MAX_COMPONENT_BYTES:
            raise StepBlocked("rdp_wrapper_package_incomplete")
        expected = hashes.get(name)
        if not isinstance(expected, str) or expected.casefold() != _hash(path):
            raise StepBlocked("rdp_wrapper_hash_mismatch")
    return WrapperPackage(
        directory=directory,
        dll=dll,
        ini=ini,
        dll_sha256=hashes["rdpwrap.dll"],
        ini_sha256=hashes["rdpwrap.ini"],
        manifest=manifest,
    )


def _is_x64_pe(path: Path) -> bool:
    try:
        with path.open("rb") as stream:
            header = stream.read(0x40)
            if len(header) < 0x40 or header[:2] != b"MZ":
                return False
            pe = struct.unpack_from("<I", header, 0x3C)[0]
            stream.seek(pe)
            data = stream.read(26)
            if len(data) < 26 or data[:4] != b"PE\0\0":
                return False
            machine = struct.unpack_from("<H", data, 4)[0]
            magic = struct.unpack_from("<H", data, 24)[0]
            return machine == 0x8664 and magic == 0x20B
    except OSError:
        return False


def deployment_directory(transaction: UUID) -> Path:
    return root_directory() / str(transaction)


def deployed_dll(transaction: UUID) -> Path:
    return deployment_directory(transaction) / "rdpwrap.dll"


def _service(access: int):
    return system._service(access)


def _wait(service, state: int) -> None:
    deadline = time.monotonic() + WAIT_SECONDS
    while scm.QueryServiceStatus(service)[1] != state:
        if time.monotonic() > deadline:
            raise StepBlocked("term_service_timeout")
        time.sleep(0.25)


def _dependents(service) -> dict[str, str]:
    names: dict[str, str] = {}
    pending = [
        row[0] for row in scm.EnumDependentServices(service, scm.SERVICE_STATE_ALL)
    ]
    while pending:
        name = pending.pop()
        key = name.casefold()
        if key in names:
            continue
        names[key] = name
        with system._service(scm.SERVICE_ENUMERATE_DEPENDENTS, name) as handle:
            pending.extend(
                row[0]
                for row in scm.EnumDependentServices(handle, scm.SERVICE_STATE_ALL)
            )
    return names


def _running_dependents(service) -> list[str]:
    running = []
    for name in _dependents(service).values():
        with system._service(scm.SERVICE_QUERY_STATUS, name) as handle:
            if scm.QueryServiceStatus(handle)[1] == scm.SERVICE_RUNNING:
                running.append(name)
    return sorted(running)


def _assert_idle() -> None:
    for entry in psutil.process_iter(["name"]):
        if (entry.info["name"] or "").casefold() in {
            "rdpw_installer.exe",
            "rdpw_uninstaller.exe",
        }:
            raise StepBlocked("wrapper_tool_running")
    for entry in system._sessions():
        if not entry["SessionId"] or entry["WinStationName"].casefold() == "console":
            continue
        if entry["State"] in (
            win32ts.WTSActive,
            win32ts.WTSConnected,
            win32ts.WTSConnectQuery,
            win32ts.WTSShadow,
        ):
            raise StepBlocked("active_rdp_session")


def _ensure_directory(path: Path, *, parent: bool = False) -> None:
    if path.exists():
        if not path.is_dir() or path.is_symlink():
            raise StepBlocked("deployment_path_invalid")
        if parent:
            return
        raise StepBlocked("deployment_directory_exists")
    path.mkdir(parents=parent)


def stage(transaction: UUID, package: WrapperPackage) -> Path:
    root = root_directory()
    _ensure_directory(root, parent=True)
    directory = deployment_directory(transaction)
    _ensure_directory(directory)
    dll = directory / "rdpwrap.dll"
    ini = directory / "rdpwrap.ini"
    shutil.copyfile(package.dll, dll)
    ini.write_bytes(package.ini_bytes)
    if _hash(dll) != package.dll_sha256.casefold():
        raise StepBlocked("rdp_wrapper_hash_mismatch")
    if _hash(ini) != package.ini_sha256.casefold():
        raise StepBlocked("rdp_wrapper_hash_mismatch")
    return dll


def write_service_dll(path: Path) -> None:
    import winreg

    with winreg.OpenKey(
        winreg.HKEY_LOCAL_MACHINE,
        system.SERVICE_PARAMETERS,
        0,
        winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY,
    ) as handle:
        winreg.SetValueEx(handle, "ServiceDll", 0, winreg.REG_EXPAND_SZ, str(path))
    if system._dll_path() != path:
        raise StepBlocked("service_dll_readback_mismatch")


def _set_registry(key: str, name: str, value: int) -> None:
    import winreg

    with winreg.OpenKey(
        winreg.HKEY_LOCAL_MACHINE,
        key,
        0,
        winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY,
    ) as handle:
        winreg.SetValueEx(handle, name, 0, winreg.REG_DWORD, value)


def apply_registry(transaction_id: UUID, snapshot: dict) -> None:
    for key, name, _ in snapshot["registry"]:
        if (key, name) not in inventory.SETTINGS:
            continue
        _set_registry(key, name, inventory.SETTINGS[(key, name)])
    if snapshot.get("policySingleSessionPresent"):
        _set_registry(inventory.POLICY, "fSingleSessionPerUser", 1)
    write_service_dll(deployed_dll(transaction_id))


def verify_loaded(pid: int, dll: Path) -> None:
    try:
        process = psutil.Process(pid)
        loaded = {
            Path(getattr(entry, "path", entry)).resolve()
            for entry in process.memory_maps()
        }
    except (psutil.Error, OSError):
        raise StepBlocked("service_loaded_dll_unverified") from None
    if dll.resolve() not in loaded:
        raise StepBlocked("service_loaded_dll_mismatch")


def _stop_running_dependent(name: str) -> None:
    with system._service(scm.SERVICE_STOP | scm.SERVICE_QUERY_STATUS, name) as handle:
        state = scm.QueryServiceStatus(handle)[1]
        if state == scm.SERVICE_STOPPED:
            return
        if state != scm.SERVICE_STOP_PENDING:
            try:
                scm.ControlService(handle, scm.SERVICE_CONTROL_STOP)
            except pywintypes.error as error:
                if error.winerror != 1062:
                    raise
        _wait(handle, scm.SERVICE_STOPPED)


def _ensure_dependent_running(name: str) -> None:
    with system._service(scm.SERVICE_START | scm.SERVICE_QUERY_STATUS, name) as handle:
        state = scm.QueryServiceStatus(handle)[1]
        if state == scm.SERVICE_RUNNING:
            return
        if state != scm.SERVICE_START_PENDING:
            scm.StartService(handle, None)
        _wait(handle, scm.SERVICE_RUNNING)


def restart_service(work, *, start_after: bool) -> list[str]:
    access = (
        scm.SERVICE_QUERY_CONFIG
        | scm.SERVICE_CHANGE_CONFIG
        | scm.SERVICE_QUERY_STATUS
        | scm.SERVICE_STOP
        | scm.SERVICE_START
        | scm.SERVICE_ENUMERATE_DEPENDENTS
    )
    with _service(access) as service:
        dependents = _running_dependents(service)
        state = scm.QueryServiceStatus(service)[1]
        if state == scm.SERVICE_RUNNING:
            for name in dependents:
                _stop_running_dependent(name)
            try:
                scm.ControlService(service, scm.SERVICE_CONTROL_STOP)
            except pywintypes.error as error:
                if error.winerror != 1062:
                    raise
            _wait(service, scm.SERVICE_STOPPED)
        elif state == scm.SERVICE_STOP_PENDING:
            _wait(service, scm.SERVICE_STOPPED)
        elif state != scm.SERVICE_STOPPED:
            raise StepBlocked("term_service_transitional")
        work()
        if start_after:
            if scm.QueryServiceStatus(service)[1] != scm.SERVICE_START_PENDING:
                scm.StartService(service, None)
            _wait(service, scm.SERVICE_RUNNING)
            for name in dependents:
                _ensure_dependent_running(name)
        return dependents


def cleanup(
    transaction: UUID,
    package: WrapperPackage | None = None,
    *,
    dll_sha256: str | None = None,
    ini_sha256: str | None = None,
) -> None:
    directory = deployment_directory(transaction)
    if not directory.exists():
        return
    if directory.is_symlink() or not directory.is_dir():
        raise StepBlocked("deployment_path_invalid")
    for name, expected in (
        ("rdpwrap.dll", dll_sha256 or (package.dll_sha256 if package else None)),
        ("rdpwrap.ini", ini_sha256 or (package.ini_sha256 if package else None)),
    ):
        path = directory / name
        if path.exists():
            if (
                not expected
                or path.is_symlink()
                or not path.is_file()
                or _hash(path) != expected.casefold()
            ):
                raise StepBlocked("deployment_cleanup_hash_mismatch")
            path.unlink()
    if any(directory.iterdir()):
        raise StepBlocked("deployment_directory_not_empty")
    directory.rmdir()


@contextmanager
def transaction_lock():
    handle = win32event.CreateMutex(None, False, r"Global\AUTO-MAS-RDP-Transaction")
    try:
        result = win32event.WaitForSingleObject(handle, 0)
        if result not in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED):
            raise StepBlocked("transaction_in_use")
        try:
            yield
        finally:
            win32event.ReleaseMutex(handle)
    finally:
        handle.Close()
