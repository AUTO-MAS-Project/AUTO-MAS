use std::cmp::Ordering as CompareOrdering;
use std::fs::{self, File, OpenOptions};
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
const LEGACY_INNO_ARTIFACTS: &[&str] = &["unins000.exe", "unins000.dat", "uninstall-mas.cmd"];
pub const INSTALLING_MARKER: &str = ".auto-mas-installing";
const INSTALL_DIR_LOCK: &str = ".auto-mas-install.lock";

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct InstallRequest {
    #[serde(default)]
    pub operation_id: Option<String>,
    pub install_dir: PathBuf,
    pub create_desktop_icon: bool,
    pub create_start_menu: bool,
    pub wait_for_exit: bool,
    pub register_uninstall: bool,
    pub install_mode: InstallMode,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct InstallResult {
    pub install_dir: String,
    pub executable_path: String,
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

/// Execute installation (fresh install, in-place overwrite upgrade, or incremental update).
pub fn run_install<F>(
    exe_path: &Path,
    embedded: &EmbeddedPayload,
    req: &InstallRequest,
    cancel_flag: &AtomicBool,
    on_event: F,
) -> Result<InstallResult, String>
where
    F: FnMut(InstallEvent),
{
    run_install_with_registration(
        exe_path,
        embedded,
        req,
        cancel_flag,
        on_event,
        |dir, version, kb, machine| {
            if req.register_uninstall {
                windows_ops::register_uninstall(dir, version, kb, machine)?;
            }
            Ok(())
        },
    )
}

fn run_install_with_registration<F, R>(
    exe_path: &Path,
    embedded: &EmbeddedPayload,
    req: &InstallRequest,
    cancel_flag: &AtomicBool,
    mut on_event: F,
    register: R,
) -> Result<InstallResult, String>
where
    F: FnMut(InstallEvent),
    R: FnOnce(&Path, &str, u32, bool) -> Result<(), String>,
{
    let install_dir = validate_safe_install_dir(&req.install_dir)?;
    let all_users = windows_ops::is_elevated();
    if req.register_uninstall && !all_users && windows_ops::has_machine_install_at(&install_dir) {
        return Err("覆盖全局安装需要管理员授权，现有安装未修改".into());
    }
    let install_mode = req.install_mode;
    let upgraded = windows_ops::detect_existing_install(&install_dir);
    let total_bytes = embedded.manifest.total_bytes;
    let weighted_total = embedded
        .manifest
        .weighted_total_bytes
        .max(total_bytes)
        .max(1);

    let mut emit_progress = |percent: f64, stage: &str, file: &str, written: u64, speed: u64| {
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

    let _install_lock = lock_install_directory(&install_dir)?;

    // The marker is written after staging and before replacing any target file. A
    // process termination leaves it behind, while a complete commit removes it and
    // a failed retry restores the marker that was already present.
    let marker_path = install_dir.join(INSTALLING_MARKER);
    let previous_marker = if marker_path.try_exists().map_err(|e| e.to_string())? {
        let previous_target = fs::read_to_string(&marker_path)
            .map_err(|e| format!("无法读取未完成安装标记 {}: {e}", marker_path.display()))?;
        if previous_target.trim().is_empty() {
            return Err(format!(
                "未完成安装标记 {} 缺少目标版本，请重新运行完整安装包",
                marker_path.display()
            ));
        }
        ensure_not_older_than_pending(&embedded.manifest.version, previous_target.trim())?;
        Some(previous_target.into_bytes())
    } else {
        None
    };

    let target = &embedded.manifest.version;
    let verify_version = || {
        verify_installed_target(
            &install_dir,
            exe_path,
            req.operation_id.as_deref(),
            target,
            previous_marker
                .as_deref()
                .and_then(|b| std::str::from_utf8(b).ok())
                .map(str::trim)
                == Some(target.as_str()),
            upgraded,
        )
    };
    verify_version()?;

    let pid = std::process::id();
    let stage_dir = install_dir.join(format!(".mas-install-stage-{pid}"));
    let backup_dir = install_dir.join(format!(".mas-install-backup-{pid}"));
    let _ = fs::remove_dir_all(&stage_dir);
    // A prior rollback can have left recoverable originals here (including PID reuse).
    if backup_dir.exists() {
        return Err(format!(
            "发现未清理的回滚备份，请先检查 {}",
            backup_dir.display()
        ));
    }
    fs::create_dir_all(&stage_dir).map_err(|e| format!("无法创建临时暂存目录: {e}"))?;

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

            let raw_path = entry.path().map_err(|e| format!("读取条目路径失败: {e}"))?;
            let rel_path = validate_relative_entry_path(&raw_path)?;
            if protected_path(&rel_path) {
                return Err(format!("安装包试图覆盖保留文件: {}", rel_path.display()));
            }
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

        if install_mode == InstallMode::Full && !stage_dir.join("AUTO-MAS.exe").is_file() {
            return Err("安装包缺少 AUTO-MAS.exe".into());
        }
        let manifest_hash = crate::handoff::check_release(
            &stage_dir,
            target,
            req.operation_id.as_deref(),
            &install_dir,
        )?;
        // 版本与发行清单在同一次文件事务中提交，允许下一次启动发现清单丢失。
        let version_info = format!(
            "{target}\n{}\n",
            manifest_hash.as_deref().unwrap_or("legacy")
        );
        fs::write(stage_dir.join(VERSION_FILE), version_info).map_err(|e| e.to_string())?;
        staged_rel_paths.push(PathBuf::from(VERSION_FILE));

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

    if let Err(err) = atomic_write_install_marker(&install_dir, target.as_bytes()) {
        let _ = fs::remove_dir_all(&stage_dir);
        return Err(format!("无法写入安装标记 {}: {err}", marker_path.display()));
    }

    // Phase 3: Atomic staging swap with full backup & rollback on any write error
    let mut moved_new = Vec::<PathBuf>::new();
    let mut backed_up = Vec::<PathBuf>::new();
    let mut shortcuts = windows_ops::ShortcutChanges::default();
    let apply_res = (|| -> Result<(), String> {
        // 先发布覆盖标记，阻止新进程接管，再等已越过启动检查的旧进程退出。
        if req.wait_for_exit || upgraded || previous_marker.is_some() || req.operation_id.is_some()
        {
            emit_progress(89.0, "正在等待旧版本退出…", "AUTO-MAS.exe", total_bytes, 0);
            windows_ops::wait_for_exit(&install_dir, req.wait_for_exit)?;
        }
        // 等待期间旧安装可能已改变。首轮校验只用于提前拒绝，不作为覆盖授权。
        verify_version()?;
        fs::create_dir_all(&backup_dir).map_err(|e| format!("创建回滚备份目录失败: {e}"))?;

        for (idx, rel) in staged_rel_paths.iter().enumerate() {
            if cancel_flag.load(Ordering::Relaxed) {
                return Err("cancelled".into());
            }
            let src = stage_dir.join(rel);
            let dst = install_dir.join(rel);
            if let Some(parent) = dst.parent() {
                fs::create_dir_all(parent)
                    .map_err(|e| format!("创建目标目录失败 {}: {e}", parent.display()))?;
            }
            if dst.exists() {
                let bak = backup_dir.join(rel);
                if let Some(bak_parent) = bak.parent() {
                    fs::create_dir_all(bak_parent).map_err(|e| format!("创建备份目录失败: {e}"))?;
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
                if cancel_flag.load(Ordering::Relaxed) {
                    return Err("cancelled".into());
                }
                let rel = validate_relative_entry_path(Path::new(raw_del))?;
                if protected_path(&rel) {
                    continue;
                }
                let target = install_dir.join(&rel);
                if target.is_file() {
                    let bak = backup_dir.join(&rel);
                    if bak.exists() || moved_new.iter().any(|placed| placed == &rel) {
                        return Err(format!("增量清单同时替换和删除 {}", rel.display()));
                    }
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
        // Treat legacy files as reversible deletions until registration commits.
        for legacy in LEGACY_INNO_ARTIFACTS {
            let rel = PathBuf::from(legacy);
            let dst = install_dir.join(&rel);
            if dst.is_file() {
                let bak = backup_dir.join(&rel);
                if !bak.exists() {
                    move_with_retry(&dst, &bak).map_err(|e| format!("暂存旧卸载器失败: {e}"))?;
                    backed_up.push(rel);
                }
            }
        }
        emit_progress(95.0, "正在创建快捷方式…", "AUTO-MAS.lnk", total_bytes, 0);
        shortcuts.install(
            &install_dir,
            req.create_desktop_icon,
            req.create_start_menu,
            all_users,
        )?;
        emit_progress(98.0, "正在登记系统安装信息…", "AUTO-MAS", total_bytes, 0);
        if cancel_flag.load(Ordering::Relaxed) {
            return Err("cancelled".into());
        }
        let estimated_kb = (total_bytes / 1024).min(u32::MAX as u64) as u32;
        register(
            &install_dir,
            &embedded.manifest.version,
            estimated_kb,
            all_users,
        )?;
        Ok(())
    })();

    let _ = fs::remove_dir_all(&stage_dir);
    if let Err(err) = apply_res {
        let mut errors = shortcuts.rollback();
        for rel in moved_new.iter().rev() {
            if let Err(e) = fs::remove_file(install_dir.join(rel)) {
                if e.kind() != io::ErrorKind::NotFound {
                    errors.push(format!("移除新文件 {}：{e}", rel.display()));
                }
            }
        }
        for rel in backed_up.iter().rev() {
            let bak = backup_dir.join(rel);
            let dst = install_dir.join(rel);
            if dst.exists() {
                errors.push(format!("无法恢复 {}：目标仍存在", rel.display()));
            } else if let Err(e) = move_with_retry(&bak, &dst) {
                errors.push(format!("恢复 {}：{e}", rel.display()));
            }
        }
        if errors.is_empty() {
            let _ = fs::remove_dir_all(&backup_dir);
            return match restore_install_marker(&install_dir, previous_marker.as_deref()) {
                Ok(()) => Err(err),
                Err(cleanup_err) => Err(format!("{err}；安装标记清理失败：{cleanup_err}")),
            };
        }
        return Err(format!(
            "{err}；回滚未完成，旧文件保留于 {}：{}",
            backup_dir.display(),
            errors.join("；")
        ));
    }
    let _ = fs::remove_dir_all(&backup_dir);
    remove_install_marker(&install_dir)?;

    emit_progress(100.0, "安装完成", "AUTO-MAS.exe", total_bytes, 0);

    let result = InstallResult {
        install_dir: install_dir.to_string_lossy().to_string(),
        executable_path: install_dir
            .join("AUTO-MAS.exe")
            .to_string_lossy()
            .to_string(),
        shortcut_paths: shortcuts
            .paths()
            .into_iter()
            .map(|p| p.to_string_lossy().to_string())
            .collect(),
        upgraded,
        install_mode,
    };
    // 成功安装后，上次同编号版本校验失败的提示已失效。
    let id = req
        .operation_id
        .as_deref()
        .filter(|id| crate::handoff::valid_id(id))
        .unwrap_or("manual");
    let _ = fs::remove_file(install_dir.join(format!(".auto-mas-install-{id}.json")));
    on_event(InstallEvent::Completed {
        install_dir: result.install_dir.clone(),
        result: result.clone(),
    });
    Ok(result)
}

fn lock_install_directory(dir: &Path) -> Result<File, String> {
    // 同一目录跨会话互斥。锁随句柄释放，崩溃后无需删除锁文件。
    lock_install_directory_for_cleanup(dir, false)
}

fn lock_install_directory_for_cleanup(dir: &Path, retire: bool) -> Result<File, String> {
    let mut options = OpenOptions::new();
    options.read(true).write(true).create(true).truncate(false);
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        use windows::Win32::Foundation::{GENERIC_READ, GENERIC_WRITE};
        use windows::Win32::Storage::FileSystem::{DELETE, FILE_FLAG_OPEN_REPARSE_POINT};
        options.custom_flags(FILE_FLAG_OPEN_REPARSE_POINT.0);
        if retire {
            // Only full removal needs DELETE on this same handle at finalization.
            options.access_mode(GENERIC_READ.0 | GENERIC_WRITE.0 | DELETE.0);
        }
    }
    #[cfg(not(windows))]
    let _ = retire;
    let lock = options
        .open(dir.join(INSTALL_DIR_LOCK))
        .map_err(|err| format!("无法打开安装锁: {err}"))?;
    let metadata = lock
        .metadata()
        .map_err(|err| format!("无法核对安装目录锁: {err}"))?;
    if !metadata.is_file() {
        return Err("安装目录锁不是普通文件".into());
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        if !plain_lock_attributes(metadata.file_attributes()) {
            return Err("拒绝使用目录或重解析点作为安装目录锁".into());
        }
    }
    lock.try_lock()
        .map_err(|err| format!("安装目录正在使用中: {err}"))?;
    Ok(lock)
}

#[cfg(windows)]
fn plain_lock_attributes(attributes: u32) -> bool {
    use windows::Win32::Storage::FileSystem::FILE_ATTRIBUTE_DIRECTORY;
    !has_reparse_attribute(attributes) && attributes & FILE_ATTRIBUTE_DIRECTORY.0 == 0
}

fn remove_install_marker(install_dir: &Path) -> Result<(), String> {
    let marker = install_dir.join(INSTALLING_MARKER);
    for attempt in 0..10 {
        match fs::remove_file(&marker) {
            Ok(()) => return Ok(()),
            Err(err) if err.kind() == io::ErrorKind::NotFound => return Ok(()),
            Err(_err) if attempt < 9 => {
                std::thread::sleep(Duration::from_millis(30));
            }
            Err(err) => return Err(format!("{}: {err}", marker.display())),
        }
    }
    unreachable!()
}

fn restore_install_marker(
    install_dir: &Path,
    previous_marker: Option<&[u8]>,
) -> Result<(), String> {
    match previous_marker {
        Some(contents) => atomic_write_install_marker(install_dir, contents),
        None => remove_install_marker(install_dir),
    }
}

fn atomic_write_install_marker(install_dir: &Path, contents: &[u8]) -> Result<(), String> {
    let marker = install_dir.join(INSTALLING_MARKER);
    let temporary = install_dir.join(format!("{INSTALLING_MARKER}.tmp"));
    match fs::remove_file(&temporary) {
        Ok(()) => {}
        Err(err) if err.kind() == io::ErrorKind::NotFound => {}
        Err(err) => return Err(format!("{}: {err}", temporary.display())),
    }

    let write_result = (|| -> io::Result<()> {
        let mut file = OpenOptions::new()
            .create_new(true)
            .write(true)
            .open(&temporary)?;
        file.write_all(contents)?;
        file.sync_all()?;
        drop(file);
        replace_file_atomically(&temporary, &marker)
    })();
    if let Err(err) = write_result {
        let _ = fs::remove_file(&temporary);
        return Err(format!("{}: {err}", marker.display()));
    }
    Ok(())
}

#[cfg(not(windows))]
fn replace_file_atomically(temporary: &Path, marker: &Path) -> io::Result<()> {
    fs::rename(temporary, marker)
}

#[cfg(windows)]
fn replace_file_atomically(temporary: &Path, marker: &Path) -> io::Result<()> {
    use std::os::windows::ffi::OsStrExt;
    use windows::core::PCWSTR;
    use windows::Win32::Storage::FileSystem::{
        MoveFileExW, MOVEFILE_REPLACE_EXISTING, MOVEFILE_WRITE_THROUGH,
    };

    let source = temporary
        .as_os_str()
        .encode_wide()
        .chain(std::iter::once(0))
        .collect::<Vec<_>>();
    let destination = marker
        .as_os_str()
        .encode_wide()
        .chain(std::iter::once(0))
        .collect::<Vec<_>>();
    unsafe {
        MoveFileExW(
            PCWSTR(source.as_ptr()),
            PCWSTR(destination.as_ptr()),
            MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH,
        )
        .map_err(|err| io::Error::other(err.to_string()))
    }
}

const VERSION_FILE: &str = ".auto-mas-version";

// 旧 Inno 可能没有 DisplayVersion。只读取同址 Electron 归档内的根 package.json，
// 保留 beta 序号，不执行旧程序，也不把后端源码版本当作已安装的桌面版本。
fn legacy_desktop_version(root: &Path) -> Option<String> {
    use std::io::{Seek, SeekFrom};
    let mut file = File::open(root.join("resources/app.asar")).ok()?;
    // Chromium Pickle: 第一个块保存第二个块的大小，第二个块保存 JSON 索引。
    let mut prefix = [0u8; 16];
    file.read_exact(&mut prefix).ok()?;
    let word = |i| u32::from_le_bytes(prefix[i..i + 4].try_into().unwrap()) as usize;
    let header_size = word(4);
    let json_len = word(12);
    if word(0) != 4
        || header_size > 16 * 1024 * 1024
        || word(8) + 4 != header_size
        || json_len.next_multiple_of(4) + 8 != header_size
    {
        return None;
    }
    let mut json = vec![0; json_len];
    file.read_exact(&mut json).ok()?;
    let header: serde_json::Value = serde_json::from_slice(&json).ok()?;
    let entry = &header["files"]["package.json"];
    let offset = entry["offset"].as_str()?.parse::<u64>().ok()?;
    let size = entry["size"].as_u64()?;
    if size > 1024 * 1024 || entry.get("link").is_some() || entry["unpacked"] == true {
        return None;
    }
    file.seek(SeekFrom::Start(
        (8 + header_size as u64).checked_add(offset)?,
    ))
    .ok()?;
    let mut bytes = vec![0; size as usize];
    file.read_exact(&mut bytes).ok()?;
    let package: serde_json::Value = serde_json::from_slice(&bytes).ok()?;
    if package["productName"] != "AUTO-MAS" {
        return None;
    }
    Some(package["version"].as_str()?.to_owned())
}

fn installed_version(root: &Path, legacy: bool) -> Result<Option<String>, String> {
    match fs::read_to_string(root.join(VERSION_FILE)) {
        Ok(version) => Ok(Some(version.lines().next().unwrap_or_default().to_owned())),
        Err(err) if err.kind() == io::ErrorKind::NotFound => {
            Ok(windows_ops::registered_version(root).or_else(|| {
                if legacy {
                    legacy_desktop_version(root)
                } else {
                    None
                }
            }))
        }
        Err(err) => Err(format!("无法读取已装版本: {err}")),
    }
}

fn verify_installed_target(
    root: &Path,
    setup: &Path,
    operation: Option<&str>,
    target: &str,
    repairing: bool,
    installed: bool,
) -> Result<(), String> {
    let current = installed_version(root, installed && !repairing);
    let result = (|| {
        let version = current.as_ref().map_err(Clone::clone)?.as_deref();
        check_target(version, target, repairing, installed)?;
        crate::handoff::check_operation(root, setup, operation, target, version)
    })();
    if let Err(reason) = &result {
        // 安装器不是 active.json 的写者，静默模式同样保留失败结果。
        let id = operation
            .filter(|id| crate::handoff::valid_id(id))
            .unwrap_or("manual");
        let result_path = root.join(format!(".auto-mas-install-{id}.json"));
        let record = serde_json::json!({
            "operationId": operation, "stage": "version_check", "success": false,
            "targetVersion": target, "installedVersion": current.ok().flatten(), "reason": reason
        });
        fs::write(result_path, record.to_string())
            .map_err(|e| format!("{reason}；无法保存版本核验结果：{e}"))?;
    }
    result
}

fn check_target(
    current: Option<&str>,
    target: &str,
    repairing: bool,
    installed: bool,
) -> Result<(), String> {
    let next = parse_release_version(target)?;
    if let Some(version) = current {
        let relation = compare_release_versions(&next, &parse_release_version(version)?);
        if relation == CompareOrdering::Less || (!repairing && relation == CompareOrdering::Equal) {
            return Err(format!(
                "安装包 {target} 必须高于已装版本 {version}，未修改现有安装"
            ));
        }
    } else if installed && !repairing {
        return Err(
            "无法确认已装版本。请检查原安装目录和 resources/app.asar，或选择空目录全新安装".into(),
        );
    }
    Ok(())
}

fn ensure_not_older_than_pending(current: &str, pending: &str) -> Result<(), String> {
    let current_key = parse_release_version(current)?;
    let pending_key = parse_release_version(pending)
        .map_err(|_| format!("未完成安装标记中的目标版本无效：{}", pending.trim()))?;
    if compare_release_versions(&current_key, &pending_key) == CompareOrdering::Less {
        return Err(format!(
            "安装包版本 {} 低于未完成安装目标 {}，拒绝覆盖",
            current.trim(),
            pending.trim()
        ));
    }
    Ok(())
}

#[derive(Debug, PartialEq, Eq)]
enum VersionIdentifier {
    Number(u64),
    Text(String),
}

#[derive(Debug, PartialEq, Eq)]
struct ReleaseVersion {
    release: Vec<u64>,
    pre: Option<Vec<VersionIdentifier>>,
}

fn parse_release_version(raw: &str) -> Result<ReleaseVersion, String> {
    let trimmed = raw.trim();
    let text = trimmed
        .strip_prefix('v')
        .or_else(|| trimmed.strip_prefix('V'))
        .unwrap_or(trimmed);
    let (release_text, pre_text) = match text.split_once('-') {
        Some((release, pre)) => (release, Some(pre)),
        None => (text, None),
    };
    let release = release_text
        .split('.')
        .map(|part| {
            part.parse::<u64>()
                .map_err(|_| format!("版本号无效：{trimmed}"))
        })
        .collect::<Result<Vec<_>, _>>()?;
    if release.len() != 3
        || pre_text.is_some_and(|s| {
            s.split(['-', '.'])
                .any(|p| p.is_empty() || !p.bytes().all(|c| c.is_ascii_alphanumeric()))
        })
    {
        return Err(format!("版本号无效：{trimmed}"));
    }
    let pre = pre_text.map(|text| {
        text.split(['-', '.'])
            .filter(|part| !part.is_empty())
            .map(|part| {
                if part.chars().all(|c| c.is_ascii_digit()) {
                    VersionIdentifier::Number(part.parse().unwrap_or(u64::MAX))
                } else {
                    VersionIdentifier::Text(part.to_ascii_lowercase())
                }
            })
            .collect()
    });
    Ok(ReleaseVersion { release, pre })
}

fn compare_release_versions(a: &ReleaseVersion, b: &ReleaseVersion) -> CompareOrdering {
    let release_len = a.release.len().max(b.release.len());
    for idx in 0..release_len {
        let left = a.release.get(idx).copied().unwrap_or(0);
        let right = b.release.get(idx).copied().unwrap_or(0);
        match left.cmp(&right) {
            CompareOrdering::Equal => {}
            ordering => return ordering,
        }
    }

    match (&a.pre, &b.pre) {
        (None, None) => CompareOrdering::Equal,
        (None, Some(_)) => CompareOrdering::Greater,
        (Some(_), None) => CompareOrdering::Less,
        (Some(left), Some(right)) => {
            for idx in 0..left.len().max(right.len()) {
                let Some(left_id) = left.get(idx) else {
                    return CompareOrdering::Less;
                };
                let Some(right_id) = right.get(idx) else {
                    return CompareOrdering::Greater;
                };
                let ordering = match (left_id, right_id) {
                    (VersionIdentifier::Number(a), VersionIdentifier::Number(b)) => a.cmp(b),
                    (VersionIdentifier::Number(_), VersionIdentifier::Text(_)) => {
                        CompareOrdering::Less
                    }
                    (VersionIdentifier::Text(_), VersionIdentifier::Number(_)) => {
                        CompareOrdering::Greater
                    }
                    (VersionIdentifier::Text(a), VersionIdentifier::Text(b)) => a.cmp(b),
                };
                if ordering != CompareOrdering::Equal {
                    return ordering;
                }
            }
            CompareOrdering::Equal
        }
    }
}

/// Verify the uninstall root before any writable path or elevation probe.
pub fn validate_safe_uninstall_dir(dir: &Path) -> Result<PathBuf, String> {
    let dir = validate_safe_install_dir(dir)?;
    // Normalize ordinary dot components without resolving any links.
    let dir = std::path::absolute(&dir)
        .map_err(|err| format!("无法确认卸载目录 {}: {err}", dir.display()))?;
    let dir = validate_safe_install_dir(&dir)?;
    #[cfg(windows)]
    if dir
        .to_string_lossy()
        .split(['\\', '/'])
        .any(|segment| matches!(segment, "." | ".."))
    {
        return Err("无法确认卸载目录，请使用不含相对分段的路径".into());
    }
    require_plain_uninstall_root(&dir, true)?;
    Ok(dir)
}

#[cfg(windows)]
fn has_reparse_attribute(attributes: u32) -> bool {
    use windows::Win32::Storage::FileSystem::FILE_ATTRIBUTE_REPARSE_POINT;
    attributes & FILE_ATTRIBUTE_REPARSE_POINT.0 != 0
}

fn require_plain_uninstall_root(dir: &Path, allow_missing: bool) -> Result<(), String> {
    // Do not follow the leaf: a Windows junction still reports directory
    // attributes, so is_symlink or is_dir alone would not be enough.
    let metadata = match fs::symlink_metadata(dir) {
        Ok(metadata) => metadata,
        Err(err) if allow_missing && err.kind() == io::ErrorKind::NotFound => return Ok(()),
        Err(err) => return Err(format!("无法确认卸载目录 {}: {err}", dir.display())),
    };
    let is_reparse = metadata.file_type().is_symlink();
    #[cfg(windows)]
    let is_reparse = {
        use std::os::windows::fs::MetadataExt;
        is_reparse || has_reparse_attribute(metadata.file_attributes())
    };
    if is_reparse {
        return Err(format!("拒绝卸载链接或重解析点目录：{}", dir.display()));
    }
    if !metadata.is_dir() {
        return Err(format!("卸载路径不是目录：{}", dir.display()));
    }
    Ok(())
}

/// Uninstall AUTO-MAS from `install_dir`, cleaning up shortcuts and registry entries.
pub fn run_uninstall(install_dir: &Path, remove_user_data: bool) -> Result<(), String> {
    run_uninstall_with_preflight(
        install_dir,
        remove_user_data,
        windows_ops::ensure_uninstall_idle,
    )
}

fn run_uninstall_with_preflight(
    install_dir: &Path,
    remove_user_data: bool,
    mut preflight: impl FnMut(&Path) -> Result<(), String>,
) -> Result<(), String> {
    let dir = validate_safe_uninstall_dir(install_dir)?;
    // First screen out a busy app without touching any installation files.
    preflight(&dir)?;
    let created_for_lock = match fs::create_dir(&dir) {
        Ok(()) => true,
        Err(err) if err.kind() == io::ErrorKind::AlreadyExists => false,
        Err(err) => return Err(format!("无法保护卸载目录 {}: {err}", dir.display())),
    };
    require_plain_uninstall_root(&dir, false)?;
    let lock = lock_install_directory_for_cleanup(&dir, remove_user_data || created_for_lock)?;
    require_plain_uninstall_root(&dir, false)?;
    let marker = dir.join(INSTALLING_MARKER);
    require_no_install_marker(&marker).map_err(|err| format!("尚未卸载：{err}"))?;
    let launcher = dir.join("AUTO-MAS.exe");
    if launcher.try_exists().map_err(|err| err.to_string())? {
        withdraw_uninstall_launcher(&dir, &launcher, &marker, &mut preflight)?;
    } else {
        // The previous attempt may already have removed the launcher. Recheck
        // once holding the directory lock, but there is no launcher to guard.
        preflight(&dir)?;
    }

    require_plain_uninstall_root(&dir, false)?;
    let mut kept_data = false;
    for entry in fs::read_dir(&dir).map_err(|err| err.to_string())? {
        let entry = entry.map_err(|err| err.to_string())?;
        let name = entry.file_name();
        let name = name.to_string_lossy();
        if name.eq_ignore_ascii_case(INSTALL_DIR_LOCK) {
            continue;
        }
        if name.eq_ignore_ascii_case(INSTALLING_MARKER) {
            return Err("检测到新的安装保护标记，保留标记并停止清理".into());
        }
        if !remove_user_data
            && PRESERVED_USER_DIRS
                .iter()
                .any(|keep| keep.eq_ignore_ascii_case(&name))
        {
            kept_data = true;
            continue;
        }
        let path = entry.path();
        if path.is_dir() {
            fs::remove_dir_all(&path)
                .map_err(|err| format!("删除目录 {} 失败: {err}", path.display()))?;
        } else {
            fs::remove_file(&path)
                .map_err(|err| format!("删除文件 {} 失败: {err}", path.display()))?;
        }
    }
    windows_ops::remove_shortcuts(&dir)?;
    let remove_directory = remove_user_data || (created_for_lock && !kept_data);
    finish_uninstall(
        &dir,
        lock,
        remove_directory,
        windows_ops::unregister_uninstall,
    )
}

fn finish_uninstall(
    dir: &Path,
    lock: File,
    remove_directory: bool,
    unregister: impl FnOnce(&Path) -> Result<(), String>,
) -> Result<(), String> {
    // No shared cleanup may remain after the lock is retired.
    unregister(dir)?;
    if remove_directory {
        remove_uninstalled_directory(dir, lock)
            .map_err(|err| format!("卸载已完成，但安装锁或空目录尚未清理：{err}"))?;
    }
    Ok(())
}

fn require_no_install_marker(marker: &Path) -> io::Result<()> {
    match fs::symlink_metadata(marker) {
        Ok(_) => Err(io::Error::other("已有安装保护标记，请先结束或恢复安装")),
        Err(err) if err.kind() == io::ErrorKind::NotFound => Ok(()),
        Err(err) => Err(err),
    }
}

fn withdraw_uninstall_launcher(
    dir: &Path,
    launcher: &Path,
    marker: &Path,
    preflight: &mut impl FnMut(&Path) -> Result<(), String>,
) -> Result<(), String> {
    // This transient guard belongs to its open Windows handle, not the path
    // or a journal token. Windows removes it even if this process crashes.
    let guard = windows_ops::open_uninstall_start_marker(marker)
        .map_err(|err| format!("无法建立卸载启动保护，尚未卸载：{err}"))?;
    preflight(dir)?;
    require_plain_uninstall_root(dir, false)?;
    // Hold the barrier until the exact packaged launcher is gone.
    match windows_ops::delete_file_on_last_close(launcher) {
        Ok(()) => (),
        Err(err) if err.kind() == io::ErrorKind::NotFound => (),
        Err(err) => {
            return Err(format!(
                "无法移除启动程序。请先正常退出 AUTO-MAS 再重试，尚未卸载：{err}"
            ))
        }
    }
    drop(guard);
    require_no_install_marker(marker).map_err(|err| format!("卸载启动保护清理失败：{err}"))
}

fn remove_uninstalled_directory(dir: &Path, lock: File) -> Result<(), String> {
    #[cfg(windows)]
    windows_ops::retire_directory_lock(&lock)
        .map_err(|err| format!("无法清理安装目录锁：{err}"))?;
    #[cfg(not(windows))]
    fs::remove_file(dir.join(INSTALL_DIR_LOCK))
        .map_err(|err| format!("无法清理安装目录锁：{err}"))?;
    drop(lock);
    // A new setup could have started after release. Only remove an empty
    // directory here; never recursively delete another setup's work.
    match fs::remove_dir(dir) {
        Ok(()) => Ok(()),
        Err(err)
            if matches!(
                err.kind(),
                io::ErrorKind::NotFound | io::ErrorKind::DirectoryNotEmpty
            ) =>
        {
            Ok(())
        }
        Err(err) => Err(format!("无法移除卸载目录 {}: {err}", dir.display())),
    }
}

pub(crate) fn protected_path(rel: &Path) -> bool {
    let mut parts = rel.iter().map(|s| s.to_string_lossy().to_ascii_lowercase());
    if let Some(first) = parts.next() {
        if first.starts_with(".auto-mas-") || first.starts_with(".mas-install-") {
            return true;
        }
        if first == "runtime" && matches!(parts.next().as_deref(), Some("candidates" | "previous"))
        {
            return true;
        }
    }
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
            Err(_) if attempt < 7 => {
                std::thread::sleep(Duration::from_millis(80 * (attempt as u64 + 1)));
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
    fn rereads_version_and_records_rejection_after_wait() {
        let dir = std::env::temp_dir().join(format!("mas-wait-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let marker = dir.join(VERSION_FILE);
        let check = |repair| verify_installed_target(&dir, &dir, None, "v2.0.0", repair, true);
        fs::write(&marker, "v1.0.0").unwrap();
        check(false).unwrap();
        fs::write(&marker, "v2.0.0").unwrap();
        assert!(check(false).is_err());
        check(true).unwrap();
        fs::write(&marker, "v3.0.0").unwrap();
        let id = "01K9T1B000A1B2C3D4E5F6G7H8";
        assert!(verify_installed_target(&dir, &dir, Some(id), "v2.0.0", false, true).is_err());
        let record = fs::read_to_string(dir.join(format!(".auto-mas-install-{id}.json"))).unwrap();
        assert!(record.contains("v3.0.0") && record.contains("version_check"));
        assert_eq!(fs::read_to_string(marker).unwrap(), "v3.0.0");
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn rejects_dangerous_install_paths_and_traversal_entries() {
        assert!(validate_safe_install_dir(Path::new("")).is_err());
        assert!(validate_safe_install_dir(Path::new("relative/dir")).is_err());
        #[cfg(windows)]
        {
            assert!(validate_safe_install_dir(Path::new(r"C:\")).is_err());
            assert!(validate_safe_install_dir(Path::new(r"C:\Windows")).is_err());
            assert!(validate_safe_install_dir(Path::new(r"C:\Windows\System32")).is_err());
            assert!(validate_safe_install_dir(Path::new(r"C:\Program Files")).is_err());
            assert!(validate_safe_install_dir(Path::new(r"C:\Program Files\AUTO-MAS")).is_ok());
        }
        #[cfg(not(windows))]
        {
            assert!(validate_safe_install_dir(Path::new("/")).is_err());
            assert!(validate_safe_install_dir(Path::new("/tmp/AUTO-MAS")).is_ok());
        }
        assert!(validate_relative_entry_path(Path::new("../escape.exe")).is_err());
        assert!(validate_relative_entry_path(Path::new("a/../../b")).is_err());
        assert!(validate_relative_entry_path(Path::new("resources/app.asar")).is_ok());
    }

    #[test]
    fn uninstall_root_validation_allows_only_directories_or_explicitly_stale_paths() {
        let root = make_temp_dir("uninstall-root-check");
        let file = root.join("ordinary-file");
        fs::write(&file, b"fixture").unwrap();
        let stale = root.join("stale");

        assert!(validate_safe_uninstall_dir(&root).is_ok());
        assert!(validate_safe_uninstall_dir(&stale).is_ok());
        assert!(require_plain_uninstall_root(&stale, false).is_err());
        assert!(validate_safe_uninstall_dir(&file).is_err());
        assert_eq!(fs::read(&file).unwrap(), b"fixture");
        assert!(!stale.exists());
        assert!(!root.join(INSTALL_DIR_LOCK).exists());

        fs::remove_dir_all(root).unwrap();
    }

    #[cfg(windows)]
    #[test]
    fn uninstall_root_rejects_reparse_points_even_with_directory_attributes() {
        use windows::Win32::Storage::FileSystem::{
            FILE_ATTRIBUTE_DIRECTORY, FILE_ATTRIBUTE_REPARSE_POINT,
        };
        assert!(!has_reparse_attribute(FILE_ATTRIBUTE_DIRECTORY.0));
        assert!(has_reparse_attribute(
            (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT).0
        ));
    }

    #[cfg(windows)]
    #[test]
    fn directory_lock_accepts_only_plain_file_attributes() {
        use windows::Win32::Storage::FileSystem::{
            FILE_ATTRIBUTE_DIRECTORY, FILE_ATTRIBUTE_NORMAL, FILE_ATTRIBUTE_REPARSE_POINT,
        };
        assert!(plain_lock_attributes(FILE_ATTRIBUTE_NORMAL.0));
        assert!(!plain_lock_attributes(FILE_ATTRIBUTE_DIRECTORY.0));
        assert!(!plain_lock_attributes(FILE_ATTRIBUTE_REPARSE_POINT.0));
    }

    #[test]
    fn uninstall_refusal_keeps_program_and_user_data() {
        let root = make_temp_dir("uninstall-refusal");
        let target = root.join("installed-mas");
        fs::create_dir_all(target.join("config")).unwrap();
        fs::write(target.join("AUTO-MAS.exe"), b"program").unwrap();
        fs::write(target.join("config/settings.yaml"), b"user data").unwrap();

        for (remove_user_data, reason) in [
            (false, "target still running"),
            (true, "could not confirm target exit"),
        ] {
            let err = run_uninstall_with_preflight(&target, remove_user_data, |dir| {
                assert_eq!(dir, target.as_path());
                Err(reason.into())
            });
            assert_eq!(err.unwrap_err(), reason);
            assert_eq!(fs::read(target.join("AUTO-MAS.exe")).unwrap(), b"program");
            assert_eq!(
                fs::read(target.join("config/settings.yaml")).unwrap(),
                b"user data"
            );
        }

        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn uninstall_rechecks_under_temporary_marker_and_preserves_existing_marker() {
        let root = make_temp_dir("uninstall-recheck");
        let launcher = root.join("AUTO-MAS.exe");
        let marker = root.join(INSTALLING_MARKER);
        fs::write(&launcher, b"program").unwrap();

        let mut scans = 0;
        let err = run_uninstall_with_preflight(&root, true, |_| {
            scans += 1;
            assert!(launcher.is_file());
            assert_eq!(marker.exists(), cfg!(windows) && scans == 2);
            if scans == 2 {
                Err("launched during preflight".into())
            } else {
                Ok(())
            }
        })
        .unwrap_err();
        assert_eq!(scans, 2);
        assert_eq!(err, "launched during preflight");
        assert!(launcher.is_file());
        assert!(!marker.exists());
        assert_eq!(fs::read_dir(&root).unwrap().count(), 2);
        assert!(root.join(INSTALL_DIR_LOCK).is_file());

        fs::write(&marker, b"previous install").unwrap();
        let err = run_uninstall_with_preflight(&root, false, |_| Ok(())).unwrap_err();
        assert!(err.contains("已有安装保护标记"));
        assert_eq!(fs::read(&marker).unwrap(), b"previous install");
        assert!(launcher.is_file());
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn uninstall_refuses_while_another_setup_owns_the_directory_lock() {
        let root = make_temp_dir("uninstall-install-lock");
        let launcher = root.join("AUTO-MAS.exe");
        let marker = root.join(INSTALLING_MARKER);
        fs::write(&launcher, b"program").unwrap();
        let lock = lock_install_directory(&root).unwrap();

        let mut scans = 0;
        let err = run_uninstall_with_preflight(&root, true, |_| {
            scans += 1;
            Ok(())
        })
        .unwrap_err();
        assert!(err.contains("安装目录正在使用中"));
        assert_eq!(scans, 1);
        assert!(launcher.is_file());
        assert!(!marker.exists());

        drop(lock);
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn uninstall_keeps_lock_through_final_cleanup_and_can_retry() {
        let root = make_temp_dir("uninstall-retire-lock");
        let lock_path = root.join(INSTALL_DIR_LOCK);
        let lock = lock_install_directory_for_cleanup(&root, true).unwrap();
        let failure = finish_uninstall(&root, lock, true, |dir| {
            assert_eq!(dir, root.as_path());
            assert!(lock_path.is_file());
            assert!(lock_install_directory(dir).is_err());
            Err("fixture cleanup did not finish".into())
        });
        assert_eq!(failure.unwrap_err(), "fixture cleanup did not finish");
        assert!(lock_path.is_file());

        let lock = lock_install_directory_for_cleanup(&root, true).unwrap();
        finish_uninstall(&root, lock, true, |dir| {
            assert!(lock_path.is_file());
            assert!(lock_install_directory(dir).is_err());
            Ok(())
        })
        .unwrap();
        assert!(!root.exists());
    }

    #[test]
    fn uninstall_retry_without_launcher_still_checks_real_install_marker() {
        let root = make_temp_dir("uninstall-missing-launcher");
        let marker = root.join(INSTALLING_MARKER);
        fs::write(&marker, b"v5.10.0").unwrap();
        let err = run_uninstall_with_preflight(&root, true, |_| Ok(())).unwrap_err();
        assert!(err.contains("已有安装保护标记"));
        assert_eq!(fs::read(&marker).unwrap(), b"v5.10.0");

        fs::remove_file(&marker).unwrap();
        run_uninstall_with_preflight(&root, true, |_| {
            assert!(!marker.exists());
            Ok(())
        })
        .unwrap();
        assert!(!root.exists());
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
        pack_installer_executable(
            &stub,
            &src_v1,
            &setup_v1,
            "v5.9.0",
            InstallMode::Full,
            vec![],
            1,
        )
        .unwrap();

        let target = root.join("installed-mas");
        let embedded_v1 = read_embedded_payload(&setup_v1).unwrap();
        let cancel = AtomicBool::new(false);
        let mut percents = Vec::new();
        let res1 = run_install(
            &setup_v1,
            &embedded_v1,
            &InstallRequest {
                operation_id: None,
                install_dir: target.clone(),
                create_desktop_icon: false,
                create_start_menu: false,
                wait_for_exit: false,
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
        assert!(!target.join(INSTALLING_MARKER).exists());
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
            vec![
                "obsolete.dll".to_string(),
                "config/settings.yaml".to_string(),
            ],
            1,
        )
        .unwrap();
        let embedded_v2 = read_embedded_payload(&setup_v2).unwrap();
        let req = InstallRequest {
            operation_id: None,
            install_dir: target.clone(),
            create_desktop_icon: false,
            create_start_menu: false,
            wait_for_exit: false,
            register_uninstall: false,
            install_mode: InstallMode::Incremental,
        };

        // A failure in final system registration must roll back file replacement,
        // incremental deletions and the old Inno removal, not just extraction.
        let failed = run_install_with_registration(
            &setup_v2,
            &embedded_v2,
            &req,
            &cancel,
            |_| {},
            |_, _, _, _| {
                assert_eq!(fs::read(target.join("AUTO-MAS.exe")).unwrap(), b"v2-exe");
                assert!(!target.join("unins000.exe").exists());
                Err("simulated registry failure".into())
            },
        );
        assert_eq!(failed.unwrap_err(), "simulated registry failure");
        assert_eq!(fs::read(target.join("AUTO-MAS.exe")).unwrap(), b"v1-exe");
        assert!(!target.join(INSTALLING_MARKER).exists());
        assert_eq!(fs::read(target.join("obsolete.dll")).unwrap(), b"old-dll");
        assert_eq!(
            fs::read(target.join("unins000.exe")).unwrap(),
            b"legacy-inno"
        );

        let during_swap = AtomicBool::new(false);
        let cancelled = run_install(&setup_v2, &embedded_v2, &req, &during_swap, |event| {
            if let InstallEvent::Progress { percent, .. } = event {
                if percent >= 90.0 {
                    during_swap.store(true, Ordering::Relaxed);
                }
            }
        });
        assert_eq!(cancelled.unwrap_err(), "cancelled");
        assert!(!target.join(INSTALLING_MARKER).exists());
        assert_eq!(fs::read(target.join("AUTO-MAS.exe")).unwrap(), b"v1-exe");
        assert_eq!(fs::read(target.join("obsolete.dll")).unwrap(), b"old-dll");

        // A failed rollback must leave the last good copy on disk.
        let failed = run_install_with_registration(
            &setup_v2,
            &embedded_v2,
            &req,
            &cancel,
            |_| {},
            |_, _, _, _| {
                fs::create_dir(target.join("obsolete.dll")).unwrap();
                Err("simulated registry failure".into())
            },
        );
        assert!(failed.unwrap_err().contains("回滚未完成"));
        assert!(target.join(INSTALLING_MARKER).exists());
        let backup = target.join(format!(".mas-install-backup-{}", std::process::id()));
        assert_eq!(fs::read(backup.join("obsolete.dll")).unwrap(), b"old-dll");
        fs::remove_dir(target.join("obsolete.dll")).unwrap();
        fs::rename(backup.join("obsolete.dll"), target.join("obsolete.dll")).unwrap();
        fs::remove_dir_all(backup).unwrap();

        let res2 = run_install(
            &setup_v2,
            &embedded_v2,
            &InstallRequest {
                operation_id: None,
                install_dir: target.clone(),
                create_desktop_icon: false,
                create_start_menu: false,
                wait_for_exit: false,
                register_uninstall: false,
                install_mode: InstallMode::Incremental,
            },
            &cancel,
            |_| {},
        )
        .unwrap();
        assert!(!target.join(INSTALLING_MARKER).exists());
        assert!(res2.upgraded);
        assert_eq!(res2.install_mode, InstallMode::Incremental);
        assert_eq!(fs::read(target.join("AUTO-MAS.exe")).unwrap(), b"v2-exe");
        assert_eq!(
            fs::read(target.join("resources/app.asar")).unwrap(),
            b"v1-asar"
        );
        assert!(!target.join("obsolete.dll").exists());
        assert!(!target.join("unins000.exe").exists());
        assert!(!target.join("unins000.dat").exists());
        // User data MUST survive even if listed in delete_files!
        assert_eq!(
            fs::read(target.join("config/settings.yaml")).unwrap(),
            b"user_keep: true"
        );

        // Partial uninstall keeping user data
        fs::create_dir_all(target.join("logs")).unwrap();
        fs::write(target.join("logs/output.log"), b"log").unwrap();
        run_uninstall(&target, false).unwrap();
        assert!(!target.join("AUTO-MAS.exe").exists());
        assert!(!target.join(INSTALLING_MARKER).exists());
        assert_eq!(
            fs::read(target.join("config/settings.yaml")).unwrap(),
            b"user_keep: true"
        );
        assert_eq!(fs::read(target.join("logs/output.log")).unwrap(), b"log");
        drop(lock_install_directory(&target).unwrap());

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
                operation_id: None,
                install_dir: target.clone(),
                create_desktop_icon: false,
                create_start_menu: false,
                wait_for_exit: false,
                register_uninstall: false,
                install_mode: InstallMode::Full,
            },
            &cancel,
            |_| {},
        )
        .unwrap_err();
        assert_eq!(err, "cancelled");
        assert_eq!(
            fs::read(target.join("AUTO-MAS.exe")).unwrap(),
            b"original-exe"
        );

        let _ = fs::remove_dir_all(&root);
    }

    fn legacy_asar(product: &str) -> Vec<u8> {
        let package =
            serde_json::json!({"productName":product,"version":"v5.10.0-beta.2"}).to_string();
        let header =
            serde_json::json!({"files":{"package.json":{"offset":"3","size":package.len()}}})
                .to_string();
        let size = header.len().next_multiple_of(4) as u32 + 8;
        let mut data = Vec::new();
        for n in [4u32, size, size - 4, header.len() as u32] {
            data.extend(n.to_le_bytes());
        }
        data.extend(header.as_bytes());
        data.resize(8 + size as usize + 3, 0);
        data.extend(package.as_bytes());
        data
    }

    #[test]
    fn legacy_asar_preserves_beta_order_and_rejects_truncation() {
        let root = make_temp_dir("legacy-version");
        fs::create_dir_all(root.join("resources")).unwrap();
        fs::write(root.join("AUTO-MAS.exe"), b"old").unwrap();
        let archive = root.join("resources/app.asar");
        let data = legacy_asar("AUTO-MAS");
        fs::write(&archive, &data).unwrap();
        let current = installed_version(&root, true).unwrap();
        assert_eq!(current.as_deref(), Some("v5.10.0-beta.2"));
        assert!(check_target(current.as_deref(), "v5.10.0-beta.1", false, true).is_err());
        assert!(check_target(current.as_deref(), "v5.10.0", false, true).is_ok());
        fs::write(&archive, &data[..data.len() - 1]).unwrap();
        assert_eq!(installed_version(&root, true).unwrap(), None);
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn legacy_asar_rejects_other_electron_products() {
        let root = make_temp_dir("foreign-asar");
        fs::create_dir_all(root.join("resources")).unwrap();
        fs::write(root.join("resources/app.asar"), legacy_asar("Other App")).unwrap();
        assert_eq!(legacy_desktop_version(&root), None);
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn normal_upgrade_requires_strict_increase_and_preserves_operation_files() {
        assert!(check_target(None, "v5.9.0", false, false).is_ok());
        assert!(check_target(None, "v5.9.0", false, true).is_err());
        assert!(check_target(Some("5.9.0"), "v5.9.0", false, true).is_err());
        assert!(check_target(Some("5.9.0"), "v5.9.0", true, true).is_ok());
        assert!(check_target(Some("5.10.0"), "v5.9.0", true, true).is_err());
        assert!(check_target(Some("v5.10.0-beta.2"), "v5.10.0-beta.10", false, true).is_ok());
        assert!(check_target(None, "v5.10.0-", false, false).is_err());
        for entry in [
            "runtime/candidates/id/file",
            "Runtime/Previous/id/repo",
            "runtime-state/operations/active.json",
            "plugins/file",
            ".auto-mas-installing",
        ] {
            assert!(protected_path(Path::new(entry)));
        }
        assert!(!protected_path(Path::new("resources/auto-mas-runtime.exe")));
    }

    #[test]
    fn pending_marker_rejects_older_package_and_survives_retry_failure() {
        let beta_one = parse_release_version("v5.10.0-beta.1").unwrap();
        let beta_two = parse_release_version("v5.10.0-beta.2").unwrap();
        let stable = parse_release_version("v5.10.0").unwrap();
        assert_eq!(
            compare_release_versions(&beta_one, &beta_two),
            CompareOrdering::Less
        );
        assert_eq!(
            compare_release_versions(&stable, &beta_two),
            CompareOrdering::Greater
        );
        assert!(ensure_not_older_than_pending("v5.10.0-beta.1", "v5.10.0-beta.2").is_err());
        assert!(ensure_not_older_than_pending("v5.9.0", "v5.10.0").is_err());
        assert!(ensure_not_older_than_pending("v5.10.0", "v5.10.0").is_ok());
        assert!(ensure_not_older_than_pending("v5.10.0", "v5.10.0-beta.2").is_ok());

        let root = make_temp_dir("pending-marker");
        let stub = root.join("stub.exe");
        fs::write(&stub, minimal_pe64_stub()).unwrap();
        let src = root.join("src");
        fs::create_dir_all(&src).unwrap();
        fs::write(src.join("AUTO-MAS.exe"), b"new-exe").unwrap();

        let setup = root.join("setup.exe");
        pack_installer_executable(&stub, &src, &setup, "v5.9.0", InstallMode::Full, vec![], 1)
            .unwrap();
        let embedded = read_embedded_payload(&setup).unwrap();
        let target = root.join("target");
        fs::create_dir_all(&target).unwrap();
        let marker = target.join(INSTALLING_MARKER);
        fs::write(&marker, "v5.10.0\n").unwrap();

        let request = InstallRequest {
            operation_id: None,
            install_dir: target.clone(),
            create_desktop_icon: false,
            create_start_menu: false,
            wait_for_exit: false,
            register_uninstall: false,
            install_mode: InstallMode::Full,
        };
        let err =
            run_install(&setup, &embedded, &request, &AtomicBool::new(false), |_| {}).unwrap_err();
        assert!(err.contains("低于未完成安装目标"));
        assert_eq!(fs::read_to_string(&marker).unwrap(), "v5.10.0\n");

        let newer_setup = root.join("newer-setup.exe");
        pack_installer_executable(
            &stub,
            &src,
            &newer_setup,
            "v5.10.0",
            InstallMode::Full,
            vec![],
            1,
        )
        .unwrap();
        let newer_embedded = read_embedded_payload(&newer_setup).unwrap();
        let err = run_install(
            &root.join("missing-setup.exe"),
            &newer_embedded,
            &request,
            &AtomicBool::new(false),
            |_| {},
        )
        .unwrap_err();
        assert!(err.contains("无法读取内置安装包数据"));
        assert_eq!(fs::read_to_string(&marker).unwrap(), "v5.10.0\n");

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn atomic_marker_replacement_keeps_complete_contents() {
        let root = make_temp_dir("atomic-marker");
        let marker = root.join(INSTALLING_MARKER);
        fs::write(&marker, "v5.10.0-beta.1\n").unwrap();

        atomic_write_install_marker(&root, b"v5.10.0-beta.2\n").unwrap();

        assert_eq!(fs::read_to_string(&marker).unwrap(), "v5.10.0-beta.2\n");
        assert!(!root.join(format!("{INSTALLING_MARKER}.tmp")).exists());
        let _ = fs::remove_dir_all(&root);
    }
}
