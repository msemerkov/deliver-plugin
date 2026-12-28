//! Replay an atomic trust journal. Local operator decisions can restrict trust.
//! Only a separate, pinned recovery authority can restart a revoked lineage.
use super::*;
use ring::{
    digest::{digest, SHA256},
    signature::{UnparsedPublicKey, ED25519},
};

const DOMAIN: &[u8] = b"deliver-rotation-v1\0";
const RECOVERY: &[u8] = b"deliver-recovery-v1\0";
const LEGACY: &[u8] = b"deliver-chain-v1\0";
const MAGIC: &[u8] = b"deliver-chain-v2\0";
const KEY: usize = 44;
const BODY: usize = DOMAIN.len() + 16 + 2 * KEY;
const RECORD: usize = 128 + BODY;
const PROOF: usize = 64 + RECOVERY.len() + 32 + 16 + KEY;
const MAX: usize = 128;

pub(super) fn fingerprint(data: &[u8]) -> String {
    digest(&SHA256, data)
        .as_ref()
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

fn encode(body: &[u8]) -> Vec<u8> {
    [MAGIC, digest(&SHA256, body).as_ref(), body].concat()
}

pub(super) fn bootstrap(fields: &[u8]) -> Result<Vec<u8>> {
    let (floor, keys) = fields.split_at(8);
    let (release, rescue) = keys.split_at(KEY);
    package::spki(release)?;
    package::spki(rescue)?;
    if release == rescue || floor == [0; 8] {
        return Err("invalid bootstrap keys or minimum".into());
    }
    Ok(encode(&[release, b"B", floor, rescue].concat()))
}

struct Epoch {
    first: u64,
    key: Vec<u8>,
    independent: bool,
    revoked: bool,
}

pub struct Trust {
    raw: Vec<u8>,
    epochs: Vec<Epoch>,
    authority: Option<Vec<u8>>,
}

impl Trust {
    pub fn load(path: &Path) -> Result<Self> {
        let file = read(path, 256 * 1024)?;
        let (bytes, legacy) = if let Some(chain) = file.strip_prefix(MAGIC) {
            let (checksum, body) = chain.split_at_checked(32).ok_or("short trust chain")?;
            if digest(&SHA256, body).as_ref() != checksum {
                return Err("damaged trust chain or transition".into());
            }
            (body, false)
        } else if let Some(chain) = file.strip_prefix(LEGACY) {
            let (&count, body) = chain.split_first().ok_or("short trust chain")?;
            if count == 0 || body.len() != KEY + usize::from(count) * RECORD {
                return Err("incomplete trust chain".into());
            }
            (body, true)
        } else if file.len() == KEY {
            (file.as_slice(), true)
        } else {
            return Err("invalid trust chain".into());
        };
        let (initial, mut rest) = bytes.split_at_checked(KEY).ok_or("short trust chain")?;
        let mut trust = Self {
            raw: initial.to_vec(),
            epochs: vec![Epoch {
                key: package::spki(initial)?,
                first: 1,
                independent: true,
                revoked: false,
            }],
            authority: None,
        };
        while !rest.is_empty() {
            let tag = if legacy {
                b'T'
            } else {
                let tag = rest[0];
                rest = &rest[1..];
                tag
            };
            let size = match tag {
                b'T' => RECORD,
                b'B' => 8 + KEY,
                b'P' => KEY,
                b'R' => KEY + 32,
                b'E' => PROOF,
                _ => return Err("unknown trust event".into()),
            };
            let (entry, tail) = rest.split_at_checked(size).ok_or("short trust chain")?;
            trust.apply(tag, entry)?;
            rest = tail;
        }
        Ok(trust)
    }

    fn last(&self) -> &Epoch {
        self.epochs.last().unwrap()
    }
    pub fn latest(&self) -> Result<(u64, &[u8])> {
        let e = self.last();
        if e.revoked {
            return Err("signing key revoked".into());
        }
        Ok((e.first, &e.key))
    }
    pub fn signer(&self, id: u64) -> Result<&[u8]> {
        let e = self
            .epochs
            .iter()
            .rev()
            .find(|e| id >= e.first)
            .ok_or("invalid sequence")?;
        if e.revoked {
            return Err("release key revoked".into());
        }
        Ok(&e.key)
    }
    pub fn status(&self) -> serde_json::Value {
        let last = self.last();
        let mut result = serde_json::json!({"epoch":self.epochs.len()-1,"first":last.first,"spki_sha256":fingerprint(&last.key)});
        if let Some(key) = &self.authority {
            result["recovery_sha256"] = fingerprint(key).into();
        }
        let revoked: Vec<_> = self
            .epochs
            .iter()
            .filter(|e| e.revoked)
            .map(|e| fingerprint(&e.key))
            .collect();
        if !revoked.is_empty() {
            result["revoked"] = revoked.into();
            result["blocked"] = last.revoked.into();
            if last.revoked && self.authority.is_some() {
                result["challenge"] = fingerprint(&self.raw).into();
            }
        }
        result
    }
    fn unused(&self, key: &[u8]) -> bool {
        self.authority.as_deref() != Some(key) && !self.epochs.iter().any(|e| e.key == key)
    }
    fn advance(&mut self, fields: &[u8], independent: bool) -> Result<()> {
        let epoch = u64::from_be_bytes(fields[..8].try_into()?);
        let first = u64::from_be_bytes(fields[8..16].try_into()?);
        let key = package::spki(&fields[16..])?;
        if epoch != self.epochs.len() as u64
            || first <= self.last().first
            || !self.unused(&key)
            || self
                .epochs
                .iter()
                .skip(1)
                .filter(|e| e.independent == independent)
                .count()
                >= MAX
        {
            return Err("invalid key transition".into());
        }
        self.epochs.push(Epoch {
            first,
            key,
            independent,
            revoked: false,
        });
        Ok(())
    }
    fn apply(&mut self, tag: u8, entry: &[u8]) -> Result<()> {
        match tag {
            b'B' if self.raw.len() == KEY => {
                let (floor, rescue) = entry.split_at(8);
                let first = u64::from_be_bytes(floor.try_into()?);
                if first == 0 || !self.unused(rescue) {
                    return Err("invalid bootstrap record".into());
                }
                self.authority = Some(package::spki(rescue)?);
                self.epochs[0].first = first;
            }
            b'P' if self.authority.is_none() && self.unused(entry) => {
                self.authority = Some(package::spki(entry)?);
            }
            b'R' => {
                let target = self
                    .epochs
                    .iter()
                    .position(|e| e.key == entry[..KEY])
                    .ok_or("unknown key")?;
                if self.epochs[target].revoked {
                    return Err("key already revoked".into());
                }
                // Ordinary successors depend on the compromised signer. A
                // recovery approved independently starts a separate lineage.
                self.epochs[target].revoked = true;
                for child in &mut self.epochs[target + 1..] {
                    if child.independent {
                        break;
                    }
                    child.revoked = true;
                }
            }
            b'T' => {
                let (_, active) = self.latest()?;
                let (sigs, body) = entry.split_at(128);
                let fields = body.strip_prefix(DOMAIN).ok_or("wrong transition domain")?;
                let (old, new) = fields[16..].split_at(KEY);
                if old != active {
                    return Err("invalid key transition".into());
                }
                for (key, sig) in [old, new].into_iter().zip(sigs.chunks_exact(64)) {
                    UnparsedPublicKey::new(&ED25519, &key[12..])
                        .verify(body, sig)
                        .map_err(|_| "invalid transition signature")?;
                }
                self.advance(&[&fields[..16], new].concat(), false)?;
            }
            b'E' if self.last().revoked => {
                let authority = self
                    .authority
                    .as_ref()
                    .ok_or("missing recovery authority")?;
                let (sig, body) = entry.split_at(64);
                UnparsedPublicKey::new(&ED25519, &authority[12..])
                    .verify(body, sig)
                    .map_err(|_| "invalid recovery signature")?;
                let fields = body.strip_prefix(RECOVERY).ok_or("wrong recovery domain")?;
                if digest(&SHA256, &self.raw).as_ref() != &fields[..32] {
                    return Err("stale recovery challenge".into());
                }
                self.advance(&fields[32..], true)?;
            }
            _ => return Err("invalid trust operation".into()),
        }
        self.raw.push(tag);
        self.raw.extend_from_slice(entry);
        Ok(())
    }
}

impl Store {
    fn commit(&mut self, tag: u8, event: &[u8]) -> Result<()> {
        self.trust.apply(tag, event)?;
        if matches!(tag, b'T' | b'E') {
            self.require_new(self.trust.last().first)?;
        }
        let tmp = temp(&self.root)?;
        let body = &self.trust.raw;
        let chain = encode(body);
        write(&tmp, &chain, 0o400)?;
        Trust::load(&tmp)?;
        fs::rename(tmp, self.root.join("key.der"))?;
        sync(&self.root)?;
        self.quarantine()
    }
    pub fn protect(&mut self, key: &Path, expected: &str) -> Result<()> {
        let der = package::key(key)?;
        if fingerprint(&der) != expected {
            return Err("recovery key fingerprint mismatch".into());
        }
        self.commit(b'P', &der)
    }
    pub fn revoke(&mut self, expected: &str) -> Result<()> {
        let key = self
            .trust
            .epochs
            .iter()
            .find(|e| fingerprint(&e.key) == expected)
            .ok_or("unknown signing key")?;
        let mut event = key.key.clone();
        let mut nonce = [0; 32];
        SystemRandom::new()
            .fill(&mut nonce)
            .map_err(|_| "randomness unavailable")?;
        event.extend_from_slice(&nonce);
        self.commit(b'R', &event)
    }
    pub fn recover(&mut self, path: &Path) -> Result<()> {
        let signed = read(path, PROOF as u64)?;
        if signed.len() != PROOF {
            return Err("invalid recovery length".into());
        }
        self.commit(b'E', &signed)
    }
    pub fn rotate(&mut self, old: &Path, new: &Path) -> Result<()> {
        let signed = read(old, (BODY + 64) as u64)?;
        let proof = read(new, (BODY + 64) as u64)?;
        if signed.len() != BODY + 64 || proof.len() != signed.len() || signed[64..] != proof[64..] {
            return Err("mismatched transition".into());
        }
        self.commit(b'T', &[&signed[..64], &proof[..64], &signed[64..]].concat())
    }

    // Commit denial before moving trees. Retry interrupted moves under flock.
    pub fn quarantine(&self) -> Result<()> {
        if !self.trust.epochs.iter().any(|e| e.revoked) {
            return Ok(());
        }
        let releases = self.root.join("releases");
        let entries = fs::read_dir(&releases)?.collect::<std::io::Result<Vec<_>>>()?;
        for item in entries {
            let Ok(id) = item.file_name().to_string_lossy().parse::<u64>() else {
                continue;
            };
            if self.trust.signer(id).is_ok() {
                continue;
            }
            let hidden = releases.join(format!(".revoked-{id}"));
            match hidden.symlink_metadata() {
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => (),
                _ => return Err("quarantine destination unsafe".into()),
            }
            private_dir(&item.path(), 0o500)?;
            self.move_release(id, &item.path(), &hidden)?;
            sync(&releases)?;
        }
        Ok(())
    }
}
