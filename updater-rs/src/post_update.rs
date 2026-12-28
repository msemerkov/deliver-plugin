//! Read-only host probes. The signed engine runs from the selected release,
//! never from the user's registration or a client cache.
use super::*;
use serde_json::{json, Value};
use std::os::unix::{ffi::OsStrExt, process::CommandExt};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

const HOSTS: [&str; 4] = ["codex", "kimi-code", "antigravity", "claude"];

struct Probe<'a> {
    home: &'a Path,
    store: &'a Path,
    release: &'a Path,
    codex: PathBuf,
    path: std::ffi::OsString,
}

// Do not let a broken CLI hang the store lock, including when a descendant
// retains stdout. Read bounded chunks without blocking the deadline check.
fn capture(command: &mut Command, timeout: Duration) -> Result<Value> {
    let deadline = Instant::now() + timeout;
    let mut child = command
        .stdin(Stdio::null())
        .stderr(Stdio::null())
        .stdout(Stdio::piped())
        .process_group(0)
        .spawn()?;
    let mut reaped = false;
    let result = (|| -> Result<Vec<u8>> {
        let mut pipe = child.stdout.take().ok_or("missing pipe")?;
        if unsafe { libc::fcntl(pipe.as_raw_fd(), libc::F_SETFL, libc::O_NONBLOCK) } == -1 {
            return Err(std::io::Error::last_os_error().into());
        }
        let mut data = Vec::new();
        let mut buf = [0; 8192];
        while Instant::now() < deadline {
            match pipe.read(&mut buf) {
                Ok(0) => {
                    if let Some(status) = child.try_wait()? {
                        reaped = true;
                        return if status.success() {
                            Ok(data)
                        } else {
                            Err("probe failed".into())
                        };
                    }
                }
                Ok(n) => {
                    if data.len() + n > 1024 * 1024 {
                        return Err("probe overflow".into());
                    }
                    data.extend_from_slice(&buf[..n]);
                    continue;
                }
                Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => (),
                Err(e) => return Err(e.into()),
            }
            std::thread::sleep(Duration::from_millis(10));
        }
        Err("probe timeout".into())
    })();
    if !reaped {
        // Keep the leader PID reserved until the group is stopped, even if a
        // helper retained stdout after the leader exited.
        unsafe {
            libc::kill(-(child.id() as i32), libc::SIGKILL);
        }
        child.wait()?;
    }
    unique::strict(std::str::from_utf8(&result?)?).ok_or_else(|| "invalid probe response".into())
}

fn registered(dest: &Path, source: &Path) -> Result<()> {
    if !dest.is_absolute()
        || dest.ancestors().any(Path::is_symlink)
        || read(&dest.join(".deliver-native"), 4096)? != source.as_os_str().as_bytes()
    {
        return Err("wrong installation".into());
    }
    let entries = fs::read_dir(source)?.collect::<std::io::Result<Vec<_>>>()?;
    if fs::read_dir(dest)?.count() != entries.len() + 1 {
        return Err("unexpected registration entries".into());
    }
    for entry in entries {
        let other = dest.join(entry.file_name());
        let matches = if entry.file_name() == "SKILL.md" {
            read(&other, LIMIT)? == read(&entry.path(), LIMIT)?
        } else {
            fs::read_link(other)? == entry.path()
        };
        if !matches {
            return Err("stale registration".into());
        }
    }
    Ok(())
}

impl Probe<'_> {
    fn command(&self, path: &Path) -> Command {
        let mut cmd = Command::new(path);
        cmd.env_clear()
            .env("HOME", self.home)
            .env("PATH", &self.path)
            .current_dir(self.release)
            .env("GIT_CEILING_DIRECTORIES", self.release.parent().unwrap())
            .env("GIT_CONFIG_NOSYSTEM", "1")
            .env("GIT_CONFIG_GLOBAL", "/dev/null")
            .env("GIT_TERMINAL_PROMPT", "0");
        cmd
    }

    fn check(&self, host: &str, version: &str, sequence: u64) -> Result<Value> {
        let mut doctor = self.command(&self.release.join(package::BINARY));
        doctor.args(["doctor", "--host", host]);
        match host {
            "codex" => {
                registered(
                    &self.codex.join("skills/deliver"),
                    &self.release.join("codex/skills/deliver"),
                )?;
                doctor.env("CODEX_HOME", &self.codex);
                if let Some(cli) = env::var_os("DELIVER_CODEX_CLI") {
                    doctor.env("DELIVER_CODEX_CLI", cli);
                }
            }
            "kimi-code" => registered(
                &self.home.join(".kimi-code/skills/deliver"),
                &self.release.join("kimi/skills/deliver"),
            )?,
            "antigravity" => registered(
                &self.home.join(".gemini/config/plugins/deliver"),
                &self.release.join("antigravity"),
            )?,
            "claude" => {
                let cli = env::split_paths(&self.path)
                    .map(|p| p.join("claude"))
                    .find(|p| p.is_file())
                    .ok_or("missing Claude CLI")?;
                let mut cmd = self.command(&cli);
                if let Some(dir) = env::var_os("CLAUDE_CONFIG_DIR") {
                    cmd.env("CLAUDE_CONFIG_DIR", dir);
                }
                let listing = capture(
                    cmd.args(["plugin", "list", "--json"]),
                    Duration::from_secs(15),
                )?;
                let cache = register::active_cache(
                    self.release,
                    &format!("{version}+{sequence}"),
                    &listing,
                )?
                .ok_or("inactive Claude cache")?;
                doctor.env("CLAUDE_PLUGIN_ROOT", &cache);
                // Do not attribute an old session to the new plugin cache.
                if env::var_os("CLAUDE_PLUGIN_ROOT").as_deref() == Some(cache.as_os_str()) {
                    if let Some(id) = env::var_os("DELIVER_SESSION_ID") {
                        doctor.env("DELIVER_SESSION_ID", id);
                    }
                }
            }
            _ => return Err("unknown host".into()),
        }
        let report = capture(&mut doctor, Duration::from_secs(15))?;
        let mut status = assess(host, &report)?;
        if host == "codex" {
            let hook = &mut status["codex_hook"];
            if !hook.is_object() {
                return Err("missing Codex hook report".into());
            }
            hook["scope"] = json!("release");
            hook["cwd"] = json!(self.release);
            hook["project_hint"] = json!("Hook status here applies only to the release directory. Run deliver-engine doctor --host codex from the project checkout to verify project trust.");
        }
        Ok(status)
    }

    fn report(&self, target: &str, sequence: u64) -> Result<Value> {
        let target = if target == "kimi" {
            "kimi-code"
        } else {
            target
        };
        if target != "all" && !HOSTS.contains(&target) {
            return Err("unknown host".into());
        }
        let manifest: Value =
            serde_json::from_slice(&read(&self.release.join("antigravity/plugin.json"), LIMIT)?)?;
        let version = manifest["version"].as_str().ok_or("missing version")?;
        let store = package::quote(self.store)?;
        let mut clients = json!({});
        let mut ok = true;
        for host in HOSTS
            .into_iter()
            .filter(|h| target == "all" || *h == target)
        {
            let mut entry = self.check(host, version, sequence).unwrap_or_else(|_| {
                json!({
                    "status":"registration_or_probe_failed","ok":false,"client_ready":false,
                })
            });
            // The updater deliberately runs outside the operator's project. A Git
            // executable on PATH proves neither forge access nor project readiness.
            for field in ["project_tools", "forge_access"] {
                entry[field] = json!({"status":"unknown", "reason":"outside_project",
                    "hint":format!("Run deliver-engine doctor --host {host} from the project checkout.")});
            }
            if entry["model_login"].is_null() {
                entry["model_login"] = json!({"status":"unknown","source":"unknown"});
            }
            if entry["client_ready"] != true {
                entry["verify"] = json!(format!("deliver doctor --host {host} --store {store}"));
            }
            if entry["ok"] != true {
                ok = false;
                entry["retry"] = json!(format!("deliver register --target {host} --store {store}"));
                if host == "claude" && entry["hint"].is_null() {
                    entry["hint"]=json!("Check Claude CLI availability and the enabled deliver@deliver-local user plugin and cache.");
                }
            }
            clients[host] = entry;
        }
        Ok(json!({"ok":ok,"sequence":sequence,"version":version,"clients":clients}))
    }
}

fn assess(host: &str, report: &Value) -> Result<Value> {
    if report["runtime"] != "rust"
        || report["host"] != host
        || !report["client_ready"].is_boolean()
        || !report["local_tools"].is_boolean()
    {
        return Err("unexpected doctor report".into());
    }
    let ready = report["client_ready"] == true && report["local_tools"] == true;
    let mut status =
        json!({"ok":ready,"client_ready":ready,"status":if ready {"ready"}else{"not_ready"}});
    if host == "codex" {
        status["codex_hook"] = report["codex_hook"].clone();
        let login = &report["model_login"];
        if login["source"] == "codex_account"
            && matches!(login["status"].as_str(), Some("signed_in" | "signed_out"))
        {
            status["model_login"] = json!({"status":login["status"],"source":"codex_account"});
        }
    }
    if report["local_tools"] != true {
        status["hint"] = json!("Check Git on PATH and the signed engine's executable permissions.");
    } else if host == "claude"
        && !ready
        && report["checks"]["claude_session"] == false
        && report["checks"]["claude_hooks_manifest"] == true
        && report["checks"]["skill"] == true
    {
        status = json!({"ok":true,"client_ready":false,"status":"restart_required",
            "hint":"Open a fresh Claude session and repeat the verification."});
    }
    Ok(status)
}

impl Store {
    pub(super) fn health(&self, target: &str) -> Result<Value> {
        let sequence = self.current()?;
        let release = self.checked(sequence)?;
        let home = env::home_dir().ok_or("missing HOME")?;
        let codex = env::var_os("CODEX_HOME")
            .filter(|p| !p.is_empty())
            .map(PathBuf::from)
            .unwrap_or_else(|| home.join(".codex"));
        let mut path = env::join_paths(
            env::split_paths(&env::var_os("PATH").unwrap_or_default()).filter(|p| p.is_absolute()),
        )?;
        // An empty PATH would search the current directory.
        if path.is_empty() {
            path = "/dev/null".into();
        }
        Probe {
            home: &home,
            store: &self.root,
            release: &release,
            codex,
            path,
        }
        .report(target, sequence)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn local_client_health_is_independent_of_publication() {
        let mut report = json!({"ok":false,"host":"codex","runtime":"rust","client_ready":true,"local_tools":true,
            "publication_ready":false, "codex_hook":{"status":"not_registered"}});
        assert_eq!(assess("codex", &report).unwrap()["ok"], true);
        assert!(assess("kimi-code", &report).is_err());
        report["client_ready"] = json!(false);
        report["codex_hook"] = json!({"status":"modified","hint":"Inspect /hooks"});
        let status = assess("codex", &report).unwrap();
        assert_eq!(status["ok"], false);
        assert_eq!(status["codex_hook"], report["codex_hook"]);
        report["client_ready"] = json!("true");
        assert!(assess("codex", &report).is_err());
    }

    #[test]
    fn model_login_is_separate_and_discards_account_details() {
        let mut report = json!({"host":"codex","runtime":"rust","local_tools":true,"client_ready":true,
            "model_login":{"status":"signed_out", "source":"codex_account", "email":"fixture@example.org"}});
        let status = assess("codex", &report).unwrap();
        assert_eq!(status["ok"], true);
        assert_eq!(
            status["model_login"],
            json!({"status":"signed_out","source":"codex_account"})
        );
        report["model_login"]["source"] = json!("unsupported");
        assert!(assess("codex", &report).unwrap()["model_login"].is_null());
    }

    #[test]
    fn claude_session_is_not_forged_and_missing_manifest_stays_a_failure() {
        let mut report = json!({"host":"claude","runtime":"rust","local_tools":true,"client_ready":false,
          "checks":{"claude_session":false,"claude_hooks_manifest":true,"skill":true}});
        let status = assess("claude", &report).unwrap();
        assert_eq!(status["client_ready"], false);
        assert_eq!(status["status"], "restart_required");
        report["checks"]["claude_hooks_manifest"] = json!(false);
        assert_eq!(assess("claude", &report).unwrap()["ok"], false);
        report["checks"]["claude_hooks_manifest"] = json!(true);
        report["local_tools"] = json!(false);
        assert_eq!(assess("claude", &report).unwrap()["ok"], false);
    }

    #[test]
    fn marker_alone_does_not_establish_registration() -> Result<()> {
        let base = temp(&env::temp_dir().canonicalize()?)?;
        mkdir(&base)?;
        let src = base.join("current");
        let dest = base.join("registration");
        mkdir(&src)?;
        mkdir(&dest)?;
        mkdir(&src.join("bin"))?;
        write(&src.join("SKILL.md"), b"current", 0o600)?;
        let marker = dest.join(".deliver-native");
        write(&marker, src.as_os_str().as_bytes(), 0o600)?;
        let skill = dest.join("SKILL.md");
        let bin = dest.join("bin");
        write(&skill, b"current", 0o600)?;
        symlink(src.join("bin"), &bin)?;
        registered(&dest, &src)?;
        fs::write(&skill, b"old")?;
        assert!(registered(&dest, &src).is_err());
        fs::write(&skill, b"current")?;
        fs::remove_file(&bin)?;
        symlink(base.join("older/bin"), &bin)?;
        assert!(registered(&dest, &src).is_err());
        fs::remove_file(&bin)?;
        symlink(src.join("bin"), &bin)?;
        fs::write(&marker, b"other")?;
        assert!(registered(&dest, &src).is_err());
        fs::remove_dir_all(base)?;
        Ok(())
    }

    #[test]
    fn recovery_lists_each_broken_client_and_pins_the_correct_store() -> Result<()> {
        let base = temp(&env::temp_dir().canonicalize()?)?;
        mkdir(&base)?;
        mkdir(&base.join("antigravity"))?;
        write(
            &base.join("antigravity/plugin.json"),
            br#"{"version":"3.1.0"}"#,
            0o600,
        )?;
        let probe = Probe {
            home: &base,
            release: &base,
            store: &base.join("my store"),
            path: base.clone().into_os_string(),
            codex: base.join(".codex"),
        };
        let report = probe.report("all", 17)?;
        assert_eq!(report["ok"], false);
        assert_eq!(report["version"], "3.1.0");
        assert_eq!(report["sequence"], 17);
        for host in HOSTS {
            let client = &report["clients"][host];
            assert_eq!(client["ok"], false);
            assert_eq!(client["model_login"]["status"], "unknown");
            for field in ["project_tools", "forge_access"] {
                assert_eq!(client[field]["reason"], "outside_project");
            }
            assert!(client["retry"].as_str().unwrap().ends_with("/my store'"));
            assert!(client["verify"]
                .as_str()
                .unwrap()
                .contains(&format!("--host {host} ")));
        }
        let kimi = probe.report("kimi", 17)?;
        assert_eq!(kimi["clients"].as_object().unwrap().len(), 1);
        assert_eq!(kimi["clients"]["kimi-code"]["ok"], false);
        assert!(probe.report("unknown", 17).is_err());
        fs::remove_dir_all(base)?;
        Ok(())
    }

    #[test]
    fn probe_rejects_duplicate_fields_and_bounds_stalls() {
        assert!(capture(
            Command::new("/bin/echo").arg(r#"{"ok":false,"ok":true}"#),
            Duration::from_secs(2)
        )
        .is_err());
        assert!(capture(
            Command::new("/bin/sleep").arg("30"),
            Duration::from_millis(20)
        )
        .is_err());
    }
}
