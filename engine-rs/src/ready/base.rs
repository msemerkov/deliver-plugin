//! Operator-directed checkpoint review. Never claim, refresh labels, rotate
//! the grant, change a checkout, or move an active assignment's base.
use super::*;

impl Queue {
    pub(super) fn accept_base(&mut self, here: &Path, args: &[&str]) -> Result<Value> {
        if here != self.main {
            return Err("primary_checkout_required".into());
        }
        let grant = &self.data["grant"];
        if grant.is_null() {
            return Err("authorization_required".into());
        }
        if self.data["claims"]
            .as_object()
            .ok_or("invalid_queue")?
            .values()
            .any(|a| a["status"] == "claimed")
        {
            return Err("active_claim".into());
        }
        let mut plan = policy::review_base(grant, &self.repo, &self.data["rolling_head"])?;
        if args.is_empty() {
            return Ok(plan);
        }
        let ["--from", from, "--to", to, "--review", review] = args else {
            return Err("invalid_accept_base".into());
        };
        if plan["from"] != *from || plan["to"] != *to || plan["review"] != *review || from == to {
            return Err("stale_base_review".into());
        }
        if plan["changes"]
            .as_array()
            .unwrap()
            .iter()
            .any(|c| c["class"] == "ineligible")
        {
            return Err("unsupported_base_change".into());
        }
        let base = field(&grant["policy"], "base")?;
        if gate::git(&["symbolic-ref", "--short", "HEAD"])? != base
            || gate::git(&["rev-parse", "HEAD"])? != *to
            || !gate::git(&["status", "--porcelain", "--untracked-files=normal"])?.is_empty()
        {
            return Err("clean_base_checkout_required".into());
        }
        if crate::publish::remote(base)? != *to || gate::origin_hash()? != grant["origin_hash"] {
            return Err("stale_base_review".into());
        }
        policy::fresh(&grant["policy"])?;
        plan["status"] = json!("accepted");
        plan["at"] = json!(crate::projection::now());
        self.data
            .as_object_mut()
            .ok_or("invalid_queue")?
            .entry("base_acceptances")
            .or_insert(json!([]))
            .as_array_mut()
            .ok_or("invalid_history")?
            .push(plan.clone());
        self.data["rolling_head"] = plan["to"].clone();
        self.save()?;
        Ok(plan)
    }
}
