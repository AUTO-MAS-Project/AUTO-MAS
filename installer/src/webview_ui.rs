use std::borrow::Cow;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};

use include_dir::{include_dir, Dir};
use serde::Deserialize;
use serde_json::json;
use tao::dpi::LogicalSize;
use tao::event::{Event, WindowEvent};
use tao::event_loop::{ControlFlow, EventLoopBuilder};
use tao::platform::windows::WindowExtWindows;
use tao::window::WindowBuilder;
use windows::Win32::Foundation::HWND;
use windows::Win32::UI::WindowsAndMessaging::{SetForegroundWindow, ShowWindow, SW_SHOWNORMAL};
use wry::http::{header::CONTENT_TYPE, Response};
use wry::WebViewBuilder;

use crate::cli::{CliOptions, InstallMode};
use crate::engine::{self, InstallEvent, InstallRequest};
use crate::pe_payload::EmbeddedPayload;
use crate::windows_ops;
use crate::LICENSE_TEXT;

static UI_ASSETS: Dir<'_> = include_dir!("$CARGO_MANIFEST_DIR/ui");

#[derive(Debug)]
enum UserEvent {
    SendToJs(String),
    Exit {
        launch_path: Option<PathBuf>,
    },
    ElevateAndWait {
        args: String,
        launch_path: Option<PathBuf>,
    },
    ElevatedFinished {
        result: Result<u32, String>,
        launch_path: Option<PathBuf>,
    },
    OperationFinished {
        message: String,
        code: i32,
    },
    CloseRequested,
}

#[derive(Debug, Deserialize)]
#[serde(tag = "cmd", rename_all = "camelCase")]
enum HostCommand {
    Ready,
    #[serde(rename_all = "camelCase")]
    PickDir {
        #[allow(dead_code)]
        current_dir: Option<String>,
    },
    #[serde(rename_all = "camelCase")]
    ProbeDir {
        install_dir: String,
    },
    #[serde(rename_all = "camelCase")]
    StartInstall {
        install_dir: String,
        create_desktop_icon: bool,
        create_start_menu: bool,
        launch_after_finish: bool,
        force_close_running: bool,
        install_mode: Option<InstallMode>,
    },
    Cancel,
    #[serde(rename_all = "camelCase")]
    Finish {
        launch: bool,
    },
    #[serde(rename_all = "camelCase")]
    StartUninstall {
        install_dir: String,
        remove_user_data: bool,
    },
    Close,
}

fn content_type_for(path: &str) -> &'static str {
    match Path::new(path).extension().and_then(|e| e.to_str()) {
        Some("html") => "text/html; charset=utf-8",
        Some("css") => "text/css; charset=utf-8",
        Some("js") => "application/javascript; charset=utf-8",
        Some("json") => "application/json; charset=utf-8",
        Some("webp") => "image/webp",
        Some("png") => "image/png",
        Some("svg") => "image/svg+xml",
        _ => "application/octet-stream",
    }
}

pub fn run_webview_ui(
    exe_path: PathBuf,
    embedded: Option<EmbeddedPayload>,
    cli: CliOptions,
    initial_dir: PathBuf,
    guard: &mut Option<windows_ops::SingleInstanceGuard>,
) -> Result<(), String> {
    let event_loop = EventLoopBuilder::<UserEvent>::with_user_event().build();
    let proxy = event_loop.create_proxy();

    let title = if cli.uninstall {
        "AUTO-MAS Uninstall"
    } else {
        "AUTO-MAS Setup"
    };

    let window = WindowBuilder::new()
        .with_title(title)
        .with_inner_size(LogicalSize::new(680.0, 588.0))
        .with_resizable(false)
        .with_visible(true)
        .build(&event_loop)
        .map_err(|e| format!("failed to create installer window: {e}"))?;

    // Explicitly show window even if parent spawned us with STARTF_USESHOWWINDOW = SW_HIDE (/SILENT auto-update).
    unsafe {
        let hwnd = HWND(window.hwnd() as *mut std::ffi::c_void);
        let _ = ShowWindow(hwnd, SW_SHOWNORMAL);
        let _ = SetForegroundWindow(hwnd);
    }

    let cancel_flag = Arc::new(AtomicBool::new(false));
    let busy_flag = Arc::new(AtomicBool::new(false));
    let last_installed_exe = Arc::new(Mutex::new(Option::<PathBuf>::None));

    let effective_mode = if cli.incremental_override {
        InstallMode::Incremental
    } else {
        embedded
            .as_ref()
            .map(|e| e.manifest.install_mode)
            .unwrap_or(InstallMode::Full)
    };

    let ipc_proxy = proxy.clone();
    let ipc_exe = exe_path.clone();
    let ipc_embedded = embedded.clone();
    let ipc_cli = cli.clone();
    let ipc_initial_dir = initial_dir.clone();
    let ipc_cancel = cancel_flag.clone();
    let ipc_busy = busy_flag.clone();
    let ipc_last_exe = last_installed_exe.clone();

    let webview = WebViewBuilder::new()
        .with_custom_protocol("mas-setup".into(), move |_id, request| {
            let raw_path = request.uri().path().trim_start_matches('/');
            let rel = if raw_path.is_empty() {
                "index.html"
            } else {
                raw_path
            };
            if let Some(file) = UI_ASSETS.get_file(rel) {
                Response::builder()
                    .status(200)
                    .header(CONTENT_TYPE, content_type_for(rel))
                    .body(Cow::Borrowed(file.contents()))
                    .unwrap()
            } else {
                Response::builder()
                    .status(404)
                    .header(CONTENT_TYPE, "text/plain; charset=utf-8")
                    .body(Cow::Borrowed(b"Not Found".as_slice()))
                    .unwrap()
            }
        })
        .with_ipc_handler(move |request| {
            let Ok(cmd) = serde_json::from_str::<HostCommand>(request.body()) else {
                return;
            };
            match cmd {
                HostCommand::Ready => {
                    let existing = windows_ops::detect_existing_install(&ipc_initial_dir);
                    let version = ipc_embedded
                        .as_ref()
                        .map(|e| e.manifest.version.clone())
                        .unwrap_or_else(|| "v0.0.0".to_string());
                    let payload_bytes = ipc_embedded
                        .as_ref()
                        .map(|e| e.manifest.total_bytes)
                        .unwrap_or(0);
                    let file_count = ipc_embedded
                        .as_ref()
                        .map(|e| e.manifest.file_count)
                        .unwrap_or(0);
                    let init_payload = json!({
                        "type": "init",
                        "lang": ipc_cli.language.as_code(),
                        "version": version,
                        "licenseText": LICENSE_TEXT,
                        "installDir": ipc_initial_dir.to_string_lossy(),
                        "existingInstallDetected": existing,
                        "payloadBytes": payload_bytes,
                        "fileCount": file_count,
                        "silent": ipc_cli.silent,
                        "resumeInstall": ipc_cli.defer_launch_to_parent,
                        "noCancel": ipc_cli.no_cancel,
                        "uninstallMode": ipc_cli.uninstall,
                        "installMode": effective_mode,
                        "createDesktopIcon": ipc_cli.create_desktop_icon,
                        "createStartMenu": ipc_cli.create_start_menu,
                        "forceCloseRunning": ipc_cli.force_close_applications || existing,
                        "launchAfterFinish": !ipc_cli.no_launch && !ipc_cli.skip_default_launch,
                    });
                    let _ = ipc_proxy.send_event(UserEvent::SendToJs(init_payload.to_string()));
                }
                HostCommand::PickDir { .. } => {
                    let proxy2 = ipc_proxy.clone();
                    std::thread::spawn(move || {
                        if let Some(selected) = windows_ops::pick_folder_dialog() {
                            let existing = windows_ops::detect_existing_install(&selected);
                            let msg = json!({
                                "type": "dirSelected",
                                "path": selected.to_string_lossy(),
                                "existingInstallDetected": existing,
                            });
                            let _ = proxy2.send_event(UserEvent::SendToJs(msg.to_string()));
                        }
                    });
                }
                HostCommand::ProbeDir { install_dir } => {
                    let existing = windows_ops::detect_existing_install(Path::new(&install_dir));
                    let msg = json!({
                        "type": "dirProbed",
                        "existingInstallDetected": existing,
                    });
                    let _ = ipc_proxy.send_event(UserEvent::SendToJs(msg.to_string()));
                }
                HostCommand::StartInstall {
                    install_dir,
                    create_desktop_icon,
                    create_start_menu,
                    launch_after_finish,
                    force_close_running,
                    install_mode,
                } => {
                    if ipc_busy.swap(true, Ordering::SeqCst) {
                        return;
                    }
                    let target_path =
                        match engine::validate_safe_install_dir(Path::new(install_dir.trim())) {
                            Ok(path) => path,
                            Err(err) => {
                                let _ = ipc_proxy.send_event(UserEvent::OperationFinished {
                                    message: json!({"type": "failed", "error": err}).to_string(),
                                    code: 1,
                                });
                                return;
                            }
                        };
                    if windows_ops::needs_elevation(&target_path) {
                        let mut elevated_cli = ipc_cli.clone();
                        elevated_cli.defer_launch_to_parent = true;
                        elevated_cli.skip_default_launch = !launch_after_finish;
                        elevated_cli.force_close_applications = force_close_running;
                        elevated_cli.create_desktop_icon = create_desktop_icon;
                        elevated_cli.create_start_menu = create_start_menu;
                        if install_mode == Some(InstallMode::Incremental) {
                            elevated_cli.incremental_override = true;
                        }
                        let args = elevated_cli.to_windows_cmdline(Some(&target_path));
                        let launch_path =
                            (!ipc_cli.no_launch).then(|| target_path.join("AUTO-MAS.exe"));
                        let _ =
                            ipc_proxy.send_event(UserEvent::ElevateAndWait { args, launch_path });
                        return;
                    }

                    let Some(payload) = ipc_embedded.clone() else {
                        let msg = json!({
                            "type": "failed",
                            "error": "安装包中未找到内嵌程序数据，请重新下载完整安装程序。",
                        });
                        let _ = ipc_proxy.send_event(UserEvent::OperationFinished {
                            message: msg.to_string(),
                            code: 1,
                        });
                        return;
                    };

                    ipc_cancel.store(false, Ordering::SeqCst);
                    let proxy2 = ipc_proxy.clone();
                    let exe2 = ipc_exe.clone();
                    let cancel2 = ipc_cancel.clone();
                    let last_exe2 = ipc_last_exe.clone();
                    let chosen_mode = install_mode.unwrap_or(effective_mode);
                    let operation_id = ipc_cli.operation_id.clone();

                    std::thread::spawn(move || {
                        let req = InstallRequest {
                            operation_id,
                            install_dir: target_path,
                            create_desktop_icon,
                            create_start_menu,
                            force_close_running,
                            register_uninstall: true,
                            install_mode: chosen_mode,
                        };
                        let res = engine::run_install(&exe2, &payload, &req, &cancel2, |ev| {
                            // Emit completion only once the worker has returned and published the launch path.
                            if matches!(ev, InstallEvent::Progress { .. }) {
                                if let Ok(text) = serde_json::to_string(&ev) {
                                    let _ = proxy2.send_event(UserEvent::SendToJs(text));
                                }
                            }
                        });
                        let (event, code) = match res {
                            Ok(done) => {
                                if let Ok(mut guard) = last_exe2.lock() {
                                    *guard = Some(PathBuf::from(&done.executable_path));
                                }
                                (
                                    InstallEvent::Completed {
                                        install_dir: done.install_dir.clone(),
                                        result: done,
                                    },
                                    0,
                                )
                            }
                            Err(err) if err == "cancelled" => (InstallEvent::Cancelled, 2),
                            Err(err) => (InstallEvent::Failed { error: err }, 1),
                        };
                        let msg = serde_json::to_string(&event).unwrap_or_else(|_| {
                            r#"{"type":"failed","error":"Install failed"}"#.into()
                        });
                        let _ =
                            proxy2.send_event(UserEvent::OperationFinished { message: msg, code });
                    });
                }
                HostCommand::Cancel => {
                    if !ipc_cli.no_cancel {
                        ipc_cancel.store(true, Ordering::SeqCst);
                    }
                }
                HostCommand::Finish { launch } => {
                    let launch_path = if launch && !ipc_cli.no_launch {
                        ipc_last_exe.lock().ok().and_then(|g| g.clone())
                    } else {
                        None
                    };
                    let _ = ipc_proxy.send_event(UserEvent::Exit { launch_path });
                }
                HostCommand::StartUninstall {
                    install_dir,
                    remove_user_data,
                } => {
                    if ipc_busy.swap(true, Ordering::SeqCst) {
                        return;
                    }
                    let target = PathBuf::from(install_dir.trim());
                    let proxy2 = ipc_proxy.clone();
                    std::thread::spawn(move || {
                        let res = engine::run_uninstall(&target, remove_user_data);
                        let code = if res.is_ok() { 0 } else { 1 };
                        let msg = match res {
                            Ok(()) => json!({ "type": "uninstallResult", "success": true }),
                            Err(err) => json!({
                                "type": "uninstallResult",
                                "success": false,
                                "error": err,
                            }),
                        };
                        let _ = proxy2.send_event(UserEvent::OperationFinished {
                            message: msg.to_string(),
                            code,
                        });
                    });
                }
                HostCommand::Close => {
                    let _ = ipc_proxy.send_event(UserEvent::CloseRequested);
                }
            }
        })
        .with_url("http://mas-setup.localhost/index.html")
        .build(&window)
        .map_err(|e| format!("WebView2 unavailable: {e}"))?;

    let no_cancel = cli.no_cancel;
    let defer_launch = cli.defer_launch_to_parent;
    let mut instance = guard.take();
    let mut close_pending = false;
    let mut handing_off = false;
    let mut exit_code = 2; // closing before any successful operation is not success
    event_loop.run(move |event, _, control_flow| {
        *control_flow = ControlFlow::Wait;
        let send_to_js = |payload: &str| {
            let _ = webview.evaluate_script(&format!("window.__masInstallerReceive({payload});"));
        };
        match event {
            Event::WindowEvent {
                event: WindowEvent::CloseRequested,
                ..
            }
            | Event::UserEvent(UserEvent::CloseRequested) => {
                if busy_flag.load(Ordering::SeqCst) {
                    if !no_cancel && !handing_off {
                        close_pending = true;
                        cancel_flag.store(true, Ordering::SeqCst);
                    }
                } else {
                    *control_flow = ControlFlow::ExitWithCode(exit_code);
                }
            }
            Event::UserEvent(UserEvent::SendToJs(payload)) => send_to_js(&payload),
            Event::UserEvent(UserEvent::OperationFinished { message, code }) => {
                exit_code = code;
                busy_flag.store(false, Ordering::SeqCst);
                if close_pending {
                    *control_flow = ControlFlow::ExitWithCode(exit_code);
                } else {
                    send_to_js(&message);
                }
            }
            Event::UserEvent(UserEvent::ElevateAndWait { args, launch_path }) => {
                handing_off = true;
                drop(instance.take());
                window.set_visible(false);
                let proxy = proxy.clone();
                std::thread::spawn(move || {
                    let result = windows_ops::relaunch_elevated_and_wait(&args);
                    let _ = proxy.send_event(UserEvent::ElevatedFinished {
                        result,
                        launch_path,
                    });
                });
            }
            Event::UserEvent(UserEvent::ElevatedFinished {
                result,
                launch_path,
            }) => match result {
                Ok(code) => {
                    let code = windows_ops::finish_elevated_install(code, launch_path.as_deref());
                    *control_flow = ControlFlow::ExitWithCode(code as i32);
                }
                Err(err) => {
                    handing_off = false;
                    exit_code = 5;
                    match windows_ops::acquire_single_instance_mutex() {
                        Ok(new_guard) => instance = Some(new_guard),
                        Err(lock_err) => {
                            windows_ops::show_message_box("AUTO-MAS Setup", &lock_err, true);
                            *control_flow = ControlFlow::ExitWithCode(exit_code);
                            return;
                        }
                    }
                    busy_flag.store(false, Ordering::SeqCst);
                    window.set_visible(true);
                    send_to_js(&json!({"type": "failed", "error": err}).to_string());
                }
            },
            Event::UserEvent(UserEvent::Exit { launch_path }) => {
                if busy_flag.load(Ordering::SeqCst) {
                    return;
                }
                if exit_code == 0 {
                    drop(instance.take());
                    exit_code = i32::from(windows_ops::finish_install(
                        launch_path.as_deref(),
                        defer_launch,
                    ));
                }
                *control_flow = ControlFlow::ExitWithCode(exit_code);
            }
            _ => {}
        }
    });
}
