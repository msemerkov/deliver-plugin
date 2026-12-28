//! Python json.dumps(sort_keys=True, separators=(",", ":"), ensure_ascii=True).
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::fmt::Write;

fn quote(out: &mut String, s: &str) {
    // Copy runs of printable ASCII directly. Most snapshot keys and all
    // regular-file fingerprints need no escaping or intermediate String.
    out.push('"');
    if s.bytes()
        .all(|c| (32..127).contains(&c) && c != b'"' && c != b'\\')
    {
        out.push_str(s);
        out.push('"');
        return;
    }
    let mut start = 0;
    for (pos, ch) in s.char_indices() {
        if (' '..='~').contains(&ch) && ch != '"' && ch != '\\' {
            continue;
        }
        out.push_str(&s[start..pos]);
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\t' => out.push_str("\\t"),
            '\r' => out.push_str("\\r"),
            '\u{08}' => out.push_str("\\b"),
            '\u{0c}' => out.push_str("\\f"),
            '\0' => out.push_str("\\u0000"),
            _ => {
                for unit in ch.encode_utf16(&mut [0; 2]) {
                    write!(out, "\\u{unit:04x}").unwrap();
                }
            }
        }
        start = pos + ch.len_utf8();
    }
    out.push_str(&s[start..]);
    out.push('"');
}

pub fn document(v: &Value, ascii: bool) -> String {
    let mut out = String::new();
    format_json(&mut out, v, ascii, true);
    out
}
// Preserve JSON indentation while escaping terminal controls, DEL and Unicode.
pub fn pretty_ascii(v: &Value) -> String {
    let mut out = String::new();
    for unit in serde_json::to_string_pretty(v).unwrap().encode_utf16() {
        if unit < 127 {
            out.push(unit as u8 as char)
        } else {
            write!(out, "\\u{unit:04x}").unwrap()
        }
    }
    out
}

pub fn compact(v: &Value) -> String {
    let mut out = String::new();
    encode(&mut out, v);
    out
}
fn encode(out: &mut String, v: &Value) {
    format_json(out, v, true, false)
}
fn format_json(out: &mut String, v: &Value, ascii: bool, spaced: bool) {
    let string = |out: &mut String, s: &str| {
        if ascii {
            quote(out, s)
        } else {
            out.push_str(&serde_json::to_string(s).unwrap())
        }
    };
    match v {
        Value::Object(map) => {
            out.push('{');
            // serde_json without preserve_order uses a sorted BTreeMap.
            for (i, (key, val)) in map.iter().enumerate() {
                if i != 0 {
                    out.push_str(if spaced { ", " } else { "," });
                }
                string(out, key);
                out.push_str(if spaced { ": " } else { ":" });
                format_json(out, val, ascii, spaced);
            }
            out.push('}');
        }
        Value::Array(values) => {
            out.push('[');
            for (i, val) in values.iter().enumerate() {
                if i != 0 {
                    out.push_str(if spaced { ", " } else { "," });
                }
                format_json(out, val, ascii, spaced);
            }
            out.push(']');
        }
        Value::String(s) => string(out, s),
        Value::Number(n) if n.is_f64() => {
            let f = n.as_f64().unwrap();
            let mut buf = ryu::Buffer::new();
            let raw = buf.format_finite(f);
            if let Some((mantissa, exponent)) = raw.split_once('e') {
                write!(out, "{mantissa}e{:+03}", exponent.parse::<i32>().unwrap()).unwrap();
            } else if f != 0. && f.abs() < 1e-4 {
                let digits = raw.trim_start_matches('-').trim_start_matches("0.");
                let significant = digits.trim_start_matches('0');
                if f < 0. {
                    out.push('-');
                }
                out.push_str(&significant[..1]);
                if significant.len() > 1 {
                    out.push('.');
                    out.push_str(&significant[1..]);
                }
                write!(out, "e-{:02}", digits.len() - significant.len() + 1).unwrap();
            } else {
                out.push_str(raw);
            }
        }
        _ => write!(out, "{v}").unwrap(),
    }
}

pub fn digest(value: &Value) -> String {
    format!("{:x}", Sha256::digest(compact(value).as_bytes()))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn escaped_snapshot_strings_match_previous_encoder() {
        let controls = (0..=127).map(char::from).collect::<String>();
        let index = "100644 abc 0\tfile\0".repeat(4096);
        for input in [
            "",
            "a/b file",
            &controls,
            &index,
            "xé\\\"\u{2028}中😀\u{10ffff}y",
        ] {
            let mut reference = String::new();
            for unit in serde_json::to_string(input).unwrap().encode_utf16() {
                if unit < 127 {
                    reference.push(unit as u8 as char);
                } else {
                    write!(reference, "\\u{unit:04x}").unwrap();
                }
            }
            let mut encoded = String::new();
            quote(&mut encoded, input);
            assert_eq!(encoded, reference);
            assert_eq!(serde_json::from_str::<String>(&encoded).unwrap(), input);
        }
    }

    #[test]
    fn wire() {
        let data = serde_json::json!({"é":"😀\u{7f}\n", "a":[0.00001,1e-9,1e16, -0.0,1.0,0.0001]});
        let mut encoded = String::new();
        encode(&mut encoded, &data);
        assert_eq!(
            encoded,
            r#"{"a":[1e-05,1e-09,1e+16,-0.0,1.0,0.0001],"\u00e9":"\ud83d\ude00\u007f\n"}"#
        );
    }
}
