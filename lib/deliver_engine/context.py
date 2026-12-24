"""Private, per-flow dispatch artifacts and optional text-read deduplication."""
import hashlib
import json
from pathlib import Path
import re

from . import actions, checks, instructions, store, views
from .workspace import (DATA, EXCLUDE, ROOT, check_writer_scopes, digest, evidence,
                        git, guard, inspect, safe, under)

MAX_TEXT_BYTES = 512 * 1024


def _bind(s):
    if (s["mode"] != "enforce" or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", s["flow_id"])
            or store.load(store.STATE) != s):
        raise ValueError("unbound_context")


def _budget(result, budget, used, default, extra_bytes=0):
    limit = default if budget is None else budget
    if type(limit) is not int or limit <= 0 or (used is not None and (type(used) is not int or used < 0)):
        raise ValueError("invalid_context_budget")
    size = len(json.dumps(result, ensure_ascii=False).encode()) + extra_bytes
    estimate = (size + 2) // 3
    result["context_budget"] = dict(limit=limit, estimated_tokens=estimate, observed_tokens=used)
    if (used or 0) + estimate > limit:
        result["warnings"].append("context_budget_exceeded")


def _artifact(name):
    folder = safe(str(DATA / "handoffs"))
    folder.mkdir(mode=0o700, exist_ok=True)
    return safe(str(folder / name))


def _absolute(path):
    return str(safe(path).absolute())


def handoff(s, role="orchestrator", budget=None, used=None):
    """Call under store.lock. Never export raw prompts, commands, approvals or files."""
    _bind(s)
    role = role.removeprefix("deliver-")
    agent = "deliver-" + role
    cfg = s["config"]
    step = s["step"]
    reports = checks.reports(s)
    reviewer = agent in reports and role != "spec-linter"
    if role != "orchestrator":
        guide = instructions.worker(s, agent)
        if not reviewer:
            check_writer_scopes(cfg)
        now = inspect(s)
        guard(s, now, "read_only")
        if any(s[k] != v for k, v in evidence(s, now["files"]).items() if k != "base"):
            raise ValueError("stale_evidence")
    filename = f'{s["flow_id"]}-{s["revision"]}-{role}.json'
    target = _artifact(filename)
    pointer = dict(worktree=s["worktree"], flow_id=s["flow_id"], revision=s["revision"],
                   handoff_path=str(target.absolute()))
    fields = {k: s[k] for k in ("flow_id", "revision", "snapshot", "spec_hash", "diff_base")}
    brief = dict(fields, pointer=pointer, role=role, fork_turns="none", step=step,
                 branch=s["branch"], route=s["route"], spec_order=s["spec_order"],
                 profile_path=_absolute(str(DATA / "profile.md")), warnings=[])
    for key in ("specs", "contracts", "product", "tests"):
        brief[key.removesuffix("s") + "_paths"] = [_absolute(p) for p in cfg.get(key, [])]
    product, tests = brief["product_paths"], brief["test_paths"]
    brief["scope_paths"] = {
        "tester": tests, "implementer": product, "spec-reviewer": brief["spec_paths"]
    }.get(role, product + tests)
    brief["tests_readonly"] = role != "tester"
    if role == "orchestrator":
        brief["role_path"] = str(ROOT / "skills/deliver/SKILL.md")
        brief.update(views.actions(s), gates=s["gates"], cycles=s["cycles"],
                     state_path=_absolute(str(store.STATE)), owners=s.get("owners", []),
                     reports={k: _absolute(v) for k, v in reports.items()})
        for key in ("mr_id", "pushed_sha", "ci_status", "pr_status", "delivery_status", "reason"):
            if key in s:
                brief[key] = s[key]
        guide = instructions.orchestrator(s, dict(brief, auto_publish=actions.chat_authorized(s)))
    else:
        brief["role_path"] = guide["path"]
    brief["instructions"] = guide
    if role == "tester":
        brief["mode"] = "red" if step == "red" else "standard"
    if reviewer:
        brief.update(report_path=_absolute(reports[agent]), report_fields=fields)
        if role == "spec-reviewer":
            brief["mode"] = cfg.get("spec_mode", "lightweight")
            if brief["mode"] == "lightweight":
                brief["template_path"] = str(ROOT / "skills/deliver/templates/spec.md")
        elif role == "correctness-reviewer":
            brief["review_scope"] = "correctness-only" if s["class"] == "major" else "combined"
        prior = next((e for e in reversed(s["journal"]) if e["type"] == step), None)
        if prior:
            path = checks.reports(dict(s, revision=prior["revision"] - 1))[agent]
            cycle = s["cycles"]["spec_review" if step == "spec_review" else "code_review"]
            name = f"spec-snapshot-{cycle}.md" if step == "spec_review" else f"diff-snapshot-{cycle}.patch"
            for key, file in (("prior_report_path", path), ("prior_snapshot_path", str(DATA / name))):
                if safe(file).is_file():
                    brief[key] = _absolute(file)
                else:
                    brief["warnings"].append("missing_" + key)
    brief["checks"] = {name: dict(exit=item["exit"], log=_absolute(item["log"]),
                                  required=item.get("required", True), reason=item.get("reason"))
                       for name, item in s.get("last_checks", {}).items()}
    # Include the static role, profile and spec sizes in the estimate, not the contents.
    startup = [brief["role_path"], brief["profile_path"], *brief["spec_paths"], *brief["contract_paths"]]
    if role == "orchestrator":
        startup.append(guide["path"])
    missing = [file for file in startup if not Path(file).is_file()]
    if missing:
        brief["warnings"].append("missing_startup_files")
    _budget(brief, budget, used, 60000 if role == "orchestrator" else 40000,
            sum(Path(file).stat().st_size for file in startup if file not in missing))
    store.atomic(target, brief)
    return brief


def _text_file(s, name):
    file = safe(name)
    if name not in {str(DATA / f) for f in ("profile.md", "spec.md", "plan.md")}:
        private = {".git", ".ssh", ".aws", ".gnupg", ".codex", ".agents", ".claude"}
        if (under(name, EXCLUDE) or any(part.lower() in private for part in file.parts)
                or not git("ls-files", "-co", "--exclude-standard", "--", ":(literal)" + name)):
            raise ValueError("private_or_ignored_file")
    if (not file.is_file() or file.stat().st_nlink != 1
            or re.match(r"(?i)^(\.env($|\.)|\.netrc|\.npmrc|id_rsa|id_ed25519|credentials|secrets?\.)", file.name)
            or file.suffix.lower() in (".pem", ".key", ".p12", ".pfx")):
        raise ValueError("unsafe_context_file")
    return file


def read(s, consumer, paths, refresh=False, budget=None, used=None):
    """Deduplicate optional source reads within a single consumer's context."""
    _bind(s)
    if (not isinstance(consumer, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", consumer)
            or not isinstance(paths, (tuple, list)) or not paths):
        raise ValueError("invalid_context_request")
    target = _artifact("reads-" + digest([s["flow_id"], s["session_id"], consumer]) + ".json")
    try:
        seen = json.loads(target.read_text()) if target.is_file() else {}
        if not isinstance(seen, dict):
            seen = {}
    except (ValueError, OSError):
        seen = {}
    result = dict(flow_id=s["flow_id"], revision=s["revision"], files=[], warnings=[])
    for name in dict.fromkeys(paths):
        file = _text_file(s, name)
        with file.open("rb") as stream:
            raw = stream.read(MAX_TEXT_BYTES + 1)
        if len(raw) > MAX_TEXT_BYTES or b"\0" in raw:
            raise ValueError("use_targeted_read_for_large_or_binary_file")
        key = digest(name)
        checksum = hashlib.sha256(raw).hexdigest()
        item = dict(path=name, sha256=checksum, unchanged=not refresh and seen.get(key) == checksum)
        if not item["unchanged"]:
            item["text"] = raw.decode("utf-8")
        seen[key] = checksum
        result["files"].append(item)
    _budget(result, budget, used, 40000)
    store.atomic(target, seen)
    return result
