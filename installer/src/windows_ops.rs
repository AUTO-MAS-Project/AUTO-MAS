use std::fs;
use std::path::{Path, PathBuf};

pub const INSTALLER_MUTEX_NAME: &str = "AUTO_MAS_Installer_Mutex";
pub const UNINSTALL_REG_SUBKEY: &str =
    r"Software\Microsoft\Windows\CurrentVersion\Uninstall\AUTO-MAS";
pub const LEGACY_INNO_UNINSTALL_SUBKEY: &str =
    r"Software\Microsoft\Windows\CurrentVersion\Uninstall\{D116A92A-E174-4699-B777-61C5FD837B19}_is1";

/// Probe whether the current process can create and remove a file inside `dir` (or its nearest
/// existing ancestor). Used to decide if on-demand UAC elevation is required.
pub fn can_write_directory(dir: &Path) -> bool {
    let mut probe = Some(dir);
    while let Some(cur) = probe {
        if cur.exists() {
            let sentinel = cur.join(format!(".mas-write-probe-{}", std::process::id()));
            return match fs::OpenOptions::new()
                .create_new(true)
                .write(true)
                .open(&sentinel)
            {
                Ok(file) => {
                    drop(file);
                    let _ = fs::remove_file(&sentinel);
                    true
                }
                Err(_) => false,
            };
        }
        probe = cur.parent();
    }
    false
}

pub fn detect_existing_install(dir: &Path) -> bool {
    dir.join("AUTO-MAS.exe").is_file()
}

pub fn default_install_dir() -> PathBuf {
    #[cfg(windows)]
    {
        if let Some(existing) = read_existing_install_location() {
            return existing;
        }
        if let Ok(pf) = std::env::var("ProgramFiles") {
            if !pf.trim().is_empty() {
                return PathBuf::from(pf).join("AUTO-MAS");
            }
        }
        PathBuf::from(r"C:\Program Files\AUTO-MAS")
    }
    #[cfg(not(windows))]
    {
        std::env::temp_dir().join("AUTO-MAS")
    }
}

#[cfg(windows)]
mod imp {
    use super::*;
    use std::ffi::OsStr;
    use std::os::windows::ffi::OsStrExt;
    use std::path::Path;
    use std::time::{Duration, Instant};

    use windows::core::{Interface, HSTRING, PCWSTR, PWSTR};
    use windows::Win32::Foundation::{
        CloseHandle, GetLastError, ERROR_ALREADY_EXISTS, ERROR_CANCELLED, HANDLE, HWND,
    };
    use windows::Win32::Security::{
        GetTokenInformation, TokenElevation, TOKEN_ELEVATION, TOKEN_QUERY,
    };
    use windows::Win32::System::Com::{
        CoCreateInstance, CoInitializeEx, CoTaskMemFree, CoUninitialize, IPersistFile,
        CLSCTX_INPROC_SERVER, COINIT_APARTMENTTHREADED,
    };
    use windows::Win32::System::Diagnostics::ToolHelp::{
        CreateToolhelp32Snapshot, Process32FirstW, Process32NextW, PROCESSENTRY32W,
        TH32CS_SNAPPROCESS,
    };
    use windows::Win32::System::Registry::{
        RegCloseKey, RegCreateKeyExW, RegDeleteTreeW, RegOpenKeyExW, RegQueryValueExW,
        RegSetValueExW, HKEY, HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE, KEY_READ, KEY_WRITE,
        REG_DWORD, REG_OPTION_NON_VOLATILE, REG_SZ, REG_VALUE_TYPE,
    };
    use windows::Win32::System::Threading::{
        CreateMutexW, GetCurrentProcess, OpenProcess, OpenProcessToken,
        QueryFullProcessImageNameW, TerminateProcess, WaitForSingleObject, PROCESS_NAME_WIN32,
        PROCESS_QUERY_LIMITED_INFORMATION, PROCESS_SYNCHRONIZE, PROCESS_TERMINATE,
    };
    use windows::Win32::UI::Shell::{
        FOLDERID_CommonPrograms, FOLDERID_Desktop, FOLDERID_Programs, FOLDERID_PublicDesktop,
        FOS_FORCEFILESYSTEM, FOS_PICKFOLDERS, FileOpenDialog, IFileOpenDialog, IShellLinkW,
        KNOWN_FOLDER_FLAG, SHGetKnownFolderPath, SIGDN_FILESYSPATH, ShellExecuteW, ShellLink,
    };
    use windows::Win32::UI::WindowsAndMessaging::{
        MessageBoxW, MB_ICONERROR, MB_ICONINFORMATION, MB_OK, SW_SHOWNORMAL,
    };

    pub struct SingleInstanceGuard {
        handle: HANDLE,
    }

    impl Drop for SingleInstanceGuard {
        fn drop(&mut self) {
            unsafe {
                let _ = CloseHandle(self.handle);
            }
        }
    }

    pub fn acquire_single_instance_mutex() -> Result<SingleInstanceGuard, String> {
        unsafe {
            let handle = CreateMutexW(None, false.into(), &HSTRING::from(INSTALLER_MUTEX_NAME))
                .map_err(|e| format!("failed to create installer mutex: {e}"))?;
            if GetLastError() == ERROR_ALREADY_EXISTS {
                let _ = CloseHandle(handle);
                return Err("AUTO-MAS installer is already running".to_string());
            }
            Ok(SingleInstanceGuard { handle })
        }
    }

    pub fn is_elevated() -> bool {
        unsafe {
            let mut token = HANDLE::default();
            if OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut token).is_err() {
                return false;
            }
            let mut elevation = TOKEN_ELEVATION::default();
            let mut ret_len = 0u32;
            let ok = GetTokenInformation(
                token,
                TokenElevation,
                Some((&mut elevation as *mut TOKEN_ELEVATION).cast()),
                std::mem::size_of::<TOKEN_ELEVATION>() as u32,
                &mut ret_len,
            )
            .is_ok();
            let _ = CloseHandle(token);
            ok && elevation.TokenIsElevated != 0
        }
    }

    pub fn relaunch_elevated(args: &str) -> Result<(), String> {
        let exe = std::env::current_exe().map_err(|e| e.to_string())?;
        unsafe {
            let result = ShellExecuteW(
                HWND::default(),
                &HSTRING::from("runas"),
                &HSTRING::from(exe.as_os_str()),
                &HSTRING::from(args),
                PCWSTR::null(),
                SW_SHOWNORMAL,
            );
            if (result.0 as isize) <= 32 {
                return Err(format!(
                    "elevation cancelled or failed (ShellExecuteW code {})",
                    result.0 as isize
                ));
            }
        }
        Ok(())
    }

    fn to_utf16_nul(s: &str) -> Vec<u16> {
        OsStr::new(s).encode_wide().chain(Some(0)).collect()
    }

    fn read_reg_string(root: HKEY, subkey: &str, value_name: &str) -> Option<String> {
        unsafe {
            let mut hkey = HKEY::default();
            if RegOpenKeyExW(root, &HSTRING::from(subkey), 0, KEY_READ, &mut hkey).is_err() {
                return None;
            }
            let mut reg_type = REG_VALUE_TYPE::default();
            let mut byte_len = 0u32;
            let ok = RegQueryValueExW(
                hkey,
                &HSTRING::from(value_name),
                None,
                Some(&mut reg_type),
                None,
                Some(&mut byte_len),
            )
            .is_ok();
            if !ok || byte_len < 2 || reg_type != REG_SZ {
                let _ = RegCloseKey(hkey);
                return None;
            }
            let mut buf = vec![0u8; byte_len as usize];
            let ok2 = RegQueryValueExW(
                hkey,
                &HSTRING::from(value_name),
                None,
                Some(&mut reg_type),
                Some(buf.as_mut_ptr()),
                Some(&mut byte_len),
            )
            .is_ok();
            let _ = RegCloseKey(hkey);
            if !ok2 {
                return None;
            }
            let wide: Vec<u16> = buf
                .chunks_exact(2)
                .map(|c| u16::from_le_bytes([c[0], c[1]]))
                .take_while(|&ch| ch != 0)
                .collect();
            let val = String::from_utf16_lossy(&wide).trim().to_string();
            if val.is_empty() { None } else { Some(val) }
        }
    }

    pub fn read_existing_install_location() -> Option<PathBuf> {
        let candidates = [
            (HKEY_LOCAL_MACHINE, UNINSTALL_REG_SUBKEY),
            (HKEY_CURRENT_USER, UNINSTALL_REG_SUBKEY),
            (HKEY_LOCAL_MACHINE, LEGACY_INNO_UNINSTALL_SUBKEY),
            (HKEY_CURRENT_USER, LEGACY_INNO_UNINSTALL_SUBKEY),
        ];
        for (root, subkey) in candidates {
            if let Some(loc) = read_reg_string(root, subkey, "InstallLocation") {
                let cleaned = loc.trim_end_matches('\\');
                if !cleaned.is_empty() {
                    return Some(PathBuf::from(cleaned));
                }
            }
        }
        None
    }

    fn known_folder(id: &windows::core::GUID) -> Option<PathBuf> {
        unsafe {
            let pwstr = SHGetKnownFolderPath(id, KNOWN_FOLDER_FLAG(0), None).ok()?;
            let result = pwstr.to_string().ok().map(PathBuf::from);
            CoTaskMemFree(Some(pwstr.0 as *const _));
            result
        }
    }

    pub fn pick_folder_dialog() -> Option<PathBuf> {
        unsafe {
            let com_inited = CoInitializeEx(None, COINIT_APARTMENTTHREADED).is_ok();
            let result = (|| -> Option<PathBuf> {
                let dialog: IFileOpenDialog =
                    CoCreateInstance(&FileOpenDialog, None, CLSCTX_INPROC_SERVER).ok()?;
                let opts = dialog.GetOptions().ok()?;
                dialog
                    .SetOptions(opts | FOS_PICKFOLDERS | FOS_FORCEFILESYSTEM)
                    .ok()?;
                if let Err(err) = dialog.Show(HWND::default()) {
                    if err.code() == windows::core::HRESULT::from_win32(ERROR_CANCELLED.0) {
                        return None;
                    }
                    return None;
                }
                let item = dialog.GetResult().ok()?;
                let pwstr = item.GetDisplayName(SIGDN_FILESYSPATH).ok()?;
                let path = pwstr.to_string().ok().map(PathBuf::from);
                CoTaskMemFree(Some(pwstr.0 as *const _));
                path
            })();
            if com_inited {
                CoUninitialize();
            }
            result
        }
    }

    pub fn terminate_processes_under(install_dir: &Path) -> Result<usize, String> {
        let norm_dir = normalize_win_path(install_dir);
        let dir_prefix = format!("{norm_dir}\\");
        let self_pid = std::process::id();
        let mut terminated = 0usize;

        unsafe {
            let snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
                .map_err(|e| format!("CreateToolhelp32Snapshot failed: {e}"))?;
            let mut entry = PROCESSENTRY32W {
                dwSize: std::mem::size_of::<PROCESSENTRY32W>() as u32,
                ..Default::default()
            };

            let mut matched_handles = Vec::<HANDLE>::new();
            if Process32FirstW(snap, &mut entry).is_ok() {
                loop {
                    let pid = entry.th32ProcessID;
                    if pid != 0 && pid != self_pid {
                        if let Ok(proc_handle) = OpenProcess(
                            PROCESS_QUERY_LIMITED_INFORMATION
                                | PROCESS_TERMINATE
                                | PROCESS_SYNCHRONIZE,
                            false.into(),
                            pid,
                        ) {
                            let mut buf = vec![0u16; 1024];
                            let mut len = buf.len() as u32;
                            if QueryFullProcessImageNameW(
                                proc_handle,
                                PROCESS_NAME_WIN32,
                                PWSTR(buf.as_mut_ptr()),
                                &mut len,
                            )
                            .is_ok()
                            {
                                let image_path =
                                    String::from_utf16_lossy(&buf[..len as usize]).to_lowercase();
                                if image_path.starts_with(&dir_prefix) {
                                    let _ = TerminateProcess(proc_handle, 1);
                                    matched_handles.push(proc_handle);
                                    terminated += 1;
                                    // Keep handle open to wait for exit below
                                    if Process32NextW(snap, &mut entry).is_err() {
                                        break;
                                    }
                                    continue;
                                }
                            }
                            let _ = CloseHandle(proc_handle);
                        }
                    }
                    if Process32NextW(snap, &mut entry).is_err() {
                        break;
                    }
                }
            }
            let _ = CloseHandle(snap);

            let deadline = Instant::now() + Duration::from_secs(5);
            for h in matched_handles {
                let remaining_ms = deadline
                    .saturating_duration_since(Instant::now())
                    .as_millis()
                    .min(5000) as u32;
                let _ = WaitForSingleObject(h, remaining_ms.max(50));
                let _ = CloseHandle(h);
            }
        }

        if terminated > 0 {
            // Brief settle for Windows to release file locks after process termination
            std::thread::sleep(Duration::from_millis(250));
        }
        Ok(terminated)
    }

    fn normalize_win_path(p: &Path) -> String {
        let s = p.to_string_lossy().replace('/', "\\");
        s.trim_end_matches('\\').to_lowercase()
    }

    fn create_shortcut(
        lnk_path: &Path,
        target_exe: &Path,
        working_dir: &Path,
        description: &str,
    ) -> Result<(), String> {
        if let Some(parent) = lnk_path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        unsafe {
            let com_inited = CoInitializeEx(None, COINIT_APARTMENTTHREADED).is_ok();
            let res = (|| -> Result<(), String> {
                let link: IShellLinkW = CoCreateInstance(&ShellLink, None, CLSCTX_INPROC_SERVER)
                    .map_err(|e| format!("CoCreateInstance(ShellLink) failed: {e}"))?;
                link.SetPath(&HSTRING::from(target_exe.as_os_str()))
                    .map_err(|e| format!("IShellLinkW::SetPath failed: {e}"))?;
                link.SetWorkingDirectory(&HSTRING::from(working_dir.as_os_str()))
                    .map_err(|e| format!("IShellLinkW::SetWorkingDirectory failed: {e}"))?;
                link.SetDescription(&HSTRING::from(description))
                    .map_err(|e| format!("IShellLinkW::SetDescription failed: {e}"))?;
                link.SetIconLocation(&HSTRING::from(target_exe.as_os_str()), 0)
                    .map_err(|e| format!("IShellLinkW::SetIconLocation failed: {e}"))?;
                let persist: IPersistFile = link
                    .cast()
                    .map_err(|e| format!("IPersistFile cast failed: {e}"))?;
                persist
                    .Save(&HSTRING::from(lnk_path.as_os_str()), true.into())
                    .map_err(|e| format!("IPersistFile::Save failed: {e}"))?;
                Ok(())
            })();
            if com_inited {
                CoUninitialize();
            }
            res
        }
    }

    pub fn install_shortcuts(
        install_dir: &Path,
        create_desktop: bool,
        create_start_menu: bool,
        all_users: bool,
    ) -> Result<Vec<PathBuf>, String> {
        let exe = install_dir.join("AUTO-MAS.exe");
        let mut created = Vec::new();
        if create_start_menu {
            let programs = if all_users {
                known_folder(&FOLDERID_CommonPrograms).or_else(|| known_folder(&FOLDERID_Programs))
            } else {
                known_folder(&FOLDERID_Programs)
            };
            if let Some(dir) = programs {
                let lnk = dir.join("AUTO-MAS.lnk");
                create_shortcut(&lnk, &exe, install_dir, "AUTO-MAS")?;
                created.push(lnk);
            }
        }
        if create_desktop {
            let desktop = if all_users {
                known_folder(&FOLDERID_PublicDesktop).or_else(|| known_folder(&FOLDERID_Desktop))
            } else {
                known_folder(&FOLDERID_Desktop)
            };
            if let Some(dir) = desktop {
                let lnk = dir.join("AUTO-MAS.lnk");
                create_shortcut(&lnk, &exe, install_dir, "AUTO-MAS")?;
                created.push(lnk);
            }
        }
        Ok(created)
    }

    pub fn remove_shortcuts() {
        let dirs = [
            known_folder(&FOLDERID_Desktop),
            known_folder(&FOLDERID_PublicDesktop),
            known_folder(&FOLDERID_Programs),
            known_folder(&FOLDERID_CommonPrograms),
        ];
        for dir in dirs.into_iter().flatten() {
            let _ = fs::remove_file(dir.join("AUTO-MAS.lnk"));
            let folder = dir.join("AUTO-MAS");
            if folder.is_dir() {
                let _ = fs::remove_dir_all(folder);
            }
        }
    }

    fn set_reg_sz(hkey: HKEY, name: &str, value: &str) -> Result<(), String> {
        let wide = to_utf16_nul(value);
        let bytes: &[u8] =
            unsafe { std::slice::from_raw_parts(wide.as_ptr().cast::<u8>(), wide.len() * 2) };
        let status = unsafe {
            RegSetValueExW(hkey, &HSTRING::from(name), 0, REG_SZ, Some(bytes))
        };
        if status.is_err() {
            return Err(format!("RegSetValueExW({name}) failed: {status:?}"));
        }
        Ok(())
    }

    fn set_reg_dword(hkey: HKEY, name: &str, value: u32) -> Result<(), String> {
        let bytes = value.to_le_bytes();
        let status = unsafe {
            RegSetValueExW(hkey, &HSTRING::from(name), 0, REG_DWORD, Some(&bytes))
        };
        if status.is_err() {
            return Err(format!("RegSetValueExW({name}) failed: {status:?}"));
        }
        Ok(())
    }

    pub fn register_uninstall(
        install_dir: &Path,
        version: &str,
        estimated_size_kb: u32,
        uninstaller_cmd: &Path,
        all_users: bool,
    ) -> Result<(), String> {
        let root = if all_users {
            HKEY_LOCAL_MACHINE
        } else {
            HKEY_CURRENT_USER
        };
        let exe = install_dir.join("AUTO-MAS.exe");
        let uninstall_string = format!("cmd.exe /c \"{}\"", uninstaller_cmd.display());

        unsafe {
            let mut hkey = HKEY::default();
            let status = RegCreateKeyExW(
                root,
                &HSTRING::from(UNINSTALL_REG_SUBKEY),
                0,
                PCWSTR::null(),
                REG_OPTION_NON_VOLATILE,
                KEY_WRITE,
                None,
                &mut hkey,
                None,
            );
            if status.is_err() {
                return Err(format!("RegCreateKeyExW failed: {status:?}"));
            }

            let res = (|| -> Result<(), String> {
                set_reg_sz(hkey, "DisplayName", "AUTO-MAS")?;
                set_reg_sz(hkey, "DisplayVersion", version)?;
                set_reg_sz(hkey, "Publisher", "AUTO-MAS Team")?;
                set_reg_sz(hkey, "URLInfoAbout", "https://auto-mas.top/")?;
                set_reg_sz(hkey, "InstallLocation", &install_dir.to_string_lossy())?;
                set_reg_sz(hkey, "DisplayIcon", &exe.to_string_lossy())?;
                set_reg_sz(hkey, "UninstallString", &uninstall_string)?;
                set_reg_sz(hkey, "QuietUninstallString", &uninstall_string)?;
                set_reg_dword(hkey, "EstimatedSize", estimated_size_kb)?;
                set_reg_dword(hkey, "NoModify", 1)?;
                set_reg_dword(hkey, "NoRepair", 1)?;
                Ok(())
            })();
            let _ = RegCloseKey(hkey);
            res?;

            // Remove legacy Inno Setup uninstall entry to prevent duplicate entries in Apps & Features.
            let _ = RegDeleteTreeW(HKEY_LOCAL_MACHINE, &HSTRING::from(LEGACY_INNO_UNINSTALL_SUBKEY));
            let _ = RegDeleteTreeW(HKEY_CURRENT_USER, &HSTRING::from(LEGACY_INNO_UNINSTALL_SUBKEY));
        }
        Ok(())
    }

    pub fn unregister_uninstall() {
        unsafe {
            let _ = RegDeleteTreeW(HKEY_LOCAL_MACHINE, &HSTRING::from(UNINSTALL_REG_SUBKEY));
            let _ = RegDeleteTreeW(HKEY_CURRENT_USER, &HSTRING::from(UNINSTALL_REG_SUBKEY));
            let _ = RegDeleteTreeW(HKEY_LOCAL_MACHINE, &HSTRING::from(LEGACY_INNO_UNINSTALL_SUBKEY));
            let _ = RegDeleteTreeW(HKEY_CURRENT_USER, &HSTRING::from(LEGACY_INNO_UNINSTALL_SUBKEY));
        }
    }

    pub fn launch_installed_app(exe_path: &Path) -> Result<(), String> {
        if !exe_path.is_file() {
            return Err(format!("executable not found: {}", exe_path.display()));
        }
        let work_dir = exe_path.parent().unwrap_or_else(|| Path::new("."));
        unsafe {
            let result = ShellExecuteW(
                HWND::default(),
                &HSTRING::from("open"),
                &HSTRING::from(exe_path.as_os_str()),
                PCWSTR::null(),
                &HSTRING::from(work_dir.as_os_str()),
                SW_SHOWNORMAL,
            );
            if (result.0 as isize) <= 32 {
                return Err(format!(
                    "failed to launch {} (ShellExecuteW code {})",
                    exe_path.display(),
                    result.0 as isize
                ));
            }
        }
        Ok(())
    }

    pub fn show_message_box(title: &str, text: &str, is_error: bool) {
        unsafe {
            let flags = if is_error {
                MB_OK | MB_ICONERROR
            } else {
                MB_OK | MB_ICONINFORMATION
            };
            let _ = MessageBoxW(
                HWND::default(),
                &HSTRING::from(text),
                &HSTRING::from(title),
                flags,
            );
        }
    }
}

#[cfg(not(windows))]
mod imp {
    use super::*;

    pub struct SingleInstanceGuard;

    pub fn acquire_single_instance_mutex() -> Result<SingleInstanceGuard, String> {
        Ok(SingleInstanceGuard)
    }

    pub fn is_elevated() -> bool {
        false
    }

    pub fn relaunch_elevated(_args: &str) -> Result<(), String> {
        Err("elevation is only supported on Windows".to_string())
    }

    pub fn read_existing_install_location() -> Option<PathBuf> {
        None
    }

    pub fn pick_folder_dialog() -> Option<PathBuf> {
        None
    }

    pub fn terminate_processes_under(_install_dir: &Path) -> Result<usize, String> {
        Ok(0)
    }

    pub fn install_shortcuts(
        _install_dir: &Path,
        _create_desktop: bool,
        _create_start_menu: bool,
        _all_users: bool,
    ) -> Result<Vec<PathBuf>, String> {
        Ok(Vec::new())
    }

    pub fn remove_shortcuts() {}

    pub fn register_uninstall(
        _install_dir: &Path,
        _version: &str,
        _estimated_size_kb: u32,
        _uninstaller_cmd: &Path,
        _all_users: bool,
    ) -> Result<(), String> {
        Ok(())
    }

    pub fn unregister_uninstall() {}

    pub fn launch_installed_app(_exe_path: &Path) -> Result<(), String> {
        Ok(())
    }

    pub fn show_message_box(_title: &str, _text: &str, _is_error: bool) {}
}

pub use imp::*;
