//! Replay Python 2.8 context contracts against the native CLI.
#![cfg(not(feature = "legacy-compat"))]
#[path = "common/bounded.rs"]
mod bounded;
mod common;
#[path = "context/private.rs"]
mod context;
#[path = "context/advice.rs"]
mod context_advice;
#[path = "context/budget.rs"]
mod context_budget;
#[path = "context/routes.rs"]
mod context_routes;
#[path = "common/hash.rs"]
mod hash;
#[path = "common/inventory.rs"]
mod snapshot;

use common::Sandbox;
use serde_json::{json, Value};
use std::{
    collections::BTreeMap,
    fs,
    os::unix::fs::PermissionsExt,
    path::{Path, PathBuf},
    process::Output,
};

fn plugin() -> PathBuf {
    let exe = Path::new(env!("CARGO_BIN_EXE_deliver-engine"))
        .canonicalize()
        .unwrap();
    let dir = exe.parent().unwrap();
    if dir.ends_with("bin") {
        return dir.parent().unwrap().to_owned();
    }
    dir.ancestors()
        .find(|p| p.ends_with("engine-rs"))
        .and_then(Path::parent)
        .unwrap_or(Path::new(""))
        .to_owned()
}

fn fixture(s: &Sandbox, name: &str) -> Value {
    let src = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/fixtures/context")
        .join(format!("{name}.json"));
    fn expand(v: &mut Value, s: &Sandbox, plugin: &Path) {
        match v {
            Value::Object(m) => m.values_mut().for_each(|v| expand(v, s, plugin)),
            Value::Array(a) => a.iter_mut().for_each(|v| expand(v, s, plugin)),
            Value::String(t) => {
                for (prefix, dir) in [("$ROOT/", s.root.as_path()), ("$PLUGIN/", plugin)] {
                    if let Some(tail) = t.strip_prefix(prefix) {
                        *v = json!(dir.join(tail));
                        break;
                    }
                }
            }
            _ => {}
        }
    }
    let mut v = serde_json::from_slice(&fs::read(src).unwrap()).unwrap();
    expand(&mut v, s, &plugin());
    v
}

// json.dumps with default separators. Add spaces only outside quoted strings.
fn spaced(v: &Value) -> String {
    let mut out = String::new();
    let (mut quote, mut escape) = (false, false);
    for c in v.to_string().chars() {
        out.push(c);
        if escape {
            escape = false
        } else if c == '\\' {
            escape = true
        } else if c == '"' {
            quote = !quote
        } else if !quote && matches!(c, ':' | ',') {
            out.push(' ')
        }
    }
    out
}
fn document(v: &Value) -> Vec<u8> {
    use std::fmt::Write;
    let mut out = String::new();
    for unit in spaced(v).encode_utf16() {
        if unit < 127 {
            out.push(unit as u8 as char)
        } else {
            write!(out, "\\u{unit:04x}").unwrap()
        }
    }
    out.push('\n');
    out.into_bytes()
}
fn state_bytes(v: &Value) -> Vec<u8> {
    let mut st = v.clone();
    st["checksum"] = json!(hash::digest(v));
    document(&st)
}
fn persist(s: &Sandbox, st: &Value) {
    let file = if st["mode"] == "shadow" {
        "shadow.json"
    } else {
        "state.json"
    };
    fs::write(s.data.join(file), state_bytes(st)).unwrap()
}
fn parse(out: Output, code: i32) -> Value {
    assert_eq!(out.status.code(), Some(code), "{out:?}");
    let raw = if code == 0 {
        assert!(out.stderr.is_empty(), "{out:?}");
        out.stdout
    } else {
        assert!(out.stdout.is_empty(), "{out:?}");
        out.stderr
    };
    serde_json::from_slice(&raw).unwrap()
}
fn invoke(s: &Sandbox, args: &[&str], code: i32) -> Value {
    parse(
        bounded::output(
            s.command(args)
                .env_remove("DELIVER_SESSION_ID")
                .env("CODEX_THREAD_ID", "root"),
            20,
        ),
        code,
    )
}

// Recalculate the oracle estimate for the actual absolute paths and startup
// file lengths. Never read a path supplied by the CLI under test.
fn estimate(file: &mut Value) {
    let mut doc = file.clone();
    doc.as_object_mut()
        .unwrap()
        .remove("context_budget")
        .unwrap();
    let warnings = doc["warnings"].as_array_mut().unwrap();
    warnings.retain(|v| v != "context_budget_exceeded" && v != "missing_startup_files");
    let mut paths = vec![&file["role_path"], &file["profile_path"]];
    for field in ["spec_paths", "contract_paths"] {
        paths.extend(file[field].as_array().unwrap())
    }
    if file["role"] == "orchestrator" {
        paths.push(&file["instructions"]["path"])
    }
    let mut size = 0;
    let mut missing = false;
    for p in paths {
        match fs::metadata(p.as_str().unwrap()) {
            Ok(m) if m.is_file() => size += m.len(),
            _ => missing = true,
        }
    }
    if missing {
        warnings.push(json!("missing_startup_files"))
    }
    let tokens = (size + spaced(&doc).len() as u64).div_ceil(3);
    let budget = &mut file["context_budget"];
    budget["estimated_tokens"] = json!(tokens);
    if tokens + budget["observed_tokens"].as_u64().unwrap_or(0) > budget["limit"].as_u64().unwrap()
    {
        doc["warnings"]
            .as_array_mut()
            .unwrap()
            .push(json!("context_budget_exceeded"))
    }
    file["warnings"] = doc["warnings"].clone();
}

#[derive(Debug, PartialEq)]
enum Artifact {
    Link(PathBuf),
    Bytes(Vec<u8>),
}
fn saved(s: &Sandbox) -> BTreeMap<String, Artifact> {
    let dir = s.data.join("handoffs");
    let mut files = BTreeMap::new();
    if !dir.exists() {
        return files;
    }
    for entry in fs::read_dir(dir).unwrap() {
        let p = entry.unwrap().path();
        if p.extension().is_none_or(|x| x != "json") {
            continue;
        }
        let content = if p.is_symlink() {
            Artifact::Link(p.read_link().unwrap())
        } else {
            assert_eq!(p.metadata().unwrap().permissions().mode() & 0o777, 0o600);
            Artifact::Bytes(fs::read(&p).unwrap())
        };
        files.insert(
            p.file_name().unwrap().to_str().unwrap().to_string(),
            content,
        );
    }
    files
}

fn replay(s: &Sandbox, rows: &Value, i: usize) {
    let row = &rows[i];
    let args: Vec<_> = row["args"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap())
        .collect();
    let mut reply = row["reply"].clone();
    let mut files = saved(s);
    if !row["file"].is_null() {
        let mut file = match &row["file"] {
            Value::Bool(true) => reply.clone(),
            Value::Number(j) => rows[j.as_u64().unwrap() as usize]["reply"].clone(),
            other => other.clone(),
        };
        estimate(&mut file);
        for k in ["context_budget", "warnings"] {
            reply[k] = file[k].clone()
        }
        let path = Path::new(file["pointer"]["handoff_path"].as_str().unwrap());
        assert_eq!(path.parent(), Some(s.data.join("handoffs").as_path()));
        let name = path.file_name().unwrap().to_str().unwrap().to_string();
        if files
            .insert(name, Artifact::Bytes(document(&file)))
            .is_some()
        {
            fs::remove_file(path).unwrap()
        }
    }
    if let Some(cache) = row["cache"].as_object() {
        files.retain(|name, _| !name.starts_with("reads-"));
        for (name, data) in cache {
            files.insert(
                name.clone(),
                Artifact::Bytes(data.as_str().unwrap().as_bytes().to_vec()),
            );
        }
    }
    let result = invoke(s, &args, row["code"].as_i64().unwrap().try_into().unwrap());
    assert_eq!(result, reply, "{args:?}");
    assert_eq!(saved(s), files, "{args:?}");
}

fn tape(s: &Sandbox, name: &str, count: usize) -> Value {
    let rows = fixture(s, name);
    assert_eq!(rows.as_array().unwrap().len(), count);
    rows
}
