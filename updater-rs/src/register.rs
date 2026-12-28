//! Register a verified release. Existing pins, worktrees and unrelated host files stay put.
use super::*;
use serde_json::{json, Value};
use std::ffi::CString;
use std::os::unix::ffi::OsStrExt;
use std::process::Command;

fn dir(path: &Path) -> Result<()> {
    if !path.is_absolute()
        || path
            .components()
            .any(|c| c == std::path::Component::ParentDir)
    {
        return Err("absolute host directory required".into());
    }
    for p in path.ancestors().collect::<Vec<_>>().into_iter().rev() {
        if p.is_symlink() {
            return Err(format!("refusing linked directory {}", p.display()).into());
        }
        if !p.try_exists()? {
            mkdir(p)?;
        }
    }
    let m = path.symlink_metadata()?;
    if !m.is_dir() || m.uid() != unsafe { libc::geteuid() } || m.mode() & 0o022 != 0 {
        return Err(format!("unsafe host directory {}", path.display()).into());
    }
    Ok(())
}

fn original(path: &Path) -> Result<Option<Vec<u8>>> {
    match path.symlink_metadata() {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Ok(m)
            if m.is_file()
                && m.nlink() == 1
                && m.uid() == unsafe { libc::geteuid() }
                && m.mode() & 0o022 == 0 =>
        {
            Ok(Some(read(path, LIMIT)?))
        }
        _ => Err(format!("unsafe settings file {}", path.display()).into()),
    }
}

// Atomic exchange keeps the old directory available outside discovery, even across a crash.
fn swap(from: &Path, to: &Path, exists: bool) -> Result<()> {
    let a = CString::new(from.as_os_str().as_bytes())?;
    let b = CString::new(to.as_os_str().as_bytes())?;
    #[cfg(target_os = "macos")]
    let status = unsafe {
        libc::renameatx_np(
            libc::AT_FDCWD,
            a.as_ptr(),
            libc::AT_FDCWD,
            b.as_ptr(),
            if exists {
                libc::RENAME_SWAP
            } else {
                libc::RENAME_EXCL
            },
        )
    };
    #[cfg(target_os = "linux")]
    let status = unsafe {
        libc::renameat2(
            libc::AT_FDCWD,
            a.as_ptr(),
            libc::AT_FDCWD,
            b.as_ptr(),
            if exists {
                libc::RENAME_EXCHANGE
            } else {
                libc::RENAME_NOREPLACE
            },
        )
    };
    if status != 0 {
        return Err(std::io::Error::last_os_error().into());
    }
    sync(to.parent().unwrap())?;
    sync(from.parent().unwrap())?;
    if exists {
        eprintln!("Previous registration preserved at {}", from.display());
    }
    Ok(())
}

fn settings(path: &Path, before: Option<Vec<u8>>, data: &[u8]) -> Result<()> {
    if before.as_deref() == Some(data) {
        return Ok(());
    }
    let parent = path.parent().unwrap();
    let tmp = temp(parent)?;
    write(&tmp, data, 0o600)?;
    if original(path)? != before {
        return Err("settings changed during registration".into());
    }
    swap(&tmp, path, before.is_some())
}

fn existing(path: &Path) -> Result<bool> {
    let m = match path.symlink_metadata() {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(false),
        result => result?,
    };
    if m.is_dir() && m.uid() == unsafe { libc::geteuid() } && m.mode() & 0o022 == 0 {
        if path.join(".deliver-native").is_file() {
            return Ok(true);
        }
        // Detect the 2.8 installer by its layout, not merely a directory name.
        if let Ok(bin) = fs::read_link(path.join("bin")) {
            if let Some(base) = bin.parent() {
                if bin.ends_with("bin")
                    && ["lib", "schemas", "docs"]
                        .iter()
                        .all(|n| fs::read_link(path.join(n)).ok() == Some(base.join(n)))
                {
                    return Ok(true);
                }
            }
        }
    }
    Err(format!("unmanaged registration at {}", path.display()).into())
}

fn mount(dest: &Path, src: &Path, history: &Path) -> Result<()> {
    let exists = existing(dest)?;
    dir(history)?;
    let tmp = temp(history)?;
    mkdir(&tmp)?;
    let mut same = exists;
    for item in fs::read_dir(src)? {
        let item = item?;
        let name = item.file_name();
        let other = dest.join(&name);
        let target = tmp.join(&name);
        if name == "SKILL.md" {
            let bytes = read(&item.path(), LIMIT)?;
            same &= read(&other, LIMIT).ok().as_deref() == Some(&bytes);
            write(&target, &bytes, 0o600)?;
        } else {
            same &= fs::read_link(other).ok() == Some(item.path());
            symlink(item.path(), target)?;
        }
    }
    let marker = src.as_os_str().as_bytes();
    write(&tmp.join(".deliver-native"), marker, 0o600)?;
    same &= read(&dest.join(".deliver-native"), 4096).ok().as_deref() == Some(marker);
    if same && fs::read_dir(dest)?.count() == fs::read_dir(&tmp)?.count() {
        fs::remove_dir_all(tmp)?;
        return Ok(());
    }
    sync(&tmp)?;
    swap(&tmp, dest, exists)
}

fn prior_release(dest: &Path, host: &str) -> Result<Option<PathBuf>> {
    let Some(marker) = original(&dest.join(".deliver-native"))? else {
        return Ok(None);
    };
    let src = PathBuf::from(std::str::from_utf8(&marker)?);
    let release = src.ancestors().nth(3).ok_or("invalid skill marker")?;
    if !src.is_absolute()
        || src != release.join(host).join("skills/deliver")
        || fs::read_link(dest.join("bin"))? != src.join("bin")
    {
        return Err("unrecognized skill registration".into());
    }
    Ok(Some(release.to_owned()))
}

fn prior_codex(dest: &Path) -> Result<Option<String>> {
    if let Some(dir) = prior_release(dest, "codex")? {
        return Ok(Some(format!(
            "{} chat-gate codex",
            package::quote(&dir.join(package::BINARY))?
        )));
    }
    if let Ok(bin) = fs::read_link(dest.join("bin")) {
        let old = bin
            .parent()
            .ok_or("invalid old installation")?
            .join("hooks/chat-gate.py");
        return Ok(Some(format!("python3 -I {} codex", package::quote(&old)?)));
    }
    Ok(None)
}

// A crash can leave settings ahead of the skill marker. The sequence is
// only a lookup hint: require the exact command and a verified local release.
fn interrupted_hook(store: &Store, text: &str, kimi: bool) -> Result<bool> {
    let Some(id) = text
        .rsplit_once("/releases/")
        .and_then(|(_, tail)| tail.split_once('/'))
        .and_then(|(id, _)| id.parse::<u64>().ok())
    else {
        return Ok(false);
    };
    let binary = package::quote(&store.version(id).join(package::BINARY))?;
    let expected = if kimi {
        profile::guard_header(&format!("{binary} guard-main-checkout kimi || exit 2"))?
    } else {
        format!("{binary} chat-gate codex")
    };
    if expected.trim_end_matches('\n') != text {
        return Ok(false);
    }
    store.checked(id)?;
    Ok(true)
}

fn codex(store: &Store, base: &Path, release: &Path, chat: bool) -> Result<()> {
    dir(base)?;
    let skills = base.join("skills");
    dir(&skills)?;
    let dest = skills.join("deliver");
    existing(&dest)?;
    let file = base.join("hooks.json");
    let before = original(&file)?;
    let mut doc = match &before {
        Some(data) => {
            unique::strict(std::str::from_utf8(data)?).ok_or("invalid Codex hooks.json")?
        }
        None => json!({}),
    };
    let mut changed = false;
    if chat || !doc["hooks"]["UserPromptSubmit"].is_null() {
        let hooks = doc
            .as_object_mut()
            .ok_or("invalid hooks.json")?
            .entry("hooks")
            .or_insert(json!({}));
        let groups = hooks
            .as_object_mut()
            .ok_or("invalid hooks")?
            .entry("UserPromptSubmit")
            .or_insert(json!([]))
            .as_array_mut()
            .ok_or("invalid UserPromptSubmit")?;
        let signed: Value =
            serde_json::from_slice(&read(&release.join("codex/hooks.json"), LIMIT)?)?;
        let group = &signed["hooks"]["UserPromptSubmit"][0];
        let cmd = group["hooks"][0]["command"]
            .as_str()
            .ok_or("missing signed hook")?;
        let old = prior_codex(&dest)?;
        let mut found = false;
        for g in groups.iter_mut() {
            for h in g["hooks"].as_array_mut().ok_or("invalid hook group")? {
                let Some(c) = h["command"].as_str() else {
                    continue;
                };
                if c == cmd || Some(c) == old.as_deref() || interrupted_hook(store, c, false)? {
                    if found || h["type"] != "command" {
                        return Err("ambiguous Codex registration".into());
                    }
                    found = true;
                    if c != cmd {
                        h["command"] = json!(cmd);
                        changed = true;
                    }
                }
            }
        }
        if chat && !found {
            groups.push(group.clone());
            changed = true;
        }
    }
    if changed {
        settings(&file, before, &serde_json::to_vec_pretty(&doc)?)?;
    }
    mount(
        &dest,
        &release.join("codex/skills/deliver"),
        &base.join(".deliver-backups"),
    )
}

fn kimi(store: &Store, home: &Path, release: &Path) -> Result<()> {
    let old_base = home.join(".kimi");
    let old = old_base.join("skills/deliver");
    if old_base.is_symlink() || old_base.join("skills").is_symlink() {
        return Err("refusing linked Kimi configuration".into());
    }
    let retire = existing(&old)?;
    if retire {
        dir(&old_base)?;
        dir(&old_base.join("skills"))?;
    }
    let base = home.join(".kimi-code");
    dir(&base)?;
    let skills = base.join("skills");
    dir(&skills)?;
    existing(&skills.join("deliver"))?;
    let file = base.join("config.toml");
    let before = original(&file)?;
    let text = std::str::from_utf8(before.as_deref().unwrap_or_default())?;
    let header = profile::kimi_header(release)?.ok_or("missing Kimi guard")?;
    let marker = "# Managed by deliver-update\n";
    let tail = if let Some(managed) = text.strip_prefix(marker) {
        let (line, tail) = managed.split_once('\n').ok_or("damaged Kimi guard")?;
        let matches_previous =
            if let Some(previous) = prior_release(&skills.join("deliver"), "kimi")? {
                let cmd = format!(
                    "{} guard-main-checkout kimi || exit 2",
                    package::quote(&previous.join(package::BINARY))?
                );
                profile::guard_header(&cmd)?.strip_suffix('\n') == Some(line)
            } else {
                false
            };
        if header.strip_suffix('\n') != Some(line)
            && !matches_previous
            && !interrupted_hook(store, line, true)?
        {
            return Err("modified Kimi guard".into());
        }
        tail
    } else {
        text
    };
    if tail
        .lines()
        .any(|l| !l.trim_start().starts_with('#') && l.contains("hooks"))
    {
        return Err(format!("existing Kimi hooks in {}", file.display()).into());
    }
    settings(
        &file,
        before.clone(),
        format!("{marker}{header}{tail}").as_bytes(),
    )?;
    mount(
        &skills.join("deliver"),
        &release.join("kimi/skills/deliver"),
        &base.join(".deliver-backups"),
    )?;
    if retire {
        let history = old_base.join(".deliver-backups");
        dir(&history)?;
        let backup = temp(&history)?;
        swap(&old, &backup, false)?;
        eprintln!(
            "Previous Kimi registration preserved at {}",
            backup.display()
        );
    }
    Ok(())
}

fn claude(store: &Store, release: &Path, optional: bool) -> Result<()> {
    let Some(cli) = env::split_paths(&env::var_os("PATH").unwrap_or_default())
        .filter(|p| p.is_absolute())
        .map(|p| p.join("claude"))
        .find(|p| p.is_file())
    else {
        if optional {
            eprintln!("Claude CLI absent, skipping Claude");
            return Ok(());
        }
        return Err("Claude CLI not found".into());
    };
    let market = store.root.join("marketplace");
    let tmp = temp(&store.root)?;
    mkdir(&tmp)?;
    mkdir(&tmp.join(".claude-plugin"))?;
    let version = package::claude_version(store.current()?);
    let manifest = json!({
        "name":"deliver-local",
        "owner":{"name":"Deliver"},
        "plugins":[{"name":"deliver","source":"./plugin","version":version}]
    });
    write(
        &tmp.join(".claude-plugin/marketplace.json"),
        &serde_json::to_vec(&manifest)?,
        0o600,
    )?;
    symlink(release.join("plugin"), tmp.join("plugin"))?;
    write(&tmp.join(".deliver-native"), b"marketplace", 0o600)?;
    swap(&tmp, &market, existing(&market)?)?;
    let run =
        |args: &[&str]| -> Result<bool> { Ok(Command::new(&cli).args(args).status()?.success()) };
    if !run(&[
        "plugin",
        "marketplace",
        "add",
        market.to_str().ok_or("invalid path")?,
    ])? {
        // Updating an old marketplace by name could fetch the 2.8 source tree.
        let config = env::var_os("CLAUDE_CONFIG_DIR")
            .map(PathBuf::from)
            .unwrap_or(env::home_dir().ok_or("missing HOME")?.join(".claude"));
        let known: Value = serde_json::from_slice(&read(
            &config.join("plugins/known_marketplaces.json"),
            LIMIT,
        )?)?;
        if known["deliver-local"]["source"]["path"] != json!(market)
            || !run(&["plugin", "marketplace", "update", "deliver-local"])?
        {
            return Err("Claude marketplace conflict: verify deliver-local source".into());
        }
    }
    let active = || -> Result<bool> {
        let out = Command::new(&cli)
            .args(["plugin", "list", "--json"])
            .output()?;
        if !out.status.success() {
            return Err("cannot verify Claude installation".into());
        }
        let plugins: Value = serde_json::from_slice(&out.stdout)?;
        let mut users = plugins
            .as_array()
            .ok_or("unexpected Claude plugin list")?
            .iter()
            .filter(|item| item["id"] == "deliver@deliver-local" && item["scope"] == "user");
        let Some(info) = users.next() else {
            return Ok(false);
        };
        if users.next().is_some() || info["version"] != version || info["enabled"] != true {
            return Ok(false);
        }
        let cache = Path::new(info["installPath"].as_str().ok_or("missing Claude cache")?);
        if !cache.is_absolute() {
            return Ok(false);
        }
        if let Some(path) = info["readFromFolder"].as_str() {
            if Path::new(path).canonicalize()? != release.join("plugin") {
                return Ok(false);
            }
        }
        for file in [
            "hooks/hooks.json",
            "bin/deliver-engine",
            "skills/deliver/SKILL.md",
        ] {
            if read(&cache.join(file), LIMIT).ok()
                != Some(read(&release.join("plugin").join(file), LIMIT)?)
            {
                return Ok(false);
            }
        }
        Ok(true)
    };
    if (!run(&["plugin", "install", "deliver@deliver-local"])? || !active()?)
        && (!run(&["plugin", "update", "deliver@deliver-local"])? || !active()?)
    {
        return Err("Claude cache or active version does not match signed release".into());
    }

    Ok(())
}

impl Store {
    pub fn register(&self, target: &str, chat: bool) -> Result<()> {
        if !matches!(
            target,
            "all" | "codex" | "kimi-code" | "kimi" | "antigravity" | "claude"
        ) {
            return Err("unknown host".into());
        }
        let release = self.checked(self.current()?)?;
        if env::var_os("DELIVER_EXPECTED_RELEASE").is_some_and(|p| p != release.as_os_str()) {
            return Err("selection changed before registration".into());
        }
        let home = env::home_dir().ok_or("missing HOME")?;
        dir(&home)?;
        if matches!(target, "all" | "codex") {
            let base = env::var_os("CODEX_HOME")
                .filter(|p| !p.is_empty())
                .map(PathBuf::from)
                .unwrap_or(home.join(".codex"));
            codex(self, &base, &release, chat)?;
        }
        if matches!(target, "all" | "kimi-code" | "kimi") {
            kimi(self, &home, &release)?;
        }
        if matches!(target, "all" | "antigravity") {
            let base = home.join(".gemini/config");
            dir(&base.join("plugins"))?;
            mount(
                &base.join("plugins/deliver"),
                &release.join("antigravity"),
                &base.join(".deliver-backups"),
            )?;
        }
        if matches!(target, "all" | "claude") {
            claude(self, &release, target == "all")?;
        }
        println!("{}", release.display());
        Ok(())
    }
}
