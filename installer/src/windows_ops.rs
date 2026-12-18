use std::fs;
use std::path::{Path, PathBuf};

pub const INSTALLER_MUTEX_NAME: &str = "AUTO_MAS_Installer_Mutex";
pub const UNINSTALL_REG_SUBKEY: &str =
    r"Software\Microsoft\Windows\CurrentVersion\Uninstall\AUTO-MAS";
pub const LEGACY_INNO_UNINSTALL_SUBKEY: &str = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\{D116A92A-E174-4699-B777-61C5FD837B19}_is1";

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

/// A writable directory does not make an existing per-machine installation per-user.
pub fn needs_elevation(dir: &Path) -> bool {
    needs_elevation_with(
        is_elevated(),
        || has_machine_install_at(dir),
        || can_write_directory(dir),
    )
}

fn needs_elevation_with(
    elevated: bool,
    has_machine_install: impl FnOnce() -> bool,
    can_write: impl FnOnce() -> bool,
) -> bool {
    !elevated && (has_machine_install() || !can_write())
}

#[cfg(test)]
#[test]
fn writable_global_install_still_requires_elevation() {
    assert!(needs_elevation_with(false, || true, || true));
    assert!(!needs_elevation_with(false, || false, || true));
    assert!(needs_elevation_with(false, || false, || false));
    assert!(!needs_elevation_with(true, || true, || true));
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

#[derive(Default)]
pub struct ShortcutChanges {
    originals: Vec<(PathBuf, Option<Vec<u8>>)>,
}

impl ShortcutChanges {
    pub fn paths(&self) -> impl Iterator<Item = &Path> {
        self.originals.iter().map(|(path, _)| path.as_path())
    }

    pub fn rollback(&mut self) -> Vec<String> {
        let mut errors = Vec::new();
        for (path, old) in self.originals.drain(..).rev() {
            let result = if let Some(bytes) = old {
                fs::write(&path, bytes)
            } else {
                fs::remove_file(&path).or_else(|e| {
                    if e.kind() == std::io::ErrorKind::NotFound {
                        Ok(())
                    } else {
                        Err(e)
                    }
                })
            };
            if let Err(e) = result {
                errors.push(format!("恢复快捷方式 {}：{e}", path.display()));
            }
        }
        errors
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
        CloseHandle, GetLastError, ERROR_ALREADY_EXISTS, ERROR_CANCELLED, ERROR_FILE_NOT_FOUND,
        HANDLE, HWND, WAIT_OBJECT_0,
    };
    use windows::Win32::Security::{
        GetTokenInformation, TokenElevation, TOKEN_ELEVATION, TOKEN_QUERY,
    };
    use windows::Win32::System::Com::{
        CoCreateInstance, CoInitializeEx, CoTaskMemFree, CoUninitialize, IPersistFile,
        CLSCTX_INPROC_SERVER, COINIT_APARTMENTTHREADED, COINIT_DISABLE_OLE1DDE,
    };
    use windows::Win32::System::Diagnostics::ToolHelp::{
        CreateToolhelp32Snapshot, Process32FirstW, Process32NextW, PROCESSENTRY32W,
        TH32CS_SNAPPROCESS,
    };
    use windows::Win32::System::Registry::{
        RegCloseKey, RegCreateKeyExW, RegDeleteTreeW, RegDeleteValueW, RegOpenKeyExW,
        RegQueryValueExW, RegSetValueExW, HKEY, HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE, KEY_READ,
        KEY_WRITE, REG_CREATED_NEW_KEY, REG_CREATE_KEY_DISPOSITION, REG_DWORD,
        REG_OPTION_NON_VOLATILE, REG_SZ, REG_VALUE_TYPE,
    };
    use windows::Win32::System::Threading::{
        CreateMutexW, GetCurrentProcess, GetExitCodeProcess, OpenProcess, OpenProcessToken,
        QueryFullProcessImageNameW, WaitForSingleObject, INFINITE, PROCESS_NAME_WIN32,
        PROCESS_QUERY_LIMITED_INFORMATION,
    };
    use windows::Win32::UI::Shell::{
        FOLDERID_CommonPrograms, FOLDERID_Desktop, FOLDERID_Programs, FOLDERID_PublicDesktop,
        FileOpenDialog, IFileOpenDialog, IShellLinkW, SHGetKnownFolderPath, ShellExecuteExW,
        ShellExecuteW, ShellLink, FOS_FORCEFILESYSTEM, FOS_PICKFOLDERS, KNOWN_FOLDER_FLAG,
        SEE_MASK_NOASYNC, SEE_MASK_NOCLOSEPROCESS, SHELLEXECUTEINFOW, SIGDN_FILESYSPATH,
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
            let handle = CreateMutexW(None, false, &HSTRING::from(INSTALLER_MUTEX_NAME))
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

    pub fn relaunch_elevated_and_wait(args: &str) -> Result<u32, String> {
        let exe = std::env::current_exe().map_err(|e| e.to_string())?;
        let verb = HSTRING::from("runas");
        let file = HSTRING::from(exe.as_os_str());
        let parameters = HSTRING::from(args);
        let mut info = SHELLEXECUTEINFOW {
            cbSize: std::mem::size_of::<SHELLEXECUTEINFOW>() as u32,
            fMask: SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC,
            lpVerb: PCWSTR(verb.as_ptr()),
            lpFile: PCWSTR(file.as_ptr()),
            lpParameters: PCWSTR(parameters.as_ptr()),
            nShow: SW_SHOWNORMAL.0,
            ..Default::default()
        };
        unsafe {
            let initialized =
                CoInitializeEx(None, COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE).is_ok();
            let launched = ShellExecuteExW(&mut info);
            if initialized {
                CoUninitialize();
            }
            launched.map_err(|e| format!("管理员授权已取消或启动失败：{e}"))?;
            if info.hProcess.is_invalid() {
                return Err("未取得提权安装器进程句柄".into());
            }
            let handle = SingleInstanceGuard {
                handle: info.hProcess,
            };
            if WaitForSingleObject(handle.handle, INFINITE) != WAIT_OBJECT_0 {
                return Err("等待提权安装器失败".into());
            }
            let mut code = 1u32;
            GetExitCodeProcess(handle.handle, &mut code).map_err(|e| e.to_string())?;
            Ok(code)
        }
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
            if val.is_empty() {
                None
            } else {
                Some(val)
            }
        }
    }

    fn registration_matches(root: HKEY, subkey: &str, install_dir: &Path) -> bool {
        read_reg_string(root, subkey, "InstallLocation").is_some_and(|location| {
            let registered = Path::new(&location);
            let same_path = |a: &Path, b: &Path| {
                let a = a.to_string_lossy().replace('/', "\\");
                let b = b.to_string_lossy().replace('/', "\\");
                a.trim_end_matches('\\')
                    .eq_ignore_ascii_case(b.trim_end_matches('\\'))
            };
            same_path(registered, install_dir)
                || match (registered.canonicalize(), install_dir.canonicalize()) {
                    (Ok(a), Ok(b)) => same_path(&a, &b),
                    _ => false,
                }
        })
    }

    pub fn has_machine_install_at(dir: &Path) -> bool {
        [UNINSTALL_REG_SUBKEY, LEGACY_INNO_UNINSTALL_SUBKEY]
            .iter()
            .any(|key| registration_matches(HKEY_LOCAL_MACHINE, key, dir))
    }

    pub fn registered_version(dir: &Path) -> Option<String> {
        for key in [UNINSTALL_REG_SUBKEY, LEGACY_INNO_UNINSTALL_SUBKEY] {
            for root in [HKEY_LOCAL_MACHINE, HKEY_CURRENT_USER] {
                if registration_matches(root, key, dir) {
                    if let Some(version) = read_reg_string(root, key, "DisplayVersion")
                        .filter(|s| !s.trim().is_empty())
                    {
                        return Some(version);
                    }
                }
            }
        }
        None
    }

    fn process_image(pid: u32) -> windows::core::Result<String> {
        unsafe {
            let process = SingleInstanceGuard {
                handle: OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid)?,
            };
            let mut buf = vec![0u16; 32768];
            let mut len = buf.len() as u32;
            QueryFullProcessImageNameW(
                process.handle,
                PROCESS_NAME_WIN32,
                PWSTR(buf.as_mut_ptr()),
                &mut len,
            )?;
            Ok(String::from_utf16_lossy(&buf[..len as usize]))
        }
    }

    fn belongs_to_installation(
        prefix: &str,
        name: &str,
        image: Result<&str, &windows::core::Error>,
    ) -> Result<bool, String> {
        use windows::Win32::Foundation::{ERROR_ACCESS_DENIED, ERROR_INVALID_PARAMETER};
        match image {
            Ok(path) => Ok(normalize_win_path(Path::new(path)).starts_with(prefix)),
            // 进程可能在快照和查询之间退出。其他账户的通用解释器不能仅凭文件名归属本次安装。
            Err(e) if e.code() == ERROR_INVALID_PARAMETER.to_hresult() => Ok(false),
            Err(e)
                if e.code() == ERROR_ACCESS_DENIED.to_hresult()
                    && matches!(name, "python.exe" | "pythonw.exe" | "uv.exe") =>
            {
                Ok(false)
            }
            // 主程序和 Runtime 可能来自目标目录，无法确认归属时保守阻止文件操作。
            Err(e) => Err(format!("无法确认 {name} 是否退出: {e}")),
        }
    }

    #[test]
    fn only_target_interpreters_block_installation() {
        let prefix = "c:\\mas\\";
        let denied = windows::core::Error::from(windows::Win32::Foundation::ERROR_ACCESS_DENIED);
        for name in ["python.exe", "pythonw.exe", "uv.exe"] {
            assert!(!belongs_to_installation(prefix, name, Err(&denied)).unwrap());
            assert!(
                !belongs_to_installation(prefix, name, Ok(&format!("c:\\mas-old\\{name}")))
                    .unwrap()
            );
            assert!(belongs_to_installation(
                prefix,
                name,
                Ok(&format!("c:\\mas\\runtime\\{name}"))
            )
            .unwrap());
        }
        for name in ["auto-mas.exe", "auto-mas-runtime.exe"] {
            assert!(belongs_to_installation(prefix, name, Err(&denied)).is_err());
            assert!(!belongs_to_installation(
                prefix,
                name,
                Ok(&format!(r"C:\mas-other\{name}"))
            )
            .unwrap());
            assert!(belongs_to_installation(
                prefix,
                name,
                Ok(&format!(r"\\?\C:\MAS\{name}"))
            )
            .unwrap());
        }
    }

    fn installation_is_running(prefix: &str) -> Result<bool, String> {
        use windows::Win32::Foundation::ERROR_NO_MORE_FILES;
        unsafe {
            let snapshot = SingleInstanceGuard {
                handle: CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
                    .map_err(|e| e.to_string())?,
            };
            let mut entry = PROCESSENTRY32W {
                dwSize: std::mem::size_of::<PROCESSENTRY32W>() as u32,
                ..Default::default()
            };
            Process32FirstW(snapshot.handle, &mut entry).map_err(|e| e.to_string())?;
            loop {
                let end = entry
                    .szExeFile
                    .iter()
                    .position(|b| *b == 0)
                    .unwrap_or(entry.szExeFile.len());
                let name = String::from_utf16_lossy(&entry.szExeFile[..end]).to_ascii_lowercase();
                if matches!(
                    name.as_str(),
                    "auto-mas.exe" | "auto-mas-runtime.exe" | "python.exe" | "pythonw.exe" | "uv.exe"
                ) {
                    let image = process_image(entry.th32ProcessID);
                    if belongs_to_installation(prefix, &name, image.as_deref())? {
                        return Ok(true);
                    }
                }
                if let Err(e) = Process32NextW(snapshot.handle, &mut entry) {
                    if e.code() != ERROR_NO_MORE_FILES.to_hresult() {
                        return Err(format!("无法完成进程检查: {e}"));
                    }
                    return Ok(false);
                }
            }
        }
    }

    // 覆盖安装不能把“已发出结束请求”当成“旧进程已退出”。
    // 只查询和等待，避免误杀同目录中的安装器、提权父进程及用户任务。
    pub fn wait_for_exit(dir: &Path, wait: bool) -> Result<(), String> {
        let prefix = format!("{}\\", normalize_win_path(dir));
        let deadline = Instant::now()
            + if wait {
                Duration::from_secs(10)
            } else {
                Duration::ZERO
            };
        loop {
            if !installation_is_running(&prefix)? {
                return Ok(());
            }
            if Instant::now() >= deadline {
                return Err("旧版仍在运行。请先正常退出 AUTO-MAS 再重试，尚未覆盖文件".into());
            }
            std::thread::sleep(Duration::from_millis(200));
        }
    }

    pub fn ensure_uninstall_idle(dir: &Path) -> Result<(), String> {
        let dir = std::path::absolute(dir).map_err(|err| format!("无法确认安装目录：{err}"))?;
        let prefix = format!("{}\\", normalize_win_path(&dir));
        match installation_is_running(&prefix) {
            Ok(false) => Ok(()),
            Ok(true) => Err("此安装仍在运行。请先正常退出 AUTO-MAS 再重试，尚未卸载。".into()),
            Err(err) => Err(format!(
                "无法确认此安装已退出。请先正常退出 AUTO-MAS 再重试，尚未卸载：{err}"
            )),
        }
    }

    pub fn open_uninstall_start_marker(marker: &Path) -> std::io::Result<Option<fs::File>> {
        use std::os::windows::fs::OpenOptionsExt;
        use windows::Win32::Storage::FileSystem::{
            FILE_FLAG_DELETE_ON_CLOSE, FILE_SHARE_DELETE, FILE_SHARE_READ,
        };
        // Electron only stats this path; share attribute reads and require other
        // handles to share deletion so the OS can remove this temporary marker.
        fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .share_mode((FILE_SHARE_READ | FILE_SHARE_DELETE).0)
            .custom_flags(FILE_FLAG_DELETE_ON_CLOSE.0)
            .open(marker)
            .map(Some)
    }

    pub fn retire_directory_lock(lock: &fs::File) -> windows::core::Result<()> {
        use std::os::windows::io::AsRawHandle;
        use windows::Win32::Foundation::{BOOLEAN, HANDLE};
        use windows::Win32::Storage::FileSystem::{
            FileDispositionInfo, SetFileInformationByHandle, FILE_DISPOSITION_INFO,
        };

        let info = FILE_DISPOSITION_INFO {
            DeleteFile: BOOLEAN(1),
        };
        // Retire the locked object, not whatever happens to be at the path.
        // Classic disposition leaves it pending until the handles close.
        unsafe {
            SetFileInformationByHandle(
                HANDLE(lock.as_raw_handle()),
                FileDispositionInfo,
                std::ptr::from_ref(&info).cast(),
                std::mem::size_of_val(&info) as u32,
            )
        }
    }

    pub fn delete_file_on_last_close(path: &Path) -> std::io::Result<()> {
        use windows::Win32::Storage::FileSystem::DeleteFileW;
        // This removes the launcher while the startup marker is still held.
        // Directory-lock retirement uses the existing lock handle instead.
        unsafe { DeleteFileW(&HSTRING::from(path.as_os_str())) }.map_err(|err| {
            if err.code() == ERROR_FILE_NOT_FOUND.to_hresult() {
                std::io::Error::from(std::io::ErrorKind::NotFound)
            } else {
                std::io::Error::other(err.to_string())
            }
        })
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

    fn normalize_win_path(p: &Path) -> String {
        let path = p.to_string_lossy().replace('/', "\\").to_lowercase();
        let path = path.trim_end_matches('\\');
        if let Some(unc) = path.strip_prefix(r"\\?\unc\") {
            return format!(r"\\{unc}");
        }
        path.strip_prefix(r"\\?\").unwrap_or(path).to_string()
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
                    .Save(&HSTRING::from(lnk_path.as_os_str()), true)
                    .map_err(|e| format!("IPersistFile::Save failed: {e}"))?;
                Ok(())
            })();
            if com_inited {
                CoUninitialize();
            }
            res
        }
    }

    impl ShortcutChanges {
        pub fn install(
            &mut self,
            install_dir: &Path,
            create_desktop: bool,
            create_start_menu: bool,
            all_users: bool,
        ) -> Result<(), String> {
            let exe = install_dir.join("AUTO-MAS.exe");
            if create_start_menu {
                let programs = if all_users {
                    known_folder(&FOLDERID_CommonPrograms)
                        .or_else(|| known_folder(&FOLDERID_Programs))
                } else {
                    known_folder(&FOLDERID_Programs)
                };
                if let Some(dir) = programs {
                    let lnk = dir.join("AUTO-MAS.lnk");
                    self.replace(lnk, &exe, install_dir)?;
                }
            }
            if create_desktop {
                let desktop = if all_users {
                    known_folder(&FOLDERID_PublicDesktop)
                        .or_else(|| known_folder(&FOLDERID_Desktop))
                } else {
                    known_folder(&FOLDERID_Desktop)
                };
                if let Some(dir) = desktop {
                    let lnk = dir.join("AUTO-MAS.lnk");
                    self.replace(lnk, &exe, install_dir)?;
                }
            }
            Ok(())
        }

        fn replace(&mut self, path: PathBuf, exe: &Path, install_dir: &Path) -> Result<(), String> {
            let old = match fs::read(&path) {
                Ok(bytes) => Some(bytes),
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => None,
                Err(e) => return Err(format!("无法备份快捷方式 {}：{e}", path.display())),
            };
            self.originals.push((path.clone(), old));
            create_shortcut(&path, exe, install_dir, "AUTO-MAS")
        }
    }

    pub fn remove_shortcuts(install_dir: &Path) -> Result<(), String> {
        // Only remove shortcuts scoped to the registered installation being removed.
        let installed = install_dir.to_string_lossy();
        for (root, ids) in [
            (HKEY_CURRENT_USER, [&FOLDERID_Programs, &FOLDERID_Desktop]),
            (
                HKEY_LOCAL_MACHINE,
                [&FOLDERID_CommonPrograms, &FOLDERID_PublicDesktop],
            ),
        ] {
            if !read_reg_string(root, UNINSTALL_REG_SUBKEY, "InstallLocation")
                .is_some_and(|s| s.eq_ignore_ascii_case(&installed))
            {
                continue;
            }
            for path in ids.into_iter().filter_map(known_folder) {
                match fs::remove_file(path.join("AUTO-MAS.lnk")) {
                    Ok(()) => (),
                    Err(e) if e.kind() == std::io::ErrorKind::NotFound => (),
                    Err(e) => return Err(format!("无法删除快捷方式：{e}")),
                }
            }
        }
        Ok(())
    }

    fn encode_command(script: &str) -> String {
        use base64::{engine::general_purpose::STANDARD, Engine};
        STANDARD.encode(
            script
                .encode_utf16()
                .flat_map(u16::to_le_bytes)
                .collect::<Vec<_>>(),
        )
    }

    fn uninstall_payload(
        install_dir: &Path,
        all_users: bool,
        quiet: bool,
    ) -> Result<String, String> {
        use std::os::windows::ffi::OsStrExt;
        let quoted_dir = install_dir.to_string_lossy().replace('\'', "''");
        let ps_bool = |b| if b { "$true" } else { "$false" };
        let mut source = format!(
            "$target = '{quoted_dir}'; $machine = {}; $quiet = {};\n",
            ps_bool(all_users),
            ps_bool(quiet),
        );
        // Normalize only whitespace in our fixed scripts, not the target value.
        // The here-string carries C# declarations, whose leading indent is immaterial.
        for script in [
            include_str!("uninstall_preflight.ps1"),
            include_str!("uninstall.ps1"),
        ] {
            for line in script.lines() {
                source.push_str(line.trim_start_matches([' ', '\t']));
                source.push('\n');
            }
        }
        let payload = encode_command(&source);
        let launcher_overhead = windows_powershell()?.as_os_str().encode_wide().count()
            + " -NoProfile -NonInteractive -WindowStyle Hidden -EncodedCommand ".len()
            + 3; // executable quotes and final NUL
        if launcher_overhead + payload.len() > 32_767 {
            return Err("安装目录过长，无法安全登记卸载命令".into());
        }
        Ok(payload)
    }

    #[test]
    fn ordinary_uninstall_paths_fit_existing_command_transport() {
        // Allow both non-ASCII/non-BMP text and escaped apostrophes in ordinary paths.
        let dir = PathBuf::from(format!(r"C:\测试🦀\O'Brien\{}", "'".repeat(220)));
        for machine in [false, true] {
            for quiet in [false, true] {
                assert!(uninstall_payload(&dir, machine, quiet).is_ok());
            }
        }
        let oversized = PathBuf::from(format!(r"C:\{}", "x".repeat(32_767)));
        assert!(uninstall_payload(&oversized, true, true).is_err());
    }

    fn windows_powershell() -> Result<PathBuf, String> {
        let system_root =
            std::env::var("SystemRoot").map_err(|e| format!("无法定位 Windows PowerShell：{e}"))?;
        let powershell = Path::new(&system_root)
            .join("System32")
            .join("WindowsPowerShell")
            .join("v1.0")
            .join("powershell.exe");
        if !powershell.is_file() {
            return Err(format!(
                "Windows PowerShell 不存在：{}",
                powershell.display()
            ));
        }
        Ok(powershell)
    }

    #[test]
    fn powershell_uninstall_preflight_checks_only_the_target() {
        let fixture_root = std::env::temp_dir().join(format!(
            "mas-install-lock-test-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        fs::create_dir(&fixture_root).unwrap();
        let rust_lock_path = fixture_root.join(".auto-mas-install.lock");
        let rust_lock = fs::OpenOptions::new()
            .read(true)
            .write(true)
            .create_new(true)
            .open(&rust_lock_path)
            .unwrap();
        rust_lock.try_lock().unwrap();
        let use_fixture = format!(
            "$rustLockPath = '{}'",
            rust_lock_path.to_string_lossy().replace('\'', "''")
        );
        let script = [
            "$ErrorActionPreference = 'Stop'",
            include_str!("uninstall_preflight.ps1"),
            &use_fixture,
            r#"
$prefix = 'C:\Fixture\MAS\'
$foreign = [pscustomobject]@{ Name = 'AUTO-MAS.exe'; ExecutablePath = 'C:\Fixture\MAS-other\AUTO-MAS.exe' }
$unknownInterpreter = [pscustomobject]@{ Name = 'python.exe'; ExecutablePath = $null }
Assert-AutoMasProcessesStopped $prefix @()
Assert-AutoMasProcessesStopped $prefix @($foreign, $unknownInterpreter)
$blocked = @(
    [pscustomobject]@{ Name = 'AUTO-MAS.exe'; ExecutablePath = 'c:\fixture\mas\AUTO-MAS.exe' }
    [pscustomobject]@{ Name = 'python.exe'; ExecutablePath = 'C:\Fixture\MAS\runtime\python.exe' }
    [pscustomobject]@{ Name = 'uv.exe'; ExecutablePath = '\\?\C:\Fixture\MAS\runtime\uv.exe' }
    [pscustomobject]@{ Name = 'auto-mas-runtime.exe'; ExecutablePath = $null }
)
foreach ($process in $blocked) {
    $refused = $false
    try { Assert-AutoMasProcessesStopped $prefix @($process) }
    catch {
        if ($_.Exception.Message -notlike '*Uninstall was not started*') { throw }
        $refused = $true
    }
    if (-not $refused) { throw "Uninstall should have refused $($process.Name)" }
}
Initialize-AutoMasDirectoryLock
if (-not [AutoMasDirectoryLockNative]::IsPlainFile(0x80) -or
    [AutoMasDirectoryLockNative]::IsPlainFile(0x10) -or
    [AutoMasDirectoryLockNative]::IsPlainFile(0x400)) {
    throw 'Directory locks must accept only plain file attributes'
}
$refused = $false
try {
    $unexpected = Open-AutoMasDirectoryLock $rustLockPath
    $unexpected.Dispose()
} catch { $refused = $true }
if (-not $refused) { throw 'PowerShell must respect the Rust installer lock' }
$tempRoot = Split-Path -Parent $rustLockPath
Assert-AutoMasPlainInstallRoot $tempRoot
$missing = Join-Path $tempRoot 'missing'
Assert-AutoMasPlainInstallRoot $missing -AllowMissing
$refused = $false
try { Assert-AutoMasPlainInstallRoot $missing }
catch { $refused = $true }
if (-not $refused) { throw 'Must not continue if the locked directory is missing' }
$refused = $false
try {
    Assert-AutoMasPlainRootAttributes ([IO.FileAttributes]::Directory -bor [IO.FileAttributes]::ReparsePoint)
} catch { $refused = $true }
if (-not $refused) { throw 'Must refuse a reparse directory before any cleanup' }
$freeLockPath = Join-Path $tempRoot 'fixture-unused.lock'
[IO.File]::WriteAllText($freeLockPath, '')
$freeLock = Open-AutoMasDirectoryLock $freeLockPath -Retire
try {
    $failed = $false
    try {
        Complete-AutoMasLockedUninstall $freeLock { throw 'fixture cleanup did not finish' }
    } catch {
        if ($_.Exception.Message -ne 'fixture cleanup did not finish') { throw }
        $failed = $true
    }
    if (-not $failed -or -not (Test-Path -LiteralPath $freeLockPath)) {
        throw 'Incomplete cleanup must leave the lock file intact'
    }
} finally { $freeLock.Dispose() }
$freeLock = Open-AutoMasDirectoryLock $freeLockPath -Retire
try {
    Complete-AutoMasLockedUninstall $freeLock {
        if (-not (Test-Path -LiteralPath $freeLockPath)) { throw 'The lock is missing during cleanup' }
        $refused = $false
        try {
            $unexpected = Open-AutoMasDirectoryLock $freeLockPath
            $unexpected.Dispose()
        } catch { $refused = $true }
        if (-not $refused) { throw 'Cleanup ran without the directory lock' }
    }
} finally { $freeLock.Dispose() }
if (Test-Path -LiteralPath $freeLockPath) { throw 'Retired directory lock must vanish on release' }
$marker = Join-Path $tempRoot '.auto-mas-installing'
$handle = Open-AutoMasUninstallMarker $marker
try {
    if (-not (Test-Path -LiteralPath $marker)) { throw 'Startup must observe the open marker' }
    $refused = $false
    try {
        $unexpected = Open-AutoMasUninstallMarker $marker
        $unexpected.Dispose()
    } catch { $refused = $true }
    if (-not $refused) { throw 'Must refuse to replace an open marker' }
} finally { $handle.Dispose() }
if (Test-Path -LiteralPath $marker) { throw 'Marker must vanish when its handle closes' }
[IO.File]::WriteAllText($marker, 'v5.10.0')
$refused = $false
try {
    $unexpected = Open-AutoMasUninstallMarker $marker
    $unexpected.Dispose()
} catch { $refused = $true }
if (-not $refused -or [IO.File]::ReadAllText($marker) -ne 'v5.10.0') {
    throw 'Must preserve the installation recovery journal'
}
[IO.File]::Delete($marker)
"#,
        ]
        .join("\n");
        // The fixture now exceeds the command-line budget. Pass only the path
        // of this test-owned source to the short launcher.
        let fixture = fixture_root.join("preflight-fixture.ps1");
        fs::write(&fixture, script).unwrap();
        let run_fixture = format!(
            "& ([ScriptBlock]::Create([IO.File]::ReadAllText('{}')))",
            fixture.to_string_lossy().replace('\'', "''")
        );
        let output = std::process::Command::new(windows_powershell().unwrap())
            .args(["-NoProfile", "-NonInteractive", "-EncodedCommand"])
            .arg(encode_command(&run_fixture))
            .output();
        drop(rust_lock);
        fs::remove_dir_all(fixture_root).unwrap();
        let output = output.unwrap();
        assert!(
            output.status.success(),
            "PowerShell preflight failed: {}",
            String::from_utf8_lossy(&output.stderr)
        );
    }

    fn uninstall_command(all_users: bool, quiet: bool) -> Result<String, String> {
        let powershell = windows_powershell()?;
        let hive = if all_users { "HKLM:" } else { "HKCU:" };
        let value = if quiet {
            "QuietUninstallPayload"
        } else {
            "UninstallPayload"
        };
        let elevation = if all_users {
            r#"if (-not ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { $opts.Verb='RunAs' }"#
        } else {
            ""
        };
        // Keep the Apps & Features command short. The machine payload is read from
        // HKLM, not from an install-directory script that another user might edit.
        let launcher = format!(
            r#"
$ErrorActionPreference='Stop'
try {{
  $p=(Get-ItemProperty -LiteralPath '{hive}\{UNINSTALL_REG_SUBKEY}').{value}
  $opts=@{{}}
  {elevation}
  $child=Start-Process -FilePath (Join-Path $PSHOME 'powershell.exe') -ArgumentList "-NoProfile -NonInteractive -WindowStyle Hidden -EncodedCommand $p" @opts -Wait -PassThru
  exit $child.ExitCode
}} catch {{ [Console]::Error.WriteLine($_.Exception.Message); exit 1 }}
"#
        );
        Ok(format!(
            "\"{}\" -NoProfile -NonInteractive -WindowStyle Hidden -EncodedCommand {}",
            powershell.display(),
            encode_command(&launcher)
        ))
    }

    fn prior_value(hkey: HKEY, name: &str) -> Result<Option<(REG_VALUE_TYPE, Vec<u8>)>, String> {
        let mut typ = REG_VALUE_TYPE::default();
        let mut len = 0u32;
        let name = HSTRING::from(name);
        let status =
            unsafe { RegQueryValueExW(hkey, &name, None, Some(&mut typ), None, Some(&mut len)) };
        if status == ERROR_FILE_NOT_FOUND {
            return Ok(None);
        }
        status.ok().map_err(|e| e.to_string())?;
        let mut bytes = vec![0; len as usize];
        unsafe {
            RegQueryValueExW(
                hkey,
                &name,
                None,
                Some(&mut typ),
                Some(bytes.as_mut_ptr()),
                Some(&mut len),
            )
        }
        .ok()
        .map_err(|e| e.to_string())?;
        bytes.truncate(len as usize);
        Ok(Some((typ, bytes)))
    }

    fn set_reg_sz(hkey: HKEY, name: &str, value: &str) -> Result<(), String> {
        let wide = to_utf16_nul(value);
        let bytes: &[u8] =
            unsafe { std::slice::from_raw_parts(wide.as_ptr().cast::<u8>(), wide.len() * 2) };
        let status = unsafe { RegSetValueExW(hkey, &HSTRING::from(name), 0, REG_SZ, Some(bytes)) };
        if status.is_err() {
            return Err(format!("RegSetValueExW({name}) failed: {status:?}"));
        }
        Ok(())
    }

    fn set_reg_dword(hkey: HKEY, name: &str, value: u32) -> Result<(), String> {
        let bytes = value.to_le_bytes();
        let status =
            unsafe { RegSetValueExW(hkey, &HSTRING::from(name), 0, REG_DWORD, Some(&bytes)) };
        if status.is_err() {
            return Err(format!("RegSetValueExW({name}) failed: {status:?}"));
        }
        Ok(())
    }

    pub fn register_uninstall(
        install_dir: &Path,
        version: &str,
        estimated_size_kb: u32,
        all_users: bool,
    ) -> Result<(), String> {
        let root = if all_users {
            HKEY_LOCAL_MACHINE
        } else {
            HKEY_CURRENT_USER
        };
        let exe = install_dir.join("AUTO-MAS.exe");
        let uninstall_string = uninstall_command(all_users, false)?;
        let quiet_string = uninstall_command(all_users, true)?;
        let payload = uninstall_payload(install_dir, all_users, false)?;
        let quiet_payload = uninstall_payload(install_dir, all_users, true)?;

        unsafe {
            let mut hkey = HKEY::default();
            let mut disposition = REG_CREATE_KEY_DISPOSITION::default();
            let status = RegCreateKeyExW(
                root,
                &HSTRING::from(UNINSTALL_REG_SUBKEY),
                0,
                PCWSTR::null(),
                REG_OPTION_NON_VOLATILE,
                KEY_WRITE | KEY_READ,
                None,
                &mut hkey,
                Some(&mut disposition),
            );
            if status.is_err() {
                return Err(format!("RegCreateKeyExW failed: {status:?}"));
            }

            let mut originals = Vec::new();
            let res = (|| -> Result<(), String> {
                for name in [
                    "DisplayName",
                    "DisplayVersion",
                    "Publisher",
                    "URLInfoAbout",
                    "InstallLocation",
                    "DisplayIcon",
                    "UninstallString",
                    "QuietUninstallString",
                    "UninstallPayload",
                    "QuietUninstallPayload",
                    "EstimatedSize",
                    "NoModify",
                    "NoRepair",
                ] {
                    originals.push((name, prior_value(hkey, name)?));
                }
                set_reg_sz(hkey, "DisplayName", "AUTO-MAS")?;
                set_reg_sz(hkey, "DisplayVersion", version)?;
                set_reg_sz(hkey, "Publisher", "AUTO-MAS Team")?;
                set_reg_sz(hkey, "URLInfoAbout", "https://auto-mas.top/")?;
                set_reg_sz(hkey, "InstallLocation", &install_dir.to_string_lossy())?;
                set_reg_sz(hkey, "DisplayIcon", &exe.to_string_lossy())?;
                set_reg_sz(hkey, "UninstallPayload", &payload)?;
                set_reg_sz(hkey, "QuietUninstallPayload", &quiet_payload)?;
                set_reg_sz(hkey, "UninstallString", &uninstall_string)?;
                set_reg_sz(hkey, "QuietUninstallString", &quiet_string)?;
                set_reg_dword(hkey, "EstimatedSize", estimated_size_kb)?;
                set_reg_dword(hkey, "NoModify", 1)?;
                set_reg_dword(hkey, "NoRepair", 1)?;
                // Migrate only the installation with the same scope and directory.
                // Keep this inside the transaction so a cleanup failure restores
                // the new registration and allows the engine to restore old files.
                if registration_matches(root, LEGACY_INNO_UNINSTALL_SUBKEY, install_dir) {
                    let status = RegDeleteTreeW(root, &HSTRING::from(LEGACY_INNO_UNINSTALL_SUBKEY));
                    if status.is_err() && status != ERROR_FILE_NOT_FOUND {
                        return Err(format!("无法迁移旧版系统卸载项：{status:?}"));
                    }
                }
                Ok(())
            })();
            if let Err(err) = res {
                let mut failures = Vec::new();
                if disposition != REG_CREATED_NEW_KEY {
                    for (name, value) in originals {
                        let name = HSTRING::from(name);
                        let status = match value {
                            Some((typ, bytes)) => RegSetValueExW(hkey, &name, 0, typ, Some(&bytes)),
                            None => RegDeleteValueW(hkey, &name),
                        };
                        if status.is_err() && status != ERROR_FILE_NOT_FOUND {
                            failures.push(format!("{name}: {status:?}"));
                        }
                    }
                }
                let _ = RegCloseKey(hkey);
                if disposition == REG_CREATED_NEW_KEY {
                    let status = RegDeleteTreeW(root, &HSTRING::from(UNINSTALL_REG_SUBKEY));
                    if status.is_err() && status != ERROR_FILE_NOT_FOUND {
                        failures.push(format!("{status:?}"));
                    }
                }
                if failures.is_empty() {
                    return Err(err);
                }
                return Err(format!(
                    "{err}；系统卸载项回滚失败：{}",
                    failures.join("；")
                ));
            }
            let _ = RegCloseKey(hkey);
        }
        Ok(())
    }

    pub fn unregister_uninstall(install_dir: &Path) -> Result<(), String> {
        for hive in [HKEY_LOCAL_MACHINE, HKEY_CURRENT_USER] {
            for subkey in [UNINSTALL_REG_SUBKEY, LEGACY_INNO_UNINSTALL_SUBKEY] {
                if !registration_matches(hive, subkey, install_dir) {
                    continue;
                }
                let status = unsafe { RegDeleteTreeW(hive, &HSTRING::from(subkey)) };
                if status.is_err() && status != ERROR_FILE_NOT_FOUND {
                    return Err(format!("无法移除系统卸载项：{status:?}"));
                }
            }
        }
        Ok(())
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

    pub fn relaunch_elevated_and_wait(_args: &str) -> Result<u32, String> {
        Err("elevation is only supported on Windows".to_string())
    }

    pub fn has_machine_install_at(_: &Path) -> bool {
        false
    }

    pub fn registered_version(_dir: &Path) -> Option<String> {
        None
    }
    pub fn wait_for_exit(_dir: &Path, _wait: bool) -> Result<(), String> {
        Ok(())
    }

    pub fn read_existing_install_location() -> Option<PathBuf> {
        None
    }

    pub fn pick_folder_dialog() -> Option<PathBuf> {
        None
    }

    pub fn ensure_uninstall_idle(_install_dir: &Path) -> Result<(), String> {
        Ok(())
    }

    pub fn open_uninstall_start_marker(_marker: &Path) -> std::io::Result<Option<fs::File>> {
        // The packaged launcher/installGuard is Windows-only.
        Ok(None)
    }

    pub fn delete_file_on_last_close(path: &Path) -> std::io::Result<()> {
        fs::remove_file(path)
    }

    impl ShortcutChanges {
        pub fn install(&mut self, _: &Path, _: bool, _: bool, _: bool) -> Result<(), String> {
            Ok(())
        }
    }
    pub fn remove_shortcuts(_: &Path) -> Result<(), String> {
        Ok(())
    }
    pub fn register_uninstall(_: &Path, _: &str, _: u32, _: bool) -> Result<(), String> {
        Ok(())
    }
    pub fn unregister_uninstall(_: &Path) -> Result<(), String> {
        Ok(())
    }

    pub fn launch_installed_app(_exe_path: &Path) -> Result<(), String> {
        Ok(())
    }

    pub fn show_message_box(_title: &str, _text: &str, _is_error: bool) {}
}

pub use imp::*;

// Internal child-to-parent success signal: install succeeded and the user
// requested launch. Only the original process starts the application.
const INSTALLED_AND_REQUESTED_LAUNCH: u8 = 10;

fn finish_install_with(
    launch_path: Option<&Path>,
    defer_launch: bool,
    launch: impl FnOnce(&Path),
) -> u8 {
    match (launch_path, defer_launch) {
        (Some(_), true) => INSTALLED_AND_REQUESTED_LAUNCH,
        (Some(path), false) => {
            launch(path);
            0
        }
        (None, _) => 0,
    }
}

pub fn finish_install(launch_path: Option<&Path>, defer_launch: bool) -> u8 {
    finish_install_with(launch_path, defer_launch, |path| {
        let _ = launch_installed_app(path);
    })
}

pub fn finish_elevated_install(child_code: u32, launch_path: Option<&Path>) -> u32 {
    finish_elevated_install_with(child_code, launch_path, |path| {
        let _ = launch_installed_app(path);
    })
}

fn finish_elevated_install_with(
    child_code: u32,
    launch_path: Option<&Path>,
    launch: impl FnOnce(&Path),
) -> u32 {
    if child_code == u32::from(INSTALLED_AND_REQUESTED_LAUNCH) {
        u32::from(finish_install_with(launch_path, false, launch))
    } else {
        child_code
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_deferred_success_launches_in_original_process() {
        let exe = Path::new("AUTO-MAS.exe");
        let request = finish_install_with(Some(exe), true, |_| panic!("child launched app"));
        let mut launched = None;
        let code = finish_elevated_install_with(u32::from(request), Some(exe), |path| {
            launched = Some(path.to_path_buf());
        });
        assert_eq!(code, 0);
        assert_eq!(launched.as_deref(), Some(exe));

        for code in [0, 1, 2, 5] {
            assert_eq!(
                finish_elevated_install_with(code, Some(exe), |_| panic!("unexpected launch")),
                code
            );
        }
        assert_eq!(
            finish_install_with(None, true, |_| panic!("unexpected launch")),
            0
        );
        assert_eq!(
            finish_elevated_install_with(u32::from(request), None, |_| panic!("launch disabled")),
            0
        );
    }
}
