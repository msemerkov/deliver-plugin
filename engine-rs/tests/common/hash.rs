//! JSON checksums for recorded vectors with stable number spelling.
use serde_json::Value;
use sha2::{Digest, Sha256};
pub fn digest(doc: &Value) -> String {
    use std::fmt::Write;
    let mut raw = String::new();
    for unit in doc.to_string().encode_utf16() {
        if unit < 127 {
            raw.push(unit as u8 as char);
        } else {
            write!(raw, "\\u{unit:04x}").unwrap();
        }
    }
    format!("{:x}", Sha256::digest(raw.as_bytes()))
}
