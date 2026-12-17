//! 安装器只读交接记录。旧 Electron 负责签收预检结果，新 Electron 仍须调用 Runtime 重验候选。
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{fs, io, path::Path};

pub fn valid_id(id: &str) -> bool {
    id.len() == 26
        && id.as_bytes()[0] <= b'7'
        && id
            .bytes()
            .all(|c| b"0123456789ABCDEFGHJKMNPQRSTVWXYZ".contains(&c))
}

fn read_json(path: &Path) -> Result<Value, String> {
    let bytes = fs::read(path).map_err(|e| format!("无法读取 {}: {e}", path.display()))?;
    serde_json::from_slice(&bytes).map_err(|e| format!("{} 格式错误: {e}", path.display()))
}

fn sha(path: &Path) -> Result<String, String> {
    let mut file = fs::File::open(path).map_err(|e| format!("无法读取 {}: {e}", path.display()))?;
    let mut hash = Sha256::new();
    io::copy(&mut file, &mut hash).map_err(|e| e.to_string())?;
    Ok(format!("{:x}", hash.finalize()))
}

fn active(root: &Path) -> Result<Value, String> {
    read_json(&root.join("runtime-state/operations/active.json"))
}

pub fn check_operation(
    root: &Path,
    setup: &Path,
    operation: Option<&str>,
    target: &str,
    current: Option<&str>,
) -> Result<(), String> {
    // 用户直接双击的安装包不认领已有候选，也不写 active.json。
    let Some(id) = operation else {
        return Ok(());
    };
    if !valid_id(id) {
        return Err("无效的安装操作编号".into());
    }
    let record = active(root)?;
    let origin = record["target"]["originAppVersion"]
        .as_str()
        .unwrap_or_default();
    let candidate = &record["candidate"];
    let lock = &record["lock"];
    let lock_path = format!("runtime-state/operations/{id}/native.uv.lock");
    let venv = format!("runtime/candidates/{id}/venv");
    let digest = candidate["candidateDigest"]
        .as_str()
        .and_then(|v| v.strip_prefix("sha256:"))
        .unwrap_or_default();
    if record["schemaVersion"] != 1
        || record["handoffProtocol"] != 1
        || record["operationId"] != id
        || record["kind"] != "full_upgrade"
        || record["stage"] != "handoff_pending"
        || record["status"] != "waiting_handoff"
        || record["target"]["appVersion"] != target
        || origin.is_empty()
        || current.map(|v| v.trim().trim_start_matches('v')) != Some(origin.trim_start_matches('v'))
        || record["baseline"]["appVersion"] != origin
        || record["processHandoff"]["oldBackend"]["exitReason"] != "update_restart"
        || record["processHandoff"]["oldBackend"]["exitedAt"]
            .as_str()
            .unwrap_or_default()
            .is_empty()
        || lock["path"] != lock_path
        || lock["preservedVerbatim"] != true
        || candidate["venvDir"] != venv
        || !root.join(&venv).is_dir()
        || digest.len() != 64
        || !digest.bytes().all(|c| c.is_ascii_hexdigit())
    {
        return Err("待接管操作与安装目标、原版本或候选不匹配，请重新预检".into());
    }
    // 只打开由固定目录和 ULID 构造的路径，不按记录中的任意路径访问文件。
    let native = root.join(lock_path);
    if lock["sha256"] != sha(&native)?
        || lock["sizeBytes"] != native.metadata().map_err(|e| e.to_string())?.len()
        || candidate["installerSha256"] != format!("sha256:{}", sha(setup)?)
    {
        return Err("交接锁或安装包摘要不匹配，请重新预检".into());
    }
    Ok(())
}

pub fn check_release(
    stage: &Path,
    target: &str,
    operation: Option<&str>,
    root: &Path,
) -> Result<Option<String>, String> {
    let path = stage.join("resources/preset/release.json");
    if !path.try_exists().map_err(|e| e.to_string())? && operation.is_none() {
        // 兼容不启用 T12 的开发构建。显式交接绝不能回退到这条路径。
        return Ok(None);
    }
    let manifest = read_json(&path)?;
    if manifest["schemaVersion"] != 1
        || manifest["appVersion"] != target
        || manifest["sdkVersion"]
            .as_str()
            .unwrap_or_default()
            .is_empty()
        || manifest["platform"] != "win32-x64"
    {
        return Err("预置清单与目标发行版本不匹配".into());
    }
    if let Some(id) = operation {
        let record = active(root)?;
        if record["operationId"] != id {
            return Err("安装期间操作编号已变化，请重新预检".into());
        }
        for key in ["sdkVersion", "platform", "pythonVersion"] {
            if record["target"][key] != manifest[key] {
                return Err(format!("待接管操作的 {key} 不匹配"));
            }
        }
        if let Some(commit) = record["target"]["targetSourceCommit"].as_str() {
            if manifest["sourceCommit"] != commit {
                return Err("待接管操作的源码提交不匹配".into());
            }
        }
    }
    let hashes = manifest["sha256"].as_object().ok_or("发行清单缺少摘要")?;
    let mut files = vec![
        "AUTO-MAS.exe",
        "resources/auto-mas-runtime.exe",
        "resources/preset/startup_preflight/startup_preflight.exe",
        "resources/preset/version-plugins.json",
        "resources/preset/solver-input.json",
    ];
    for key in hashes
        .keys()
        .filter(|name| name.starts_with("resources/preset/startup_preflight/"))
    {
        if key
            .split('/')
            .any(|p| p.is_empty() || p == "." || p == ".." || p.contains(['\\', ':']))
        {
            return Err("发行清单路径无效".into());
        }
        if key != "resources/preset/startup_preflight/startup_preflight.exe" {
            files.push(key.as_str());
        }
    }
    for name in files {
        let expected = manifest["sha256"][name]
            .as_str()
            .filter(|hash| hash.len() == 64 && hash.bytes().all(|b| b.is_ascii_hexdigit()))
            .ok_or_else(|| format!("发行清单缺少有效的 SHA-256: {name}"))?;
        if expected != sha(&stage.join(name))? {
            return Err(format!("发行文件校验失败: {name}"));
        }
    }
    sha(&path).map(Some)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn operation_binds_origin_installer_and_native_lock() {
        let id = "01K9T1S000B2C3D4E5F6G7H8J9";
        assert!(!valid_id("../../other"));
        let root = std::env::temp_dir().join(format!("mas-operation-{}", std::process::id()));
        let ops = root.join("runtime-state/operations");
        fs::create_dir_all(ops.join(id)).unwrap();
        let venv = format!("runtime/candidates/{id}/venv");
        fs::create_dir_all(root.join(&venv)).unwrap();
        let setup = root.join("setup.exe");
        fs::write(&setup, b"test").unwrap();
        let native = format!("runtime-state/operations/{id}/native.uv.lock");
        fs::write(root.join(&native), b"lock").unwrap();
        let record = json!({
            "schemaVersion":1,"handoffProtocol":1,"kind":"full_upgrade","operationId":id,
            "stage":"handoff_pending","status":"waiting_handoff",
            "target":{"appVersion":"v2.0.0","originAppVersion":"v1.0.0"},
            "baseline":{"appVersion":"v1.0.0"},
            "processHandoff":{"oldBackend":{"exitReason":"update_restart","exitedAt":"2026-12-01T00:00:00Z"}},
            "lock":{"path":native,"preservedVerbatim":true,"sizeBytes":4,"sha256":sha(&root.join(&native)).unwrap()},
            "candidate":{"venvDir":venv,"candidateDigest":format!("sha256:{}", "a".repeat(64)),
                "installerSha256":format!("sha256:{}",sha(&setup).unwrap())}
        });
        fs::write(ops.join("active.json"), record.to_string()).unwrap();
        let check = |origin| check_operation(&root, &setup, Some(id), "v2.0.0", Some(origin));
        check("v1.0.0").unwrap();
        assert!(check("v0.9.0").is_err());
        fs::write(root.join(native), b"drift").unwrap();
        assert!(check("v1.0.0").is_err());
        assert_eq!(active(&root).unwrap(), record);
        fs::remove_dir_all(root).unwrap();
    }
}
