//! An operator-owned HOME per pin. Only fixed registrations are managed.
use super::*;

const DIRS: &[&str] = &[
    ".codex",
    ".kimi-code",
    ".gemini",
    ".gemini/config",
    ".gemini/config/plugins",
    ".claude",
];
const LINKS: &[(&str, &str)] = &[
    ("plugin", "plugin"),
    (".codex/skills", "codex/skills"),
    (".kimi-code/skills", "kimi/skills"),
    (".gemini/config/plugins/deliver", "antigravity"),
];

fn check(home: &Path, release: &Path, name: &str, hooks: &[u8]) -> Result<()> {
    private_dir(home, 0o700)?;
    for dir in DIRS {
        private_dir(&home.join(dir), 0o700)?;
    }
    for (link, target) in LINKS {
        if fs::read_link(home.join(link))?.as_os_str() != release.join(target).as_os_str() {
            return Err("profile link mismatch".into());
        }
    }
    for (file, expected) in [
        (".deliver-pin", name.as_bytes()),
        (".codex/hooks.json", hooks),
    ] {
        let path = home.join(file);
        let m = path.symlink_metadata()?;
        if !m.is_file()
            || m.nlink() != 1
            || m.uid() != unsafe { libc::geteuid() }
            || m.mode() & 0o7777 != 0o400
            || read(&path, LIMIT)? != expected
        {
            return Err("profile registration mismatch".into());
        }
    }
    Ok(())
}

// The signed template is bound to the pinned release during installation.
// Keep operator settings after the first line. Never rewrite an existing profile.
pub(super) fn kimi_header(release: &Path) -> Result<Option<String>> {
    let path = release.join("kimi/guard.json");
    if !path.try_exists()? {
        return Ok(None);
    }
    let command: String = serde_json::from_slice(&read(&path, LIMIT)?)?;
    Ok(Some(guard_header(&command)?))
}

pub fn guard_header(command: &str) -> Result<String> {
    Ok(format!(
        "hooks = [{{event=\"PreToolUse\", matcher=\"^(Write|Edit)$\", command={}, timeout=10}}]\n",
        serde_json::to_string(command)?
    ))
}

pub fn check_kimi(home: &Path) -> Result<()> {
    let plugin = fs::read_link(home.join("plugin"))?;
    let header = kimi_header(plugin.parent().ok_or("missing release")?)?
        .ok_or("Kimi guard missing from release")?;
    let path = home.join(".kimi-code/config.toml");
    let meta = path.symlink_metadata()?;
    if !meta.is_file()
        || meta.nlink() != 1
        || meta.uid() != unsafe { libc::geteuid() }
        || meta.mode() & 0o022 != 0
        || !read(&path, LIMIT)?.starts_with(header.as_bytes())
    {
        return Err("Kimi guard registration mismatch".into());
    }
    Ok(())
}

impl Store {
    pub fn profile(&self, name: &str, resume: bool) -> Result<PathBuf> {
        validate_name(name)?;
        let profiles = self.root.join("profiles");
        if !resume && !profiles.try_exists()? {
            mkdir(&profiles)?;
            sync(&self.root)?;
        }
        private_dir(&profiles, 0o700)?;
        let home = profiles.join(name);
        let exists = match home.symlink_metadata() {
            Ok(_) => true,
            Err(e) if !resume && e.kind() == std::io::ErrorKind::NotFound => false,
            Err(e) => return Err(e.into()),
        };
        // Never reconstruct a lost pin from today's current release.
        let release = if exists {
            self.checked(self.linked(&self.root.join("pins").join(name), "../")?)?
        } else {
            self.pin(name)?
        };
        let hooks = read(&release.join("codex/hooks.json"), LIMIT)?;
        if !exists {
            let stage = temp(&profiles)?;
            mkdir(&stage)?;
            for dir in DIRS {
                mkdir(&stage.join(dir))?;
            }
            for (link, target) in LINKS {
                symlink(release.join(target), stage.join(link))?;
            }
            write(&stage.join(".deliver-pin"), name.as_bytes(), 0o400)?;
            write(&stage.join(".codex/hooks.json"), &hooks, 0o400)?;
            if let Some(header) = kimi_header(&release)? {
                write(
                    &stage.join(".kimi-code/config.toml"),
                    header.as_bytes(),
                    0o600,
                )?;
            }
            check(&stage, &release, name, &hooks)?;
            for dir in DIRS.iter().rev() {
                sync(&stage.join(dir))?;
            }
            sync(&stage)?;
            fs::rename(stage, &home)?;
            sync(&profiles)?;
        }
        check(&home, &release, name, &hooks)?;
        Ok(home)
    }
}
