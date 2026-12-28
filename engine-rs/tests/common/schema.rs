//! Optional external Draft 2020-12 validation. The release suite supplies the
//! validator explicitly, while a plain engine build has no schema dependencies.
use crate::{bounded, common::Sandbox};
use serde_json::Value;
use std::{env, fs, io::Seek, os::unix::fs::OpenOptionsExt, path::PathBuf, process::Command};

pub fn check(s: &Sandbox, valid: bool, doc: &Value) {
    let Some(program) = env::var_os("DELIVER_SCHEMA_VALIDATOR") else {
        return;
    };
    assert!(!program.is_empty(), "empty DELIVER_SCHEMA_VALIDATOR");
    let program = PathBuf::from(program)
        .canonicalize()
        .expect("DELIVER_SCHEMA_VALIDATOR");
    let verdict = if valid { "valid" } else { "invalid" };
    let path = s.root.join("schema-input");
    let mut input = fs::File::options()
        .create_new(true)
        .read(true)
        .write(true)
        .mode(0o600)
        .open(&path)
        .unwrap();
    fs::remove_file(path).unwrap();
    serde_json::to_writer(&mut input, doc).unwrap();
    input.rewind().unwrap();
    let mut command = Command::new(program);
    command
        .current_dir(&s.root)
        .env_clear()
        .arg(verdict)
        .stdin(input);
    let out = bounded::output(&mut command, 15);
    assert!(
        out.status.success() && out.stderr.is_empty(),
        "validator failed: {out:?}"
    );
    assert_eq!(out.stdout, format!("{verdict}\n").as_bytes());
    println!(
        "schema-verified {} {verdict}",
        std::thread::current().name().unwrap()
    );
}
