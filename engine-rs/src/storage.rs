//! Same-directory replacement under the engine lock for workflow writes.
use crate::{canonical::document, workspace, Result};
use serde_json::Value;
use std::{
    fs::{self, File, OpenOptions},
    io::{self, Read, Write},
    os::{fd::AsRawFd, unix::fs::OpenOptionsExt},
    path::Path,
};
fn error(e: io::Error) -> String {
    e.to_string()
}
pub fn lock() -> Result<File> {
    workspace::identity()?;
    fs::create_dir_all(".agents/deliver").map_err(error)?;
    lock_path(Path::new(".agents/deliver/engine.lock"))
}

pub fn lock_path(path: &Path) -> Result<File> {
    let file = OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .mode(0o600)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)
        .map_err(error)?;
    if !file.metadata().map_err(error)?.is_file() {
        return Err("unsafe_lock".into());
    }
    // SAFETY: file owns the fd until the write operation has finished.
    if unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX) } != 0 {
        return Err(error(io::Error::last_os_error()));
    }
    Ok(file)
}

pub fn nonce() -> Result<u128> {
    let mut bytes = [0u8; 16];
    File::open("/dev/urandom")
        .and_then(|mut f| f.read_exact(&mut bytes))
        .map_err(error)?;
    Ok(u128::from_ne_bytes(bytes))
}
pub fn uuid4() -> Result<String> {
    let id = (nonce()? & !((15u128 << 76) | (3u128 << 62))) | (4u128 << 76) | (2u128 << 62);
    Ok(format!("{id:032x}"))
}

pub fn atomic(target: &Path, value: &Value) -> Result<()> {
    atomic_checked(target, value, || Ok(()))
}

pub fn atomic_pretty(target: &Path, value: &Value) -> Result<()> {
    let mut data = crate::canonical::pretty_ascii(value);
    data.push('\n');
    write(target, data.as_bytes(), Install::Replace, || Ok(()))
}

pub fn atomic_checked(
    target: &Path,
    value: &Value,
    check: impl FnOnce() -> Result<()>,
) -> Result<()> {
    let mut data = document(value, true);
    data.push('\n');
    write(target, data.as_bytes(), Install::Replace, check)
}

// Do not rely on the engine lock for older tools or manual imports. Only
// install a fully synced state if the name is still vacant at publication.
pub fn create_state(target: &Path, value: &Value) -> Result<()> {
    let mut data = document(value, true);
    data.push('\n');
    write(target, data.as_bytes(), Install::Create, || Ok(()))
}

// Publish only a complete backup. A hard link cannot replace an existing entry.
pub fn backup(target: &Path, bytes: &[u8]) -> Result<()> {
    if !target.try_exists().map_err(|_| "legacy_backup_conflict")? && !target.is_symlink() {
        write(target, bytes, Install::Backup, || Ok(()))?;
    }
    let file = workspace::regular(target).map_err(|_| "legacy_backup_conflict")?;
    let mut saved = Vec::new();
    (&file).read_to_end(&mut saved).map_err(error)?;
    if saved != bytes {
        return Err("legacy_backup_conflict".into());
    }
    file.sync_all().map_err(error)?;
    File::open(target.parent().ok_or("unsafe_path")?)
        .and_then(|d| d.sync_all())
        .map_err(error)
}

enum Install {
    Replace,
    Create,
    Backup,
}

fn write(
    target: &Path,
    data: &[u8],
    mode: Install,
    check: impl FnOnce() -> Result<()>,
) -> Result<()> {
    let _grant = if target == crate::ready::state_path() {
        crate::ready::write_lock()?
    } else {
        None
    };
    let parent = target.parent().ok_or("unsafe_path")?;
    let dir = File::open(parent).map_err(error)?;
    let tmp = parent.join(format!(".deliver-{:032x}", nonce()?));
    let mut f = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&tmp)
        .map_err(error)?;
    let result = (|| -> Result<()> {
        #[cfg(test)]
        let data = {
            let (prefix, rest) = data.split_at(data.len() / 2);
            f.write_all(prefix).map_err(error)?;
            interrupt(target, "partial");
            rest
        };
        f.write_all(data).map_err(error)?;
        f.sync_all().map_err(error)?;
        #[cfg(test)]
        interrupt(target, "synced");
        check()?;
        if !matches!(mode, Install::Replace) {
            match fs::hard_link(&tmp, target) {
                Ok(()) => (),
                Err(e) if e.kind() == io::ErrorKind::AlreadyExists => {
                    // A retry can reuse a byte-identical backup (verified by backup()).
                    if matches!(mode, Install::Create) {
                        return Err("state_exists_or_wrong_mode".into());
                    }
                }
                Err(e) => return Err(error(e)),
            }
            #[cfg(test)]
            interrupt(target, "linked");
            fs::remove_file(&tmp).map_err(error)?;
        } else {
            fs::rename(&tmp, target).map_err(error)?;
        }
        #[cfg(test)]
        interrupt(target, "renamed");
        Ok(())
    })();
    if let Err(e) = result {
        let _ = fs::remove_file(tmp);
        return Err(e);
    }
    dir.sync_all().map_err(error)?;
    #[cfg(test)]
    interrupt(target, "committed");
    Ok(())
}

// Test binary only. SIGKILL skips destructors and unlocks through process exit.
#[cfg(test)]
fn interrupt(path: &Path, point: &str) {
    if std::env::var("DELIVER_TEST_PAUSE").ok().as_deref()
        == Some(&format!("{}:{point}", path.display()))
    {
        // SAFETY: the parent resumes this test child after simulating an external edit.
        unsafe {
            libc::raise(libc::SIGSTOP);
        }
    }
    if std::env::var("DELIVER_TEST_CRASH").ok().as_deref()
        == Some(&format!("{}:{point}", path.display()))
    {
        // SAFETY: raise targets only the calling test process.
        unsafe {
            libc::raise(libc::SIGKILL);
        }
    }
}

#[test]
#[ignore = "launched in a disposable worktree by intake_contract.py"]
fn crash_writer() {
    let args: Vec<String> =
        serde_json::from_str(&std::env::var("DELIVER_TEST_REQUEST").unwrap()).unwrap();
    let result = crate::run(&args, &mut None);
    if let Ok(expected) = std::env::var("DELIVER_TEST_REJECTION") {
        assert_eq!(result, Err(expected));
        return;
    }
    panic!("crash point not reached: {result:?}");
}
