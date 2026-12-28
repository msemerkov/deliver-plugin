//! Offline end-to-end CLI tests. No inherited HOME, PATH or host credentials.
use base64::{engine::general_purpose::STANDARD, Engine};
use ring::{
    digest::{digest, SHA256},
    signature::{Ed25519KeyPair, KeyPair},
};
use serde_json::{json, Value};
use std::{
    env::{
        self,
        consts::{ARCH, OS},
    },
    fs,
    os::unix::fs::{MetadataExt, PermissionsExt},
    path::{Path, PathBuf},
    process::Command,
    sync::atomic::{AtomicUsize, Ordering},
};

const CLI: &str = env!("CARGO_BIN_EXE_deliver-update");
const DOMAIN: &[u8] = b"deliver-update-index-v1\0";
const HOST: &str = "antigravity";
fn platform() -> String {
    format!("{OS}-{ARCH}")
}
fn hash(bytes: &[u8]) -> String {
    digest(&SHA256, bytes)
        .as_ref()
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}
fn key(seed: u8) -> Ed25519KeyPair {
    Ed25519KeyPair::from_seed_unchecked(&[seed; 32]).unwrap()
}
fn der(seed: u8) -> Vec<u8> {
    [
        &[0x30, 0x2a, 0x30, 5, 6, 3, 0x2b, 0x65, 0x70, 3, 0x21, 0][..],
        key(seed).public_key().as_ref(),
    ]
    .concat()
}
fn signed(bytes: &[u8]) -> Vec<u8> {
    [key(7).sign(bytes).as_ref(), bytes].concat()
}
fn bundle(id: u64, version: &str, engine: &str) -> Vec<u8> {
    let mut files = json!({"plugin/bin/deliver-engine":STANDARD.encode(engine),
    "plugin/.claude-plugin/plugin.json":STANDARD.encode(json!({"name":"deliver","version":format!("{version}+{id}")}).to_string()),
    "antigravity/plugin.json":STANDARD.encode(json!({"name":"deliver","version":version}).to_string())});
    for p in [
        "plugin/skills/deliver/SKILL.md",
        "plugin/docs/admission.md",
        "plugin/schemas/flow-state-v2.schema.json",
        "plugin/agents/demo.md",
        "kimi/skills/deliver/SKILL.md",
        "codex/skills/deliver/SKILL.md",
    ] {
        files[p] = json!(STANDARD.encode("{}"));
    }
    for p in [
        "plugin/hooks/hooks.json",
        "kimi/guard.json",
        "codex/hooks.json",
        "statusline.json",
    ] {
        files[p] =
            json!(STANDARD.encode(r#"{"command":"/DELIVER_PREFIX/plugin/bin/deliver-engine"}"#));
    }
    signed(
        &serde_json::to_vec(
            &json!({"format":"deliver-native-v1","target":platform(),"sequence":id,"files":files}),
        )
        .unwrap(),
    )
}
const DOCTOR: &str = r#"#!/bin/sh
[ "$*" = "doctor --host antigravity" ] || exit 3
printf '%s\n' '{"runtime":"rust","host":"antigravity","client_ready":true,"local_tools":true}'
"#;

struct Case {
    home: PathBuf,
    store: PathBuf,
    kit: String,
}
impl Drop for Case {
    fn drop(&mut self) {
        fn unseal(dir: &Path) {
            fs::set_permissions(dir, fs::Permissions::from_mode(0o700)).unwrap();
            for file in fs::read_dir(dir).unwrap() {
                let file = file.unwrap();
                if file.file_type().unwrap().is_dir() {
                    unseal(&file.path());
                }
            }
        }
        unseal(&self.home);
        fs::remove_dir_all(&self.home).unwrap();
    }
}
impl Case {
    fn new() -> Self {
        static NEXT: AtomicUsize = AtomicUsize::new(0);
        let home = env::temp_dir().canonicalize().unwrap().join(format!(
            "deliver проверка ' {} {}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&home).unwrap();
        let kit = [
            &b"deliver-bootstrap-v1\0"[..],
            digest(&SHA256, &fs::read(CLI).unwrap()).as_ref(),
            &1u64.to_be_bytes(),
            &der(7),
            &der(8),
        ]
        .concat();
        fs::write(home.join("bootstrap.kit"), &kit).unwrap();
        fs::write(home.join("first"), bundle(1, "3.0.0", DOCTOR)).unwrap();
        fs::write(home.join("second"), bundle(2, "3.1.0", DOCTOR)).unwrap();
        // A concurrent fork can retain a copy's writer until exec and trigger
        // Linux ETXTBSY. /proc/self/exe resolves the alias for bootstrap.
        #[cfg(target_os = "linux")]
        std::os::unix::fs::symlink(CLI, home.join("deliver")).unwrap();
        // On macOS current_exe keeps the alias and bootstrap uses O_NOFOLLOW.
        #[cfg(not(target_os = "linux"))]
        fs::copy(CLI, home.join("deliver")).unwrap();
        Self {
            store: home.join(".deliver-native"),
            home,
            kit: hash(&kit),
        }
    }
    fn run(&self, args: &[&str], ok: bool) -> String {
        let output = Command::new(self.home.join("deliver"))
            .current_dir(&self.home)
            .env_clear()
            .env("HOME", &self.home)
            .env("PATH", self.home.join("empty"))
            .args(args)
            .output()
            .unwrap();
        assert_eq!(output.status.success(), ok, "{args:?} {output:?}");
        String::from_utf8(if ok { output.stdout } else { output.stderr }).unwrap()
    }
    fn json(&self, args: &[&str]) -> Value {
        serde_json::from_str(self.run(args, true).lines().last().unwrap()).unwrap()
    }
    fn install(&self) {
        let report = self.json(&[
            "install",
            "--kit",
            "bootstrap.kit",
            "--kit-sha256",
            &self.kit,
            "--bundle",
            "first",
            "--target",
            HOST,
        ]);
        assert_eq!(report["ok"], true);
        assert_eq!(report["version"], "3.0.0");
    }
    fn index(&self) -> Value {
        let h = hash(&fs::read(self.home.join("second")).unwrap());
        json!({"bundles":{(platform()):h},"sequence":2,"version":"3.1.0"})
    }
    fn sign(&self, doc: &Value) {
        fs::write(
            self.home.join("index"),
            signed(&[DOMAIN, &serde_json::to_vec(doc).unwrap()].concat()),
        )
        .unwrap();
    }
    fn snapshot(&self) -> Vec<String> {
        fn walk(dir: &Path, out: &mut Vec<String>) {
            let meta = dir.symlink_metadata().unwrap();
            let contents = if meta.is_symlink() {
                format!("{:?}", dir.read_link().unwrap())
            } else if meta.is_file() {
                hash(&fs::read(dir).unwrap())
            } else {
                String::new()
            };
            out.push(format!(
                "{dir:?} {} {} {:?} {contents}",
                meta.ino(),
                meta.mode(),
                meta.modified().unwrap()
            ));
            if meta.is_dir() {
                for item in fs::read_dir(dir).unwrap() {
                    walk(&item.unwrap().path(), out)
                }
            }
        }
        let mut out = vec![];
        walk(&self.store, &mut out);
        out.sort();
        out
    }
}
#[cfg(target_os = "linux")]
#[test]
fn cli_aliases_share_the_built_executable_without_copying_it() {
    let built = fs::metadata(CLI).unwrap();
    let first = Case::new();
    let second = Case::new();
    assert_ne!(first.home, second.home);
    for case in [&first, &second] {
        let alias = fs::metadata(case.home.join("deliver")).unwrap();
        assert_eq!((alias.dev(), alias.ino()), (built.dev(), built.ino()));
    }
}

#[test]
fn signed_round_trip_with_pins_and_legacy_interface() {
    let c = Case::new();
    assert!(c.run(&["--version"], true).contains(&platform()));
    assert!(c.run(&["--help"], true).contains("update --check"));
    assert!(!c.store.exists());
    c.install();
    let root = c.store.to_str().unwrap();
    assert_eq!(
        c.json(&["doctor", "--host", HOST])["clients"][HOST]["ok"],
        true
    );
    c.run(&["doctor", "--host", "codex"], false);
    let pin = c.run(&["pin", root, "active"], true);
    c.sign(&c.index());
    fs::copy(c.home.join("index"), c.store.join("update.index")).unwrap();
    let before = c.snapshot();
    for args in [
        &["update", "--check"][..],
        &["update", "--check", "--bundle", "second"],
        &[
            "update", "--check", "--bundle", "second", "--index", "index",
        ],
    ] {
        let result = c.json(args);
        assert_eq!(result["status"], "available");
        assert_eq!(result["platform"], platform());
        assert_eq!(result["candidate"]["version"], "3.1.0");
        assert_eq!(result["current"]["sequence"], 1);
    }
    assert_eq!(before, c.snapshot());
    let result = c.json(&[
        "update", "--index", "index", "--bundle", "second", "--target", HOST,
    ]);
    assert_eq!(result["sequence"], 2);
    assert_eq!(c.json(&["update", "--check"])["status"], "current");
    assert_eq!(c.run(&["pin", root, "active"], true), pin);
    assert!(c.run(&["version"], true).contains("3.1.0"));
    assert!(c.run(&["verify", root], true).contains("releases/2"));
    c.run(&["update", "--bundle", "second", "--target", HOST], false);
    c.run(&["rollback", "--sequence", "1", "--target", HOST], true);
    assert_eq!(c.json(&["version", "--json"])["current"]["sequence"], 1);
    assert_eq!(c.json(&["update", "--check"])["status"], "installed");
    c.run(&["update", "--check", "--bundle", "first"], false);
    c.run(&["rollback", "--sequence", "2", "--target", HOST], false);
    c.run(&["select", root, "2"], true);
    c.run(&["register", root, HOST], true);
}
#[test]
fn invalid_check_and_interrupted_move_are_read_only() {
    let c = Case::new();
    c.install();
    let before = c.snapshot();
    for args in [
        &["update", "--check"][..],
        &["update", "--check", "--check"],
        &["update", "--check", "--target", "all"],
        &["update", "--check", "--store", "."],
        &["update", "--check", "--bundle", "--index"],
        &["update", "--check", "--bundle", "bootstrap.kit"],
        &["rollback", "--sequence", "01"],
        &["doctor", "--host", "all"],
        &["register", "--target", HOST, "--chat-approvals"],
    ] {
        c.run(args, false);
    }
    assert_eq!(before, c.snapshot());
    fs::write(c.store.join(".moving"), "broken marker").unwrap();
    let before = c.snapshot();
    for args in [
        &["update", "--check", "--bundle", "second"][..],
        &["version"],
    ] {
        assert!(c.run(args, false).contains("unfinished store move"));
    }
    assert_eq!(before, c.snapshot());
}
#[test]
fn signature_encoding_platform_epoch_and_digest_are_checked() {
    let c = Case::new();
    c.install();
    let before = c.snapshot();
    let path = c.home.join("index");
    for (field, value) in [
        ("bundles", json!({})),
        ("bundles", json!({"other":"0".repeat(64)})),
        ("bundles", json!({(platform()):"A".repeat(64)})),
        ("sequence", json!(0)),
        ("version", json!("4.0.0")),
        ("url", json!("file:///tmp/other")),
    ] {
        let mut index = c.index();
        index[field] = value;
        c.sign(&index);
        c.run(&["update", "--check", "--index", "index"], false);
    }
    let raw = serde_json::to_vec(&c.index()).unwrap();
    let mut bad_signature = signed(&[DOMAIN, &raw].concat());
    bad_signature[0] ^= 1;
    for bytes in [
        bad_signature,
        signed(&raw),
        signed(&[DOMAIN, &raw, b"\n"].concat()),
        vec![0; 63],
        vec![0; 65537],
    ] {
        fs::write(&path, bytes).unwrap();
        c.run(&["update", "--check", "--index", "index"], false);
    }
    let mut index = c.index();
    index["bundles"][platform()] = json!("0".repeat(64));
    c.sign(&index);
    for args in [
        &[
            "update", "--check", "--index", "index", "--bundle", "second",
        ][..],
        &[
            "update", "--index", "index", "--bundle", "second", "--target", HOST,
        ],
    ] {
        assert!(c.run(args, false).contains("disagree"));
    }
    assert_eq!(before, c.snapshot());
}
#[test]
fn kit_pin_failure_and_retry_after_failed_client_probe() {
    let c = Case::new();
    c.run(
        &[
            "install",
            "--kit",
            "bootstrap.kit",
            "--kit-sha256",
            "bad",
            "--bundle",
            "first",
            "--target",
            HOST,
        ],
        false,
    );
    assert!(!c.store.exists());
    let root = c.store.to_str().unwrap();
    c.run(&["bootstrap", root, "bootstrap.kit", &c.kit], true);
    c.run(&["install", "--bundle", "first", "--target", HOST], true);
    fs::write(
        c.home.join("broken"),
        bundle(2, "3.1.0", "#!/bin/sh\nexit 1\n"),
    )
    .unwrap();
    let result = c.run(&["update", "--bundle", "broken", "--target", HOST], false);
    assert!(result.contains("release 2 selected") && result.contains("deliver register --store"));
    assert_eq!(c.json(&["version", "--json"])["current"]["sequence"], 2);
    c.run(&["rollback", "--sequence", "1", "--target", HOST], true);
    assert_eq!(c.json(&["register", "--target", HOST])["ok"], true);
}

#[test]
fn revoked_store_is_not_repaired_by_check() {
    let c = Case::new();
    c.install();
    c.run(&["revoke", c.store.to_str().unwrap(), &hash(&der(7))], true);
    // Reproduce a crash between trust commit and quarantine. macOS 15
    // requires write access to the moved directory itself. Reseal the same
    // directory through its open descriptor even if the rename fails.
    let hidden = c.store.join("releases/.revoked-1");
    let original = c.store.join("releases/1");
    let dir = fs::File::open(&hidden).unwrap();
    let sealed = dir.metadata().unwrap();
    assert!(sealed.is_dir());
    assert_eq!(sealed.mode() & 0o7777, 0o500);
    dir.set_permissions(fs::Permissions::from_mode(0o700))
        .unwrap();
    let moved = fs::rename(&hidden, &original);
    dir.set_permissions(sealed.permissions()).unwrap();
    moved.unwrap();
    let restored = original.symlink_metadata().unwrap();
    assert_eq!(restored.ino(), sealed.ino());
    assert_eq!(restored.mode(), sealed.mode());
    drop(dir);
    let before = c.snapshot();
    c.run(&["update", "--check", "--bundle", "second"], false);
    c.run(&["version"], false);
    assert_eq!(before, c.snapshot());
}

#[test]
fn discovery_uses_the_current_key_and_signing_floor_after_rotation() {
    let c = Case::new();
    c.install();
    let rotation = [
        &b"deliver-rotation-v1\0"[..],
        &1u64.to_be_bytes(),
        &3u64.to_be_bytes(),
        &der(7),
        &der(9),
    ]
    .concat();
    let sign_new = |raw: &[u8]| [key(9).sign(raw).as_ref(), raw].concat();
    fs::write(c.home.join("old"), signed(&rotation)).unwrap();
    fs::write(c.home.join("new"), sign_new(&rotation)).unwrap();
    c.run(&["rotate", c.store.to_str().unwrap(), "old", "new"], true);

    let before = c.snapshot();
    let check = ["update", "--check", "--index", "index"];
    let mut doc = c.index();
    let index = |doc: &Value| sign_new(&[DOMAIN, &serde_json::to_vec(doc).unwrap()].concat());
    fs::write(c.home.join("index"), index(&doc)).unwrap();
    assert!(c.run(&check, false).contains("stale signing epoch"));
    doc["sequence"] = json!(3);
    c.sign(&doc);
    assert!(c.run(&check, false).contains("invalid index signature"));
    fs::write(c.home.join("index"), index(&doc)).unwrap();
    assert_eq!(c.json(&check)["status"], "available");
    assert_eq!(before, c.snapshot());
}
