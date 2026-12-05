pub mod cli;
pub mod engine;
pub mod pe_payload;
pub mod windows_ops;

#[cfg(windows)]
pub mod webview_ui;

pub const LICENSE_TEXT: &str = include_str!("../../LICENSE");
