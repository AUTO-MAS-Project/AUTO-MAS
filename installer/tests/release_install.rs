//! Exercise the actual packer and setup stub without registering an uninstall entry
//! or launching the installed app. The payload is a fixture, not a signed release.
use auto_mas_installer::{
    cli::InstallMode,
    engine::{run_install, InstallRequest},
    pe_payload::read_embedded_payload,
};
use serde_json::json;
use sha2::{Digest, Sha256};
use std::{fs, path::Path, process::Command, sync::atomic::AtomicBool};

fn pack(base: &Path, version: &str, damaged: Option<&str>) -> std::path::PathBuf {
    let src = base.join("payload");
    let setup = base.join("setup.exe");
    fs::create_dir_all(src.join("resources/preset/startup_preflight/_internal")).unwrap();
    let mut hashes = serde_json::Map::new();
    for path in [
        "AUTO-MAS.exe",
        "resources/auto-mas-runtime.exe",
        "resources/preset/startup_preflight/_internal/python312.dll",
        "resources/preset/startup_preflight/startup_preflight.exe",
        "resources/preset/version-plugins.json",
        "resources/preset/solver-input.json",
    ] {
        let data = format!("{version}/{path}");
        fs::write(src.join(path), &data).unwrap();
        hashes.insert(
            path.to_owned(),
            json!(format!("{:x}", Sha256::digest(data))),
        );
    }
    fs::write(src.join("resources/preset/release.json"), json!({
        "schemaVersion":1,"platform":"win32-x64","appVersion":version,"sdkVersion":&version[1..],
        "pythonVersion":"3.12.13","sourceCommit":"a".repeat(40),"sha256":hashes,
    }).to_string()).unwrap();
    if let Some(name) = damaged {
        fs::write(src.join(name), "wrong").unwrap();
    }
    assert!(Command::new(env!("CARGO_BIN_EXE_mas-pack"))
        .args(["--stub", env!("CARGO_BIN_EXE_auto-mas-setup"), "--source"])
        .arg(src)
        .arg("--output")
        .arg(&setup)
        .args(["--version", version, "--zstd-level", "1"])
        .status()
        .unwrap()
        .success());
    setup
}

#[test]
fn packed_install_checks_versions_integrity_and_recovers_in_place() {
    let root = std::env::temp_dir().join(format!("mas-real-pack-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let dir = root.join("app");
    let request = InstallRequest {
        operation_id: None,
        install_dir: dir.clone(),
        create_desktop_icon: false,
        create_start_menu: false,
        wait_for_exit: false,
        register_uninstall: false,
        install_mode: InstallMode::Full,
    };
    let apply = |version, damaged| {
        let exe = pack(&root, version, damaged);
        let payload = read_embedded_payload(&exe).unwrap();
        run_install(&exe, &payload, &request, &AtomicBool::new(false), |_| {})
    };
    assert!(!apply("v1.0.0", None).unwrap().upgraded);
    for file in [
        "config/profile",
        "plugins/a",
        "runtime-state/operations/active.json",
        "runtime/candidates/id/venv/file",
    ] {
        let path = dir.join(file);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, "preserved").unwrap();
    }
    assert!(apply("v1.0.0", None).unwrap_err().contains("已装版本"));
    assert!(apply("v0.9.0", None).is_err());
    // 可执行文件在安装时核验，不能等启动时拿随包摘要检查已经自更新的 Runtime。
    for name in [
        "AUTO-MAS.exe",
        "resources/auto-mas-runtime.exe",
        "resources/preset/startup_preflight/_internal/python312.dll",
    ] {
        let error = apply("v2.0.0", Some(name)).unwrap_err();
        assert!(
            error.contains("校验失败") && error.contains(name),
            "{error}"
        );
        assert_eq!(
            fs::read_to_string(dir.join(name)).unwrap(),
            format!("v1.0.0/{name}")
        );
    }
    assert!(apply("v2.0.0", None).unwrap().upgraded);
    let marker = dir.join(".auto-mas-installing");
    fs::write(&marker, "v2.0.0").unwrap();
    assert!(apply("v1.0.0", None).is_err());
    assert!(marker.exists());
    apply("v2.0.0", None).unwrap();
    assert!(!marker.exists());
    // 中断时版本文件可能还没写入。仍须拒绝旧包，并允许同版修复。
    fs::remove_file(dir.join(".auto-mas-version")).unwrap();
    fs::write(&marker, "v2.0.0").unwrap();
    assert!(apply("v1.0.0", None)
        .unwrap_err()
        .contains("未完成安装目标"));
    assert_eq!(fs::read_to_string(&marker).unwrap(), "v2.0.0");
    apply("v2.0.0", None).unwrap();
    assert!(!marker.exists());
    assert!(dir.join(".auto-mas-version").is_file());
    for file in [
        "config/profile",
        "plugins/a",
        "runtime-state/operations/active.json",
        "runtime/candidates/id/venv/file",
    ] {
        assert_eq!(fs::read_to_string(dir.join(file)).unwrap(), "preserved");
    }
    fs::remove_dir_all(root).unwrap();
}
