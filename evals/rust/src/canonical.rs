//! Python json.dumps(sort_keys=True, separators=(",", ":"), ensure_ascii=True).
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::fmt::Write;

fn quote(out: &mut String, s: &str) {
    // serde_json handles the JSON short escapes. Python additionally escapes
    // DEL and encodes supplementary characters as pairs of UTF-16 escapes.
    for ch in serde_json::to_string(s).unwrap().encode_utf16() {
        if ch < 127 {
            out.push(ch as u8 as char);
        } else {
            write!(out, "\\u{ch:04x}").unwrap();
        }
    }
}

fn encode(out: &mut String, v: &Value) {
    match v {
        Value::Object(map) => {
            out.push('{');
            // serde_json without preserve_order uses a sorted BTreeMap.
            for (i, (key, val)) in map.iter().enumerate() {
                if i != 0 {
                    out.push(',');
                }
                quote(out, key);
                out.push(':');
                encode(out, val);
            }
            out.push('}');
        }
        Value::Array(values) => {
            out.push('[');
            for (i, val) in values.iter().enumerate() {
                if i != 0 {
                    out.push(',');
                }
                encode(out, val);
            }
            out.push(']');
        }
        Value::String(s) => quote(out, s),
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
    let mut encoded = String::new();
    encode(&mut encoded, value);
    format!("{:x}", Sha256::digest(encoded.as_bytes()))
}

#[cfg(test)]
mod tests {
    use super::*;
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
