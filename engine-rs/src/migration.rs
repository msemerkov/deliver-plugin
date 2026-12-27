//! Import the exact v1 document read under engine.lock. Never infer evidence.
use crate::{
    routes,
    state::{self, field},
    storage, workspace, Result,
};
use serde_json::{json, Value};
use std::path::Path;

const BACKUP: &str = ".agents/deliver/state.v1.json";

pub struct Legacy {
    pub old: Value,
    pub bytes: Vec<u8>,
}

impl Legacy {
    // Keep the original CLI arguments for the journal's request digest.
    pub fn settings(&self, req: &Value) -> Result<Value> {
        let mut settings = req.clone();
        for (src, dst) in [
            ("route", "route"),
            ("base", "base"),
            ("forge", "forge"),
            ("class", "klass"),
            ("spec_order", "order"),
            ("diff_base", "diff_base"),
        ] {
            let value = &self.old[src];
            if value.is_null() || value == "" {
                continue;
            }
            if !value.is_string() {
                return Err("invalid_binding".into());
            }
            settings[dst] = value.clone();
        }
        Ok(settings)
    }

    pub fn apply(&self, s: &mut Value, req: &Value) -> Result<()> {
        let old = &self.old;
        if old["branch"] != s["branch"]
            || old["worktree"]
                .as_str()
                .and_then(|p| Path::new(p).canonicalize().ok())
                .as_deref()
                != Some(Path::new(field(s, "worktree")?))
        {
            return Err("invalid_legacy_identity".into());
        }
        let route = field(s, "route")?;
        let order = field(s, "spec_order")?;
        let seq = routes::steps(route, order)?;
        let index = old["current_step"]
            .as_u64()
            .filter(|n| (1..=seq.len() as u64).contains(n))
            .ok_or("invalid_legacy_index")? as usize
            - 1;
        let name = &old["current_step_name"];
        let previous = if let Some(step) = req["from_step"].as_str().filter(|v| !v.is_empty()) {
            if step != "ci" && !seq.contains(&step) {
                return Err("invalid_legacy_step".into());
            }
            step
        } else {
            if !name.is_null()
                && name != ""
                && name != seq[index]
                && *name != routes::labels(route, order)?[index]
            {
                return Err("ambiguous_legacy_step_supply_from_step".into());
            }
            seq[index]
        };
        let mr = &old["mr_id"];
        if previous == "ci" || (!mr.is_null() && mr != "" && mr != 0 && mr != false) {
            let id = mr
                .as_str()
                .map(str::to_owned)
                .unwrap_or_else(|| mr.to_string());
            if id.is_empty()
                || !id.bytes().all(|c| c.is_ascii_digit())
                || !state::sha(&old["pushed_sha"], true)
                || old["gates"]["gate_b"] != "approved"
                || s["forge"].is_null()
            {
                return Err("verify_legacy_mr_and_sha_first".into());
            }
            s["step"] = json!("ci");
            s["mr_id"] = json!(id);
            s["pushed_sha"] = old["pushed_sha"].clone();
        } else if previous == "publish" {
            return Err("reconcile_legacy_publication_first".into());
        } else if matches!(previous, "intake" | "worktree" | "classify") {
            return Err("finish_intake_first".into());
        } else if route == "light" {
            if order == "tests-first" && previous != "red" {
                return Err("legacy_red_evidence_required_restart_from_clean_checkout".into());
            }
            s["step"] = json!(if matches!(previous, "green" | "review" | "gate_b") {
                "green"
            } else {
                previous
            });
        } else if route == "prototype-first" && matches!(previous, "spike" | "gate_spike") {
            return Err("discard_or_finish_legacy_spike_first".into());
        }
        // Other routes restart at their first substantive step, as in init.
        s["legacy_step"] = json!(previous);
        for key in ["spec_review", "code_review", "green_loop"] {
            let count = old["cycles"][key].as_u64().ok_or("invalid_legacy_cycles")?;
            s["cycles"][key] = json!(count);
        }
        storage::backup(Path::new(BACKUP), &self.bytes)
    }

    pub fn verify(&self, path: &Path) -> Result<()> {
        for (file, reason) in [
            (path, "legacy_state_changed"),
            (Path::new(BACKUP), "legacy_backup_conflict"),
        ] {
            if workspace::read_regular(file).map_err(|_| reason)? != self.bytes {
                return Err(reason.into());
            }
        }
        Ok(())
    }
}
