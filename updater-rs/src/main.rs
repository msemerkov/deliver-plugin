//! Signed offline store. Only register touches host configuration.
mod bootstrap;
mod cli;
mod index;
mod launch;
mod moving;
mod package;
mod post_update;
mod profile;
mod register;
mod trust;
mod unique;
use package::{Entry, Package, LIMIT};
use ring::rand::{SecureRandom, SystemRandom};
use std::{
    env,
    fs::{self, DirBuilder, File, OpenOptions, Permissions},
    io::{Read, Write},
    os::{
        fd::AsRawFd,
        unix::fs::{symlink, DirBuilderExt, MetadataExt, OpenOptionsExt, PermissionsExt},
    },
    path::{Path, PathBuf},
};
type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

fn read(path: &Path, limit: u64) -> Result<Vec<u8>> {
    let f = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)?;
    if !f.metadata()?.is_file() {
        return Err("regular file required".into());
    }
    let mut data = Vec::new();
    f.take(limit + 1).read_to_end(&mut data)?;
    if data.len() as u64 > limit {
        return Err("file too large".into());
    }
    Ok(data)
}
fn mkdir(path: &Path) -> Result<()> {
    DirBuilder::new().mode(0o700).create(path)?;
    Ok(())
}
fn sync(path: &Path) -> Result<()> {
    File::open(path)?.sync_all()?;
    Ok(())
}
fn write(path: &Path, data: &[u8], mode: u32) -> Result<()> {
    let mut f = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(path)?;
    f.write_all(data)?;
    f.set_permissions(Permissions::from_mode(mode))?;
    f.sync_all()?;
    Ok(())
}
fn private_dir(path: &Path, mode: u32) -> Result<()> {
    let m = path.symlink_metadata()?;
    if !m.is_dir() || m.uid() != unsafe { libc::geteuid() } || m.mode() & 0o7777 != mode {
        return Err(format!("unsafe directory {}", path.display()).into());
    }
    Ok(())
}
fn temp(root: &Path) -> Result<PathBuf> {
    let mut nonce = [0; 16];
    SystemRandom::new()
        .fill(&mut nonce)
        .map_err(|_| "randomness unavailable")?;
    Ok(root.join(format!(".stage-{:032x}", u128::from_be_bytes(nonce))))
}
fn init(root: &Path, key: &Path) -> Result<()> {
    let der = package::key(key)?;
    mkdir(root)?;
    for dir in ["pins", "releases"] {
        mkdir(&root.join(dir))?;
    }
    write(&root.join("key.der"), &der, 0o400)?;
    sync(root)?;
    sync(root.parent().ok_or("missing parent")?)?;
    Ok(())
}
struct Store {
    root: PathBuf,
    trust: trust::Trust,
    _lock: File,
}
impl Store {
    fn locked(path: &Path) -> Result<Self> {
        private_dir(path, 0o700)?;
        let root = path.canonicalize()?;
        let lock = File::open(&root)?;
        // flock on the directory serializes install, selection and pinning.
        if unsafe { libc::flock(lock.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } != 0 {
            return Err("update busy".into());
        }
        for name in ["releases", "pins"] {
            private_dir(&root.join(name), 0o700)?;
        }
        let anchor = root.join("key.der");
        let meta = anchor.symlink_metadata()?;
        if !meta.is_file()
            || meta.nlink() != 1
            || meta.mode() & 0o7777 != 0o400
            || meta.uid() != unsafe { libc::geteuid() }
        {
            return Err("unsafe trust anchor".into());
        }
        let trust = trust::Trust::load(&anchor)?;
        let store = Self {
            root,
            trust,
            _lock: lock,
        };
        Ok(store)
    }
    fn inspect(path: &Path) -> Result<Self> {
        let store = Self::locked(path)?;
        match store.root.join(".moving").symlink_metadata() {
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(store),
            Err(e) => Err(e.into()),
            Ok(_) => Err("unfinished store move; run verify before inspecting releases".into()),
        }
    }
    fn open(path: &Path) -> Result<Self> {
        let store = Self::locked(path)?;
        store.recover_move()?;
        store.quarantine()?;
        Ok(store)
    }
    fn version(&self, id: u64) -> PathBuf {
        self.root.join(format!("releases/{id}"))
    }
    fn checked(&self, id: u64) -> Result<PathBuf> {
        self.checked_package(id)?;
        Ok(self.version(id))
    }
    fn checked_package(&self, id: u64) -> Result<Package> {
        let key = self.trust.signer(id)?;
        let dir = self.version(id);
        private_dir(&dir, 0o500)?;
        let package = Package::verify(read(&dir.join("signed.bundle"), LIMIT)?, key, &self.root)?;
        if package.id != id {
            return Err("wrong release".into());
        }
        package.check(&dir)?;
        Ok(package)
    }
    fn linked(&self, path: &Path, prefix: &str) -> Result<u64> {
        let target = fs::read_link(path)?;
        let id = target
            .file_name()
            .and_then(|n| n.to_str())
            .ok_or("invalid link")?
            .parse::<u64>()?;
        if target.as_os_str() != Path::new(&format!("{prefix}releases/{id}")).as_os_str() {
            return Err("invalid pointer".into());
        }
        Ok(id)
    }
    fn current(&self) -> Result<u64> {
        self.linked(&self.root.join("current"), "")
    }
    fn select(&self, id: u64) -> Result<PathBuf> {
        let dir = self.checked(id)?;
        let current = self.root.join("current");
        match current.symlink_metadata() {
            Ok(_) => {
                self.current()?;
            }
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => (),
            Err(e) => return Err(e.into()),
        }
        let link = temp(&self.root)?;
        symlink(format!("releases/{id}"), &link)?;
        fs::rename(link, current)?;
        sync(&self.root)?;
        Ok(dir)
    }
    fn highest(&self) -> Result<u64> {
        let mut highest = 0;
        let releases = self.root.join("releases");
        for item in fs::read_dir(&releases)? {
            let item = item?;
            if item.file_name().to_string_lossy().starts_with(".stage-") {
                continue;
            }
            let name = item.file_name();
            let text = name.to_str().ok_or("invalid sequence")?;
            let n = text
                .strip_prefix(".revoked-")
                .unwrap_or(text)
                .parse::<u64>()?;
            highest = highest.max(n);
        }
        Ok(highest)
    }
    fn require_new(&self, id: u64) -> Result<()> {
        if self.highest()? >= id {
            return Err("sequence already installed or stale".into());
        }
        Ok(())
    }
    fn candidate(&self, source: &Path) -> Result<Package> {
        let (first, key) = self.trust.latest()?;
        let pkg = Package::verify(read(source, LIMIT)?, key, &self.root)?;
        if pkg.id < first {
            return Err("stale signing epoch".into());
        }
        Ok(pkg)
    }
    fn install(&self, source: &Path) -> Result<PathBuf> {
        self.install_verified(self.candidate(source)?)
    }
    fn install_verified(&self, pkg: Package) -> Result<PathBuf> {
        self.require_new(pkg.id)?;
        let releases = self.root.join("releases");
        let stage = temp(&releases)?;
        mkdir(&stage)?;
        let result = (|| -> Result<()> {
            for (name, entry) in &pkg.entries {
                let path = stage.join(name);
                match entry {
                    Entry::Dir => mkdir(&path)?,
                    Entry::File(data) => write(&path, data, package::mode(name))?,
                    Entry::Link(target) => symlink(target, path)?,
                }
            }
            for (name, entry) in pkg.entries.iter().rev() {
                if matches!(entry, Entry::Dir) {
                    let path = stage.join(name);
                    fs::set_permissions(&path, Permissions::from_mode(0o500))?;
                    sync(&path)?;
                }
            }
            pkg.check(&stage)?;
            fs::set_permissions(&stage, Permissions::from_mode(0o500))?;
            sync(&stage)?;
            self.move_release(pkg.id, &stage, &self.version(pkg.id))
                .map_err(|e| format!("publish release: {e}"))?;
            Ok(())
        })();
        if let Err(e) = result {
            // Only our unpublished tree is disposable.
            let _ = fs::set_permissions(&stage, Permissions::from_mode(0o700));
            for (name, entry) in &pkg.entries {
                if matches!(entry, Entry::Dir) {
                    let _ = fs::set_permissions(stage.join(name), Permissions::from_mode(0o700));
                }
            }
            let _ = fs::remove_dir_all(stage);
            return Err(e);
        }
        sync(&releases)?;
        sync(&self.root)?;
        self.select(pkg.id)
    }
    fn pin(&self, name: &str) -> Result<PathBuf> {
        validate_name(name)?;
        let pins = self.root.join("pins");
        let pin = pins.join(name);
        match pin.symlink_metadata() {
            Ok(_) => self.checked(self.linked(&pin, "../")?),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
                let id = self.current()?;
                let dir = self.checked(id)?;
                symlink(format!("../releases/{id}"), pin)?;
                sync(&pins)?;
                Ok(dir)
            }
            Err(e) => Err(e.into()),
        }
    }
}

fn validate_name(name: &str) -> Result<()> {
    if name.is_empty()
        || name.len() > 96
        || !name
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"-_".contains(&c))
    {
        return Err("invalid pin".into());
    }
    Ok(())
}
fn run() -> Result<()> {
    let argv: Vec<_> = env::args_os().skip(1).collect();
    if cli::dispatch(&argv)? {
        return Ok(());
    }
    let [op, root, rest @ ..] = argv.as_slice() else {
        return Err("expected command and root".into());
    };
    let root = Path::new(root);
    if !root.is_absolute() {
        return Err("absolute root required".into());
    }
    if op == "bootstrap" {
        let [kit, pin] = rest else {
            return Err("expected bootstrap ROOT KIT SHA256".into());
        };
        return bootstrap::provision(
            root,
            Path::new(kit),
            pin.to_str().ok_or("invalid bootstrap fingerprint")?,
        );
    }
    if let (Some("init"), [key]) = (op.to_str(), rest) {
        return init(root, Path::new(key));
    }
    let mut store = Store::open(root)?;
    const USAGE:&str="expected register ROOT TARGET [--chat-approvals] | bootstrap ROOT KIT SHA256 | init ROOT KEY | install ROOT BUNDLE | select ROOT SEQUENCE | verify ROOT | pin ROOT NAME | profile ROOT NAME | resume-profile ROOT NAME | launch ROOT NAME HOST ABS_CLI -- [ARGS...] | trust ROOT | protect ROOT RECOVERY_DER SHA256 | revoke ROOT SHA256 | recover ROOT SIGNED | rotate ROOT OLD_SIGNED NEW_SIGNED";
    let dir = match (op.to_str(), rest) {
        (Some("register"), [host, flags @ ..])
            if flags.is_empty() || flags == ["--chat-approvals"] =>
        {
            return store.register(host.to_str().ok_or("invalid target")?, !flags.is_empty())
        }
        (Some("launch"), [name, host, cli, sep, args @ ..]) if sep == "--" => {
            return store.launch(
                name.to_str().ok_or("invalid pin")?,
                host.to_str().ok_or("invalid client")?,
                Path::new(cli),
                args,
            )
        }
        (Some("trust"), []) => {
            println!("{}", store.trust.status());
            return Ok(());
        }
        (Some("protect"), [key, expected]) => {
            return store.protect(
                Path::new(key),
                expected.to_str().ok_or("invalid fingerprint")?,
            )
        }
        (Some("revoke"), [expected]) => {
            return store.revoke(expected.to_str().ok_or("invalid fingerprint")?)
        }
        (Some("recover"), [signed]) => return store.recover(Path::new(signed)),
        (Some("rotate"), [old, new]) => return store.rotate(Path::new(old), Path::new(new)),
        (Some(cmd @ ("profile" | "resume-profile")), [name]) => {
            store.profile(name.to_str().ok_or("invalid pin")?, cmd == "resume-profile")?
        }
        (Some("install"), [file]) => store.install(Path::new(file))?,
        (Some("select"), [id]) => store.select(id.to_str().ok_or("invalid sequence")?.parse()?)?,
        (Some("verify"), []) => store.checked(store.current()?)?,
        (Some("pin"), [name]) => store.pin(name.to_str().ok_or("invalid pin")?)?,
        _ => return Err(USAGE.into()),
    };
    println!("{}", dir.display());
    Ok(())
}
fn main() {
    if let Err(e) = run() {
        eprintln!("deliver-update: {e}");
        std::process::exit(1);
    }
}
