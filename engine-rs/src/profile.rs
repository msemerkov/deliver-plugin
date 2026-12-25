//! Bounded, data-only subset for repository defaults and route advice. No YAML tags or command execution.
use crate::{config, workspace, Result as EngineResult};
use regex::Regex;
use serde::de::{Deserialize, Deserializer, MapAccess, SeqAccess, Visitor};
use serde_json::{json, Map, Value};
use std::{fmt, io::Read, path::Path, sync::LazyLock};

// serde_json normally accepts duplicate keys. Reject ambiguous profiles at every depth.
struct Unique(Value);
impl<'de> Deserialize<'de> for Unique {
    fn deserialize<D: Deserializer<'de>>(d: D) -> Result<Self, D::Error> {
        struct Strict;
        impl<'de> Visitor<'de> for Strict {
            type Value = Unique;
            fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
                f.write_str("a profile value")
            }
            fn visit_u64<E>(self, v: u64) -> Result<Unique, E> {
                Ok(Unique(json!(v)))
            }
            fn visit_i64<E>(self, v: i64) -> Result<Unique, E> {
                Ok(Unique(json!(v)))
            }
            fn visit_f64<E>(self, v: f64) -> Result<Unique, E> {
                Ok(Unique(json!(v)))
            }
            fn visit_unit<E>(self) -> Result<Unique, E> {
                Ok(Unique(Value::Null))
            }
            fn visit_bool<E>(self, v: bool) -> Result<Unique, E> {
                Ok(Unique(json!(v)))
            }
            fn visit_str<E>(self, v: &str) -> Result<Unique, E> {
                Ok(Unique(json!(v)))
            }
            fn visit_seq<A: SeqAccess<'de>>(self, mut seq: A) -> Result<Unique, A::Error> {
                let mut values = Vec::new();
                while let Some(Unique(v)) = seq.next_element()? {
                    values.push(v);
                }
                Ok(Unique(Value::Array(values)))
            }
            fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> Result<Unique, A::Error> {
                let mut values = Map::new();
                while let Some((key, Unique(v))) = map.next_entry::<String, Unique>()? {
                    if values.insert(key.clone(), v).is_some() {
                        return Err(serde::de::Error::custom(format!(
                            "duplicate_config_key:{key}"
                        )));
                    }
                }
                Ok(Unique(Value::Object(values)))
            }
        }
        d.deserialize_any(Strict)
    }
}
pub fn strict(raw: &str) -> Option<Value> {
    serde_json::from_str::<Unique>(raw).ok().map(|u| u.0)
}

fn scalar(raw: &str) -> Option<Value> {
    static LIST: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^\[[\w./*?@+, -]*\]$").unwrap());
    static WORD: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^[\w./*?@+-]+$").unwrap());
    if LIST.is_match(raw) {
        let body = raw[1..raw.len() - 1].trim();
        if body.is_empty() {
            return Some(json!([]));
        }
        return body
            .split(',')
            .map(|s| scalar(s.trim()))
            .collect::<Option<Vec<_>>>()
            .map(Value::Array);
    }
    if raw.starts_with(['"', '[', '{']) || matches!(raw, "true" | "false") {
        return strict(raw);
    }
    if let Some(text) = raw.strip_prefix('\'').and_then(|v| v.strip_suffix('\'')) {
        return (!text.is_empty() && !text.contains('\'')).then(|| json!(text));
    }
    (WORD.is_match(raw) && !raw.starts_with(['*', '@'])).then(|| json!(raw))
}

fn yaml(text: &str) -> Option<Value> {
    let mut doc = json!({});
    let (mut key, mut block, mut argv) = ("", false, false);
    for line in text.lines().map(str::trim_end) {
        if line.is_empty() || line.trim_start().starts_with('#') {
            continue;
        }
        if line.contains('\t') {
            return None;
        }
        let raw = line.trim_start_matches(' ');
        let indent = line.len() - raw.len();
        let item = raw.strip_prefix("- ").map(str::trim);
        if indent == 6 && argv && item.is_some() {
            doc[key].as_array_mut()?.last_mut()?["argv"]
                .as_array_mut()?
                .push(scalar(item?)?);
            continue;
        }
        argv = false;
        if key == "sensitive_paths" && block && item.is_some() {
            doc[key].as_array_mut()?.push(scalar(item?)?);
            continue;
        }
        if indent == 0 {
            let (field, value) = raw.split_once(':')?;
            if doc.get(field).is_some() {
                return None;
            }
            key = field;
            block = value.trim().is_empty();
            doc[key] = if block {
                json!([])
            } else {
                scalar(value.trim())?
            };
            continue;
        }
        if !block {
            return None;
        }
        let items = doc[key].as_array_mut()?;
        let record = if indent == 2 {
            let value = item?;
            if key != "local_checks" || value.starts_with('{') {
                items.push(scalar(value)?);
                continue;
            }
            items.push(json!({}));
            value
        } else if indent == 4 && key == "local_checks" {
            raw
        } else {
            return None;
        };
        let (field, value) = record.split_once(':')?;
        let object = items.last_mut()?.as_object_mut()?;
        if !matches!(field, "id" | "argv" | "required") || object.contains_key(field) {
            return None;
        }
        argv = field == "argv" && value.trim().is_empty();
        object.insert(
            field.into(),
            if argv {
                json!([])
            } else {
                scalar(value.trim())?
            },
        );
    }
    Some(doc)
}

pub fn relative(path: &str) -> bool {
    !path.trim().is_empty()
        && !path.contains(['\0', '\\'])
        && !path.split('/').any(|p| matches!(p, "" | "." | ".."))
}

pub fn printable(text: &str) -> bool {
    static INVALID: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"[\p{C}\p{Z}&&[^ ]]").unwrap());
    !INVALID.is_match(text)
}

pub fn parse(raw: &str) -> EngineResult<Value> {
    serde_json::from_str::<Unique>(raw)
        .map(|v| v.0)
        .map_err(|e| {
            let msg = e.to_string();
            if msg.starts_with("duplicate_config_key:") {
                msg.rsplit_once(" at line ")
                    .map_or(msg.clone(), |p| p.0.into())
            } else {
                "invalid_json".into()
            }
        })
}

pub fn load() -> EngineResult<Value> {
    let file = match workspace::regular(Path::new(".deliver.yaml")) {
        Ok(f) => f,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(json!({})),
        Err(_) => return Err("invalid_profile".into()),
    };
    let mut text = String::new();
    file.take(65537)
        .read_to_string(&mut text)
        .map_err(|_| "invalid_profile")?;
    if text.len() > 65536 {
        return Err("invalid_profile".into());
    }
    let doc = if text.trim_start().starts_with('{') {
        strict(&text)
    } else {
        yaml(&text)
    }
    .ok_or("invalid_profile")?;
    if doc.as_object().ok_or("invalid_profile")?.keys().any(|k| {
        !matches!(
            k.as_str(),
            "route"
                | "forge"
                | "base"
                | "local_checks"
                | "sensitive_paths"
                | "required_checks"
                | "build"
                | "test"
                | "coverage"
        )
    }) {
        return Err("invalid_profile".into());
    }
    if doc.get("route").is_some()
        && !matches!(
            doc["route"].as_str(),
            Some("light" | "spec" | "prototype-first" | "contract-first")
        )
    {
        return Err("invalid_profile_route".into());
    }
    if doc.get("forge").is_some() && !matches!(doc["forge"].as_str(), Some("github" | "gitlab")) {
        return Err("invalid_profile_forge".into());
    }
    static BASE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^[\w.][\w./-]*$").unwrap());
    if doc
        .get("base")
        .is_some_and(|v| !v.as_str().is_some_and(|s| BASE.is_match(s)))
    {
        return Err("invalid_profile_base".into());
    }
    if let Some(paths) = doc.get("sensitive_paths") {
        for p in paths.as_array().ok_or("invalid_profile")? {
            if !p.as_str().is_some_and(relative) {
                return Err("invalid_scope_path".into());
            }
        }
    }
    config::checks(&doc, false, true)?;
    config::ci(&doc)?;
    Ok(doc)
}

pub fn patterns() -> Option<Vec<String>> {
    let doc = load().ok()?;
    Some(
        doc["sensitive_paths"]
            .as_array()
            .into_iter()
            .flatten()
            .map(|p| p.as_str().unwrap().to_owned())
            .collect(),
    )
}
