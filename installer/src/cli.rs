use std::path::PathBuf;

use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum InstallMode {
    Full,
    Incremental,
}

impl Default for InstallMode {
    fn default() -> Self {
        Self::Full
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Language {
    Zh,
    En,
}

impl Language {
    pub fn as_code(self) -> &'static str {
        match self {
            Self::Zh => "zh",
            Self::En => "en",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CliOptions {
    pub silent: bool,
    pub very_silent: bool,
    pub no_cancel: bool,
    pub wait_for_exit: bool,
    pub language: Language,
    pub dir: Option<PathBuf>,
    pub operation_id: Option<String>,
    pub uninstall: bool,
    pub keep_user_data: bool,
    pub no_launch: bool,
    pub defer_launch_to_parent: bool,
    pub skip_default_launch: bool,
    pub incremental_override: bool,
    pub create_desktop_icon: bool,
    pub create_start_menu: bool,
}

impl Default for CliOptions {
    fn default() -> Self {
        Self {
            silent: false,
            very_silent: false,
            no_cancel: false,
            wait_for_exit: false,
            language: Language::Zh,
            dir: None,
            operation_id: None,
            uninstall: false,
            keep_user_data: false,
            no_launch: false,
            defer_launch_to_parent: false,
            skip_default_launch: false,
            incremental_override: false,
            create_desktop_icon: false,
            create_start_menu: true,
        }
    }
}

impl CliOptions {
    /// Parse Inno-Setup-compatible installer flags plus AUTO-MAS extensions.
    pub fn parse<I, S>(args: I) -> Self
    where
        I: IntoIterator<Item = S>,
        S: AsRef<str>,
    {
        let mut opts = Self::default();
        for raw in args {
            let arg = raw.as_ref().trim();
            if arg.is_empty() {
                continue;
            }
            let normalized = arg.trim_start_matches('/').trim_start_matches('-');
            let upper = normalized.to_ascii_uppercase();

            if upper == "SP-" || upper == "SP" {
                continue;
            } else if upper == "SILENT" {
                opts.silent = true;
            } else if upper == "VERYSILENT" {
                opts.silent = true;
                opts.very_silent = true;
            } else if upper == "NOCANCEL" {
                opts.no_cancel = true;
            } else if upper == "WAITFOREXIT" || upper == "FORCECLOSEAPPLICATIONS" {
                // 兼容旧客户端的 Inno 参数。只等待正常退出，不强制终止业务。
                opts.wait_for_exit = true;
            } else if upper == "UNINSTALL" {
                opts.uninstall = true;
            } else if upper == "KEEP_USERDATA" || upper == "KEEPUSERDATA" {
                opts.keep_user_data = true;
            } else if upper == "NO_LAUNCH" || upper == "NOLAUNCH" {
                opts.no_launch = true;
            } else if upper == "HANDOFF_DEFER_LAUNCH" {
                opts.defer_launch_to_parent = true;
            } else if upper == "HANDOFF_SKIP_LAUNCH_DEFAULT" {
                opts.skip_default_launch = true;
            } else if upper == "DESKTOP_ICON" {
                opts.create_desktop_icon = true;
            } else if upper == "NO_START_MENU" {
                opts.create_start_menu = false;
            } else if upper == "INCREMENTAL" {
                opts.incremental_override = true;
            } else if let Some(val) = strip_prefix_ignore_ascii_case(normalized, "LANG=") {
                let lang = val.trim().trim_matches('"').to_ascii_lowercase();
                if lang.starts_with("en") {
                    opts.language = Language::En;
                } else {
                    opts.language = Language::Zh;
                }
            } else if let Some(val) = strip_prefix_ignore_ascii_case(normalized, "OPERATION_ID=") {
                opts.operation_id = Some(val.to_string());
            } else if let Some(val) = strip_prefix_ignore_ascii_case(normalized, "DIR=") {
                let cleaned = val.trim().trim_matches('"').trim();
                if !cleaned.is_empty() {
                    opts.dir = Some(PathBuf::from(cleaned));
                }
            }
        }
        opts
    }

    /// Re-serialize options as Windows command-line arguments when self-elevating.
    pub fn to_windows_cmdline(&self, override_dir: Option<&PathBuf>) -> String {
        let mut parts = Vec::<String>::new();
        parts.push("/SP-".to_string());
        if let Some(id) = &self.operation_id {
            // 不把未校验的用户参数重新拼进提权命令行。
            let safe = if crate::handoff::valid_id(id) {
                id.as_str()
            } else {
                "invalid"
            };
            parts.push(format!("/OPERATION_ID={safe}"));
        }
        if self.very_silent {
            parts.push("/VERYSILENT".to_string());
        } else if self.silent {
            parts.push("/SILENT".to_string());
        }
        if self.no_cancel {
            parts.push("/NOCANCEL".to_string());
        }
        if self.wait_for_exit {
            parts.push("/WAITFOREXIT".to_string());
        }
        if self.uninstall {
            parts.push("/UNINSTALL".to_string());
        }
        if self.keep_user_data {
            parts.push("/KEEP_USERDATA".to_string());
        }
        if self.no_launch {
            parts.push("/NO_LAUNCH".to_string());
        }
        if self.defer_launch_to_parent {
            parts.push("/HANDOFF_DEFER_LAUNCH".into());
        }
        if self.skip_default_launch {
            parts.push("/HANDOFF_SKIP_LAUNCH_DEFAULT".into());
        }
        if self.create_desktop_icon {
            parts.push("/DESKTOP_ICON".into());
        }
        if !self.create_start_menu {
            parts.push("/NO_START_MENU".into());
        }
        if self.incremental_override {
            parts.push("/INCREMENTAL".to_string());
        }
        parts.push(match self.language {
            Language::Zh => "/LANG=Chinese".to_string(),
            Language::En => "/LANG=English".to_string(),
        });
        if let Some(dir) = override_dir.or(self.dir.as_ref()) {
            let escaped = dir.to_string_lossy().replace('"', "");
            parts.push(format!("\"/DIR={escaped}\""));
        }
        parts.join(" ")
    }
}

fn strip_prefix_ignore_ascii_case<'a>(input: &'a str, prefix: &str) -> Option<&'a str> {
    if input.len() < prefix.len() {
        return None;
    }
    let head = input.get(..prefix.len())?;
    if head.eq_ignore_ascii_case(prefix) {
        input.get(prefix.len()..)
    } else {
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn elevation_round_trips_only_canonical_operation_ids() {
        let id = "01K9T1S000B2C3D4E5F6G7H8J9";
        let options = CliOptions::parse([format!("/OPERATION_ID={id}")]);
        let cmdline = options.to_windows_cmdline(None);
        assert_eq!(
            CliOptions::parse(cmdline.split_whitespace())
                .operation_id
                .as_deref(),
            Some(id)
        );
        let invalid = CliOptions::parse(["/OPERATION_ID=x /UNINSTALL"]);
        let args = invalid.to_windows_cmdline(None);
        assert!(!args.contains("/UNINSTALL"));
        assert!(args.contains("OPERATION_ID=invalid"));
    }

    #[test]
    fn parses_app_update_service_inno_arguments() {
        let opts = CliOptions::parse([
            "/SP-",
            "/SILENT",
            "/NOCANCEL",
            "/FORCECLOSEAPPLICATIONS",
            "/LANG=Chinese",
            r"/DIR=C:\Program Files\AUTO-MAS",
        ]);
        assert!(opts.silent);
        assert!(!opts.very_silent);
        assert!(opts.no_cancel);
        assert!(opts.wait_for_exit);
        assert_eq!(opts.language, Language::Zh);
        assert_eq!(opts.dir, Some(PathBuf::from(r"C:\Program Files\AUTO-MAS")));
        assert!(!opts.uninstall);
        assert!(!opts.incremental_override);
    }

    #[test]
    fn elevation_preserves_selected_shortcuts_and_update_flags() {
        let options = CliOptions::parse([
            "/SILENT",
            "/NOCANCEL",
            "/WAITFOREXIT",
            "/DESKTOP_ICON",
            "/NO_START_MENU",
            "/NO_LAUNCH",
            "/HANDOFF_DEFER_LAUNCH",
            "/HANDOFF_SKIP_LAUNCH_DEFAULT",
        ]);
        assert_eq!(
            CliOptions::parse(options.to_windows_cmdline(None).split_whitespace()),
            options,
        );
    }

    #[test]
    fn parses_verysilent_english_incremental_and_uninstall() {
        let opts = CliOptions::parse([
            "/VERYSILENT",
            "/LANG=English",
            "/INCREMENTAL",
            "/UNINSTALL",
            "/KEEP_USERDATA",
            r#"/DIR="D:\Apps\AUTO MAS""#,
        ]);
        assert!(opts.silent);
        assert!(opts.very_silent);
        assert_eq!(opts.language, Language::En);
        assert!(opts.incremental_override);
        assert!(opts.uninstall);
        assert!(opts.keep_user_data);
        assert_eq!(opts.dir, Some(PathBuf::from(r"D:\Apps\AUTO MAS")));
    }
}
