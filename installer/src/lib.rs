pub mod cli;
pub mod engine;
mod handoff;
pub mod pe_payload;
pub mod windows_ops;

#[cfg(windows)]
pub mod webview_ui;

pub const LICENSE_TEXT: &str = include_str!("../../LICENSE");
