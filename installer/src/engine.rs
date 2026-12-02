use std::fs::{self, File};
use std::io::{self, Read, Write};
use std::path::{Component, Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};

use crate::cli::InstallMode;
use crate::pe_payload::{
    EmbeddedPayload, VerifiedPayloadReader, FILE_OVERHEAD_BYTES, PRESERVED_USER_DIRS,
};
use crate::windows_ops;

const CHUNK_SIZE: usize = 256 * 1024;
const LEGACY_INNO_ARTIFACTS: &[&str] = &["unins000.exe", "unins000.dat"];

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct InstallRequest {
    pub install_dir: PathBuf,
    pub create_desktop_icon: bool,
    pub create_start_menu: bool,
    pub force_close_running: bool,
    pub register_uninstall: bool,
    pub install_mode: InstallMode,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct InstallResult {
    pub install_dir: String,
    pub executable_path: String,
    pub uninstaller_path: String,
    pub shortcut_paths: Vec<String>,
    pub upgraded: bool,
    pub install_mode: InstallMode,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "type", rename_all = "camelCase")]
pub enum InstallEvent {
    #[serde(rename_all = "camelCase")]
    Progress {
        percent: f64,
        stage_title: String,
        current_file: String,
        bytes_written: u64,
        total_bytes: u64,
        speed_bytes_per_sec: u64,
        install_mode: InstallMode,
    },
    #[serde(rename_all = "camelCase")]
    Completed {
        install_dir: String,
        result: InstallResult,
    },
    Cancelled,
    Failed {
        error: String,
    },
}

/// Guard against destructive or invalid installation/uninstallation directories.
pub fn validate_safe_install_dir(dir: &Path) -> Result<PathBuf, String> {
    let raw = dir.to_string_lossy().trim().to_string();
    if raw.is_empty() {
        return Err("安装目录不能为空".to_string());
    }
    if !dir.is_absolute() {
        return Err("安装目录必须是绝对路径".to_string());
    }

    // Reject drive roots (e.g. C:\) and protected top-level OS directories
    let mut normal_components = Vec::<String>::new();
    for comp in dir.components() {
        match comp {
            Component::Prefix(_) | Component::RootDir => {}
            Component::Normal(seg) => {
                normal_components.push(seg.to_string_lossy().to_ascii_lowercase());
            }
            Component::ParentDir => {
                return Err("安装目录不能包含上级目录跳转 (..)".to_string());
            }
            Component::CurDir => {}
        }
    }

    if normal_components.is_empty() {
        return Err("禁止直接安装到磁盘根目录".to_string());
    }

    if normal_components.len() == 1 {
        let top = normal_components[0].as_str();
        if matches!(
            top,
            "windows"
                | "program files"
                | "program files (x86)"
                | "users"
                | "programdata"
                | "system32"
        ) {
            return Err(format!("禁止直接安装到系统目录: {}", dir.display()));
        }
    }

    if normal_components.first().map(String::as_str) == Some("windows") {
        return Err(format!("禁止安装到 Windows 系统目录内: {}", dir.display()));
    }

    Ok(PathBuf::from(raw.trim_end_matches(['\\', '/'])))
}

/// Validate a tar entry relative path against Zip/Tar-Slip and drive traversal.
pub fn validate_relative_entry_path(rel: &Path) -> Result<PathBuf, String> {
    let mut clean = PathBuf::new();
    for comp in rel.components() {
        match comp {
            Component::Normal(part) => {
                let s = part.to_string_lossy();
                if s.is_empty() || s.contains('\0') || s.contains(':') {
                    return Err(format!("非法条目路径: {}", rel.display()));
                }
                clean.push(part);
            }
            Component::CurDir => {}
            Component::ParentDir | Component::RootDir | Component::Prefix(_) => {
                return Err(format!("检测到越界路径条目: {}", rel.display()));
            }
        }
    }
    if clean.as_os_str().is_empty() {
        return Err("条目路径为空".to_string());
    }
    Ok(clean)
}

/// Generate a self-contained uninstall script for Windows Apps & Features.
pub fn build_uninstall_cmd_content(install_dir: &Path) -> String {
    let escaped_dir = install_dir.to_string_lossy().replace('\'', "''");
    format!(
        "@echo off\r\n\
setlocal\r\n\
set \"TARGET={dir}\"\r\n\
powershell -NoProfile -ExecutionPolicy Bypass -Command ^\r\n\
  \"$dir = '{ps_dir}'; ^\r\n\
   Get-Process -ErrorAction SilentlyContinue | Where-Object {{ $_.Path -and $_.Path.StartsWith($dir + '\\', [System.StringComparison]::OrdinalIgnoreCase) }} | Stop-Process -Force -ErrorAction SilentlyContinue; ^\r\n\
   Start-Sleep -Milliseconds 300; ^\r\n\
   foreach ($p in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('CommonDesktopDirectory'), [Environment]::GetFolderPath('Programs'), [Environment]::GetFolderPath('CommonPrograms'))) {{ ^\r\n\
     if ($p) {{ Remove-Item -LiteralPath (Join-Path $p 'AUTO-MAS.lnk') -Force -ErrorAction SilentlyContinue }} ^\r\n\
   }}; ^\r\n\
   Remove-Item -Path 'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\AUTO-MAS' -Recurse -Force -ErrorAction SilentlyContinue; ^\r\n\
   Remove-Item -Path 'HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\AUTO-MAS' -Recurse -Force -ErrorAction SilentlyContinue; ^\r\n\
   Remove-Item -Path 'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\{{D116A92A-E174-4699-B777-61C5FD837B19}}_is1' -Recurse -Force -ErrorAction SilentlyContinue; ^\r\n\
   Remove-Item -Path 'HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\{{D116A92A-E174-4699-B777-61C5FD837B19}}_is1' -Recurse -Force -ErrorAction SilentlyContinue; ^\r\n\
   Start-Process -WindowStyle Hidden cmd.exe -ArgumentList ('/c timeout /t 1 /nobreak >nul & rmdir /s /q \"' + $dir + '\"')\"\r\n\
endlocal\r\n",
        dir = install_dir.display(),
        ps_dir = escaped_dir,
    )
}

/// Execute installation (fresh install, in-place overwrite upgrade, or incremental update).
pub fn run_install<F>(
    exe_path: &Path,
    embedded: &EmbeddedPayload,
    req: &InstallRequest,
    cancel_flag: &AtomicBool,
    mut on_event: F,
) -> Result<InstallResult, String>
where
    F: FnMut(InstallEvent),
{
    let install_dir = validate_safe_install_dir(&req.install_dir)?;
    let install_mode = req.install_mode;
    let upgraded = windows_ops::detect_existing_install(&install_dir);
    let total_bytes = embedded.manifest.total_bytes;
    let weighted_total = embedded
        .manifest
        .weighted_total_bytes
        .max(total_bytes)
        .max(1);

    let mut emit_progress =
        |percent: f64, stage: &str, file: &str, written: u64, speed: u64| {
            on_event(InstallEvent::Progress {
                percent: percent.clamp(0.0, 100.0),
                stage_title: stage.to_string(),
                current_file: file.to_string(),
                bytes_written: written,
                total_bytes,
                speed_bytes_per_sec: speed,
                install_mode,
            });
        };

    emit_progress(1.0, "正在校验安装目录与环境…", "", 0, 0);
    if cancel_flag.load(Ordering::Relaxed) {
        return Err("cancelled".to_string());
    }

    fs::create_dir_all(&install_dir)
        .map_err(|e| format!("无法创建安装目录 {}: {e}", install_dir.display()))?;

    let pid = std::process::id();
    let stage_dir = install_dir.join(format!(".mas-install-stage-{pid}"));
    let backup_dir = install_dir.join(format!(".mas-install-backup-{pid}"));
    let _ = fs::remove_dir_all(&stage_dir);
    let _ = fs::remove_dir_all(&backup_dir);
    fs::create_dir_all(&stage_dir)
        .map_err(|e| format!("无法创建临时暂存目录: {e}"))?;

    emit_progress(
        4.0,
        if install_mode == InstallMode::Incremental {
            "正在准备增量更新…"
        } else if upgraded {
            "正在准备覆盖更新（保留用户数据）…"
        } else {
            "正在准备解压安装文件…"
        },
        "",
        0,
        0,
    );

    // Phase 1: Stream zstd + tar extraction into staging dir while computing payload SHA-256
    let mut staged_rel_paths = Vec::<PathBuf>::new();
    let extract_res = (|| -> Result<(), String> {
        let verified_reader = VerifiedPayloadReader::open(exe_path, embedded)
            .map_err(|e| format!("无法读取内置安装包数据: {e}"))?;
        let zstd_decoder = zstd::stream::read::Decoder::new(verified_reader)
            .map_err(|e| format!("初始化解压器失败: {e}"))?;
        let mut archive = tar::Archive::new(zstd_decoder);

        let started = Instant::now();
        let mut last_emit = Instant::now() - Duration::from_secs(1);
        let mut bytes_written = 0u64;
        let mut weighted_written = 0u64;
        let mut buf = vec![0u8; CHUNK_SIZE];

        for entry_res in archive
            .entries()
            .map_err(|e| format!("读取安装包条目失败: {e}"))?
        {
            if cancel_flag.load(Ordering::Relaxed) {
                return Err("cancelled".to_string());
            }
            let mut entry = entry_res.map_err(|e| format!("解析安装包条目失败: {e}"))?;
            let entry_type = entry.header().entry_type();
            if entry_type.is_symlink() || entry_type.is_hard_link() {
                return Err("安装包包含不受支持的链接条目".to_string());
            }
            if !entry_type.is_file() {
                continue;
            }

            let raw_path = entry
                .path()
                .map_err(|e| format!("读取条目路径失败: {e}"))?;
            let rel_path = validate_relative_entry_path(&raw_path)?;
            let rel_display = rel_path.to_string_lossy().replace('/', "\\");

            let dst_stage = stage_dir.join(&rel_path);
            if let Some(parent) = dst_stage.parent() {
                fs::create_dir_all(parent)
                    .map_err(|e| format!("创建目录失败 {}: {e}", parent.display()))?;
            }

            let mut out = File::create(&dst_stage)
                .map_err(|e| format!("创建文件失败 {}: {e}", dst_stage.display()))?;

            loop {
                if cancel_flag.load(Ordering::Relaxed) {
                    return Err("cancelled".to_string());
                }
                let n = entry
                    .read(&mut buf)
                    .map_err(|e| format!("解压文件 {rel_display} 失败: {e}"))?;
                if n == 0 {
                    break;
                }
                out.write_all(&buf[..n])
                    .map_err(|e| format!("写入文件 {rel_display} 失败: {e}"))?;
                bytes_written += n as u64;
                weighted_written += n as u64;

                if last_emit.elapsed() >= Duration::from_millis(60) {
                    last_emit = Instant::now();
                    let elapsed = started.elapsed().as_secs_f64().max(0.05);
                    let speed = (bytes_written as f64 / elapsed) as u64;
                    let ratio = (weighted_written as f64 / weighted_total as f64).min(1.0);
                    let percent = 5.0 + ratio * 83.0;
                    emit_progress(
                        percent,
                        if install_mode == InstallMode::Incremental {
                            "正在解压增量更新文件…"
                        } else {
                            "正在写入程序文件…"
                        },
                        &rel_display,
                        bytes_written,
                        speed,
                    );
                }
            }

            weighted_written += FILE_OVERHEAD_BYTES;
            staged_rel_paths.push(rel_path);
        }

        // Verify SHA-256 of the entire compressed payload stream
        let zstd_decoder = archive.into_inner();
        let verified_reader = zstd_decoder.finish().into_inner();
        verified_reader
            .finish_and_verify(&embedded.manifest.payload_sha256)
            .map_err(|e| format!("安装包完整性校验失败: {e}"))?;

        let elapsed = started.elapsed().as_secs_f64().max(0.05);
        let speed = (bytes_written as f64 / elapsed) as u64;
        emit_progress(88.0, "正在校验并应用更新文件…", "", bytes_written, speed);
        Ok(())
    })();

    if let Err(err) = extract_res {
        let _ = fs::remove_dir_all(&stage_dir);
        return Err(err);
    }

    if cancel_flag.load(Ordering::Relaxed) {
        let _ = fs::remove_dir_all(&stage_dir);
        return Err("cancelled".to_string());
    }

    // Phase 2: Close running target processes if requested or upgrading in place
    if req.force_close_running || upgraded {
        emit_progress(
            89.0,
            "正在关闭旧版本运行中的进程…",
            "AUTO-MAS.exe",
            total_bytes,
            0,
        );
        let _ = windows_ops::terminate_processes_under(&install_dir);
    }

    // Phase 3: Atomic staging swap with full backup & rollback on any write error
    let mut moved_new = Vec::<PathBuf>::new();
    let mut backed_up = Vec::<PathBuf>::new();
    let apply_res = (|| -> Result<(), String> {
        fs::create_dir_all(&backup_dir).map_err(|e| format!("创建回滚备份目录失败: {e}"))?;

        for (idx, rel) in staged_rel_paths.iter().enumerate() {
            let src = stage_dir.join(rel);
            let dst = install_dir.join(rel);
            if let Some(parent) = dst.parent() {
                fs::create_dir_all(parent)
                    .map_err(|e| format!("创建目标目录失败 {}: {e}", parent.display()))?;
            }
            if dst.exists() {
                let bak = backup_dir.join(rel);
                if let Some(bak_parent) = bak.parent() {
                    fs::create_dir_all(bak_parent)
                        .map_err(|e| format!("创建备份目录失败: {e}"))?;
                }
                move_with_retry(&dst, &bak)
                    .map_err(|e| format!("无法替换正在使用的文件 {}: {e}", rel.display()))?;
                backed_up.push(rel.clone());
            }
            move_with_retry(&src, &dst)
                .map_err(|e| format!("无法写入目标文件 {}: {e}", rel.display()))?;
            moved_new.push(rel.clone());

            if idx % 256 == 0 {
                let frac = (idx + 1) as f64 / staged_rel_paths.len().max(1) as f64;
                emit_progress(
                    90.0 + frac * 4.0,
                    "正在应用新版本程序文件…",
                    &rel.to_string_lossy().replace('/', "\\"),
                    total_bytes,
                    0,
                );
            }
        }

        // Apply incremental deletion manifest if present (backed up first for rollback safety)
        if install_mode == InstallMode::Incremental {
            for raw_del in &embedded.manifest.delete_files {
                let rel = validate_relative_entry_path(Path::new(raw_del))?;
                if is_under_preserved_user_dir(&rel) {
                    continue;
                }
                let target = install_dir.join(&rel);
                if target.is_file() {
                    let bak = backup_dir.join(&rel);
                    if let Some(bak_parent) = bak.parent() {
                        fs::create_dir_all(bak_parent)
                            .map_err(|e| format!("创建删除备份目录失败: {e}"))?;
                    }
                    move_with_retry(&target, &bak)
                        .map_err(|e| format!("移除过期文件 {} 失败: {e}", rel.display()))?;
                    backed_up.push(rel);
                }
            }
        }
        Ok(())
    })();

    if let Err(err) = apply_res {
        // Roll back every newly placed file and restore backed-up originals
        for rel in moved_new.iter().rev() {
            let _ = fs::remove_file(install_dir.join(rel));
        }
        for rel in backed_up.iter().rev() {
            let bak = backup_dir.join(rel);
            let dst = install_dir.join(rel);
            if bak.exists() {
                if let Some(parent) = dst.parent() {
                    let _ = fs::create_dir_all(parent);
                }
                let _ = fs::rename(&bak, &dst);
            }
        }
        let _ = fs::remove_dir_all(&stage_dir);
        let _ = fs::remove_dir_all(&backup_dir);
        return Err(err);
    }

    // Clean up legacy Inno Setup uninstaller files on overwrite upgrade
    for legacy in LEGACY_INNO_ARTIFACTS {
        let legacy_path = install_dir.join(legacy);
        if legacy_path.is_file() {
            let _ = fs::remove_file(legacy_path);
        }
    }

    let _ = fs::remove_dir_all(&stage_dir);
    let _ = fs::remove_dir_all(&backup_dir);

    // Phase 4: Uninstaller helper, shortcuts, and Windows Uninstall registry
    emit_progress(95.0, "正在创建快捷方式与卸载入口…", "AUTO-MAS.lnk", total_bytes, 0);
    let uninstaller_path = install_dir.join("uninstall-mas.cmd");
    fs::write(&uninstaller_path, build_uninstall_cmd_content(&install_dir))
        .map_err(|e| format!("写入卸载脚本失败: {e}"))?;

    let all_users = windows_ops::is_elevated();
    let shortcut_paths = windows_ops::install_shortcuts(
        &install_dir,
        req.create_desktop_icon,
        req.create_start_menu,
        all_users,
    )
    .map_err(|e| format!("创建快捷方式失败: {e}"))?;

    emit_progress(98.0, "正在登记系统安装信息…", "AUTO-MAS", total_bytes, 0);
    if req.register_uninstall {
        let estimated_kb = (total_bytes / 1024).min(u32::MAX as u64) as u32;
        windows_ops::register_uninstall(
            &install_dir,
            &embedded.manifest.version,
            estimated_kb,
            &uninstaller_path,
            all_users,
        )
        .map_err(|e| format!("写入系统卸载项失败: {e}"))?;
    }

    emit_progress(100.0, "安装完成", "AUTO-MAS.exe", total_bytes, 0);

    let result = InstallResult {
        install_dir: install_dir.to_string_lossy().to_string(),
        executable_path: install_dir.join("AUTO-MAS.exe").to_string_lossy().to_string(),
        uninstaller_path: uninstaller_path.to_string_lossy().to_string(),
        shortcut_paths: shortcut_paths
            .into_iter()
            .map(|p| p.to_string_lossy().to_string())
            .collect(),
        upgraded,
        install_mode,
    };
    on_event(InstallEvent::Completed {
        install_dir: result.install_dir.clone(),
        result: result.clone(),
    });
    Ok(result)
}

/// Uninstall AUTO-MAS from `install_dir`, cleaning up shortcuts and registry entries.
pub fn run_uninstall(install_dir: &Path, remove_user_data: bool) -> Result<(), String> {
    let dir = validate_safe_install_dir(install_dir)?;
    let _ = windows_ops::terminate_processes_under(&dir);
    windows_ops::remove_shortcuts();
    windows_ops::unregister_uninstall();

    if !dir.exists() {
        return Ok(());
    }

    if remove_user_data {
        fs::remove_dir_all(&dir)
            .map_err(|e| format!("清理安装目录 {} 失败: {e}", dir.display()))?;
    } else {
        for entry_res in fs::read_dir(&dir).map_err(|e| e.to_string())? {
            let entry = entry_res.map_err(|e| e.to_string())?;
            let name = entry.file_name();
            let name_str = name.to_string_lossy();
            if PRESERVED_USER_DIRS
                .iter()
                .any(|keep| keep.eq_ignore_ascii_case(&name_str))
            {
                continue;
            }
            let path = entry.path();
            if path.is_dir() {
                fs::remove_dir_all(&path)
                    .map_err(|e| format!("删除目录 {} 失败: {e}", path.display()))?;
            } else {
                fs::remove_file(&path)
                    .map_err(|e| format!("删除文件 {} 失败: {e}", path.display()))?;
            }
        }
    }
    Ok(())
}

fn is_under_preserved_user_dir(rel: &Path) -> bool {
    if let Some(Component::Normal(first)) = rel.components().next() {
        let s = first.to_string_lossy();
        return PRESERVED_USER_DIRS
            .iter()
            .any(|keep| keep.eq_ignore_ascii_case(&s));
    }
    false
}

fn move_with_retry(src: &Path, dst: &Path) -> io::Result<()> {
    for attempt in 0..8 {
        match fs::rename(src, dst) {
            Ok(()) => return Ok(()),
            Err(err) if attempt < 7 => {
                if dst.exists() {
                    let _ = fs::remove_file(dst);
                }
                std::thread::sleep(Duration::from_millis(80 * (attempt as u64 + 1)));
                if attempt == 6 {
                    // Fallback copy + remove on final retry before returning error
                    if fs::copy(src, dst).is_ok() {
                        let _ = fs::remove_file(src);
                        return Ok(());
                    }
                    return Err(err);
                }
            }
            Err(err) => return Err(err),
        }
    }
    unreachable!()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::pe_payload::{pack_installer_executable, read_embedded_payload};
    use std::time::{SystemTime, UNIX_EPOCH};

    fn make_temp_dir(label: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = std::env::temp_dir().join(format!("mas-engine-test-{label}-{nanos}"));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn minimal_pe64_stub() -> Vec<u8> {
        let mut buf = vec![0u8; 512];
        buf[0..2].copy_from_slice(b"MZ");
        buf[0x3c..0x40].copy_from_slice(&0x80u32.to_le_bytes());
        buf[0x80..0x84].copy_from_slice(b"PE\0\0");
        buf[0x98..0x9a].copy_from_slice(&0x20bu16.to_le_bytes());
        buf
    }

    #[test]
    fn rejects_dangerous_install_paths_and_traversal_entries() {
        assert!(validate_safe_install_dir(Path::new("")).is_err());
        assert!(validate_safe_install_dir(Path::new("relative/dir")).is_err());
        assert!(validate_safe_install_dir(Path::new(r"C:\")).is_err());
        assert!(validate_safe_install_dir(Path::new(r"C:\Windows")).is_err());
        assert!(validate_safe_install_dir(Path::new(r"C:\Windows\System32")).is_err());
        assert!(validate_safe_install_dir(Path::new(r"C:\Program Files")).is_err());
        assert!(validate_safe_install_dir(Path::new(r"C:\Program Files\AUTO-MAS")).is_ok());

        assert!(validate_relative_entry_path(Path::new("../escape.exe")).is_err());
        assert!(validate_relative_entry_path(Path::new("a/../../b")).is_err());
        assert!(validate_relative_entry_path(Path::new("resources/app.asar")).is_ok());
    }

    #[test]
    fn full_install_overwrite_upgrade_incremental_and_uninstall() {
        let root = make_temp_dir("full-flow");
        let stub = root.join("stub.exe");
        fs::write(&stub, minimal_pe64_stub()).unwrap();

        // Build v1 full installer
        let src_v1 = root.join("src-v1");
        fs::create_dir_all(src_v1.join("resources")).unwrap();
        fs::write(src_v1.join("AUTO-MAS.exe"), b"v1-exe").unwrap();
        fs::write(src_v1.join("resources/app.asar"), b"v1-asar").unwrap();
        fs::write(src_v1.join("obsolete.dll"), b"old-dll").unwrap();
        let setup_v1 = root.join("setup-v1.exe");
        pack_installer_executable(&stub, &src_v1, &setup_v1, "v5.9.0", InstallMode::Full, vec![], 1)
            .unwrap();

        let target = root.join("installed-mas");
        let embedded_v1 = read_embedded_payload(&setup_v1).unwrap();
        let cancel = AtomicBool::new(false);
        let mut percents = Vec::new();
        let res1 = run_install(
            &setup_v1,
            &embedded_v1,
            &InstallRequest {
                install_dir: target.clone(),
                create_desktop_icon: false,
                create_start_menu: false,
                force_close_running: false,
                register_uninstall: false,
                install_mode: InstallMode::Full,
            },
            &cancel,
            |ev| {
                if let InstallEvent::Progress { percent, .. } = ev {
                    percents.push(percent);
                }
            },
        )
        .unwrap();
        assert!(!res1.upgraded);
        assert_eq!(fs::read(target.join("AUTO-MAS.exe")).unwrap(), b"v1-exe");
        assert!(target.join("uninstall-mas.cmd").is_file());
        // Verify progress is monotonic
        for w in percents.windows(2) {
            assert!(w[1] >= w[0], "progress regressed: {} -> {}", w[0], w[1]);
        }
        assert_eq!(*percents.last().unwrap(), 100.0);

        // Create user data + legacy Inno files to verify overwrite upgrade preserves user data & cleans Inno files
        fs::create_dir_all(target.join("config")).unwrap();
        fs::write(target.join("config/settings.yaml"), b"user_keep: true").unwrap();
        fs::write(target.join("unins000.exe"), b"legacy-inno").unwrap();
        fs::write(target.join("unins000.dat"), b"legacy-inno-dat").unwrap();

        // Build v2 incremental installer deleting obsolete.dll and updating AUTO-MAS.exe
        let src_v2 = root.join("src-v2");
        fs::create_dir_all(&src_v2).unwrap();
        fs::write(src_v2.join("AUTO-MAS.exe"), b"v2-exe").unwrap();
        let setup_v2 = root.join("setup-v2.exe");
        pack_installer_executable(
            &stub,
            &src_v2,
            &setup_v2,
            "v5.10.0",
            InstallMode::Incremental,
            vec!["obsolete.dll".to_string(), "config/settings.yaml".to_string()],
            1,
        )
        .unwrap();
        let embedded_v2 = read_embedded_payload(&setup_v2).unwrap();
        let res2 = run_install(
            &setup_v2,
            &embedded_v2,
            &InstallRequest {
                install_dir: target.clone(),
                create_desktop_icon: false,
                create_start_menu: false,
                force_close_running: false,
                register_uninstall: false,
                install_mode: InstallMode::Incremental,
            },
            &cancel,
            |_| {},
        )
        .unwrap();
        assert!(res2.upgraded);
        assert_eq!(res2.install_mode, InstallMode::Incremental);
        assert_eq!(fs::read(target.join("AUTO-MAS.exe")).unwrap(), b"v2-exe");
        assert_eq!(fs::read(target.join("resources/app.asar")).unwrap(), b"v1-asar");
        assert!(!target.join("obsolete.dll").exists());
        assert!(!target.join("unins000.exe").exists());
        assert!(!target.join("unins000.dat").exists());
        // User data MUST survive even if listed in delete_files!
        assert_eq!(
            fs::read(target.join("config/settings.yaml")).unwrap(),
            b"user_keep: true"
        );

        // Partial uninstall keeping user data
        run_uninstall(&target, false).unwrap();
        assert!(!target.join("AUTO-MAS.exe").exists());
        assert!(target.join("config/settings.yaml").is_file());

        // Full uninstall removing everything
        run_uninstall(&target, true).unwrap();
        assert!(!target.exists());

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn cancel_aborts_cleanly_without_corrupting_existing_install() {
        let root = make_temp_dir("cancel");
        let stub = root.join("stub.exe");
        fs::write(&stub, minimal_pe64_stub()).unwrap();

        let src = root.join("src");
        fs::create_dir_all(&src).unwrap();
        fs::write(src.join("AUTO-MAS.exe"), b"new-exe").unwrap();
        let setup = root.join("setup.exe");
        pack_installer_executable(&stub, &src, &setup, "v5.10.0", InstallMode::Full, vec![], 1)
            .unwrap();

        let target = root.join("target");
        fs::create_dir_all(&target).unwrap();
        fs::write(target.join("AUTO-MAS.exe"), b"original-exe").unwrap();

        let embedded = read_embedded_payload(&setup).unwrap();
        let cancel = AtomicBool::new(true);
        let err = run_install(
            &setup,
            &embedded,
            &InstallRequest {
                install_dir: target.clone(),
                create_desktop_icon: false,
                create_start_menu: false,
                force_close_running: false,
                register_uninstall: false,
                install_mode: InstallMode::Full,
            },
            &cancel,
            |_| {},
        )
        .unwrap_err();
        assert_eq!(err, "cancelled");
        assert_eq!(fs::read(target.join("AUTO-MAS.exe")).unwrap(), b"original-exe");

        let _ = fs::remove_dir_all(&root);
    }
}
