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
