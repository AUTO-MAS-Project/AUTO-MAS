"""第三批 RDP 事务的失败隔离及重启恢复。"""

import json
import struct
import sys
from contextlib import contextmanager
from hashlib import sha256
from uuid import uuid4

import pytest

from app.utils.common.io import atomic_write
from app.utils.windows.local_rdp.recovery import (
    DIRECTORY_PREFIX,
    RecoveryStep,
    load_record,
    pending_recovery,
    recover_steps,
)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows RDP 组件适配")
@pytest.mark.parametrize(
    ("tamper", "expected_code"),
    [
        ("dll_content", "rdp_wrapper_hash_mismatch"),
        ("ini_content", "rdp_wrapper_hash_mismatch"),
        ("dll_header", "rdp_wrapper_architecture_invalid"),
    ],
)
def test_bundled_package_rejects_tampered_files(tmp_path, tamper, expected_code):
    from app.utils.windows.local_rdp import bundled
    from app.utils.windows.local_rdp.recovery import StepBlocked

    package = tmp_path / "rdp-wrapper"
    package.mkdir()
    dll = package / "rdpwrap.dll"
    ini = package / "rdpwrap.ini"

    data = bytearray(256)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 0x3C, 0x80)
    data[0x80:0x84] = b"PE\0\0"
    struct.pack_into("<H", data, 0x84, 0x8664)
    struct.pack_into("<H", data, 0x80 + 24, 0x20B)
    dll.write_bytes(bytes(data))
    ini.write_bytes(b"[10.0.0.0]\nTest.X64=1\n")
    manifest = {
        "architecture": "x64",
        "upstream_sha": "a5c64a43319e4e375b391ad42c41504bcb349b4a",
        "sha256": {
            "rdpwrap.dll": sha256(dll.read_bytes()).hexdigest(),
            "rdpwrap.ini": sha256(ini.read_bytes()).hexdigest(),
        },
    }
    (package / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert bundled.read_package(package).dll == dll
    if tamper == "dll_content":
        data[-1] ^= 1  # Change the digest while keeping the test header intact.
        dll.write_bytes(data)
    elif tamper == "ini_content":
        ini.write_bytes(ini.read_bytes() + b"\n")
    else:
        dll.write_bytes(b"invalid PE header")
    with pytest.raises(StepBlocked, match=expected_code):
        bundled.read_package(package)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows RDP 组件适配")
def test_packaged_install_resolves_bundled_wrapper_next_to_resources(
    tmp_path, monkeypatch
):
    from app.core import Config
    from app.utils.windows.local_rdp import bundled

    monkeypatch.delenv("AUTO_MAS_APP_ROOT", raising=False)
    install = tmp_path / "AUTO-MAS"
    package = install / "resources" / "rdp-wrapper"
    package.mkdir(parents=True)
    (package / "manifest.json").write_text("{}", encoding="utf-8")
    source = install / "repo" / "app" / "utils" / "windows" / "local_rdp" / "bundled.py"
    source.parent.mkdir(parents=True)
    source.write_text("", encoding="utf-8")
    monkeypatch.setattr(Config, "install_path", tmp_path / "elsewhere")
    monkeypatch.setattr(bundled, "__file__", str(source))
    assert bundled.package_directory() == package.resolve()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows RDP 组件适配")
def test_install_path_resolves_bundled_wrapper_without_sibling_repo(
    tmp_path, monkeypatch
):
    from app.core import Config
    from app.utils.windows.local_rdp import bundled

    monkeypatch.delenv("AUTO_MAS_APP_ROOT", raising=False)
    install = tmp_path / "AUTO-MAS"
    package = install / "resources" / "rdp-wrapper"
    package.mkdir(parents=True)
    (package / "manifest.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(Config, "install_path", install)
    assert bundled.package_directory() == package


@pytest.mark.skipif(sys.platform != "win32", reason="Windows RDP 组件适配")
def test_dev_mode_prefers_build_native_over_stale_resources(tmp_path, monkeypatch):
    from app.core import Config
    from app.execution_session import _local_rdp_executable
    from app.utils.windows.local_rdp import bundled

    repo = tmp_path / "repo"
    app_root = tmp_path / "install"
    fake_bundled_py = repo / "app" / "utils" / "windows" / "local_rdp" / "bundled.py"
    fake_bundled_py.parent.mkdir(parents=True)
    fake_bundled_py.write_text("", encoding="utf-8")

    old_exe = app_root / "resources" / "local-rdp" / "auto-mas-local-rdp.exe"
    new_exe = (
        repo / "frontend" / "build-native" / "local-rdp" / "auto-mas-local-rdp.exe"
    )
    old_exe.parent.mkdir(parents=True)
    new_exe.parent.mkdir(parents=True)
    old_exe.write_bytes(b"old")
    new_exe.write_bytes(b"new")

    old_wrap = app_root / "resources" / "rdp-wrapper"
    new_wrap = repo / "frontend" / "build-native" / "rdp-wrapper"
    old_wrap.mkdir(parents=True)
    new_wrap.mkdir(parents=True)
    (old_wrap / "manifest.json").write_text('{"v":1}', encoding="utf-8")
    (new_wrap / "manifest.json").write_text('{"v":2}', encoding="utf-8")

    monkeypatch.setenv("AUTO_MAS_APP_ROOT", str(app_root))
    monkeypatch.delenv("AUTO_MAS_ENV", raising=False)
    monkeypatch.delenv("AUTO_MAS_BACKEND_REPO", raising=False)
    monkeypatch.delenv("AUTO_MAS_LOCAL_RDP_ROOT", raising=False)
    monkeypatch.setattr(Config, "source_path", repo)
    monkeypatch.setattr(Config, "install_path", app_root)
    monkeypatch.setattr(bundled, "__file__", str(fake_bundled_py))

    # 源码开发态（含未打包 Electron 显式指定开发后端并复用发行目录）：优先选用 frontend/build-native。
    assert _local_rdp_executable() == new_exe
    assert bundled.package_directory() == new_wrap.resolve()

    monkeypatch.setenv("AUTO_MAS_BACKEND_REPO", str(repo))
    assert _local_rdp_executable() == new_exe
    assert bundled.package_directory() == new_wrap.resolve()

    # 未打包 Electron 显式透传组件根目录到 frontend/build-native 时，即使发行目录存在旧文件也指向新文件。
    monkeypatch.setenv(
        "AUTO_MAS_LOCAL_RDP_ROOT", str(repo / "frontend" / "build-native")
    )
    assert _local_rdp_executable() == new_exe
    assert bundled.package_directory() == new_wrap

    # 安装版挂载开发后端：桌面端显式透传安装目录 resources，后端与下载落点保持一致。
    monkeypatch.setenv("AUTO_MAS_LOCAL_RDP_ROOT", str(app_root / "resources"))
    assert _local_rdp_executable() == old_exe
    assert bundled.package_directory() == old_wrap

    # 生产态兜底（未显式透传时）仍指向 resources。
    monkeypatch.delenv("AUTO_MAS_LOCAL_RDP_ROOT", raising=False)
    monkeypatch.setenv("AUTO_MAS_ENV", "production")
    assert _local_rdp_executable() == old_exe
    assert bundled.package_directory() == old_wrap


@pytest.mark.skipif(sys.platform != "win32", reason="Windows RDP 组件适配")
def test_custom_ini_overrides_matching_sections_and_appends_new_version():
    from app.utils.windows.local_rdp import bundled

    base = b"; bundled\r\n[Main]\r\nUpdated=1\r\n[10.0.1.1]\r\nA.X64=1\r\n"
    custom = b"[10.0.1.1]\r\nA.X64=2\r\n[10.0.2.2]\r\nB.X64=3\r\n"
    merged = bundled.merge_ini(base, custom).decode("utf-8")
    assert "Updated=1" in merged
    assert "A.X64=2" in merged
    assert "A.X64=1" not in merged
    assert "[10.0.2.2]" in merged and "B.X64=3" in merged


@pytest.mark.skipif(sys.platform != "win32", reason="Windows RDP 组件适配")
def test_custom_ini_must_cover_current_version_and_merges_with_bundled(
    tmp_path, monkeypatch
):
    from app.core import Config
    from app.utils.windows.local_rdp import bundled, system
    from app.utils.windows.local_rdp.recovery import StepBlocked

    monkeypatch.setattr(Config, "config_path", tmp_path / "config")
    monkeypatch.setattr(system, "_versions", lambda: ["10.0.99999.1"])
    with pytest.raises(StepBlocked, match="rdp_custom_ini_uncovered"):
        bundled.save_custom_ini("[10.0.11111.1]\nOnly.Other=1\n")
    assert bundled.read_custom_ini() is None

    bundled.save_custom_ini("[10.0.99999.1]\nTest.X64=1\n")
    saved = bundled.read_custom_ini()
    assert saved is not None and b"\r\n" in saved
    assert b"[10.0.99999.1]" in saved

    ini = tmp_path / "rdpwrap.ini"
    ini.write_bytes(b"; bundled\r\n[Main]\r\nUpdated=1\r\n[10.0.1.1]\r\nA.X64=1\r\n")
    package = bundled.WrapperPackage(
        directory=tmp_path,
        dll=tmp_path / "rdpwrap.dll",
        ini=ini,
        dll_sha256="0" * 64,
        ini_sha256=sha256(ini.read_bytes()).hexdigest(),
        manifest={},
    )
    monkeypatch.setattr(bundled, "read_package", lambda directory=None: package)
    effective = bundled.read_effective_package()
    assert b"Updated=1" in effective.ini_bytes
    assert b"Test.X64=1" in effective.ini_bytes
    assert effective.ini_sha256 == sha256(effective.ini_bytes).hexdigest()
    assert effective.ini_sha256 != package.ini_sha256


@pytest.mark.skipif(sys.platform != "win32", reason="Windows RDP 组件适配")
@pytest.mark.parametrize(
    ("value", "blocked"),
    [
        (None, False),
        ((0, None), False),
        ((1, None), True),
        (("0", None), True),
        ((0, 11), True),
    ],
)
def test_rdp_policy_only_blocks_restrictive_group_policy(monkeypatch, value, blocked):
    import winreg

    from app.utils.windows.local_rdp import unlock

    if isinstance(value, tuple):
        value = (value[0], winreg.REG_DWORD if value[1] is None else value[1])
    calls = []

    def registry(key, name):
        calls.append((key, name))
        return value

    monkeypatch.setattr(unlock.system, "_registry", registry)
    assert unlock._policy_restricts_rdp() is blocked
    assert calls == [(unlock.inventory.POLICY, "fDenyTSConnections")]


def test_bundled_schema_v4_record_is_recoverable_not_invalid(tmp_path):
    transaction = uuid4()
    work = tmp_path / (DIRECTORY_PREFIX + str(transaction))
    work.mkdir()
    raw = {
        "schemaVersion": 4,
        "kind": "bundled",
        "transactionId": str(transaction),
        "state": "recovery_required",
        "recovery": {},
    }
    atomic_write(work / "transaction.json", json.dumps(raw).encode())
    assert pending_recovery(tmp_path) == {
        "state": "recovery_required",
        "transactionId": str(transaction),
        "steps": {},
    }
    assert load_record(work)[2].schemaVersion == 4


@pytest.mark.skipif(sys.platform != "win32", reason="Windows RDP 组件适配")
def test_cleanup_uses_recorded_hashes_when_bundled_build_changed(tmp_path, monkeypatch):
    from app.utils.windows.local_rdp import bundled
    from app.utils.windows.local_rdp.recovery import StepBlocked

    root = tmp_path / "wrapper-root"
    monkeypatch.setattr(bundled, "root_directory", lambda: root)
    transaction = uuid4()
    directory = bundled.deployment_directory(transaction)
    directory.mkdir(parents=True)
    dll = directory / "rdpwrap.dll"
    ini = directory / "rdpwrap.ini"
    dll.write_bytes(b"deployed dll")
    ini.write_bytes(b"deployed ini")
    package = bundled.WrapperPackage(
        directory=tmp_path,
        dll=tmp_path / "current.dll",
        ini=tmp_path / "current.ini",
        dll_sha256="0" * 64,
        ini_sha256="1" * 64,
        manifest={},
    )
    with pytest.raises(StepBlocked, match="deployment_cleanup_hash_mismatch"):
        bundled.cleanup(transaction, package)
    bundled.cleanup(
        transaction,
        package,
        dll_sha256=sha256(dll.read_bytes()).hexdigest(),
        ini_sha256=sha256(ini.read_bytes()).hexdigest(),
    )
    assert not directory.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows RDP 组件适配")
def test_cleanup_works_without_local_package_when_recorded_hashes_exist(
    tmp_path, monkeypatch
):
    from app.utils.windows.local_rdp import bundled

    root = tmp_path / "wrapper-root"
    monkeypatch.setattr(bundled, "root_directory", lambda: root)
    transaction = uuid4()
    directory = bundled.deployment_directory(transaction)
    directory.mkdir(parents=True)
    dll = directory / "rdpwrap.dll"
    ini = directory / "rdpwrap.ini"
    dll.write_bytes(b"deployed dll")
    ini.write_bytes(b"deployed ini")
    bundled.cleanup(
        transaction,
        None,
        dll_sha256=sha256(dll.read_bytes()).hexdigest(),
        ini_sha256=sha256(ini.read_bytes()).hexdigest(),
    )
    assert not directory.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows RDP 组件适配")
def test_bundled_transaction_snapshot_does_not_require_installed_before():
    from app.utils.windows.local_rdp.snapshot import Snapshot

    raw = {
        "schemaVersion": 4,
        "kind": "bundled",
        "version": ["1.2.3.4"],
        "registry": [],
        "service_start_type": 2,
        "service_state": 4,
        "service_dependents": [],
    }
    snapshot = Snapshot.model_validate_json(json.dumps(raw))
    assert snapshot.installed_before is False


def write_record(root, data):
    work = root / (DIRECTORY_PREFIX + str(uuid4()))
    work.mkdir()
    atomic_write(work / "transaction.json", json.dumps(data).encode())
    return work


def test_cleanup_error_preserves_independent_restoration_and_can_resume(tmp_path):
    original = {
        "state": "applying",
        "installed_before": False,
        "snapshot": {"service": 3},
    }
    work = write_record(tmp_path, original)
    transaction, raw, _ = load_record(work)
    actual = {"wrapper_cleanup": False, "registry": False, "state": False}
    fail_cleanup = True

    def step(name, requires=()):
        def apply():
            if name == "wrapper_cleanup" and fail_cleanup:
                raise OSError("uninstaller returned a nonzero status")
            actual[name] = True

        return RecoveryStep(name, lambda: actual[name], apply, requires)

    steps = [step("wrapper_cleanup"), step("registry"), step("state", ("registry",))]

    def save(record):
        atomic_write(work / "transaction.json", json.dumps(record).encode())

    partial = recover_steps(raw, steps, save)
    assert partial.state == "recovery_required"
    assert pending_recovery(tmp_path)["transactionId"] == str(transaction)
    assert partial.recovery["wrapper_cleanup"].status == "failed"
    assert (
        partial.recovery["registry"].status == partial.recovery["state"].status == "ok"
    )
    assert actual == {"wrapper_cleanup": False, "registry": True, "state": True}

    fail_cleanup = False
    _, persisted, _ = load_record(work)
    completed = recover_steps(persisted, steps, save)
    assert completed.state == "rolled_back"
    assert completed.recovery["wrapper_cleanup"].attempts == 2
    assert (
        completed.recovery["registry"].attempts
        == completed.recovery["state"].attempts
        == 1
    )
    assert load_record(work)[1]["snapshot"] == original["snapshot"]
    assert pending_recovery(tmp_path) is None


def test_interruption_after_write_before_journal_save_is_rechecked(tmp_path):
    work = write_record(tmp_path, {"state": "applying"})
    _, raw, _ = load_record(work)
    calls = []
    step = RecoveryStep("registry", lambda: bool(calls), lambda: calls.append("write"))

    def save(record, *, fail=False):
        if fail and record["recovery"]:
            raise OSError("journal interrupted")
        atomic_write(work / "transaction.json", json.dumps(record).encode())

    with pytest.raises(OSError, match="journal interrupted"):
        recover_steps(raw, [step], lambda record: save(record, fail=True))
    assert load_record(work)[2].state == "rolling_back"
    assert pending_recovery(tmp_path)["state"] == "rolling_back"
    assert recover_steps(load_record(work)[1], [step], save).state == "rolled_back"
    assert calls == ["write"]


def test_discovery_does_not_choose_between_unfinished_or_damaged_records(tmp_path):
    write_record(tmp_path, {"state": "prepared"})
    pending = write_record(tmp_path, {"state": "applying"})
    assert pending_recovery(tmp_path)["state"] == "applying"
    other = write_record(tmp_path, {"state": "rolling_back"})
    assert pending_recovery(tmp_path) == {
        "state": "manual_review",
        "reason": "multiple_transactions",
        "count": 2,
    }
    (other / "transaction.json").write_text("{", encoding="utf-8")
    assert pending_recovery(tmp_path)["reason"] == "invalid_records"
    assert load_record(pending)[2].state == "applying"


def test_final_readback_catches_changes_after_initial_verification(tmp_path):
    work = write_record(tmp_path, {"state": "applying"})
    path = work / "transaction.json"
    state = {"registry": True, "service": False}
    plan = [
        RecoveryStep(
            "registry",
            lambda: state["registry"],
            lambda: None,
            final_verify=lambda: state["registry"],
        ),
        RecoveryStep(
            "service",
            lambda: state["service"],
            lambda: state.update(service=True, registry=False),
            ("registry",),
        ),
    ]
    result = recover_steps(
        load_record(work)[1],
        plan,
        lambda record: atomic_write(path, json.dumps(record).encode()),
    )
    assert result.state == "recovery_required"
    assert result.recovery["registry"].error == "final_readback"
    assert load_record(work)[2].recovery["service"].status == "ok"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows SCM/注册表适配")
@pytest.mark.parametrize("external_change", [False, True])
def test_windows_restore_keeps_wrapper_cleanup_pending_and_restores_system(
    tmp_path, monkeypatch, external_change
):
    from app.utils.windows.local_rdp import restore, snapshot

    scm, winreg = restore.scm, restore.winreg
    system_dll = tmp_path / "termsrv.dll"
    system_dll.touch()
    wrapper = tmp_path / "RDP Wrapper"
    wrapper.mkdir()
    original_dll = (str(system_dll), winreg.REG_EXPAND_SZ)
    original = {restore.DLL: original_dll}
    original.update(
        {key: (1 - value, winreg.REG_DWORD) for key, value in restore.SETTINGS.items()}
    )
    original.update(dict.fromkeys(snapshot.POLICY_KEYS))
    current = {**original, restore.DLL: (str(wrapper / "rdpwrap.dll"), winreg.REG_SZ)}
    current.update(
        {key: (value, winreg.REG_DWORD) for key, value in restore.SETTINGS.items()}
    )
    current.update({key: (1, winreg.REG_DWORD) for key in snapshot.POLICY_KEYS})
    if external_change:
        current[restore.system.TERM_SERVER, "fDenyTSConnections"] = (
            2,
            winreg.REG_DWORD,
        )
    service = {"state": scm.SERVICE_RUNNING, "start": scm.SERVICE_DEMAND_START}
    finished = write_record(
        tmp_path,
        {
            "state": "applying",
            "version": ["10.0.0.0"],
            "installed_before": False,
            "registry": [[*key, value] for key, value in original.items()],
            "service_start_type": scm.SERVICE_AUTO_START,
            "service_state": scm.SERVICE_RUNNING,
            "service_dependents": [],
        },
    )

    @contextmanager
    def opened_key(root, key, *args):
        yield key

    @contextmanager
    def opened_service(*args):
        yield service

    monkeypatch.setattr(restore, "_wrapper_directory", lambda: wrapper)
    monkeypatch.setattr(restore, "_assert_protected", lambda *a, **k: None)
    monkeypatch.setattr(restore, "_require_idle", lambda: None)
    monkeypatch.setattr(restore.system, "_system_dll", lambda: system_dll)
    monkeypatch.setattr(restore.system, "_versions", lambda: ["10.0.0.0"])
    monkeypatch.setattr(restore.system, "_service", opened_service)
    monkeypatch.setattr(restore.system, "_registry", lambda *key: current.get(key))
    monkeypatch.setattr(restore.system, "_dll_path", lambda: wrapper / "rdpwrap.dll")
    monkeypatch.setattr(winreg, "OpenKey", opened_key)
    monkeypatch.setattr(
        winreg,
        "SetValueEx",
        lambda key, name, _, kind, val: current.__setitem__((key, name), (val, kind)),
    )
    monkeypatch.setattr(scm, "QueryServiceStatus", lambda svc: (0, svc["state"]))
    monkeypatch.setattr(scm, "QueryServiceConfig", lambda svc: (0, svc["start"]))
    monkeypatch.setattr(
        scm, "ChangeServiceConfig", lambda svc, _, start, *args: svc.update(start=start)
    )
    monkeypatch.setattr(
        scm, "ControlService", lambda svc, _: svc.update(state=scm.SERVICE_STOPPED)
    )
    monkeypatch.setattr(
        scm, "StartService", lambda svc, _: svc.update(state=scm.SERVICE_RUNNING)
    )
    transaction = load_record(finished)[0]
    partial = restore._restore(transaction, tmp_path)
    assert partial["state"] == "recovery_required"
    assert partial["recovery"]["wrapper_cleanup"]["status"] == "blocked"
    if external_change:
        assert (
            partial["recovery"]["service_stopped"]["error"]
            == "external_registry_change"
        )
        assert current[restore.system.TERM_SERVER, "fDenyTSConnections"] == (
            2,
            winreg.REG_DWORD,
        )
        assert current[restore.DLL][0] == str(wrapper / "rdpwrap.dll")
        assert service == {
            "state": scm.SERVICE_RUNNING,
            "start": scm.SERVICE_AUTO_START,
        }
        return
    assert current[restore.DLL] == original_dll
    assert all(current[key] == original[key] for key in restore.SETTINGS)
    assert all(current[key] == (1, winreg.REG_DWORD) for key in snapshot.POLICY_KEYS)
    assert service == {"state": scm.SERVICE_RUNNING, "start": scm.SERVICE_AUTO_START}
    wrapper.rmdir()
    resumed = restore._restore(transaction, tmp_path)
    assert resumed["state"] == "recovery_required"
    assert resumed["recovery"]["wrapper_cleanup"]["status"] == "ok"
    assert (
        resumed["recovery"]["installer_side_effects"]["error"]
        == "installer_side_effects_unrecorded"
    )
    assert resumed["recovery"]["ServiceDll"]["attempts"] == 1


@pytest.mark.skipif(sys.platform != "win32", reason="Windows SCM/注册表适配")
def test_snapshot_records_installer_scope_and_original_ini(tmp_path, monkeypatch):
    from hashlib import sha256
    from pathlib import Path

    from app.utils.windows.local_rdp import restore, snapshot

    root = tmp_path / "ProgramData"
    root.mkdir()
    wrapper = tmp_path / "RDP Wrapper"
    wrapper.mkdir()
    dll = wrapper / "rdpwrap.dll"
    dll.write_bytes(b"test dll")
    ini = b"test original ini"
    (wrapper / "rdpwrap.ini").write_bytes(ini)
    scm = restore.scm
    term = snapshot.ServiceSnapshot(
        start=scm.SERVICE_AUTO_START, state=scm.SERVICE_RUNNING
    )
    disabled = snapshot.ServiceSnapshot(
        start=scm.SERVICE_DISABLED, state=scm.SERVICE_STOPPED
    )
    fake_services = {
        "TermService": term,
        "SessionEnv": disabled,
        "CertPropSvc": disabled,
        "Cohost": term,
    }
    shared = {"existing-rule": "original firewall rule"}
    policy_key = (snapshot.POLICY, "fDenyTSConnections")
    expected_registry = {
        snapshot.DLL: (str(dll), restore.winreg.REG_SZ),
        policy_key: (0, restore.winreg.REG_DWORD),
    }

    @contextmanager
    def service(access, name="TermService"):
        yield fake_services[name]

    monkeypatch.setattr(restore, "_require_idle", lambda: None)
    monkeypatch.setattr(restore, "_dependents", lambda *_: {})
    monkeypatch.setattr(restore, "_wrapper_directory", lambda: wrapper)
    monkeypatch.setattr(restore.system, "_dll_path", lambda: dll)
    monkeypatch.setattr(restore.system, "_versions", lambda: ["10.0.0.0"])
    monkeypatch.setattr(restore.system, "_service", service)
    monkeypatch.setattr(
        restore.system, "_registry", lambda *key: expected_registry.get(key)
    )
    monkeypatch.setattr(snapshot, "cohosted_services", lambda _: ["Cohost"])
    monkeypatch.setattr(snapshot, "read_service", lambda service: service)
    monkeypatch.setattr(
        snapshot, "registry_key_exists", lambda key: key == snapshot.LICENSING
    )
    monkeypatch.setattr(snapshot, "firewall_rules", lambda: shared)
    monkeypatch.setattr(
        restore.win32file, "CreateDirectory", lambda path, acl: Path(path).mkdir()
    )

    prepared = restore._capture(root)
    work = root / (DIRECTORY_PREFIX + prepared["transactionId"])
    _, raw, record = load_record(work)
    before, registry = restore._read_snapshot(raw)
    assert record.schemaVersion == 3 and prepared["state"] == "prepared"
    assert set(registry) == snapshot.BASE_REGISTRY | set(snapshot.INSTALLER_SETTINGS)
    assert registry[policy_key] == expected_registry[policy_key]
    assert before.installer.services == {
        name: fake_services[name] for name in ("SessionEnv", "CertPropSvc", "Cohost")
    }
    assert before.installer.cohosted_running == ["Cohost"]
    assert before.installer.firewall_rules == shared
    assert before.installer.registry_keys == {
        name: name == snapshot.LICENSING for name in snapshot.INSTALLER_KEYS
    }
    assert before.iniSha256 == sha256(ini).hexdigest()
    assert (work / "rdpwrap.ini.bak").read_bytes() == ini
    assert pending_recovery(root) is None
    with pytest.raises(restore.StepBlocked, match="installer_snapshot_incomplete"):
        restore._read_snapshot({**raw, "installer": None})


@pytest.mark.skipif(sys.platform != "win32", reason="Windows SCM/注册表适配")
def test_bundled_recovery_stops_dependents_restores_registry_and_cleans_recorded_files(
    tmp_path, monkeypatch
):
    from app.utils.windows.local_rdp import bundled, restore, snapshot

    scm, winreg = restore.scm, restore.winreg
    transaction = uuid4()
    native_dll = tmp_path / "termsrv.dll"
    native_dll.write_bytes(b"native")
    wrapper_root = tmp_path / "wrapper-root"
    deployed_dir = wrapper_root / str(transaction)
    deployed_dir.mkdir(parents=True)
    deployed_dll = deployed_dir / "rdpwrap.dll"
    deployed_ini = deployed_dir / "rdpwrap.ini"
    deployed_dll.write_bytes(b"deployed dll")
    deployed_ini.write_bytes(b"deployed ini")

    values = {}
    for key in snapshot.BASE_REGISTRY:
        if key == snapshot.DLL:
            values[key] = (str(native_dll), winreg.REG_EXPAND_SZ)
        elif key == (snapshot.POLICY, "fDenyTSConnections"):
            values[key] = None
        else:
            values[key] = (1, winreg.REG_DWORD)
    current = {
        key: (1, winreg.REG_DWORD)
        if key == (snapshot.POLICY, "fDenyTSConnections")
        else value
        for key, value in values.items()
    }
    raw = {
        "schemaVersion": 4,
        "kind": "bundled",
        "transactionId": str(transaction),
        "state": "recovery_required",
        "version": ["10.0.0.0"],
        "registry": [[key[0], key[1], value] for key, value in values.items()],
        "service_start_type": scm.SERVICE_AUTO_START,
        "service_state": scm.SERVICE_RUNNING,
        "service_dependents": ["UmRdpService"],
        "policySingleSessionPresent": True,
        "packageDllSha256": sha256(deployed_dll.read_bytes()).hexdigest(),
        "packageIniSha256": sha256(deployed_ini.read_bytes()).hexdigest(),
        "recovery": {},
    }
    work = tmp_path / (DIRECTORY_PREFIX + str(transaction))
    work.mkdir()
    atomic_write(work / "transaction.json", json.dumps(raw).encode())
    _, loaded, record = load_record(work)
    package = bundled.WrapperPackage(
        directory=tmp_path,
        dll=tmp_path / "new.dll",
        ini=tmp_path / "new.ini",
        dll_sha256="0" * 64,
        ini_sha256="1" * 64,
        manifest={},
    )
    monkeypatch.setattr(bundled, "root_directory", lambda: wrapper_root)
    monkeypatch.setattr(bundled, "read_package", lambda: package)
    monkeypatch.setattr(restore, "_require_idle", lambda: None)
    states = {"TermService": scm.SERVICE_RUNNING, "UmRdpService": scm.SERVICE_RUNNING}
    events = []

    @contextmanager
    def opened_service(access, name="TermService"):
        yield name

    def control(service, code):
        events.append(("stop", service))
        states[service] = scm.SERVICE_STOPPED

    def start(service, args=None):
        events.append(("start", service))
        states[service] = scm.SERVICE_RUNNING

    monkeypatch.setattr(restore.system, "_service", opened_service)
    monkeypatch.setattr(scm, "QueryServiceStatus", lambda service: (0, states[service]))
    monkeypatch.setattr(scm, "ControlService", control)
    monkeypatch.setattr(scm, "StartService", start)

    @contextmanager
    def opened_key(root, key, *args):
        yield key

    def set_value(key, name, reserved, kind, value):
        current[(key, name)] = (value, kind)

    def delete_value(key, name):
        if (key, name) not in current:
            raise FileNotFoundError(name)
        del current[(key, name)]

    monkeypatch.setattr(winreg, "OpenKey", opened_key)
    monkeypatch.setattr(winreg, "SetValueEx", set_value)
    monkeypatch.setattr(winreg, "DeleteValue", delete_value)
    monkeypatch.setattr(
        restore.system, "_registry", lambda key, name: current.get((key, name))
    )

    result = restore._restore_bundled(transaction, tmp_path, work, loaded, record)
    assert result["state"] == "rolled_back"
    assert all(step["status"] == "ok" for step in result["recovery"].values())
    assert not deployed_dir.exists()
    assert (snapshot.POLICY, "fDenyTSConnections") not in current
    assert events[:2] == [("stop", "UmRdpService"), ("stop", "TermService")]
    assert ("start", "TermService") in events
    assert ("start", "UmRdpService") in events
    assert states == {
        "TermService": scm.SERVICE_RUNNING,
        "UmRdpService": scm.SERVICE_RUNNING,
    }


@pytest.mark.skipif(sys.platform != "win32", reason="Windows SCM/适配")
def test_restart_service_stops_and_restores_dependents_first(monkeypatch):
    from app.utils.windows.local_rdp import bundled

    scm = bundled.scm
    states = {"TermService": scm.SERVICE_RUNNING, "UmRdpService": scm.SERVICE_RUNNING}
    events = []

    @contextmanager
    def opened_service(access, name="TermService"):
        yield name

    def control(service, code):
        events.append(("stop", service))
        states[service] = scm.SERVICE_STOPPED

    def start(service, args=None):
        events.append(("start", service))
        states[service] = scm.SERVICE_RUNNING

    monkeypatch.setattr(bundled, "_service", opened_service)
    monkeypatch.setattr(bundled.system, "_service", opened_service)
    monkeypatch.setattr(
        bundled, "_running_dependents", lambda service: ["UmRdpService"]
    )
    monkeypatch.setattr(scm, "QueryServiceStatus", lambda service: (0, states[service]))
    monkeypatch.setattr(scm, "ControlService", control)
    monkeypatch.setattr(scm, "StartService", start)
    dependents = bundled.restart_service(
        lambda: events.append(("work", "apply")), start_after=True
    )
    assert dependents == ["UmRdpService"]
    assert events == [
        ("stop", "UmRdpService"),
        ("stop", "TermService"),
        ("work", "apply"),
        ("start", "TermService"),
        ("start", "UmRdpService"),
    ]
    assert states == {
        "TermService": scm.SERVICE_RUNNING,
        "UmRdpService": scm.SERVICE_RUNNING,
    }


@pytest.mark.skipif(sys.platform != "win32", reason="Windows RDP 组件适配")
def test_apply_registry_skips_non_setting_snapshot_rows(monkeypatch):
    from pathlib import Path

    from app.utils.windows.local_rdp import bundled, snapshot

    calls = []
    written = []
    monkeypatch.setattr(
        bundled,
        "_set_registry",
        lambda key, name, value: calls.append((key, name, value)),
    )
    monkeypatch.setattr(bundled, "write_service_dll", written.append)
    monkeypatch.setattr(bundled, "deployed_dll", lambda transaction: Path("dll"))
    bundled.apply_registry(
        uuid4(),
        {
            "registry": [
                [snapshot.POLICY, "fDenyTSConnections", None],
                [snapshot.POLICY, "fSingleSessionPerUser", (1, 4)],
                [bundled.system.TERM_SERVER, "fDenyTSConnections", (1, 4)],
                [bundled.system.TERM_SERVER, "fSingleSessionPerUser", (1, 4)],
                [bundled.system.SERVICE_PARAMETERS, "ServiceDll", ("x", 2)],
            ],
            "policySingleSessionPresent": True,
        },
    )
    assert calls == [
        (bundled.system.TERM_SERVER, "fDenyTSConnections", 0),
        (bundled.system.TERM_SERVER, "fSingleSessionPerUser", 1),
        (snapshot.POLICY, "fSingleSessionPerUser", 1),
    ]
    assert written == [Path("dll")]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows SCM/会话适配")
def test_verify_running_reads_status_ex_state_and_listener(monkeypatch):
    from pathlib import Path

    import win32ts

    from app.utils.windows.local_rdp import unlock

    transaction = uuid4()
    deployed = Path("C:/test/rdpwrap.dll")
    status = {"CurrentState": unlock.scm.SERVICE_RUNNING, "ProcessId": 123}
    events = []

    @contextmanager
    def opened_service(access):
        yield object()

    monkeypatch.setattr(unlock.bundled, "deployed_dll", lambda value: deployed)
    monkeypatch.setattr(unlock.system, "_dll_path", lambda: deployed)
    monkeypatch.setattr(unlock.system, "_service", opened_service)
    monkeypatch.setattr(unlock.scm, "QueryServiceStatusEx", lambda service: status)
    monkeypatch.setattr(
        unlock.bundled, "verify_loaded", lambda pid, path: events.append((pid, path))
    )
    monkeypatch.setattr(
        unlock.system,
        "_sessions",
        lambda: [{"WinStationName": "RDP-Tcp", "State": win32ts.WTSListen}],
    )
    unlock._verify_running(transaction)
    assert events == [(123, deployed)]

    status["CurrentState"] = unlock.scm.SERVICE_STOPPED
    with pytest.raises(unlock.StepBlocked, match="term_service_not_running"):
        unlock._verify_running(transaction)

    status["CurrentState"] = unlock.scm.SERVICE_RUNNING
    monkeypatch.setattr(
        unlock.system,
        "_sessions",
        lambda: [{"WinStationName": "RDP-Tcp", "State": win32ts.WTSConnected}],
    )
    with pytest.raises(unlock.StepBlocked, match="rdp_listener_missing"):
        unlock._verify_running(transaction)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows RDP 组件适配")
def test_verify_loaded_reads_memory_map_paths(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from app.utils.windows.local_rdp import bundled
    from app.utils.windows.local_rdp.recovery import StepBlocked

    dll = tmp_path / "rdpwrap.dll"
    dll.write_bytes(b"dll")

    class Process:
        def __init__(self, maps):
            self.maps = maps

        def memory_maps(self):
            return self.maps

    monkeypatch.setattr(
        bundled.psutil,
        "Process",
        lambda pid: Process([SimpleNamespace(path=str(dll))]),
    )
    bundled.verify_loaded(123, dll)

    monkeypatch.setattr(
        bundled.psutil,
        "Process",
        lambda pid: Process([SimpleNamespace(path=str(tmp_path / "other.dll"))]),
    )
    with pytest.raises(StepBlocked, match="service_loaded_dll_mismatch"):
        bundled.verify_loaded(123, dll)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows SCM/注册表/会话适配")
def test_unlock_end_to_end_with_mocked_windows_interfaces(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import win32ts

    from app.utils.common.io import atomic_write as write_file
    from app.utils.windows.local_rdp import bundled, unlock

    scm, winreg = unlock.scm, unlock.winreg
    transaction = uuid4()
    package_dir = tmp_path / "package"
    package_dir.mkdir()
    package_dll = package_dir / "rdpwrap.dll"
    package_ini = package_dir / "rdpwrap.ini"
    package_dll.write_bytes(b"wrapped dll")
    package_ini.write_bytes(b"merged ini")
    package = bundled.WrapperPackage(
        directory=package_dir,
        dll=package_dll,
        ini=package_ini,
        dll_sha256=sha256(package_dll.read_bytes()).hexdigest(),
        ini_sha256=sha256(package_ini.read_bytes()).hexdigest(),
        manifest={},
    )
    wrapper_root = tmp_path / "wrapper-root"
    work = tmp_path / (DIRECTORY_PREFIX + str(transaction))
    work.mkdir()
    native_dll = tmp_path / "termsrv.dll"
    values = {}
    snapshot_keys = (
        (unlock.inventory.POLICY, "fDenyTSConnections"),
        (unlock.inventory.POLICY, "fSingleSessionPerUser"),
        (unlock.system.TERM_SERVER, "fDenyTSConnections"),
        (unlock.system.TERM_SERVER, "fSingleSessionPerUser"),
        unlock.inventory.DLL,
    )
    for key in snapshot_keys:
        if key == unlock.inventory.DLL:
            values[key] = (str(native_dll), winreg.REG_EXPAND_SZ)
        elif key[0] == unlock.inventory.POLICY:
            values[key] = (0 if key[1] == "fDenyTSConnections" else 1, winreg.REG_DWORD)
        else:
            values[key] = (1, winreg.REG_DWORD)
    registry_state = dict(values)
    raw = {
        "schemaVersion": 4,
        "kind": "bundled",
        "transactionId": str(transaction),
        "state": "prepared",
        "registry": [[key[0], key[1], value] for key, value in values.items()],
        "version": ["10.0.0.0"],
        "service_start_type": scm.SERVICE_AUTO_START,
        "service_state": scm.SERVICE_RUNNING,
        "service_dependents": ["UmRdpService"],
        "policySingleSessionPresent": True,
        "packageDllSha256": package.dll_sha256,
        "packageIniSha256": package.ini_sha256,
        "recovery": {},
    }
    write_file(work / "transaction.json", json.dumps(raw).encode())

    monkeypatch.setattr(bundled, "root_directory", lambda: wrapper_root)
    monkeypatch.setattr(unlock, "_prepare", lambda: (transaction, raw, work, package))
    monkeypatch.setattr(unlock.bundled, "read_effective_package", lambda: package)

    states = {"TermService": scm.SERVICE_RUNNING, "UmRdpService": scm.SERVICE_RUNNING}
    events = []

    @contextmanager
    def opened_service(access, name=unlock.system.SERVICE):
        yield name

    def control(service, code):
        events.append(("stop", service))
        states[service] = scm.SERVICE_STOPPED

    def start(service, args=None):
        events.append(("start", service))
        states[service] = scm.SERVICE_RUNNING

    monkeypatch.setattr(unlock.system, "_service", opened_service)
    monkeypatch.setattr(
        bundled, "_running_dependents", lambda service: ["UmRdpService"]
    )
    monkeypatch.setattr(scm, "QueryServiceStatus", lambda service: (0, states[service]))
    monkeypatch.setattr(scm, "ControlService", control)
    monkeypatch.setattr(scm, "StartService", start)
    monkeypatch.setattr(
        scm,
        "QueryServiceStatusEx",
        lambda service: {"CurrentState": states[service], "ProcessId": 4242},
    )

    @contextmanager
    def opened_key(root, key, *args):
        yield key

    def set_value(key, name, reserved, kind, value):
        registry_state[(key, name)] = (value, kind)

    monkeypatch.setattr(winreg, "OpenKey", opened_key)
    monkeypatch.setattr(winreg, "SetValueEx", set_value)
    monkeypatch.setattr(
        unlock.system, "_registry", lambda key, name: registry_state.get((key, name))
    )
    monkeypatch.setattr(
        unlock.system,
        "_sessions",
        lambda: [{"WinStationName": "RDP-Tcp", "State": win32ts.WTSListen}],
    )
    deployed = wrapper_root / str(transaction) / "rdpwrap.dll"

    class Process:
        def memory_maps(self):
            return [SimpleNamespace(path=str(deployed))]

    monkeypatch.setattr(bundled.psutil, "Process", lambda pid: Process())

    outcome = unlock.unlock()
    assert outcome == {"state": "completed", "transactionId": str(transaction)}
    assert load_record(work)[1]["state"] == "completed"
    assert deployed.is_file()
    assert (deployed.parent / "rdpwrap.ini").read_bytes() == b"merged ini"
    assert registry_state[(unlock.inventory.DLL[0], "ServiceDll")] == (
        str(deployed),
        winreg.REG_EXPAND_SZ,
    )
    assert registry_state[(unlock.system.TERM_SERVER, "fDenyTSConnections")] == (
        0,
        winreg.REG_DWORD,
    )
    assert events == [
        ("stop", "UmRdpService"),
        ("stop", "TermService"),
        ("start", "TermService"),
        ("start", "UmRdpService"),
    ]
    assert states == {
        "TermService": scm.SERVICE_RUNNING,
        "UmRdpService": scm.SERVICE_RUNNING,
    }

    # 解锁完成后可由卸载入口还原原生设置并清理本次部署。
    from app.utils.windows.local_rdp import restore

    monkeypatch.setattr(restore, "_require_idle", lambda: None)
    monkeypatch.setattr(restore.system, "transaction_root", lambda: tmp_path)
    monkeypatch.setattr(bundled, "read_package", lambda: package)
    monkeypatch.setattr(restore, "shell", SimpleNamespace(IsUserAnAdmin=lambda: True))
    monkeypatch.setattr(restore, "_assert_protected", lambda *args, **kwargs: None)
    uninstalled = restore.uninstall()
    assert uninstalled["state"] == "rolled_back"
    assert load_record(work)[1]["state"] == "rolled_back"
    assert not deployed.parent.exists()
    assert registry_state[(unlock.inventory.DLL[0], "ServiceDll")] == (
        str(native_dll),
        winreg.REG_EXPAND_SZ,
    )
    assert registry_state[(unlock.system.TERM_SERVER, "fDenyTSConnections")] == (
        1,
        winreg.REG_DWORD,
    )
    assert registry_state[(unlock.inventory.POLICY, "fSingleSessionPerUser")] == (
        1,
        winreg.REG_DWORD,
    )
    assert events[-4:] == [
        ("stop", "UmRdpService"),
        ("stop", "TermService"),
        ("start", "TermService"),
        ("start", "UmRdpService"),
    ]
    assert states == {
        "TermService": scm.SERVICE_RUNNING,
        "UmRdpService": scm.SERVICE_RUNNING,
    }
