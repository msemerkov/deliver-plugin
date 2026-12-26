//! First use assumes a separately authenticated updater and kit digest.
use super::*;
use ring::digest::{digest, SHA256};
use std::{ffi::CString, os::unix::ffi::OsStrExt};

const DOMAIN: &[u8] = b"deliver-bootstrap-v1\0";
const SIZE: usize = DOMAIN.len() + 32 + 8 + 44 * 2;

fn publish(stage: &Path, root: &Path) -> Result<()> {
    let from = CString::new(stage.as_os_str().as_bytes())?;
    let to = CString::new(root.as_os_str().as_bytes())?;
    // A concurrent init, even an empty directory, must never be replaced.
    #[cfg(target_os = "macos")]
    let rc = unsafe { libc::renamex_np(from.as_ptr(), to.as_ptr(), libc::RENAME_EXCL) };
    #[cfg(target_os = "linux")]
    let rc = unsafe {
        libc::renameat2(
            libc::AT_FDCWD,
            from.as_ptr(),
            libc::AT_FDCWD,
            to.as_ptr(),
            libc::RENAME_NOREPLACE,
        )
    };
    if rc != 0 {
        return Err(std::io::Error::last_os_error().into());
    }
    Ok(())
}

pub fn provision(root: &Path, kit: &Path, pin: &str) -> Result<()> {
    let data = read(kit, SIZE as u64)?;
    if data.len() != SIZE || trust::fingerprint(&data) != pin {
        return Err("bootstrap fingerprint or size mismatch".into());
    }
    let body = data
        .strip_prefix(DOMAIN)
        .ok_or("invalid bootstrap format")?;
    let (binary, fields) = body.split_at(32);
    if digest(&SHA256, &read(&env::current_exe()?, LIMIT)?).as_ref() != binary {
        return Err("bootstrap updater mismatch".into());
    }
    let chain = trust::bootstrap(fields)?;
    let parent = root.parent().ok_or("missing parent")?;
    let stage = temp(parent)?;
    mkdir(&stage)?;
    let result: Result<serde_json::Value> = (|| {
        for name in ["pins", "releases"] {
            mkdir(&stage.join(name))?;
        }
        write(&stage.join("key.der"), &chain, 0o400)?;
        let store = Store::open(&stage)?;
        let status = store.trust.status();
        sync(&stage)?;
        publish(&stage, root)?;
        Ok(status)
    })();
    let status: serde_json::Value = match result {
        Ok(status) => status,
        Err(e) => {
            let _ = fs::remove_dir_all(stage);
            return Err(e);
        }
    };
    sync(parent)?;
    println!("{status}");
    Ok(())
}
