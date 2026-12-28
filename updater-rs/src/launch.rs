//! Start an operator-selected CLI under a verified, existing profile.
use super::*;
use std::{ffi::OsString, os::unix::process::CommandExt, process::Command};

impl Store {
    pub fn launch(&self, name: &str, host: &str, cli: &Path, args: &[OsString]) -> Result<()> {
        if !matches!(host, "claude" | "codex" | "kimi" | "antigravity") {
            return Err("unsupported client".into());
        }
        if !cli.is_absolute() || !cli.is_file() {
            return Err("absolute client executable required".into());
        }
        if host == "claude"
            && args
                .iter()
                .any(|a| a == "--plugin-dir" || a.as_encoded_bytes().starts_with(b"--plugin-dir="))
        {
            return Err("profile already sets --plugin-dir".into());
        }
        let home = self.profile(name, true)?;
        if host == "kimi" {
            profile::check_kimi(&home)?;
        }
        let mut cmd = Command::new(cli);
        cmd.env("HOME", &home)
            .env("CODEX_HOME", home.join(".codex"))
            .env("CLAUDE_CONFIG_DIR", home.join(".claude"))
            .env("XDG_CONFIG_HOME", home.join(".config"))
            .env("XDG_CACHE_HOME", home.join(".cache"))
            .env("XDG_DATA_HOME", home.join(".local/share"))
            .env("XDG_STATE_HOME", home.join(".local/state"));
        for key in [
            "CLAUDE_PLUGIN_ROOT",
            "CLAUDE_ENV_FILE",
            "DELIVER_SESSION_ID",
            "CODEX_THREAD_ID",
            "CODEX_SESSION_ID",
            "DELIVER_CODEX_CLI",
            "KIMI_CODE_SESSION_ID",
            "KIMI_HOME",
            "KIMI_CODE_HOME",
            "KIMI_CONFIG_FILE",
            "GEMINI_CLI_HOME",
            "ANTIGRAVITY_HOME",
        ] {
            cmd.env_remove(key);
        }
        if host == "claude" {
            cmd.arg("--plugin-dir")
                .arg(fs::read_link(home.join("plugin"))?);
        } else if host == "codex" {
            cmd.env("DELIVER_CODEX_CLI", cli);
        }
        // Keep the store locked until exec. The lock descriptor is close-on-exec.
        Err(cmd.args(args).exec().into())
    }
}
