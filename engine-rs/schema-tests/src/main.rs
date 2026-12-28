//! Test-only validator for the complete persisted envelope. No schema retrieval.
use jsonschema::{Registry, Validator, draft202012};
use serde_json::Value;
use std::{env, io, process::ExitCode};

const STATE: &str = include_str!("../../../schemas/flow-state-v2.schema.json");
const EVENT: &str = include_str!("../../../schemas/flow-event-v2.schema.json");
const EVENT_ID: &str = "https://local/deliver/flow-event-v2.schema.json";

fn schema(text: &str) -> Result<Value, String> {
    let doc: Value = serde_json::from_str(text).map_err(|e| e.to_string())?;
    if doc["$schema"] != "https://json-schema.org/draft/2020-12/schema" {
        return Err("unexpected JSON Schema draft".into());
    }
    draft202012::meta::validate(&doc).map_err(|e| e.to_string())?;
    Ok(doc)
}

fn validator() -> Result<Validator, String> {
    let event = schema(EVENT)?;
    if event["$id"] != EVENT_ID {
        return Err("unexpected event schema id".into());
    }
    let registry = Registry::new()
        .add(EVENT_ID, event)
        .map_err(|e| e.to_string())?
        .prepare()
        .map_err(|e| e.to_string())?;
    // Draft202012Validator used by the 2.8 oracle treats format as annotation.
    draft202012::options()
        .with_registry(&registry)
        .offline()
        .should_validate_formats(false)
        .build(&schema(STATE)?)
        .map_err(|e| e.to_string())
}

fn run(expected: &str, reader: impl io::Read) -> Result<&str, String> {
    if !matches!(expected, "valid" | "invalid") {
        return Err("expected valid or invalid".into());
    }
    let doc: Value = serde_json::from_reader(reader).map_err(|e| e.to_string())?;
    let validator = validator()?;
    match (expected, validator.validate(&doc)) {
        ("valid", Err(e)) => Err(format!(
            "invalid state at {} (rule {})",
            e.instance_path(),
            e.schema_path()
        )),
        ("invalid", Ok(())) => Err("expected schema violation".into()),
        _ => Ok(expected),
    }
}

fn main() -> ExitCode {
    let args = env::args().skip(1).collect::<Vec<_>>();
    let [expected] = args.as_slice() else {
        eprintln!("Usage: validate-deliver-state valid|invalid < state.json");
        return ExitCode::FAILURE;
    };
    match run(expected, io::stdin().lock()) {
        Ok(verdict) => {
            println!("{verdict}");
            ExitCode::SUCCESS
        }
        Err(e) => {
            eprintln!("{e}");
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    const INITIAL: &str = include_str!("../../../tests/engine/fixture-v2-270.json");

    #[test]
    fn required_fields_in_state_and_journal() {
        let v = validator().unwrap();
        let initial: Value = serde_json::from_str(INITIAL).unwrap();
        v.validate(&initial).unwrap();
        for text in [STATE, EVENT] {
            for field in schema(text).unwrap()["required"].as_array().unwrap() {
                let mut doc = initial.clone();
                let target = if text == STATE {
                    &mut doc
                } else {
                    &mut doc["journal"][0]
                };
                target
                    .as_object_mut()
                    .unwrap()
                    .remove(field.as_str().unwrap())
                    .unwrap();
                assert!(!v.is_valid(&doc), "missing {field}");
            }
        }
    }
    #[test]
    fn invalid_values_and_missing_publication() {
        let v = validator().unwrap();
        let initial: Value = serde_json::from_str(INITIAL).unwrap();
        for (field, value) in [
            ("version", json!(1)),
            ("mode", json!("other")),
            ("class", json!("major")),
            ("step", json!("publish")),
            ("step", json!("unknown")),
            ("journal", json!([])),
            ("checksum", json!("not-a-digest")),
        ] {
            let mut doc = initial.clone();
            doc[field] = value;
            assert!(!v.is_valid(&doc), "{field}");
        }
        let mut doc = initial;
        doc["step"] = json!("done");
        doc["mr_id"] = json!("99");
        assert!(!v.is_valid(&doc));
        doc["pushed_sha"] = doc["diff_base"].clone();
        v.validate(&doc).unwrap();
    }
    #[test]
    fn linked_evidence_and_conditional_matrix() {
        let v = validator().unwrap();
        let mut doc: Value = serde_json::from_str(INITIAL).unwrap();
        doc["journal"][0]["evidence"] = json!({
            "review_hash": "a".repeat(64),
            "issues": [],
            "deviations": [],
            "reviewers": [],
            "reports_hash": "b".repeat(64),
            "verdict": "NO_OBJECTIONS",
            "changed_files": [],
            "green_hash": "c".repeat(64),
            "plan_hash": "d".repeat(64),
            "matrix": {
                "format": "junit",
                "report_sha256": null,
                "requirements": [{
                    "id": "P1",
                    "status": "covered",
                    "tests": [{"id": "test", "status": "passed"}]
                }]
            }
        });
        v.validate(&doc).unwrap();
        let mut missing = doc.clone();
        missing["journal"][0]["evidence"]
            .as_object_mut()
            .unwrap()
            .remove("issues")
            .unwrap();
        assert!(!v.is_valid(&missing));
        for cases in [json!([]), json!([{"id":"test","status":"skipped"}])] {
            doc["journal"][0]["evidence"]["matrix"]["requirements"][0]["tests"] = cases;
            assert!(!v.is_valid(&doc));
        }
    }
    #[test]
    fn rejects_bad_input_and_unresolved_references() {
        assert!(
            schema(
                r#"{"$schema":"https://json-schema.org/draft/2020-12/schema","required":"wrong"}"#
            )
            .is_err()
        );
        for uri in ["https://example.invalid/no.json", "file:///no.json"] {
            assert!(
                draft202012::options()
                    .offline()
                    .build(&json!({"$ref":uri}))
                    .is_err()
            );
        }
        assert!(run("invalid", b"{".as_slice()).is_err());
        assert!(run("valid", b"{}".as_slice()).is_err());
        assert!(run("invalid", INITIAL.as_bytes()).is_err());
        assert_eq!(run("valid", INITIAL.as_bytes()).unwrap(), "valid");
        assert_eq!(run("invalid", b"{}".as_slice()).unwrap(), "invalid");
    }
}
