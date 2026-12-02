#![cfg_attr(all(windows, not(test)), windows_subsystem = "windows")]

use std::path::PathBuf;
use std::process::ExitCode;
use std::sync::atomic::AtomicBool;

use auto_mas_installer::cli::{CliOptions, InstallMode};
use auto_mas_installer::engine::{self, InstallRequest};
use auto_mas_installer::pe_payload;
use auto_mas_installer::windows_ops;

fn main() -> ExitCode {
    let cli = CliOptions::parse(std::env::args().skip(1));
    let mut mutex_guard = match windows_ops::acquire_single_instance_mutex() {
        Ok(guard) => Some(guard),
        Err(err) => {
            if !cli.very_silent {
                windows_ops::show_message_box("AUTO-MAS Setup", &err, true);
            }
            return ExitCode::from(2);
        }
    };

    let exe_path = match std::env::current_exe() {
        Ok(p) => p,
        Err(err) => {
            if !cli.very_silent {
                windows_ops::show_message_box("AUTO-MAS Setup", &err.to_string(), true);
            }
            return ExitCode::from(1);
        }
    };

    let install_dir = cli
        .dir
        .clone()
        .unwrap_or_else(windows_ops::default_install_dir);

    if cli.uninstall
        && !windows_ops::can_write_directory(&install_dir)
        && !windows_ops::is_elevated()
    {
        return elevate(&cli, &install_dir, &mut mutex_guard);
    }

    // Headless /VERYSILENT uninstall path
    if cli.uninstall && cli.very_silent {
        return match engine::run_uninstall(&install_dir, !cli.keep_user_data) {
            Ok(()) => ExitCode::SUCCESS,
            Err(_) => ExitCode::from(1),
        };
    }

    let embedded = pe_payload::read_embedded_payload(&exe_path).ok();

    // Headless /VERYSILENT install path (zero GUI / WebView2 required)
    if cli.very_silent {
        return run_headless_install(&exe_path, embedded, &cli, &install_dir, &mut mutex_guard);
    }

    // Standard GUI & /SILENT progress wizard using WebView2 (with headless fallback if WebView2 is absent)
    #[cfg(windows)]
    {
        if let Err(webview_err) = auto_mas_installer::webview_ui::run_webview_ui(
            exe_path.clone(),
            embedded.clone(),
            cli.clone(),
            install_dir.clone(),
            &mut mutex_guard,
        ) {
            if (cli.silent || cli.defer_launch_to_parent) && !cli.uninstall {
                return run_headless_install(
                    &exe_path,
                    embedded,
                    &cli,
                    &install_dir,
                    &mut mutex_guard,
                );
            }
            windows_ops::show_message_box(
                "AUTO-MAS Setup",
                &format!(
                    "无法初始化 WebView2 图形界面（{webview_err}）。\n\
                     请安装 Microsoft Edge WebView2 Runtime，或使用 /VERYSILENT /DIR=... 参数静默安装。"
                ),
                true,
            );
            return ExitCode::from(1);
        }
        ExitCode::SUCCESS
    }

    #[cfg(not(windows))]
    {
        run_headless_install(&exe_path, embedded, &cli, &install_dir, &mut mutex_guard)
    }
}

fn elevate(
    cli: &CliOptions,
    install_dir: &std::path::Path,
    guard: &mut Option<windows_ops::SingleInstanceGuard>,
) -> ExitCode {
    let dir = match engine::validate_safe_install_dir(install_dir) {
        Ok(dir) => dir,
        Err(err) => {
            if !cli.very_silent {
                windows_ops::show_message_box("AUTO-MAS Setup", &err, true);
            }
            return ExitCode::from(1);
        }
    };
    // Parent performs no installation during handoff. The elevated child takes the
    // normal installer lock, and the original PID stays alive until it finishes.
    drop(guard.take());
    let mut child = cli.clone();
    child.defer_launch_to_parent = !child.uninstall;
    let app = dir.join("AUTO-MAS.exe");
    let launch_path =
        (!cli.uninstall && !cli.no_launch && !cli.very_silent).then_some(app.as_path());
    match windows_ops::relaunch_elevated_and_wait(&child.to_windows_cmdline(Some(&dir))) {
        Ok(code) => {
            let code = windows_ops::finish_elevated_install(code, launch_path);
            ExitCode::from(u8::try_from(code).unwrap_or(1))
        }
        Err(err) => {
            if !cli.very_silent {
                windows_ops::show_message_box("AUTO-MAS Setup", &err, true);
            }
            ExitCode::from(5)
        }
    }
}

fn run_headless_install(
    exe_path: &PathBuf,
    embedded: Option<pe_payload::EmbeddedPayload>,
    cli: &CliOptions,
    install_dir: &PathBuf,
    guard: &mut Option<windows_ops::SingleInstanceGuard>,
) -> ExitCode {
    let Some(payload) = embedded else {
        if !cli.very_silent {
            windows_ops::show_message_box("AUTO-MAS Setup", "安装包中未找到内嵌程序数据。", true);
        }
        return ExitCode::from(1);
    };

    if !windows_ops::can_write_directory(install_dir) && !windows_ops::is_elevated() {
        return elevate(cli, install_dir, guard);
    }

    let install_mode = if cli.incremental_override {
        InstallMode::Incremental
    } else {
        payload.manifest.install_mode
    };
    let req = InstallRequest {
        install_dir: install_dir.clone(),
        create_desktop_icon: cli.create_desktop_icon,
        create_start_menu: cli.create_start_menu,
        force_close_running: cli.force_close_applications
            || windows_ops::detect_existing_install(install_dir),
        register_uninstall: true,
        install_mode,
    };
    let cancel = AtomicBool::new(false);
    match engine::run_install(exe_path, &payload, &req, &cancel, |_| {}) {
        Ok(result) => {
            let launch = (!cli.no_launch && !cli.very_silent && !cli.skip_default_launch)
                .then(|| std::path::Path::new(&result.executable_path));
            ExitCode::from(windows_ops::finish_install(
                launch,
                cli.defer_launch_to_parent,
            ))
        }
        Err(err) => {
            if !cli.very_silent {
                windows_ops::show_message_box("AUTO-MAS Setup", &err, true);
            }
            ExitCode::from(1)
        }
    }
}
