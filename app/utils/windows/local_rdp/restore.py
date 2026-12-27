"""管理员恢复既有 RDP 事务中可核验的 Windows 设置。"""

import argparse
import json
import time
import winreg
from collections.abc import Callable
from contextlib import contextmanager
from hashlib import file_digest, sha256
from pathlib import Path
from uuid import UUID, uuid4

import psutil
import pywintypes
import win32con
import win32event
import win32file
import win32security
import win32service as scm
import win32ts
from win32com.shell import shell, shellcon

from app.utils.common.io import atomic_write

from . import snapshot as inventory
from . import system
from .recovery import (
    DIRECTORY_PREFIX,
    MAX_RECORD_BYTES,
    RecoveryStep,
    StepBlocked,
    inspect_path,
    load_record,
    pending_recovery,
    recover_steps,
)
from .snapshot import DLL, SETTINGS, RegistrySnapshot, RegistryValue, Snapshot

WAIT_SECONDS = 20
MAX_INI_BYTES = 4 * 1024 * 1024


def _require_idle() -> None:
    if any(
        (entry.info["name"] or "").casefold()
        in {"rdpw_installer.exe", "rdpw_uninstaller.exe"}
        for entry in psutil.process_iter(["name"])
    ):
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


def _assert_protected(path: Path, *, directory: bool) -> None:
    inspect_path(path, directory=directory)
    trusted = {"S-1-5-18", "S-1-5-32-544"}
    sd = win32security.GetNamedSecurityInfo(
        str(path),
        win32security.SE_FILE_OBJECT,
        win32security.OWNER_SECURITY_INFORMATION
        | win32security.DACL_SECURITY_INFORMATION,
    )
    dacl = sd.GetSecurityDescriptorDacl()
    if (
        dacl is None
        or win32security.ConvertSidToStringSid(sd.GetSecurityDescriptorOwner())
        not in trusted
    ):
        raise StepBlocked("transaction_acl")
    writes = (
        win32con.GENERIC_ALL
        | win32con.GENERIC_WRITE
        | win32con.MAXIMUM_ALLOWED
        | win32con.DELETE
        | win32con.WRITE_DAC
        | win32con.WRITE_OWNER
        | 0x156
    )
    for index in range(dacl.GetAceCount()):
        (kind, _), access, *entry = dacl.GetAce(index)
        if kind == win32security.ACCESS_DENIED_ACE_TYPE:
            continue
        if kind != win32security.ACCESS_ALLOWED_ACE_TYPE or (
            access & writes
            and win32security.ConvertSidToStringSid(entry[0]) not in trusted
        ):
            raise StepBlocked("transaction_acl")


@contextmanager
def _transaction_lock():
    handle = win32event.CreateMutex(None, False, r"Global\AUTO-MAS-RDP-Recovery")
    try:
        outcome = win32event.WaitForSingleObject(handle, 0)
        if outcome not in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED):
            raise StepBlocked("transaction_in_use")
        try:
            yield
        finally:
            win32event.ReleaseMutex(handle)
    finally:
        handle.Close()


def _registry_steps(
    values: RegistrySnapshot, snapshot: Snapshot, check_stopped: Callable[[], None]
) -> list[RecoveryStep]:
    def step(
        key: str, name: str, original: RegistryValue, applied: RegistryValue
    ) -> RecoveryStep:
        def verify():
            return system._registry(key, name) == original

        def apply():
            _require_idle()
            check_stopped()
            if system._registry(key, name) != applied:
                raise StepBlocked("external_registry_change")
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                key,
                0,
                winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY,
            ) as handle:
                if original is None:
                    winreg.DeleteValue(handle, name)
                else:
                    value, kind = original
                    winreg.SetValueEx(handle, name, 0, kind, value)

        key_name = key.split("\\")[-1]
        label = f"{key_name}:{name}" if key.startswith(inventory.ADDINS) else name
        return RecoveryStep(label, verify, apply, ("service_stopped",), verify)

    # 旧事务代码只直接写这两项；策略项仅快照，保留外部管理员的设置。
    steps = [
        step(key, name, values[key, name], target)
        for (key, name), target in _written_values(snapshot).items()
    ]
    original = values[DLL]
    assert original is not None
    wrapper = _wrapper_directory() / "rdpwrap.dll"
    if not snapshot.installed_before:

        def restore_dll():
            _require_idle()
            check_stopped()
            if system._dll_path() != wrapper:
                raise StepBlocked("external_service_dll_change")
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                DLL[0],
                0,
                winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY,
            ) as handle:
                winreg.SetValueEx(handle, DLL[1], 0, original[1], original[0])

        steps.append(
            RecoveryStep(
                DLL[1],
                lambda: system._registry(*DLL) == original,
                restore_dll,
                ("service_stopped",),
                lambda: system._registry(*DLL) == original,
            )
        )
    else:
        steps.append(
            RecoveryStep(
                DLL[1],
                lambda: system._registry(*DLL) == original,
                lambda: _block("wrapper_configuration_changed"),
                (),
                lambda: system._registry(*DLL) == original,
            )
        )
    return steps


def _written_values(snapshot: Snapshot) -> dict[tuple[str, str], RegistryValue]:
    changes: dict[tuple[str, str], str | int] = dict(SETTINGS)
    if snapshot.installer and not snapshot.installed_before:
        changes.update(inventory.INSTALLER_SETTINGS)
        if snapshot.installer.registry_keys[inventory.ADDINS]:
            for key in inventory.ADDIN_SETTINGS:
                changes.pop(key)
    return {
        key: (value, winreg.REG_SZ if isinstance(value, str) else winreg.REG_DWORD)
        for key, value in changes.items()
    }


def _check_restart_configuration(values: RegistrySnapshot, snapshot: Snapshot) -> None:
    for key, applied in _written_values(snapshot).items():
        if system._registry(*key) not in (values[key], applied):
            raise StepBlocked("external_registry_change")
    if system._registry(*DLL) != values[DLL] and (
        snapshot.installed_before
        or system._dll_path() != _wrapper_directory() / "rdpwrap.dll"
    ):
        raise StepBlocked("external_service_dll_change")
    if not snapshot.installed_before and not system._system_dll().is_file():
        raise StepBlocked("system_service_dll_missing")


def _wrapper_directory() -> Path:
    return (
        Path(shell.SHGetFolderPath(0, shellcon.CSIDL_PROGRAM_FILES, None, 0))
        / "RDP Wrapper"
    )


def _block(reason: str) -> None:
    raise StepBlocked(reason)


def _read_snapshot(raw: dict) -> tuple[Snapshot, RegistrySnapshot]:
    snapshot = Snapshot.model_validate_json(json.dumps(raw))
    values = {(key, name): value for key, name, value in snapshot.registry}
    installer = snapshot.installer
    if raw.get("schemaVersion", 1) >= 3 and installer is None:
        raise StepBlocked("installer_snapshot_incomplete")
    expected_keys = inventory.BASE_REGISTRY | (
        set(inventory.INSTALLER_SETTINGS) if installer else set()
    )
    if len(values) != len(snapshot.registry) or set(values) != expected_keys:
        raise StepBlocked("registry_snapshot_incomplete")
    if installer and (
        set(installer.registry_keys) != inventory.INSTALLER_KEYS
        or not set(inventory.INSTALLER_SERVICES).issubset(installer.services)
        or not set(installer.cohosted_running).issubset(installer.services)
    ):
        raise StepBlocked("installer_snapshot_incomplete")
    dll = values[DLL]
    if (
        dll is None
        or not isinstance(dll[0], str)
        or dll[1] not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ)
    ):
        raise StepBlocked("service_dll_snapshot_invalid")
    expected = (
        _wrapper_directory() / "rdpwrap.dll"
        if snapshot.installed_before
        else system._system_dll()
    )
    dll_path = dll[0].strip('"')
    if dll_path.casefold() in {
        r"%systemroot%\system32\termsrv.dll",
        r"%windir%\system32\termsrv.dll",
    }:
        dll_path = str(system._system_dll())
    if dll_path.casefold() in {
        r"%programfiles%\rdp wrapper\rdpwrap.dll",
        r"%programw6432%\rdp wrapper\rdpwrap.dll",
    }:
        dll_path = str(_wrapper_directory() / "rdpwrap.dll")
    if Path(dll_path) != expected:
        raise StepBlocked("service_dll_snapshot_invalid")
    if any(
        (value := values[key]) is not None
        and (value[1] != applied[1] or type(value[0]) is not type(applied[0]))
        for key, applied in _written_values(snapshot).items()
        if applied is not None
    ):
        raise StepBlocked("registry_snapshot_invalid")
    if snapshot.service_state not in (scm.SERVICE_RUNNING, scm.SERVICE_STOPPED):
        raise StepBlocked("service_snapshot_transitional")
    if (
        snapshot.service_state == scm.SERVICE_RUNNING
        and snapshot.service_start_type == scm.SERVICE_DISABLED
    ):
        raise StepBlocked("service_snapshot_running_disabled")
    if not set(snapshot.version).intersection(system._versions()):
        raise StepBlocked("windows_version_changed")
    return snapshot, values


def _wait(service, state: int) -> None:
    deadline = time.monotonic() + WAIT_SECONDS
    while scm.QueryServiceStatus(service)[1] != state:
        if time.monotonic() >= deadline:
            raise TimeoutError("TermService 状态未稳定")
        time.sleep(0.25)


def _dependents(service) -> dict[str, str]:
    names = {}
    pending = [
        row[0] for row in scm.EnumDependentServices(service, scm.SERVICE_STATE_ALL)
    ]
    while pending:
        name = pending.pop()
        canonical = name.casefold()
        if canonical in names:
            continue
        names[canonical] = name
        with system._service(scm.SERVICE_ENUMERATE_DEPENDENTS, name) as handle:
            pending.extend(
                row[0]
                for row in scm.EnumDependentServices(handle, scm.SERVICE_STATE_ALL)
            )
    return names


def _dependent_step(name: str, service_name: str | None) -> RecoveryStep:
    def running():
        if service_name is None:
            return False
        with system._service(scm.SERVICE_QUERY_STATUS, service_name) as dependent:
            return scm.QueryServiceStatus(dependent)[1] == scm.SERVICE_RUNNING

    def start():
        if service_name is None:
            raise StepBlocked("dependent_service_relationship_changed")
        _require_idle()
        with system._service(
            scm.SERVICE_START | scm.SERVICE_QUERY_STATUS, service_name
        ) as dependent:
            if scm.QueryServiceStatus(dependent)[1] != scm.SERVICE_START_PENDING:
                scm.StartService(dependent, None)
            _wait(dependent, scm.SERVICE_RUNNING)

    return RecoveryStep(
        f"dependent:{name}", running, start, ("service_state",), running
    )


def _change_start(service, start: int) -> None:
    scm.ChangeServiceConfig(
        service,
        scm.SERVICE_NO_CHANGE,
        start,
        scm.SERVICE_NO_CHANGE,
        None,
        None,
        0,
        None,
        None,
        None,
        None,
    )


def _installer_start_step(name: str, before: int) -> RecoveryStep:
    def verify():
        with system._service(scm.SERVICE_QUERY_CONFIG, name) as handle:
            return scm.QueryServiceConfig(handle)[1] == before

    def restore():
        _require_idle()
        with system._service(
            scm.SERVICE_QUERY_CONFIG | scm.SERVICE_CHANGE_CONFIG, name
        ) as handle:
            if (
                before != scm.SERVICE_DISABLED
                or scm.QueryServiceConfig(handle)[1] != scm.SERVICE_DEMAND_START
            ):
                raise StepBlocked("external_service_start_type_change")
            _change_start(handle, before)

    return RecoveryStep(f"start_type:{name}", verify, restore, (), verify)


def _registry_key_step(
    key: str, existed: bool, check_stopped: Callable[[], None]
) -> RecoveryStep:
    def verify():
        return inventory.registry_key_exists(key) == existed

    def restore():
        if existed:
            raise StepBlocked("existing_registry_key_missing")
        _require_idle()
        check_stopped()
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, key, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY
        ) as handle:
            subkeys, values, _ = winreg.QueryInfoKey(handle)
            if subkeys or values:
                raise StepBlocked("registry_key_contains_other_settings")
            winreg.DeleteKeyEx(winreg.HKEY_LOCAL_MACHINE, key, winreg.KEY_WOW64_64KEY)

    return RecoveryStep(
        f"key:{key.split(chr(92))[-1]}", verify, restore, ("service_stopped",), verify
    )


def _installer_checks(snapshot: Snapshot) -> list[RecoveryStep]:
    baseline = snapshot.installer
    if baseline is None:
        return [
            RecoveryStep(
                "installer_side_effects",
                lambda: snapshot.installed_before,
                lambda: _block("installer_side_effects_unrecorded"),
            )
        ]

    def firewall_matches():
        return inventory.firewall_rules() == baseline.firewall_rules

    checks = [
        RecoveryStep(
            "firewall",
            firewall_matches,
            lambda: _block("firewall_diff_requires_review"),
            (),
            firewall_matches,
        ),
    ]
    for name in inventory.INSTALLER_SERVICES:
        checks.append(_installer_start_step(name, baseline.services[name].start))
    for name, service in baseline.services.items():

        def matches(name=name, service=service):
            with system._service(
                scm.SERVICE_QUERY_CONFIG | scm.SERVICE_QUERY_STATUS, name
            ) as handle:
                return inventory.read_service(handle) == service

        def restore(name=name, service=service):
            if name not in baseline.cohosted_running:
                raise StepBlocked("service_state_diff_requires_review")
            _require_idle()
            with system._service(
                scm.SERVICE_START | scm.SERVICE_QUERY_STATUS | scm.SERVICE_QUERY_CONFIG,
                name,
            ) as handle:
                if scm.QueryServiceConfig(handle)[1] != service.start:
                    raise StepBlocked("external_service_start_type_change")
                if scm.QueryServiceStatus(handle)[1] != scm.SERVICE_START_PENDING:
                    scm.StartService(handle, None)
                _wait(handle, scm.SERVICE_RUNNING)

        checks.append(RecoveryStep(f"state:{name}", matches, restore, (), matches))
    return checks


def _save_record(work: Path, data: dict) -> None:
    record_path = work / "transaction.json"
    stage = record_path.with_suffix(".json.tmp")
    if stage.exists() or stage.is_symlink():
        _assert_protected(stage, directory=False)
    encoded = json.dumps(data, ensure_ascii=False).encode("utf-8")
    if len(encoded) > MAX_RECORD_BYTES:
        raise StepBlocked("transaction_record_size")
    atomic_write(record_path, encoded)


def _capture(root: Path) -> dict:
    """在运行安装器前生成快照。prepared 表示从未开始写 Windows 设置。"""
    with _transaction_lock():
        if pending_recovery(root):
            raise StepBlocked("rdp_recovery_pending")
        _require_idle()
        transaction = uuid4()
        wrapper = _wrapper_directory()
        ini = wrapper / "rdpwrap.ini"
        dll = system._dll_path()
        if (
            dll not in (system._system_dll(), wrapper / "rdpwrap.dll")
            or not dll.is_file()
        ):
            raise StepBlocked("service_dll_snapshot_invalid")
        installed = dll == wrapper / "rdpwrap.dll"
        with system._service(
            scm.SERVICE_QUERY_CONFIG
            | scm.SERVICE_QUERY_STATUS
            | scm.SERVICE_ENUMERATE_DEPENDENTS
        ) as service:
            original = inventory.read_service(service)
            installer = inventory.capture_installer(wrapper, service)
            dependents = []
            for name in _dependents(service).values():
                with system._service(scm.SERVICE_QUERY_STATUS, name) as handle:
                    state = scm.QueryServiceStatus(handle)[1]
                    if state not in inventory.STABLE:
                        raise StepBlocked("service_snapshot_transitional")
                    if state == scm.SERVICE_RUNNING:
                        dependents.append(name)
        ini_digest = (installer.wrapper_files or {}).get("rdpwrap.ini")
        old_ini = None
        if ini_digest is not None:
            inspect_path(ini, directory=False)
            with ini.open("rb") as stream:
                old_ini = stream.read(MAX_INI_BYTES + 1)
            if (
                len(old_ini) > MAX_INI_BYTES
                or sha256(old_ini).hexdigest() != ini_digest
            ):
                raise StepBlocked("ini_snapshot_changed")
        raw = Snapshot(
            registry=[
                (key, name, system._registry(key, name))
                for key, name in sorted(
                    inventory.BASE_REGISTRY | set(inventory.INSTALLER_SETTINGS)
                )
            ],
            version=system._versions(),
            service_start_type=original.start,
            service_state=original.state,
            service_dependents=dependents,
            installed_before=installed,
            iniSha256=ini_digest,
            installer=installer,
        ).model_dump(mode="json")
        raw.update(state="prepared", schemaVersion=3, transactionId=str(transaction))
        _read_snapshot(raw)
        inspect_path(root, directory=True)
        security = pywintypes.SECURITY_ATTRIBUTES()
        security.SECURITY_DESCRIPTOR = (
            win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
                "O:BAG:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FR;;;AU)", 1
            )
        )
        stage = root / ("AUTO-MAS-Snapshot-" + str(transaction))
        win32file.CreateDirectory(str(stage), security)
        if old_ini is not None:
            atomic_write(stage / "rdpwrap.ini.bak", old_ini)
        _save_record(stage, raw)
        stage.rename(root / (DIRECTORY_PREFIX + str(transaction)))
        return {"state": "prepared", "transactionId": str(transaction)}


def _ini_step(
    snapshot: Snapshot, work: Path, check_stopped: Callable[[], None]
) -> tuple[RecoveryStep, Callable[[], bytes]]:
    ini = _wrapper_directory() / "rdpwrap.ini"

    def digest() -> str | None:
        try:
            inspect_path(ini, directory=False)
        except FileNotFoundError:
            return None
        with ini.open("rb") as stream:
            return file_digest(stream, "sha256").hexdigest()

    def verify() -> bool:
        return not snapshot.installed_before or (
            snapshot.iniSha256 is not None and snapshot.iniSha256 == digest()
        )

    def backup_data() -> bytes:
        backup = work / "rdpwrap.ini.bak"
        if (
            not snapshot.iniSha256
            or not snapshot.appliedIniSha256
            or not backup.is_file()
        ):
            raise StepBlocked("ini_requires_review")
        _assert_protected(backup, directory=False)
        with backup.open("rb") as stream:
            data = stream.read(MAX_INI_BYTES + 1)
        if len(data) > MAX_INI_BYTES or sha256(data).hexdigest() != snapshot.iniSha256:
            raise StepBlocked("ini_backup_digest_mismatch")
        if digest() != snapshot.appliedIniSha256:
            raise StepBlocked("external_ini_change")
        return data

    def restore():
        data = backup_data()
        _assert_protected(ini.parent, directory=True)
        _assert_protected(ini, directory=False)
        stage = ini.with_name(ini.name + ".tmp")
        if stage.exists() or stage.is_symlink():
            _assert_protected(stage, directory=False)
        _require_idle()
        check_stopped()
        if digest() != snapshot.appliedIniSha256:
            raise StepBlocked("external_ini_change")
        atomic_write(ini, data)

    return RecoveryStep(
        "ini", verify, restore, ("service_stopped",), verify
    ), backup_data


def _restore(transaction: UUID, root: Path) -> dict:
    with _transaction_lock():
        inspect_path(root, directory=True)
        work = root / (DIRECTORY_PREFIX + str(transaction))
        record_path = work / "transaction.json"
        _assert_protected(work, directory=True)
        _assert_protected(record_path, directory=False)
        _, raw, record = load_record(work)
        if raw.get("kind") == "bundled":
            return _restore_bundled(transaction, root, work, raw, record)
        if record.state == "rolled_back":
            return {
                **record.model_dump(mode="json", exclude_none=True),
                "transactionId": str(transaction),
            }
        status = pending_recovery(root)
        if not status or status.get("transactionId") != str(transaction):
            raise StepBlocked("transaction_not_uniquely_recoverable")
        _require_idle()
        snapshot, values = _read_snapshot(raw)
        raw.update(
            schemaVersion=raw.get("schemaVersion", 2), transactionId=str(transaction)
        )
        access = (
            scm.SERVICE_QUERY_CONFIG
            | scm.SERVICE_CHANGE_CONFIG
            | scm.SERVICE_QUERY_STATUS
            | scm.SERVICE_STOP
            | scm.SERVICE_START
            | scm.SERVICE_ENUMERATE_DEPENDENTS
        )
        with system._service(access) as service:
            dependents = _dependents(service) if snapshot.service_dependents else {}

            def state():
                return scm.QueryServiceStatus(service)[1]

            def check_stopped():
                if state() != scm.SERVICE_STOPPED:
                    raise StepBlocked("service_not_stopped")

            ini_step, check_ini_backup = _ini_step(snapshot, work, check_stopped)
            steps = [
                *_registry_steps(values, snapshot, check_stopped),
                ini_step,
            ]
            keys = []
            if snapshot.installer is not None:
                # 先清理子键。已有父键或有其它数据的键需要人工复核。
                keys = [
                    _registry_key_step(key, existed, check_stopped)
                    for key, existed in sorted(
                        snapshot.installer.registry_keys.items(), reverse=True
                    )
                ]

            def stop_service():
                _require_idle()
                if (
                    state() == scm.SERVICE_RUNNING
                    and snapshot.service_state == scm.SERVICE_RUNNING
                ):
                    _check_restart_configuration(values, snapshot)
                    if not ini_step.verify():
                        check_ini_backup()
                if state() != scm.SERVICE_STOP_PENDING:
                    scm.ControlService(service, scm.SERVICE_CONTROL_STOP)
                _wait(service, scm.SERVICE_STOPPED)

            def start_type_matches():
                return scm.QueryServiceConfig(service)[1] == snapshot.service_start_type

            def restore_start_type():
                _require_idle()
                if scm.QueryServiceConfig(service)[1] != scm.SERVICE_DEMAND_START:
                    raise StepBlocked("external_service_start_type_change")
                _change_start(service, snapshot.service_start_type)

            def state_matches():
                return state() == snapshot.service_state

            def restore_state():
                if snapshot.service_state == scm.SERVICE_STOPPED:
                    stop_service()
                else:
                    _require_idle()
                    if not (
                        all(step.verify() for step in steps) and start_type_matches()
                    ):
                        raise StepBlocked("service_configuration_unverified")
                    if state() != scm.SERVICE_START_PENDING:
                        scm.StartService(service, None)
                    _wait(service, scm.SERVICE_RUNNING)

            baseline = snapshot.installer

            def wrapper_matches():
                if baseline is not None:
                    current = inventory.wrapper_files(_wrapper_directory())
                    expected = baseline.wrapper_files
                    # INI 单独按其备份与摘要恢复，随后参与最终复核。
                    if current is not None and expected is not None:
                        return {
                            k: v for k, v in current.items() if k != "rdpwrap.ini"
                        } == {k: v for k, v in expected.items() if k != "rdpwrap.ini"}
                    return current is expected
                return snapshot.installed_before or not _wrapper_directory().exists()

            plan = [
                RecoveryStep(
                    "wrapper_cleanup",
                    wrapper_matches,
                    lambda: _block("wrapper_cleanup_requires_review"),
                    (),
                    wrapper_matches,
                ),
                RecoveryStep(
                    "service_stopped",
                    lambda: (
                        all(step.verify() for step in steps)
                        and all(step.verify() for step in keys)
                        or state() == scm.SERVICE_STOPPED
                    ),
                    stop_service,
                ),
                *steps,
                *keys,
                RecoveryStep(
                    "start_type",
                    start_type_matches,
                    restore_start_type,
                    (),
                    start_type_matches,
                ),
                RecoveryStep(
                    "service_state",
                    state_matches,
                    restore_state,
                    (*tuple(step.name for step in steps), "start_type")
                    if snapshot.service_state == scm.SERVICE_RUNNING
                    else (),
                    state_matches,
                ),
                *(
                    _dependent_step(name, dependents.get(name.casefold()))
                    for name in dict.fromkeys(snapshot.service_dependents)
                ),
                *_installer_checks(snapshot),
            ]
            record = recover_steps(raw, plan, lambda data: _save_record(work, data))
        return record.model_dump(mode="json", exclude_none=True)


def _restore_bundled(
    transaction: UUID, root: Path, work: Path, raw: dict, record
) -> dict:
    """按随包事务快照恢复，不触碰旧安装器的额外系统项。"""
    from . import bundled

    if record.state == "rolled_back":
        return {
            **record.model_dump(mode="json", exclude_none=True),
            "transactionId": str(transaction),
        }
    uninstalling = record.state == "completed"
    if uninstalling:
        if pending_recovery(root):
            raise StepBlocked("rdp_recovery_pending")
    else:
        status = pending_recovery(root)
        if not status or status.get("transactionId") != str(transaction):
            raise StepBlocked("transaction_not_uniquely_recoverable")
    _require_idle()
    snapshot = Snapshot.model_validate_json(json.dumps(raw))
    values = {(key, name): value for key, name, value in snapshot.registry}
    if set(values) != inventory.BASE_REGISTRY:
        raise StepBlocked("registry_snapshot_incomplete")
    if values[DLL] is None or not isinstance(values[DLL][0], str):
        raise StepBlocked("service_dll_snapshot_invalid")
    if snapshot.service_state not in (scm.SERVICE_RUNNING, scm.SERVICE_STOPPED):
        raise StepBlocked("service_snapshot_transitional")
    raw.update(schemaVersion=4, transactionId=str(transaction))
    deployed = bundled.deployed_dll(transaction)
    recorded_dll_sha256 = raw.get("packageDllSha256")
    recorded_ini_sha256 = raw.get("packageIniSha256")
    # 事务记录已保存部署摘要时不再强依赖本地组件目录，避免升级后未下载组件前无法卸载或恢复。
    package = (
        None
        if isinstance(recorded_dll_sha256, str)
        and recorded_dll_sha256
        and isinstance(recorded_ini_sha256, str)
        and recorded_ini_sha256
        else bundled.read_package()
    )

    with system._service(
        scm.SERVICE_QUERY_CONFIG
        | scm.SERVICE_CHANGE_CONFIG
        | scm.SERVICE_QUERY_STATUS
        | scm.SERVICE_STOP
        | scm.SERVICE_START
        | scm.SERVICE_ENUMERATE_DEPENDENTS
    ) as service:

        def service_state() -> int:
            return scm.QueryServiceStatus(service)[1]

        def restore_dll() -> None:
            original = values[DLL]
            assert original is not None
            if system._dll_path() not in (system._system_dll(), deployed):
                raise StepBlocked("external_service_dll_change")
            if system._dll_path() != system._system_dll():
                with winreg.OpenKey(
                    winreg.HKEY_LOCAL_MACHINE,
                    DLL[0],
                    0,
                    winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY,
                ) as handle:
                    winreg.SetValueEx(handle, DLL[1], 0, original[1], original[0])

        def restore_registry() -> None:
            for key, name in sorted(set(inventory.SETTINGS) | inventory.POLICY_KEYS):
                original = values[(key, name)]
                current = system._registry(key, name)
                target = (
                    (inventory.SETTINGS[(key, name)], winreg.REG_DWORD)
                    if (key, name) in inventory.SETTINGS
                    else None
                )
                if target is not None and current == target and original == target:
                    continue
                with winreg.OpenKey(
                    winreg.HKEY_LOCAL_MACHINE,
                    key,
                    0,
                    winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY,
                ) as handle:
                    if original is None:
                        try:
                            winreg.DeleteValue(handle, name)
                        except FileNotFoundError:
                            pass
                    else:
                        winreg.SetValueEx(handle, name, 0, original[1], original[0])

        def stop() -> None:
            state = service_state()
            if state != scm.SERVICE_STOPPED:
                for name in snapshot.service_dependents:
                    _stop_service(name)
                state = service_state()
                if state == scm.SERVICE_STOP_PENDING:
                    _wait(service, scm.SERVICE_STOPPED)
                    return
                if state != scm.SERVICE_STOPPED:
                    try:
                        scm.ControlService(service, scm.SERVICE_CONTROL_STOP)
                    except pywintypes.error as error:
                        if error.winerror != 1062:
                            raise
                    _wait(service, scm.SERVICE_STOPPED)

        def start() -> None:
            if service_state() != scm.SERVICE_START_PENDING:
                scm.StartService(service, None)
            _wait(service, scm.SERVICE_RUNNING)

        def cleanup() -> None:
            bundled.cleanup(
                transaction,
                package,
                dll_sha256=recorded_dll_sha256
                if isinstance(recorded_dll_sha256, str)
                else None,
                ini_sha256=recorded_ini_sha256
                if isinstance(recorded_ini_sha256, str)
                else None,
            )

        def restored() -> bool:
            return system._registry(*DLL) == values[DLL] and all(
                system._registry(key, name) == values[(key, name)]
                for key, name in set(inventory.SETTINGS) | inventory.POLICY_KEYS
            )

        plan = [
            RecoveryStep(
                "service_stopped", lambda: service_state() == scm.SERVICE_STOPPED, stop
            ),
            RecoveryStep(
                "ServiceDll",
                lambda: system._registry(*DLL) == values[DLL],
                restore_dll,
                ("service_stopped",),
                lambda: system._registry(*DLL) == values[DLL],
            ),
            RecoveryStep(
                "registry",
                restored,
                restore_registry,
                ("service_stopped",),
                restored,
            ),
            RecoveryStep(
                "service_state",
                lambda: service_state() == snapshot.service_state,
                start if snapshot.service_state == scm.SERVICE_RUNNING else stop,
                ("ServiceDll", "registry"),
                lambda: service_state() == snapshot.service_state,
            ),
            RecoveryStep(
                "wrapper_cleanup",
                lambda: not deployed.exists(),
                cleanup,
                (),
                lambda: not deployed.exists(),
            ),
        ]
        for name in snapshot.service_dependents:
            plan.append(
                RecoveryStep(
                    f"dependent:{name}",
                    lambda name=name: _service_running(name),
                    lambda name=name: _start_service(name),
                    ("service_state",),
                    lambda name=name: _service_running(name),
                )
            )
        result = recover_steps(
            raw,
            plan,
            lambda data: _save_record(work, data),
            allow_completed=uninstalling,
        )
        return result.model_dump(mode="json", exclude_none=True)


def _service_running(name: str) -> bool:
    with system._service(scm.SERVICE_QUERY_STATUS, name) as handle:
        return scm.QueryServiceStatus(handle)[1] == scm.SERVICE_RUNNING


def _stop_service(name: str) -> None:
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


def _start_service(name: str) -> None:
    with system._service(scm.SERVICE_START | scm.SERVICE_QUERY_STATUS, name) as handle:
        if scm.QueryServiceStatus(handle)[1] != scm.SERVICE_START_PENDING:
            scm.StartService(handle, None)
        _wait(handle, scm.SERVICE_RUNNING)


def recover(transaction: UUID) -> dict:
    if not shell.IsUserAnAdmin():
        raise StepBlocked("rdp_recovery_admin_required")
    return _restore(transaction, system.transaction_root())


def uninstall() -> dict:
    """卸载当前由 AUTO-MAS 部署的随包 RDP Wrapper 并还原系统设置。"""
    if not shell.IsUserAnAdmin():
        raise StepBlocked("rdp_recovery_admin_required")
    from . import bundled

    root = system.transaction_root()
    with _transaction_lock():
        dll = system._dll_path()
        if (
            dll is None
            or dll.name.casefold() != "rdpwrap.dll"
            or dll.parent.parent != bundled.root_directory()
        ):
            raise StepBlocked("rdp_not_managed_by_auto_mas")
        try:
            transaction = UUID(dll.parent.name)
        except ValueError:
            raise StepBlocked("rdp_not_managed_by_auto_mas") from None
        if dll != bundled.deployed_dll(transaction):
            raise StepBlocked("rdp_not_managed_by_auto_mas")
        if pending_recovery(root):
            raise StepBlocked("rdp_recovery_pending")
        work = root / (DIRECTORY_PREFIX + str(transaction))
        try:
            inspect_path(work, directory=True)
            inspect_path(work / "transaction.json", directory=False)
            _assert_protected(work, directory=True)
            _assert_protected(work / "transaction.json", directory=False)
            transaction, raw, record = load_record(work)
        except FileNotFoundError:
            raise StepBlocked("rdp_transaction_invalid") from None
        except (OSError, ValueError):
            raise StepBlocked("rdp_transaction_invalid") from None
        if raw.get("kind") != "bundled" or record.state != "completed":
            raise StepBlocked("rdp_uninstall_state_invalid")
        _require_idle()
        return _restore_bundled(transaction, root, work, raw, record)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("status", "snapshot", "recover"))
    parser.add_argument("transaction", nargs="?", type=UUID)
    args = parser.parse_args()
    root = system.transaction_root()
    try:
        if args.action == "status":
            if args.transaction is not None:
                parser.error("status 不接收事务编号")
            result = {"pendingRecovery": pending_recovery(root)}
        elif args.action == "snapshot":
            if args.transaction is not None:
                parser.error("snapshot 不接收事务编号")
            if not shell.IsUserAnAdmin():
                raise StepBlocked("rdp_recovery_admin_required")
            result = _capture(root)
        else:
            if args.transaction is None:
                parser.error("recover 需要事务编号")
            result = recover(args.transaction)
    except (StepBlocked, ValueError, OSError, pywintypes.error) as error:
        detail = str(error) if isinstance(error, StepBlocked) else type(error).__name__
        print(json.dumps({"state": "manual_review", "reason": detail}))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return int(result.get("state") == "recovery_required")


if __name__ == "__main__":
    raise SystemExit(main())
