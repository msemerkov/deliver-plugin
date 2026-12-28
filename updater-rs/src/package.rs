//! Signed v1 package. No archive extractor, host programs or package code run here.
use crate::{read, Result};
use base64::{engine::general_purpose::STANDARD, Engine};
use ring::signature::{UnparsedPublicKey, ED25519};
use serde_json::Value;
use std::{
    collections::BTreeMap,
    env::consts::{ARCH, OS},
    fs,
    path::Path,
};

pub const BINARY: &str = "plugin/bin/deliver-engine";
pub const LIMIT: u64 = 64 << 20;
pub enum Entry {
    File(Vec<u8>),
    Link(String),
    Dir,
}
pub struct Package {
    pub id: u64,
    pub version: String,
    pub entries: BTreeMap<String, Entry>,
}

pub fn key(path: &Path) -> Result<Vec<u8>> {
    spki(&read(path, 44)?)
}

pub fn spki(der: &[u8]) -> Result<Vec<u8>> {
    if der.len() != 44
        || !der.starts_with(&[0x30, 0x2a, 0x30, 5, 6, 3, 0x2b, 0x65, 0x70, 3, 0x21, 0])
    {
        return Err("expected Ed25519 public key (SPKI DER)".into());
    }
    Ok(der.to_vec())
}

pub fn quote(path: &Path) -> Result<String> {
    let s = path.to_str().ok_or("invalid path")?;
    if s.chars().any(char::is_control) {
        return Err("invalid prefix".into());
    }
    let quoted = if s
        .bytes()
        .all(|c| c.is_ascii_alphanumeric() || b"_@%+=:,./-".contains(&c))
    {
        s.to_string()
    } else {
        format!("'{}'", s.replace('\'', "'\"'\"'"))
    };
    Ok(quoted)
}

fn bind(raw: &[u8], dir: &Path) -> Result<Vec<u8>> {
    let path = dir.join(BINARY);
    let quoted = quote(&path)?;
    let text = std::str::from_utf8(raw)?;
    let template = "/DELIVER_PREFIX/plugin/bin/deliver-engine";
    if !text.contains(template) {
        return Err("missing command template".into());
    }
    let escaped = serde_json::to_string(&quoted)?;
    let bound = text.replace(template, &escaped[1..escaped.len() - 1]);
    serde_json::from_str::<Value>(&bound)?;
    Ok(bound.into_bytes())
}

// The signed release owns the version. An updater may outlive several 3.x releases.
pub(super) fn supported(version: &str) -> bool {
    let mut parts = version.split('.');
    let number = |part: &str| part.parse::<u64>().is_ok_and(|n| n.to_string() == part);
    parts.next() == Some("3")
        && parts.next().is_some_and(number)
        && parts.next().is_some_and(number)
        && parts.next().is_none()
}

impl Package {
    pub fn verify(bytes: Vec<u8>, der: &[u8], root: &Path) -> Result<Self> {
        let (sig, raw) = bytes.split_at_checked(64).ok_or("truncated package")?;
        UnparsedPublicKey::new(&ED25519, &der[12..])
            .verify(raw, sig)
            .map_err(|_| "invalid signature")?;
        let doc: Value = serde_json::from_slice(raw)?;
        if doc["format"] != "deliver-native-v1"
            || doc["target"] != format!("{OS}-{ARCH}")
            || doc.as_object().is_none_or(|o| o.len() != 4)
            || serde_json::to_vec(&doc)? != raw
        {
            return Err("wrong format, target or encoding".into());
        }
        let id = doc["sequence"]
            .as_u64()
            .filter(|n| *n > 0)
            .ok_or("invalid sequence")?;
        let dir = root.join(format!("releases/{id}"));
        let files = doc["files"]
            .as_object()
            .filter(|o| o.len() <= 1024)
            .ok_or("invalid inventory")?;
        for required in [
            BINARY,
            "plugin/.claude-plugin/plugin.json",
            "plugin/skills/deliver/SKILL.md",
            "plugin/hooks/hooks.json",
            "plugin/docs/admission.md",
            "plugin/schemas/flow-state-v2.schema.json",
            "kimi/guard.json",
            "codex/hooks.json",
            "statusline.json",
            "antigravity/plugin.json",
            "kimi/skills/deliver/SKILL.md",
            "codex/skills/deliver/SKILL.md",
        ] {
            if !files.contains_key(required) {
                return Err(format!("missing {required}").into());
            }
        }
        let mut entries = BTreeMap::new();
        let mut claude = String::new();
        let mut base = String::new();
        for (name, data) in files {
            if name.len() > 512
                || name.split('/').any(|p| {
                    matches!(p, "" | "." | "..")
                        || !p
                            .bytes()
                            .all(|c| c.is_ascii_alphanumeric() || b"._-".contains(&c))
                })
                || !matches!(
                    name.split('/').next(),
                    Some("plugin" | "antigravity" | "codex" | "kimi" | "statusline.json")
                )
                || (name != BINARY && !name.ends_with(".md") && !name.ends_with(".json"))
            {
                return Err("unsafe file name".into());
            }
            let mut data = STANDARD.decode(data.as_str().ok_or("invalid file")?)?;
            if data.is_empty() {
                return Err("empty file".into());
            }
            if matches!(
                name.as_str(),
                "plugin/docs/legacy-workflow.md" | "plugin/schemas/flow-state.schema.json"
            ) {
                return Err("unsupported workflow".into());
            }
            if matches!(
                name.as_str(),
                "plugin/.claude-plugin/plugin.json" | "antigravity/plugin.json"
            ) {
                let info = crate::unique::strict(std::str::from_utf8(&data)?)
                    .ok_or("invalid plugin manifest")?;
                if info["name"] != "deliver" {
                    return Err("invalid Deliver version or sequence".into());
                }
                let version = info["version"].as_str().ok_or("missing plugin version")?;
                if name.starts_with("plugin/") {
                    claude = version.to_owned();
                } else {
                    base = version.to_owned();
                }
            }
            if matches!(
                name.as_str(),
                "plugin/hooks/hooks.json"
                    | "codex/hooks.json"
                    | "statusline.json"
                    | "kimi/guard.json"
            ) {
                data = bind(&data, &dir)?;
            }
            entries.insert(name.clone(), Entry::File(data));
        }
        if !supported(&base) || claude != format!("{base}+{id}") {
            return Err("invalid Deliver version or sequence".into());
        }
        for host in ["kimi", "codex"] {
            for name in ["bin", "docs", "schemas", "agents"] {
                entries.insert(
                    format!("{host}/skills/deliver/{name}"),
                    Entry::Link(format!("../../../plugin/{name}")),
                );
            }
        }
        for name in ["skills", "bin", "docs", "schemas"] {
            entries.insert(
                format!("antigravity/{name}"),
                Entry::Link(format!("../plugin/{name}")),
            );
        }
        entries.insert("signed.bundle".into(), Entry::File(bytes));
        for path in entries.keys().cloned().collect::<Vec<_>>() {
            for parent in Path::new(&path)
                .ancestors()
                .skip(1)
                .filter(|p| !p.as_os_str().is_empty())
            {
                if !matches!(
                    entries
                        .entry(parent.to_str().unwrap().into())
                        .or_insert(Entry::Dir),
                    Entry::Dir
                ) {
                    return Err("file or link used as directory".into());
                }
            }
        }
        for (path, entry) in &entries {
            if let Entry::Link(to) = entry {
                let target = to.trim_start_matches("../");
                if !matches!(entries.get(target), Some(Entry::Dir)) {
                    return Err(format!("missing target for {path}").into());
                }
            }
        }
        Ok(Self {
            id,
            version: base,
            entries,
        })
    }

    pub fn check(&self, dir: &Path) -> Result<()> {
        use std::os::unix::fs::MetadataExt;
        // BTreeMap orders parents before children. Never traverse a substituted link.
        let mut count = 0;
        for (name, entry) in &self.entries {
            let path = dir.join(name);
            let meta = path.symlink_metadata()?;
            let ok = match entry {
                Entry::Dir if meta.is_dir() => {
                    count += fs::read_dir(&path)?
                        .collect::<std::io::Result<Vec<_>>>()?
                        .len();
                    meta.mode() & 0o7777 == 0o500
                }
                Entry::File(data) if meta.is_file() => {
                    meta.nlink() == 1
                        && meta.mode() & 0o7777 == mode(name)
                        && read(&path, LIMIT)? == *data
                }
                Entry::Link(target) if meta.is_symlink() => {
                    fs::read_link(path)?.as_os_str() == Path::new(target).as_os_str()
                }
                _ => false,
            };
            if !ok {
                return Err(format!("modified: {name}").into());
            }
        }
        count += fs::read_dir(dir)?
            .collect::<std::io::Result<Vec<_>>>()?
            .len();
        if count != self.entries.len() {
            return Err("unexpected file".into());
        }
        Ok(())
    }
}
pub fn mode(name: &str) -> u32 {
    if name == BINARY {
        0o500
    } else {
        0o400
    }
}
