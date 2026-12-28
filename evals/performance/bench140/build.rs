use std::{env, process::Command};

fn main() {
    println!("cargo:rerun-if-changed=build.rs");
    let out = Command::new(env::var_os("RUSTC").unwrap())
        .arg("--version")
        .output()
        .unwrap();
    assert!(out.status.success());
    println!(
        "cargo:rustc-env=BENCH_RUSTC={}",
        String::from_utf8(out.stdout).unwrap().trim()
    );
}
