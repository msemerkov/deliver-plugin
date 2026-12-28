use super::{bounded, common::Sandbox, hash};
use serde_json::{json, Value};
use std::{
    fs,
    os::unix::fs::{symlink, PermissionsExt},
    path::{Path, PathBuf},
};

pub(super) fn save(path: impl AsRef<Path>, data: impl AsRef<[u8]>) {
    fs::write(&path, data).unwrap();
    fs::set_permissions(path, fs::Permissions::from_mode(0o644)).unwrap();
}
pub(super) fn read(path: impl AsRef<Path>) -> String {
    fs::read_to_string(path).unwrap()
}
pub(super) fn doc(path: impl AsRef<Path>) -> Value {
    serde_json::from_str(&read(path)).unwrap()
}
pub(super) struct Flow {
    pub(super) s: Sandbox,
    pub(super) state: PathBuf,
    pub(super) oracle_modes: bool,
}
impl Flow {
    pub(super) fn new() -> Self {
        let s = Sandbox::new();
        // Relocatable Git binaries may locate git-upload-pack relative to argv[0].
        let upload = PathBuf::from(s.git(&["--exec-path"])).join("git-upload-pack");
        if upload.is_file() {
            symlink(upload, s.root.join("tools/git-upload-pack")).unwrap();
        }
        let state = s.data.join("state.json");
        Self {
            s,
            state,
            oracle_modes: false,
        }
    }
    pub(super) fn put(&self, file: &str, data: &str) {
        save(self.s.wt.join(file), data)
    }
    pub(super) fn write(&self, file: &str, data: &str) {
        save(self.s.data.join(file), data)
    }
    pub(super) fn load(&self) -> Value {
        let mut v = doc(&self.state);
        let checksum = v.as_object_mut().unwrap().remove("checksum").unwrap();
        assert_eq!(checksum, hash::digest(&v));
        v
    }
    pub(super) fn persist(&self, mut v: Value) {
        v["checksum"] = json!(hash::digest(&v));
        save(&self.state, v.to_string());
    }
    pub(super) fn call(&self, args: &[&str], error: Option<&str>) -> Value {
        let before = fs::read(&self.state).ok();
        let mut cmd = self.s.command(args);
        if self.oracle_modes {
            use std::os::unix::process::CommandExt;
            // Detached Git checkouts inherit umask. Match 2.8 fixture permissions
            // in the child only. All sandboxes and checkout roots are private.
            // SAFETY: umask is async-signal-safe and the callback allocates nothing.
            unsafe {
                cmd.pre_exec(|| {
                    libc::umask(0o022);
                    Ok(())
                });
            }
        }
        let out = bounded::output(&mut cmd, 30);
        assert_eq!(
            out.status.code(),
            Some(i32::from(error.is_some())),
            "{args:?} {out:?}"
        );
        if let Some(reason) = error {
            assert!(out.stdout.is_empty());
            let v: Value = serde_json::from_slice(&out.stderr).unwrap();
            assert!(
                v["reason"].as_str().unwrap().contains(reason),
                "{args:?} {v}"
            );
            assert_eq!(fs::read(&self.state).ok(), before);
            v
        } else {
            assert!(out.stderr.is_empty(), "{out:?}");
            serde_json::from_slice(&out.stdout).unwrap()
        }
    }
    pub(super) fn cmd(&self, args: &[&str]) -> Value {
        self.call(args, None)
    }
}
