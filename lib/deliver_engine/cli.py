"""Parse engine commands, collect terminal confirmations and render responses."""
from types import SimpleNamespace
import json
import subprocess
import sys
import time

from . import core, store


def confirm(s, kind):
    from . import decisions
    challenge = kind + " " + decisions.token(s)
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise ValueError("operator_terminal_required")
    print(f"{s['branch']} · {s['step']} · revision {s['revision']} · {s['snapshot'][:12]}", file=sys.stderr)
    print("Verify files and reports independently. Type to confirm:", file=sys.stderr)
    print(challenge, file=sys.stderr)
    if input() != challenge:
        raise ValueError("confirmation_mismatch")


def confirm_main(preview):
    from .gate_evidence import clean
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise ValueError("operator_terminal_required")
    code = store.digest(preview)[:12]
    print(json.dumps(clean(preview), ensure_ascii=True, indent=2), file=sys.stderr)
    print("Verify the main checkout independently. Accept this baseline or keep the flow paused.",
          f"Type approve {code} or reject {code}", sep="\n", file=sys.stderr, flush=True)
    try:
        answer = input()
    except EOFError:
        raise ValueError("main_confirmation_required") from None
    if answer not in ("approve " + code, "reject " + code):
        raise ValueError("main_confirmation_required")
    return answer.split()[0]


def confirm_profile(plan):
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise ValueError("operator_terminal_required")
    print(json.dumps(plan, ensure_ascii=True, indent=2), file=sys.stderr)
    print("Verify all commands and the scripts they run. Type to approve this repository plan:", file=sys.stderr)
    challenge = "approve " + plan["commands_digest"][:12]
    print(challenge, file=sys.stderr)
    if input() != challenge:
        raise ValueError("confirmation_mismatch")


COMMANDS = (
    "recommend-route", "steps", "init", "migrate", "profile", "extend-budget",
    "evidence", "matrix", "prune-logs", "status", "reconcile", "watchdog",
    "doctor", "analyze", "sync-chat", "next", "resume", "mode", "preflight",
    "set-default", "ship", "event", "review-main", "git-check", "run", "handoff", "read",
)


def build_parser(only=None):
    from .arguments import build_parser as build
    return build(COMMANDS, only)


def parse_args(argv):
    """Recognize only the standard unambiguous forms used by the orchestrator."""
    compact = argv[:1] == ["--compact"]
    words = argv[1:] if compact else argv
    if len(words) == 1 and words[0] in ("next", "mode", "status", "git-check", "preflight", "resume"):
        params = dict(command=words[0], shadow=False, compact=compact)
        if words[0] == "status":
            params["all"] = False
        return SimpleNamespace(**params)

    # Keep option-like values, alternate order, shadow, and all other forms
    # on argparse's normal path, including its help and exit codes.
    if (len(words) == 7 and words[0] == "run" or len(words) == 8 and words[0] == "event"):
        flow, rev, key = words[-5::2]
        if (words[-6::2] == ["--flow", "--rev", "--id"]
                and not any(w.startswith("-") for w in (words[1:-6] + [flow, key]))
                and rev.isascii() and rev.isdecimal() and len(rev) <= 18):
            if words[0] == "run":
                from .operations import Run
                params = Run(flow, int(rev), key)._asdict()
                params["command"] = "run"
            else:
                from .actions import Event
                params = Event(flow, int(rev), key, words[1])._asdict()
            return SimpleNamespace(**params, compact=compact)
    command = next((arg for arg in argv if arg not in ("--compact", "--shadow")), None)
    return build_parser(command).parse_args(argv)


def main():
    args = parse_args(sys.argv[1:])
    compact = args.compact
    del args.compact  # Presentation must never affect journal request digests.
    try:
        params = {k: v for k, v in vars(args).items() if k != "command"}
        if args.command == "profile":
            from . import intake, profile
            approve = params.pop("approve")
            if approve and args.shadow:
                raise ValueError("enforce_only")
            answer = intake.preview(intake.Start(**params))
            if approve:
                answer = profile.approve(answer, confirm_profile)
        elif args.command in ("init", "migrate"):
            from . import intake, workflow
            request = intake.Migration if args.command == "migrate" else intake.Start
            answer = workflow.initialize(request(**params))
        elif args.command == "event":
            from . import actions, workflow
            answer = workflow.event(actions.Event(**params), confirm=confirm)
        elif args.command == "resume":
            from . import workflow
            answer = workflow.resume(**params)
        elif args.command == "prune-logs":
            from . import operations
            answer = operations.prune_logs(**params)
        elif args.command == "doctor":
            from . import diagnostics
            answer = diagnostics.doctor()
        elif args.command == "status" and args.all:
            from . import diagnostics
            answer = diagnostics.status_all()
        elif args.command == "reconcile":
            from . import operations
            answer = operations.reconcile(shadow=args.shadow, all_flows=args.all, dry_run=args.dry_run)
        elif args.command == "watchdog":
            from . import operations
            interval = params.pop("interval")
            if args.shadow:
                raise ValueError("shadow_watchdog_forbidden")
            if interval is not None and interval < 10:
                raise ValueError("watchdog_interval_minimum_10_seconds")
            while interval:
                print(json.dumps(operations.watchdog(**params)), flush=True)
                time.sleep(interval)
            answer = operations.watchdog(**params)
        elif args.command == "analyze":
            from . import diagnostics
            answer = diagnostics.analyze(store.load(store.SHADOW if args.shadow else store.STATE))
        elif args.command == "sync-chat":
            from . import workflow
            answer = workflow.sync_chat(**params)
        elif args.command == "recommend-route":
            from . import route_advice
            answer = route_advice.recommend(args)
        elif args.command == "steps":
            answer = core.labels(args.route, args.order)
        elif args.command in ("mode", "set-default"):
            answer = store.engine_mode(**params)
        elif args.command == "ship":
            from . import workflow
            answer = workflow.ship(**params)
        elif args.command == "evidence":
            if args.shadow:
                raise ValueError("enforce_only")
            from . import gate_evidence
            answer = gate_evidence.project(store.load(store.STATE))
        elif args.command == "matrix":
            if args.shadow:
                raise ValueError("enforce_only")
            s = store.load(store.STATE)
            from . import matrix
            answer = matrix.template(s) if args.template else matrix.project(s)
        elif args.command == "preflight":
            from . import operations
            answer = operations.preflight(store.load(store.SHADOW if args.shadow else store.STATE))
        elif args.command == "extend-budget":
            from . import workflow
            answer = workflow.extend_budget(**params, confirm=confirm)
        elif args.command == "run":
            from . import operations
            answer = operations.run(operations.Run(**params))
        elif args.command == "review-main":
            from . import main_checkout
            answer = main_checkout.review(**params, confirm=confirm_main)
        elif args.command == "git-check":
            if args.shadow:
                raise ValueError("enforce_only")
            from . import operations
            answer = operations.git_check()
        elif args.command in ("handoff", "read"):
            from . import operations
            answer = operations.task_context(**params)
        elif args.command == "status":
            from . import workflow
            answer = workflow.status(shadow=args.shadow)
        elif args.command == "next":
            from .views import view
            answer = view(store.load(store.SHADOW if args.shadow else store.STATE))
        else:
            raise ValueError("unknown_command")
        if compact:
            from . import operations
            answer = operations.compact(answer)
        print(json.dumps(answer, ensure_ascii=True, separators=(",", ":") if compact else None))
        return int(args.command == "reconcile" and bool(answer.get("errors")))
    except (ValueError, KeyError, TypeError, AttributeError, OSError, EOFError, subprocess.SubprocessError) as err:
        from . import operations
        if args.command in ("ship", "resume", "event", "run") and not args.shadow:
            try:
                from . import alerts
                alerts.notify(store.load(store.STATE), error=True)
            except (ValueError, KeyError, TypeError, OSError, AttributeError):
                pass
        print(json.dumps(operations.error(err, compact=compact)), file=sys.stderr)
        return 1
