use crate::Result;
use serde_json::{json, Value};

pub fn steps(route: &str, order: &str) -> Result<Vec<&'static str>> {
    let mut seq = vec!["intake", "worktree"];
    if route != "light" {
        seq.push("classify");
        match route {
            "prototype-first" => seq.extend(["spike", "gate_spike"]),
            "contract-first" => seq.extend(["contract", "gate_contract"]),
            "spec" => (),
            _ => return Err("invalid_route".into()),
        }
        seq.extend(["spec", "spec_review", "gate_a"]);
    }
    seq.extend(match order {
        "code-first" => ["implement", "tests"],
        "tests-first" => ["red", "implement"],
        _ => return Err("invalid_order".into()),
    });
    seq.extend(["green", "review", "gate_b", "publish"]);
    Ok(seq)
}

pub fn labels(route: &str, order: &str) -> Result<Value> {
    let labels: Vec<_> = steps(route, order)?
        .into_iter()
        .map(|step| match step {
            "intake" if route == "light" => "intake+plan",
            "gate_a" | "gate_b" | "gate_contract" | "gate_spike" => "your review",
            "spec" => "spec draft",
            "spec_review" => "spec review",
            "red" => "tests (red)",
            "green" => "green loop",
            "review" => "code review",
            "publish" => "mr",
            _ => step,
        })
        .collect();
    Ok(json!(labels))
}
