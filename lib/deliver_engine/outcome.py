"""Keep workflow completion, CI and merge evidence distinct."""


def status(s):
    if s["step"] == "aborted":
        return "aborted"
    if s.get("pr_status") == "closed":
        return "closed"
    if s["step"] == "blocked" or s.get("ci_status") in ("failed", "canceled", "manual"):
        return "blocked"
    if s["step"] == "done" and s.get("ci_status") == "success":
        return {"merged": "completed", "open": "awaiting_merge"}.get(s.get("pr_status"), "unverified")
    return "in_progress"


def update(s, observation=None):
    if observation and observation.get("pr_status"):
        pr = observation["pr_status"]
        if pr not in ("open", "closed", "merged") or (pr == "merged") != bool(observation.get("merged_at")):
            raise ValueError("invalid_merge_evidence")
        s["pr_status"] = pr
        if pr == "merged":
            s["merged_at"] = observation["merged_at"]
        else:
            s.pop("merged_at", None)
    s["delivery_status"] = status(s)
