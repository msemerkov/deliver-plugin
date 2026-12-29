//! Child processes must retain a writable private temp directory after env_clear.
#[path = "common/sandbox.rs"]
mod sandbox;

use sandbox::Sandbox;
use std::{fs, path::Path};

#[test]
fn child_uses_private_tmpdir() {
    let s = Sandbox::new();
    let out = s
        .base("/bin/sh")
        .args([
            "-c",
            r#"set -eu
            test -z "${GH_TOKEN-}${SSH_AUTH_SOCK-}${CODEX_HOME-}"
            printf %s "${TMPDIR-}"
            if test -n "${TMPDIR-}"; then
                printf private > "$TMPDIR/child.tmp"
            fi"#,
        ])
        .output()
        .unwrap();
    assert!(out.status.success(), "{out:?}");
    let child = String::from_utf8(out.stdout).unwrap();
    assert_eq!(Path::new(&child), s.root, "child must use fixture TMPDIR");
    assert_eq!(fs::read(s.root.join("child.tmp")).unwrap(), b"private");
    assert_eq!(s.git(&["status", "--porcelain"]), "");
    s.assert_main_intact();
}
