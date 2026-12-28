//! Offline discovery. An index is signed by the current release key and
//! identifies complete signed bundles, never executable download instructions.
use super::*;
use ring::signature::{UnparsedPublicKey, ED25519};
use serde_json::{json, Value};
use std::env::consts::{ARCH, OS};

const DOMAIN: &[u8] = b"deliver-update-index-v1\0";
pub(super) fn platform() -> String {
    format!("{OS}-{ARCH}")
}

#[derive(PartialEq, Eq)]
pub(super) struct Release {
    sequence: u64,
    version: String,
    sha256: String,
}

impl Release {
    fn from_package(pkg: &Package) -> Result<Self> {
        let Some(Entry::File(bytes)) = pkg.entries.get("signed.bundle") else {
            return Err("missing signed bundle".into());
        };
        Ok(Self {
            sequence: pkg.id,
            version: pkg.version.clone(),
            sha256: trust::fingerprint(bytes),
        })
    }
    pub(super) fn info(&self) -> Value {
        json!({"sequence":self.sequence,"version":self.version,"sha256":self.sha256})
    }
    fn verify_index(store: &Store, path: &Path) -> Result<Self> {
        let (floor, key) = store.trust.latest()?;
        let data = read(path, 64 * 1024)?;
        let (sig, signed) = data.split_at_checked(64).ok_or("truncated update index")?;
        UnparsedPublicKey::new(&ED25519, &key[12..])
            .verify(signed, sig)
            .map_err(|_| "invalid index signature")?;
        let raw = signed.strip_prefix(DOMAIN).ok_or("wrong index format")?;
        let doc = unique::strict(std::str::from_utf8(raw)?).ok_or("invalid update index")?;
        let valid_hash = |v: &Value| {
            v.as_str().is_some_and(|s| {
                s.len() == 64
                    && s.bytes()
                        .all(|c| c.is_ascii_digit() || matches!(c, b'a'..=b'f'))
            })
        };
        let bundles = doc["bundles"].as_object().ok_or("missing bundle map")?;
        if doc.as_object().is_none_or(|o| o.len() != 3)
            || serde_json::to_vec(&doc)? != raw
            || bundles.iter().any(|(target, hash)| {
                !matches!(
                    target.as_str(),
                    "macos-aarch64" | "macos-x86_64" | "linux-x86_64" | "linux-aarch64"
                ) || !valid_hash(hash)
            })
        {
            return Err("invalid update index fields or encoding".into());
        }
        let version = doc["version"]
            .as_str()
            .filter(|v| package::supported(v))
            .ok_or("unsupported index version")?;
        let sequence = doc["sequence"]
            .as_u64()
            .filter(|n| *n >= floor)
            .ok_or("invalid sequence or stale signing epoch")?;
        let sha256 = bundles
            .get(&platform())
            .and_then(Value::as_str)
            .ok_or("no bundle for this platform")?;
        Ok(Self {
            sequence,
            version: version.into(),
            sha256: sha256.into(),
        })
    }
}

impl Store {
    pub(super) fn active(&self) -> Result<Release> {
        Release::from_package(&self.checked_package(self.current()?)?)
    }
    pub(super) fn matched(&self, bundle: &Path, index: Option<&Path>) -> Result<Package> {
        let candidate = self.candidate(bundle)?;
        if let Some(path) = index {
            if Release::verify_index(self, path)? != Release::from_package(&candidate)? {
                return Err("signed index and bundle disagree".into());
            }
        }
        Ok(candidate)
    }
    pub(super) fn check_update(
        &self,
        bundle: Option<&Path>,
        index: Option<&Path>,
    ) -> Result<Value> {
        let current = self.active()?;
        let candidate = if let Some(source) = bundle {
            Release::from_package(&self.matched(source, index)?)?
        } else {
            Release::verify_index(self, index.unwrap_or(&self.root.join("update.index")))?
        };
        let highest = self.highest()?;
        let status = if candidate.sequence > highest {
            "available"
        } else if candidate.sequence == highest && candidate.sequence == current.sequence {
            if candidate != current {
                return Err("current sequence conflicts with signed candidate".into());
            }
            "current"
        } else if candidate.sequence == highest {
            if candidate != Release::from_package(&self.checked_package(highest)?)? {
                return Err("installed sequence conflicts with signed candidate".into());
            }
            "installed"
        } else {
            return Err("stale update sequence".into());
        };
        Ok(
            json!({"status":status,"platform":platform(),"current":current.info(),"highest_sequence":highest,"candidate":candidate.info()}),
        )
    }
}
