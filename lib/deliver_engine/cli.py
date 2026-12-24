"""Public engine commands. No arbitrary event payloads in enforcement mode."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid

from . import budget, check_logs, gate_evidence, local_checks, matrix, regression, route_advice
from . import alerts, batch, checks, ci, context, core, operations, decisions, diagnostics, metrics, outcome, publish, recovery, store
from .workspace import (DATA, checkout, config_check, digest, evidence,
                        git, guard, identity, inspect, safe, tree)


def _config_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_config_key:" + key)
        result[key] = value
    return result


def create(args, old=None):
    info = identity()
    config = json.loads(Path(args.config).read_text(), object_pairs_hook=_config_object)
    config_check(config)
    if "task_budget" in config:
        budget.validate(config["task_budget"])
    opt = old or {}
    route = opt.get("route") or args.route
    klass = opt.get("class") or args.klass or ("patch" if route == "light" else None)
    order = opt.get("spec_order") or args.order
    s = core.initial(route, klass, order, uuid.uuid4().hex)
    config.setdefault("specs", [str(DATA / ("plan.md" if route == "light" else "spec.md"))])
    if not config["specs"] or (route == "contract-first" and not config.get("contracts")):
        raise ValueError("spec_or_contract_paths_required")
    if route == "light" and not all(safe(p).is_file() for p in config["specs"]):
        raise ValueError("confirmed_plan_required")
    if order == "tests-first" and not config.get("expected_failure", "").strip():
        raise ValueError("expected_failure_required")
    regression.validate(local_checks.test_profile(config), required=order == "tests-first" and not args.shadow)
    base = opt.get("base") or args.base
    if not base or base == info["branch"] or base.startswith("-"):
        raise ValueError("invalid_base")
    ref = opt.get("diff_base") or args.diff_base or base
    sha = git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}")
    ci.validate_config(config)
    required = diagnostics.base_requirements(sha)
    if required:
        config["required_checks"] = sorted(set(required + config.get("required_checks", [])))
        ci.validate_config(config)
    before = checkout(".")
    if not old and (git("status", "--porcelain", "--untracked-files=all",
            "--", ".", ":(exclude).agents/deliver", ":(exclude).agents/worktrees", ":(exclude).claude/worktrees")):
        raise ValueError("clean_initial_worktree_required")
    s.update(info, version=2, plugin_version="2.7.0", base=base, diff_base=sha, config=config, before=before,
             host=args.host, mode="shadow" if args.shadow else "enforce",
             data_class=args.data_class, session_id=decisions.session(args.host),
             main_before=checkout(info["main"]), journal=[], forge=opt.get("forge") or args.forge)
    s["local_checks"] = local_checks.entries(config)
    budget.bind(s)
    if config.get("auto_labels"):
        s["explicit_labels"] = config.get("labels", [])
    if config.get("auto_publish") and not s["forge"]:
        raise ValueError("publication_forge_required")
    hashes = evidence(s, before["files"])
    s.update({k: v for k, v in hashes.items() if k != "base"})
    s["initial_files"] = before["files"] if route == "prototype-first" else {}
    if old:
        migrate(s, old, args)
    kind = args.command
    store.append(s, kind, digest(vars(args)), kind, kind, "engine")
    if not args.shadow:
        safe(str(DATA / "reports")).mkdir(exist_ok=True)
    return s


def migrate(s, old, args):
    if (old.get("version") != 1 or old["branch"] != s["branch"]
            or Path(old["worktree"]).resolve() != Path.cwd()):
        raise ValueError("invalid_legacy_identity")
    seq = core.steps(s["route"], s["spec_order"])
    i = old.get("current_step")
    labels = core.labels(s["route"], s["spec_order"])
    if type(i) is not int or not 1 <= i <= len(seq):
        raise ValueError("invalid_legacy_index")
    name = old.get("current_step_name")
    if not args.from_step and name and name not in (seq[i-1], labels[i-1]):
        raise ValueError("ambiguous_legacy_step_supply_from_step")
    previous = args.from_step or seq[i-1]
    if previous not in seq + ["ci"]:
        raise ValueError("invalid_legacy_step")
    if old.get("mr_id") or previous == "ci":
        if not (str(old.get("mr_id")).isdigit() and re.fullmatch("[a-f0-9]{40}([a-f0-9]{24})?", old.get("pushed_sha") or "")
                and old["gates"]["gate_b"] == "approved" and s["forge"]):
            raise ValueError("verify_legacy_mr_and_sha_first")
        s.update(step="ci", pushed_sha=old["pushed_sha"], mr_id=str(old["mr_id"]))
    elif previous == "publish":
        raise ValueError("reconcile_legacy_publication_first")
    elif previous in ("intake", "worktree", "classify"):
        raise ValueError("finish_intake_first")
    elif s["route"] == "light":
        # A v1 verdict cannot prove which snapshot was reviewed.
        if s["spec_order"] == "tests-first" and previous != "red":
            raise ValueError("legacy_red_evidence_required_restart_from_clean_checkout")
        s["step"] = "green" if previous in ("green", "review", "gate_b") else previous
    elif previous in ("spike", "gate_spike") and s["route"] == "prototype-first":
        raise ValueError("discard_or_finish_legacy_spike_first")
    else:
        s["step"] = seq[3]
    s["legacy_step"] = previous
    for name in s["cycles"]:
        count = old["cycles"][name]
        if type(count) is not int or count < 0:
            raise ValueError("invalid_legacy_cycles")
        s["cycles"][name] = count
    backup = DATA / "state.v1.json"
    if backup.exists():
        if backup.is_symlink() or backup.read_bytes() != store.STATE.read_bytes():
            raise ValueError("legacy_backup_conflict")
    else:
        with backup.open("xb") as f:
            f.write(store.STATE.read_bytes())
            f.flush()
            os.fsync(f.fileno())


def confirm(s, kind):
    challenge = kind + " " + decisions.token(s)
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise ValueError("operator_terminal_required")
    print(f"{s['branch']} · {s['step']} · revision {s['revision']} · {s['snapshot'][:12]}", file=sys.stderr)
    print("Verify files and reports independently. Type to confirm:", file=sys.stderr)
    print(challenge, file=sys.stderr)
    if input() != challenge:
        raise ValueError("confirmation_mismatch")


def chat_authorized(s):
    if (s["mode"] != "enforce" or s["step"] != "publish"
            or not s["config"].get("auto_publish") or s["config"].get("terminal_only")):
        return False
    row = s["journal"][-1]
    return (row["source"] == "chat_hook" and row["step"] == "gate_b"
            and row["type"] == "approve" and row["next_step"] == "publish"
            and row["evidence"].get("publication_plan") == publish.plan(s)
            and decisions.verify_publication(s))


def execute(s, args, chat=None):
    kind = args.type
    if kind not in core.expected(s):
        raise ValueError("unexpected_event")
    if kind == "abort" and s.get("publication", {}).get("intent"):
        raise ValueError("publication_requires_reconciliation")
    if kind == "abort":
        return core.apply(s, {"type": kind}), {}
    # CI observation is read-only and can follow a merge in the main checkout.
    now = checkout(".") if kind == "ci" else inspect(s)
    e = dict(evidence(s, now["files"]), type=kind)
    if s["step"] == "spec" and s["journal"][-1]["step"] == "gate_spike":
        guard(dict(s, before=dict(s["before"], files=s["initial_files"])), now, "spec")
    elif kind == "invalidate" and s["step"] in ("red", "tests", "implement", "spike", "contract", "spec"):
        guard(s, now, s["step"])
    elif kind == "invalidate":
        allowed = s["config"]
        scope = sum((allowed.get(k, []) for k in ("product", "tests", "specs", "contracts")), [])
        guard(dict(s, config=dict(allowed, product=scope, tests=[])), now, "spike")
    elif kind != "published":
        guard(s, now, kind)
    if kind == "contract" and not all(safe(p).is_file() for p in s["config"]["contracts"]):
        raise ValueError("missing_contract")
    if kind == "spec" and not all(safe(p).is_file() for p in s["config"]["specs"]):
        raise ValueError("missing_spec")
    if kind in ("approve", "reject"):
        if any(s[k] != e[k] for k in ("snapshot", "spec_hash", "contract_hash")):
            raise ValueError("stale_evidence")
        if kind == "approve" and s["step"] == "gate_b":
            gate_evidence.require(s, now)
        if chat is None:
            confirm(s, kind)
        elif not decisions.matches(s, *chat):
            raise ValueError("stale_chat_decision")
        else:
            e.update(receipt=decisions.witness(s, kind, chat[1], chat[2]), decision_session=chat[1])
            if kind == "approve" and s["step"] == "gate_b" and s["config"].get("auto_publish"):
                e["publication_plan"] = publish.plan(s)
        e.update(gate=s["step"], trusted=True, flow_id=s["flow_id"])
    if kind in ("review", "spec_review"):
        e.update(checks.review(s))
    if kind == "published":
        # Check the transition before calling any external writer.
        core.authorize_publication(s, e)
        if args.mr_id:
            e.update(publish.verify(s, now["head"], args.mr_id))
        else:
            if not s["config"].get("message"):
                raise ValueError("publication_message_required")
            if chat_authorized(s):
                e["authorization"] = "chat_gate_b"
            elif args.command == "ship":
                raise ValueError("chat_publication_not_authorized")
            else:
                confirm(s, kind)

            def snapshot():
                if e.get("authorization") and not chat_authorized(s):
                    raise ValueError("publication_plan_changed")
                current = evidence(s, inspect(s)["files"])
                if current != {k: e[k] for k in current}:
                    raise ValueError("changed_during_publication")
                return current["snapshot"]
            budget.require(s)
            e.update(publish.reconcile(s, lambda: store.persist(s), snapshot))
        now = inspect(s)
    if kind == "ci":
        e.update(sha=s["pushed_sha"], **publish.observe(s))
    with check_logs.capture(s, kind) as folder:
        if folder is not None:
            e.update(checks.commands(s, red=kind == "red", files=now["files"], folder=folder))
        if kind in ("green", "red", "review", "spec_review", "approve", "reject", "published", "ci"):
            after = checkout(".") if kind == "ci" else inspect(s)
            if after != now or any(e[k] != v for k, v in evidence(s, after["files"]).items()):
                raise ValueError("changed_during_action")
        if kind == "fix_ci":
            e["intervention"] = True
        if kind == "approve" and s["step"] == "gate_b":
            gate_evidence.require(s, after)
        result = core.apply(s, e)
    if kind == "published" and publish.supports(result, "merge_status"):
        # verify() has just required a single open same-repository request.
        outcome.update(result, {"pr_status": "open"})
    if kind == "ci":
        outcome.update(result, e)
    if result["step"] == "gate_b" and kind == "review" and result["config"].get("auto_labels"):
        analysis = diagnostics.analyze(result)
        labels = sorted(set(result["explicit_labels"] + analysis["recommended_labels"]))
        result["config"]["labels"] = labels
        config_check(result["config"])
    if kind == "review" and result["step"] == "gate_b":
        gate_evidence.seal(result, e)
    if kind == "ci" and e["status"] == "failed" and s.get("legacy_step"):
        result.update(step="blocked", reason="legacy_failure_requires_reassessment")
    result["before"] = now
    return result, e


def view(s, *, status=None):
    keys = ("flow_id", "revision", "mode", "host", "step", "route", "class", "spec_order",
            "snapshot", "spec_hash", "diff_base", "cycles", "owners", "legacy_step",
            "plugin_version", "pr_status", "merged_at", "delivery_status", "failure_kind", "previous_ci", "ci_status", "divergences", "mr_id", "pushed_sha", "publication", "reason", "gates", "last_checks")
    result = {k: s[k] for k in keys if k in s}
    trace = matrix.project(s, summary=True)
    if trace:
        result["matrix"] = trace
    if s["revision"] == 0 and "local_checks" in s:
        result["local_checks"] = s["local_checks"]
    # State serialization sorts object keys. Keep the approved execution order.
    optional = gate_evidence.optional_failures(s)
    if optional:
        result["optional_failures"] = optional
    result.update(reports=checks.reports(s),
                  reason=s.get("reason", "awaiting_operator" if s["step"] in core.GATES else "ok"))
    result.update(gate_evidence.actions(s))
    if status is None:
        status = budget.report(s)
    if status:
        result["task_budget"] = status
        if status["paused"]:
            result.update(reason="task_budget_paused", expected=["abort"], reports={},
                          decision="refresh usage, extend-budget or abort")
            return result
    if s["step"] in ("review", "spec_review"):
        result["report_fields"] = {k: s[k] for k in ("flow_id", "revision", "snapshot", "spec_hash", "diff_base")}
    if s["step"] == "gate_b":
        result["analysis"] = diagnostics.analyze(s)
        if result.get("evidence_blockers"):
            return result
    if s["journal"][-1]["type"] in ("ci", "sync_ci"):
        last = s["journal"][-1].get("evidence", {})
        result.update({k: last[k] for k in ("missing_checks", "failure_evidence", "candidate_since") if k in last})
    if s["step"] == "gate_b" and s["config"].get("auto_publish"):
        result["publication_plan"] = publish.plan(s)
    if s["step"] == "publish":
        result["auto_publish"] = chat_authorized(s)
    replies = decisions.choices(s)
    if replies:
        result.update(chat_replies=replies, reason="awaiting_chat_decision")
        result.update(chat_binding=decisions.chat_binding(s), chat_prompts=decisions.prompts(s))
    return result


def update(args, chat=None):
    path = store.SHADOW if args.shadow else store.STATE
    if args.command in ("init", "migrate"):
        old = None
        if path.is_symlink():
            raise ValueError("unsafe_state_file")
        if args.command == "migrate" and not args.shadow:
            old = json.loads(path.read_text())
            if old.get("version") == 2 and "legacy_step" in old:
                return view(store.load(path))
            if old.get("version") != 1:
                raise ValueError("expected_v1")
        elif path.exists() or args.command == "migrate":
            raise ValueError("state_exists_or_wrong_mode")
        s = create(args, old)
    else:
        s = store.load(path)
        if args.command == "resume":
            if not s.get("pushed_sha") or s["step"] == "publish":
                inspect(s)
            session = decisions.session(s["host"])
            if session and session != s["session_id"] and s["step"] not in core.TERMINAL:
                s.update(session_id=session, session_changed=True)
                budget.bind(s)
            status = budget.report(s)
            if not args.shadow and s["step"] not in core.TERMINAL and not (status and status["paused"]):
                if s["step"] == "publish" and s.get("publication") and chat_authorized(s):
                    args = publication_event(s, "recover")
                elif publish.supports(s, "reconcile") and s.get("pushed_sha") and not s.get("legacy_step"):
                    if s["step"] == "ci":
                        args = ci_event(s, "resume")
                    else:
                        recovery.refresh(s)
        if args.command != "resume":
            if args.flow != s["flow_id"] or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", args.id):
                raise ValueError("invalid_flow_or_event_id")
            request = digest(vars(args))
            for row in s["journal"]:
                if row["event_id"] == args.id:
                    if request != row["request"]:
                        raise ValueError("conflicting_event_id")
                    store.project(s)
                    return dict(view(s), duplicate=True)
            if args.rev != s["revision"]:
                raise ValueError("stale_revision")
            if args.type != "abort":
                budget.require(s)
            prior = s["step"]
            if args.shadow:
                e = json.loads(args.observed or "{}")
                if not isinstance(e, dict):
                    raise ValueError("invalid_observation")
                event = dict(evidence(s, tree()), **e)
                event.update(type=args.type, trusted=True, flow_id=s["flow_id"], gate=prior)
                s = core.apply(s, event)
                observed = e.get("next_step")
                if observed and observed != s["step"]:
                    s.setdefault("divergences", []).append(dict(
                        revision=s["revision"] + 1, observed=observed, expected=s["step"]))
                source = "shadow"
            else:
                if args.observed is not None:
                    raise ValueError("observation_in_enforce")
                s, e = execute(s, args, chat)
                source = "operator" if args.type in ("approve", "reject", "published") else "engine"
                if e.get("authorization") == "chat_gate_b":
                    source = "engine"
                if chat is not None:
                    source = "chat_hook"
            if "checks" in e:
                s["last_checks"] = e["checks"]
            reason = s.get("reason", e.get("status", "ok"))
            if e.get("passed") is False and s["step"] != "blocked":
                reason = "check_failed"
            elif e.get("verdict") == "OBJECTIONS" and s["step"] != "blocked":
                reason = "objections"
            store.append(s, args.id, request, args.type, prior, source, reason)
            s["journal"][-1]["evidence"] = e
    outcome.update(s)
    status = budget.report(s, capture=True)
    store.persist(s)
    store.project(s)
    alerts.notify(s)
    return view(s, status=status)


def publication_event(s, command):
    rev = s["revision"]
    return argparse.Namespace(command="ship", shadow=False, flow=s["flow_id"], rev=rev,
                              type="published", id=f"{command}-published-{rev}", mr_id=None, observed=None)


def ci_event(s, command):
    rev = s["revision"]
    return argparse.Namespace(command="event", shadow=False, flow=s["flow_id"], rev=rev,
                              type="ci", id=f"{command}-ci-{rev}", mr_id=None, observed=None)


def ship(args):
    """Publish once and poll in bounded batches. Release the lock between observations."""
    if args.shadow or not 1 <= args.polls <= 240:
        raise ValueError("invalid_ship_options")
    rev = args.rev
    remaining = args.polls
    cancellations = 0
    while True:
        with store.lock():
            s = store.load(store.STATE)
            if args.flow != s["flow_id"] or rev != s["revision"]:
                raise ValueError("stale_ship_request")
            if s["step"] not in ("publish", "ci"):
                raise ValueError("unexpected_ship_step")
            if getattr(args, "command", None) == "run" and s["step"] != "ci":
                raise ValueError("unexpected_run_step")
            kind = "published" if s["step"] == "publish" else "ci"
            event = publication_event(s, "ship") if kind == "published" else ci_event(s, "ship")
            result = update(event)
        rev = result["revision"]
        if result.get("task_budget", {}).get("paused"):
            return result
        if kind == "published":
            continue
        remaining -= 1
        status = result.get("ci_status")
        cancellations = cancellations + 1 if status == "canceled" else 0
        # A labeled event can cancel the first run before its replacement is visible.
        grace = publish.supports(s, "cancellation_grace") and 0 < cancellations < 3
        if not remaining or (not grace and status not in ("pending", "running")):
            if status in ("pending", "running") and args.polls >= 120:
                alerts.notify_stall(s, result["revision"])
            return result
        time.sleep(15)


def main():
    parser = argparse.ArgumentParser(prog="deliver-engine")
    parser.add_argument("--shadow", action="store_true", help="isolated simulation without actions")
    sub = parser.add_subparsers(dest="command", required=True)
    route_advice.register(sub)
    steps = sub.add_parser("steps")
    steps.add_argument("route")
    steps.add_argument("order", nargs="?", default="code-first")
    for name in ("init", "migrate"):
        p = sub.add_parser(name)
        p.add_argument("--config", required=True)
        p.add_argument("--route", choices=core.CLASSES)
        p.add_argument("--class", dest="klass")
        p.add_argument("--order", default="code-first")
        p.add_argument("--base")
        p.add_argument("--diff-base")
        p.add_argument("--host", choices=sorted(metrics.HOSTS), default="unknown")
        p.add_argument("--data-class", choices=("fixture","eval","live"), default="live")
        p.add_argument("--forge", choices=tuple(publish.ADAPTERS))
        if name == "migrate":
            p.add_argument("--from-step")
    extension = sub.add_parser("extend-budget")
    extension.add_argument("--flow", required=True)
    extension.add_argument("--rev", required=True, type=int)
    extension.add_argument("--limits", required=True, help="JSON with higher absolute limits")
    sub.add_parser("evidence")
    sub.add_parser("matrix").add_argument("--template", action="store_true")
    sub.add_parser("prune-logs")
    sub.add_parser("status").add_argument("--all", action="store_true")
    reconcile = sub.add_parser("reconcile")
    reconcile.add_argument("--all", action="store_true", help="all published GitHub flows in this repo")
    reconcile.add_argument("--dry-run", action="store_true", help="preview without recording changes")
    watch = sub.add_parser("watchdog")
    watch.add_argument("--local-only", action="store_true", help="do not query GitHub")
    watch.add_argument("--minutes", type=int, default=60)
    watch.add_argument("--interval", type=int, help="repeat scans every N seconds in foreground")
    for name in ("doctor", "analyze", "sync-chat", "next", "resume", "mode", "preflight"):
        sub.add_parser(name)
    defaults = sub.add_parser("set-default", help="select engine mode for new flows in this user profile")
    defaults.add_argument("mode", choices=("legacy", "enforce"))
    p = sub.add_parser("ship")
    p.add_argument("--flow", required=True)
    p.add_argument("--rev", required=True, type=int)
    p.add_argument("--polls", type=int, default=120)
    p = sub.add_parser("event")
    p.add_argument("type")
    p.add_argument("--flow", required=True)
    p.add_argument("--rev", required=True, type=int)
    p.add_argument("--id", required=True)
    p.add_argument("--observed", help="JSON simulation payload, shadow only")
    p.add_argument("--mr-id", help="verify an existing PR/MR instead of publishing")
    sub.add_parser("git-check")
    run = sub.add_parser("run")
    run.add_argument("--flow", required=True)
    run.add_argument("--rev", required=True, type=int)
    run.add_argument("--id", required=True)
    run.add_argument("--polls", type=int, default=120)
    handoff = sub.add_parser("handoff")
    handoff.add_argument("--role", default="orchestrator")
    read = sub.add_parser("read")
    read.add_argument("--consumer", required=True)
    read.add_argument("--refresh", action="store_true")
    read.add_argument("paths", nargs="+")
    for command in (handoff, read):
        command.add_argument("--budget", type=int)
        command.add_argument("--used", type=int)
    parser.add_argument("--compact", action="store_true")
    for command in sub.choices.values():
        command.add_argument("--compact", action="store_true", default=argparse.SUPPRESS)
    args = parser.parse_args()
    compact = args.compact
    del args.compact  # Presentation must never affect journal request digests.
    try:
        if args.command == "prune-logs":
            if args.shadow:
                raise ValueError("enforce_only")
            with store.lock():
                answer = check_logs.prune(store.load(store.STATE))
        elif args.command == "doctor":
            answer = diagnostics.doctor()
        elif args.command == "status" and args.all:
            answer = diagnostics.status_all()
        elif args.command == "reconcile":
            if args.shadow:
                raise ValueError("shadow_reconciliation_forbidden")
            if args.all:
                answer = batch.reconcile_all(dry_run=args.dry_run)
            else:
                if not (DATA / "engine.lock").is_file():
                    raise ValueError("missing_flow_lock")
                with store.lock():
                    answer = recovery.sync(store.load(store.STATE), dry_run=args.dry_run)
        elif args.command == "watchdog":
            if args.shadow:
                raise ValueError("shadow_watchdog_forbidden")
            def scan():
                summary = alerts.scan(args.minutes)
                if not args.local_only:
                    summary["github"] = batch.detect()
                return summary

            if args.interval is not None and args.interval < 10:
                raise ValueError("watchdog_interval_minimum_10_seconds")
            while args.interval:
                print(json.dumps(scan()), flush=True)
                time.sleep(args.interval)
            answer = scan()
        elif args.command == "analyze":
            answer = diagnostics.analyze(store.load(store.SHADOW if args.shadow else store.STATE))
        elif args.command == "sync-chat":
            if args.shadow:
                raise ValueError("shadow_chat_forbidden")
            with store.lock():
                answer = decisions.sync(store.load(store.STATE))
        elif args.command == "recommend-route":
            answer = route_advice.recommend(args, _config_object)
        elif args.command == "steps":
            answer = core.labels(args.route, args.order)
        elif args.command in ("mode", "set-default"):
            preference = Path.home() / ".config/deliver/engine-mode.json"
            if args.command == "set-default":
                if args.shadow or preference.is_symlink():
                    raise ValueError("invalid_preference_target")
                preference.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                store.atomic(preference, {"mode": args.mode})
                mode = args.mode
            elif store.STATE.exists():
                identity()
                if store.STATE.is_symlink():
                    raise ValueError("unsafe_state_file")
                existing = json.loads(store.STATE.read_text())
                mode = "legacy" if existing.get("version") == 1 else store.load(store.STATE)["mode"]
            elif os.getenv("DELIVER_ENGINE"):
                mode = os.environ["DELIVER_ENGINE"]
            elif preference.exists():
                mode = json.loads(preference.read_text())["mode"]
            else:
                mode = "legacy"
            if mode not in ("legacy", "enforce"):
                raise ValueError("invalid_engine_mode")
            answer = {"mode": mode}
        elif args.command == "ship":
            answer = ship(args)
        elif args.command == "evidence":
            if args.shadow:
                raise ValueError("enforce_only")
            answer = gate_evidence.project(store.load(store.STATE))
        elif args.command == "matrix":
            if args.shadow:
                raise ValueError("enforce_only")
            s = store.load(store.STATE)
            answer = matrix.template(s) if args.template else matrix.project(s)
        elif args.command == "preflight":
            answer = operations.preflight(store.load(store.SHADOW if args.shadow else store.STATE))
        elif args.command == "extend-budget":
            with store.lock():
                s = store.load(store.SHADOW if args.shadow else store.STATE)
                if args.flow != s["flow_id"] or args.rev != s["revision"]:
                    raise ValueError("stale_budget_request")
                if "task_budget" not in s["config"] or s["step"] in (*core.TERMINAL, "blocked"):
                    raise ValueError("no_active_budget")
                budget.extend(s, json.loads(args.limits), confirm)
                status = budget.report(s, capture=True)
                store.persist(s)
                answer = view(s, status=status)
        elif args.command == "run":
            answer = operations.run(args)
        elif args.command in ("git-check", "handoff", "read"):
            if args.shadow:
                raise ValueError("enforce_only")
            if args.command == "git-check":
                answer = operations.git_check()
            else:
                with store.lock():
                    s = store.load(store.STATE)
                    budget.require(s)
                    if args.command == "handoff":
                        answer = context.handoff(s, args.role, args.budget, args.used)
                        if compact:
                            answer = {k: answer[k] for k in ("pointer", "context_budget", "warnings") if k in answer}
                    else:
                        answer = context.read(s, args.consumer, args.paths, args.refresh, args.budget, args.used)
        elif args.command in ("status", "next"):
            s = store.load(store.SHADOW if args.shadow else store.STATE)
            answer = view(s) if args.command == "next" else s
            if args.command == "status" and "task_budget" in s["config"]:
                answer["task_budget"] = budget.report(s)
        else:
            with store.lock():
                answer = update(args)
        if compact:
            answer = operations.compact(answer)
        print(json.dumps(answer, ensure_ascii=True, separators=(",", ":") if compact else None))
        return int(args.command == "reconcile" and bool(answer.get("errors")))
    except (ValueError, KeyError, TypeError, AttributeError, OSError, EOFError, subprocess.SubprocessError) as err:
        if args.command in ("ship", "resume", "event", "run") and not args.shadow:
            try:
                alerts.notify(store.load(store.STATE), error=True)
            except (ValueError, KeyError, TypeError, OSError, AttributeError):
                pass
        print(json.dumps(operations.error(err) if compact else {"reason": str(err), "accepted": False}), file=sys.stderr)
        return 1
