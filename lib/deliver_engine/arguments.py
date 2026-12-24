"""Full argparse grammar, including help and diagnostics."""
from . import core


def _options(p, name):
    if name == "steps":
        p.add_argument("route")
        p.add_argument("order", nargs="?", default="code-first")
    elif name in ("init", "migrate", "profile"):
        from . import measurement
        p.add_argument("--config", required=True)
        p.add_argument("--route", choices=core.CLASSES)
        p.add_argument("--class", dest="klass")
        p.add_argument("--order", default="code-first")
        p.add_argument("--base")
        p.add_argument("--diff-base")
        p.add_argument("--host", choices=sorted(measurement.HOSTS), default="unknown")
        p.add_argument("--data-class", choices=("fixture","eval","live"), default="live")
        p.add_argument("--forge", choices=core.FORGES)
        if name == "profile":
            p.add_argument("--approve", action="store_true")
        if name == "migrate":
            p.add_argument("--from-step")
    elif name in ("review-main", "extend-budget", "ship", "event", "run"):
        if name == "event":
            p.add_argument("type")
        p.add_argument("--flow", required=True)
        p.add_argument("--rev", required=True, type=int)
        if name in ("run", "event"):
            p.add_argument("--id", required=True)
        if name in ("run", "ship"):
            p.add_argument("--polls", type=int, default=120)
        if name == "event":
            p.add_argument("--observed", help="JSON simulation payload, shadow only")
            p.add_argument("--mr-id", help="verify an existing PR/MR instead of publishing")
        if name == "extend-budget":
            p.add_argument("--limits", required=True, help="JSON with higher absolute limits")
    elif name == "matrix":
        p.add_argument("--template", action="store_true")
    elif name == "status":
        p.add_argument("--all", action="store_true")
    elif name == "reconcile":
        p.add_argument("--all", action="store_true", help="all published GitHub flows in this repo")
        p.add_argument("--dry-run", action="store_true", help="preview without recording changes")
    elif name == "watchdog":
        p.add_argument("--local-only", action="store_true")
        p.add_argument("--minutes", type=int, default=60)
        p.add_argument("--interval", type=int, help="repeat scans every N seconds in foreground")
    elif name == "set-default":
        p.add_argument("mode", choices=("legacy", "enforce"))
    elif name in ("handoff", "read"):
        if name == "handoff":
            p.add_argument("--role", default="orchestrator")
        else:
            p.add_argument("--consumer", required=True)
            p.add_argument("--refresh", action="store_true")
            p.add_argument("paths", nargs="+")
        p.add_argument("--budget", type=int)
        p.add_argument("--used", type=int)


def build_parser(commands, only):
    import argparse
    parser = argparse.ArgumentParser(prog="deliver-engine")
    parser.add_argument("--shadow", action="store_true", help="isolated simulation without actions")
    parser.add_argument("--compact", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in (only,) if only in commands else commands:
        if name == "recommend-route":
            from . import route_advice
            route_advice.register(sub)
        else:
            _options(sub.add_parser(name), name)
        sub.choices[name].add_argument("--compact", action="store_true", default=argparse.SUPPRESS)
    return parser
