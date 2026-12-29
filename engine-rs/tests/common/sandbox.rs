//! Linked checkouts for black-box CLI tests. No inherited credentials or network remotes.
use std::{
    env, fs,
    os::unix::fs::{symlink, DirBuilderExt, PermissionsExt},
    path::PathBuf,
    process::{Command, Stdio},
    sync::atomic::{AtomicU64, Ordering},
};

pub struct Sandbox {
    pub root: PathBuf,
    pub main: PathBuf,
    pub wt: PathBuf,
    pub data: PathBuf,
}

impl Drop for Sandbox {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.root);
    }
}

impl Sandbox {
    pub fn new() -> Self {
        static NEXT: AtomicU64 = AtomicU64::new(0);
        let root = env::temp_dir().canonicalize().unwrap().join(format!(
            "deliver-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::DirBuilder::new().mode(0o700).create(&root).unwrap();
        let main = root.join("main");
        let wt = root.join("worktree");
        let data = wt.join(".agents/deliver");
        let s = Self {
            root,
            main,
            wt,
            data,
        };
        let tools = s.root.join("tools");
        fs::create_dir(&tools).unwrap();
        for name in ["git", "true"] {
            let path = env::split_paths(&env::var_os("PATH").unwrap())
                .map(|dir| dir.join(name))
                .find(|file| file.is_file())
                .unwrap();
            symlink(path.canonicalize().unwrap(), tools.join(name)).unwrap();
        }
        fs::create_dir(&s.main).unwrap();
        let main_git = |args: &[&str]| {
            let out = s
                .base("git")
                .current_dir(&s.main)
                .args(args)
                .output()
                .unwrap();
            assert!(out.status.success(), "{args:?} {out:?}");
        };
        main_git(&["init", "-q", "-b", "main"]);
        main_git(&["init", "--bare", "-q", "-b", "main", "../origin.git"]);
        main_git(&[
            "remote",
            "add",
            "origin",
            s.root.join("origin.git").to_str().unwrap(),
        ]);
        for (name, bytes) in [(".gitignore", ".agents/\n"), ("product", "initial")] {
            let p = s.main.join(name);
            fs::write(&p, bytes).unwrap();
            fs::set_permissions(p, fs::Permissions::from_mode(0o644)).unwrap();
        }
        main_git(&["add", "."]);
        main_git(&["commit", "-qm", "base"]);
        main_git(&["push", "-q", "origin", "main"]);
        main_git(&[
            "worktree",
            "add",
            "-qb",
            "feature/demo",
            s.wt.to_str().unwrap(),
        ]);
        fs::write(s.main.join("product"), "unsaved user edits").unwrap();
        fs::create_dir_all(&s.data).unwrap();
        fs::write(s.data.join("plan.md"), "confirmed").unwrap();
        // The reference snapshots include file modes, independent of umask.
        for file in [
            s.data.join("plan.md"),
            s.wt.join(".gitignore"),
            s.wt.join("product"),
        ] {
            fs::set_permissions(file, fs::Permissions::from_mode(0o644)).unwrap();
        }
        s.assert_main_intact();
        s
    }

    pub(super) fn base(&self, exe: &str) -> Command {
        let mut cmd = Command::new(exe);
        cmd.env_clear()
            .current_dir(&self.wt)
            .stdin(Stdio::null())
            .env("HOME", &self.root)
            .env("TMPDIR", &self.root)
            .env("PATH", self.root.join("tools"))
            .env("DELIVER_SESSION_ID", "primary")
            .env("GIT_CONFIG_NOSYSTEM", "1")
            .env("GIT_ALLOW_PROTOCOL", "file")
            .env("GIT_TERMINAL_PROMPT", "0")
            .env("GIT_AUTHOR_DATE", "2020-01-01T00:00:00Z")
            .env("GIT_COMMITTER_DATE", "2020-01-01T00:00:00Z")
            .env("GIT_AUTHOR_NAME", "Test")
            .env("GIT_AUTHOR_EMAIL", "test@example.org")
            .env("GIT_COMMITTER_NAME", "Test")
            .env("GIT_COMMITTER_EMAIL", "test@example.org");
        cmd
    }

    pub fn git(&self, args: &[&str]) -> String {
        let out = self.base("git").args(args).output().unwrap();
        assert!(out.status.success(), "{args:?} {out:?}");
        String::from_utf8(out.stdout).unwrap().trim().to_owned()
    }
}

impl Sandbox {
    pub fn assert_main_intact(&self) {
        let mut names: Vec<_> = fs::read_dir(&self.main)
            .unwrap()
            .map(|entry| entry.unwrap().file_name())
            .collect();
        names.sort();
        assert_eq!(names, [".git", ".gitignore", "product"]);
        for (name, expected) in [
            (".gitignore", ".agents/\n"),
            ("product", "unsaved user edits"),
        ] {
            let path = self.main.join(name);
            assert!(path.symlink_metadata().unwrap().is_file());
            assert_eq!(fs::read(path).unwrap(), expected.as_bytes());
        }
    }
}
