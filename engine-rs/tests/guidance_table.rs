//! Offline replacement for guidance_table.py --check, outside the unittest count.
//! Frozen from the generator run against deliver--v2.8.0 (72239d583125).
//! The whole-file digest preserves the exact formatting contract. The digests
//! of the compact, sorted sections identify which reference text changed.
#![cfg(not(feature = "legacy-compat"))]

use serde_json::Value;
use sha2::{Digest, Sha256};

const TABLE: &[u8] = include_bytes!("../src/guidance.json");
const REFERENCE: &str = "28be3a4b9e8e697286769f07485eebac7c3c1c1cf9f122ca42c6f78bb3d62147";
const SECTIONS: &[(&str, &str)] = &[
    (
        "attempts",
        "4be4b04d1a10131eb04fb58edc68c8c0705074c59c3300a145398a30d28d7aa4",
    ),
    (
        "drift",
        "9d3e1e3709a5432884a3c46455c48b271beed856188ac82f8e06ce3bb0d4e572",
    ),
    (
        "incomplete",
        "e9704a46db460fda7dbe5f7d6349df68a2c77d75d084e1b645624e5297b47378",
    ),
    (
        "missing_ci",
        "07ee6ee0ab2226e45956f8b7bde25713634e38d247b54fef790777b1189108af",
    ),
    (
        "pauses",
        "fe7543aec84f8d58dc7b80dbd94ebf7ffbdba54fbcdb20bc1cba7076b9efc0d3",
    ),
    (
        "pending",
        "b45bad20ef654648a498777f420d5ebef32808b11431c8c6e4f7174ac781ce91",
    ),
    (
        "red",
        "d4e959fa5c06e6ce8af9de02d44309b9bff858f303cc5808eddc4336e9448198",
    ),
    (
        "rejected",
        "c873dfab11a9cb750450fedeafd59a97149d08dcde53b5c302b01df415a3c3cc",
    ),
    (
        "secret",
        "f9771b566f1c42559de349413ff9ec010ffe8f0113ebb7e151fa6340440ad777",
    ),
    (
        "workspace",
        "d39b334f43d95be4342d377efac475bfaeae8bb0de927ae11322cdee1fd5e5b6",
    ),
];

fn check(bytes: &[u8]) -> Result<(), &'static str> {
    let value: Value = serde_json::from_slice(bytes).map_err(|_| "invalid JSON")?;
    let fields = value.as_object().ok_or("expected an object")?;
    for &(key, digest) in SECTIONS {
        let item = fields.get(key).ok_or(key)?;
        if format!("{:x}", Sha256::digest(item.to_string())) != digest {
            return Err(key);
        }
    }
    if fields.len() != SECTIONS.len() {
        return Err("unexpected section");
    }
    if format!("{:x}", Sha256::digest(bytes)) != REFERENCE {
        return Err("byte mismatch");
    }
    Ok(())
}

#[test]
fn guidance_matches_reference() {
    assert_eq!(check(TABLE), Ok(()));
}

#[test]
fn guidance_rejects_changed_or_missing_section() {
    let original: Value = serde_json::from_slice(TABLE).unwrap();
    for &(key, _) in SECTIONS {
        let mut table = original.clone();
        table.as_object_mut().unwrap().remove(key);
        assert_eq!(check(table.to_string().as_bytes()), Err(key));
    }
    let mut table = original;
    table["pending"]["next_action"] = Value::from("approve");
    assert_eq!(check(table.to_string().as_bytes()), Err("pending"));
}

#[test]
fn guidance_rejects_malformed_extra_and_reformatted_data() {
    assert_eq!(check(b"{"), Err("invalid JSON"));
    assert_eq!(check(b"[]"), Err("expected an object"));
    let mut table: Value = serde_json::from_slice(TABLE).unwrap();
    assert_eq!(check(table.to_string().as_bytes()), Err("byte mismatch"));
    table["extra"] = Value::Null;
    assert_eq!(
        check(table.to_string().as_bytes()),
        Err("unexpected section")
    );
}
