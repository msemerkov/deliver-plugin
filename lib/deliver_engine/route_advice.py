"""Read-only intake advice. Never modify the engine's class, route or evidence."""
from fnmatch import fnmatchcase
import json
from pathlib import Path
import re
import stat

from . import core


SIGNALS = {
    "auth": {"auth", "authn", "authz", "authentication", "authorization", "oauth", "permissions"},
    "payments": {"payment", "payments", "billing", "checkout", "refund", "refunds"},
    "migration": {"migration", "migrations", "alembic", "flyway"},
    "public-api": {"api", "openapi", "swagger", "graphql", "proto", "protobuf"},
    "infrastructure": {"infrastructure", "infra", "terraform", "tf", "k8s", "helm",
                       "dockerfile", "docker", "kubernetes", "jenkinsfile"},
}


def register(sub):
    p = sub.add_parser("recommend-route", help="read-only risk advice before intake confirmation")
    p.add_argument("--route", required=True, choices=core.CLASSES)
    p.add_argument("--class", dest="klass", required=True, choices=("patch", "minor", "major"))
    p.add_argument("--paths", nargs="+", help="expected repo-relative paths")
    p.add_argument("--lines", type=int, help="estimated additions plus deletions")
    p.add_argument("--risk", action="append", choices=(*SIGNALS, "new-boundary", "none"))
    p.add_argument("--coverage", default="unknown", choices=("adequate", "weak", "n/a", "unknown"))
    p.add_argument("--requirements", default="unknown",
                   choices=("clear", "unclear", "exploratory", "unknown"))


def _path(value):
    if (not isinstance(value, str) or not value.strip() or "\\" in value or "\x00" in value
            or any(part in ("", ".", "..") for part in value.split("/"))):
        raise ValueError("invalid_scope_path")
    return value


def _profile(path, object_pairs_hook):
    """Until #90, accept JSON objects or a single simple YAML list. No YAML tags."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return []
    if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
        raise ValueError("invalid_profile")
    text = path.read_text(encoding="utf-8").strip()
    if text.startswith("{"):
        values = json.loads(text, object_pairs_hook=object_pairs_hook).get("sensitive_paths", [])
    else:
        lines = [line.strip() for line in text.splitlines()
                 if line.strip() and not line.lstrip().startswith("#")]
        if not lines or not lines[0].startswith("sensitive_paths:"):
            raise ValueError("invalid_profile")
        inline = lines[0].split(":", 1)[1].strip()
        if inline and len(lines) == 1:
            values = json.loads(inline)
        else:
            if inline or len(lines) == 1:
                raise ValueError("invalid_profile")
            values = []
            for line in lines[1:]:
                match = re.fullmatch(r"""-\s+(['"]?)([\w./*?-]+)\1""", line)
                if not match:
                    raise ValueError("invalid_profile")
                values.append(match[2])
    if not isinstance(values, list):
        raise ValueError("invalid_profile")
    return [_path(value) for value in values]


def _signals(path):
    name = path.lower()
    words = set(re.findall("[a-z0-9]+", name))
    hits = {key for key, tokens in SIGNALS.items() if words & tokens}
    if name.startswith((".github/workflows/", ".gitlab-ci.", ".circleci/")):
        hits.add("infrastructure")
    return hits


def recommend(args, object_pairs_hook):
    if args.klass not in core.CLASSES[args.route]:
        raise ValueError("invalid_class")
    paths = sorted({_path(path) for path in args.paths or []})
    risks = set(args.risk or [])
    if (args.lines is not None and args.lines < 0) or ("none" in risks and len(risks) > 1):
        raise ValueError("invalid_risk_inputs")
    missing = []
    if not paths:
        missing.append("unknown_paths")
    if args.lines is None:
        missing.append("unknown_size")
    if not risks:
        missing.append("unknown_risks")
    if args.requirements == "unknown":
        missing.append("unknown_requirements")
    docs = bool(paths) and all(Path(path).suffix.lower() in (".md", ".rst", ".txt")
                               and (path.startswith("docs/") or Path(path).stem.upper()
                                    in ("README", "CHANGELOG", "CONTRIBUTING")) for path in paths)
    if args.coverage == "unknown" or (args.coverage == "n/a" and not docs):
        missing.append("unknown_coverage")
    try:
        patterns = _profile(Path(".deliver.yaml"), object_pairs_hook)
    except (ValueError, OSError, RecursionError):
        patterns = []
        missing.append("unknown_profile")
    matches = {}
    for path in paths:
        hits = set() if docs else _signals(path)
        if any(fnmatchcase(path, pat) or path.startswith(pat + "/") for pat in patterns):
            hits.add("sensitive_path")
        if hits:
            matches[path] = sorted(hits)
            risks.update(hits)
    risks.discard("none")
    if args.coverage == "weak":
        risks.add("weak_coverage")
    if args.requirements in ("unclear", "exploratory"):
        risks.add(args.requirements)
    if not docs and (len(paths) >= 10 or (args.lines or 0) >= 300):
        risks.add("large_change")

    current = recommended = f"{args.klass}/{args.route}"
    reasons = sorted(risks) + missing
    if docs:
        reasons.append("docs_only")
    if not reasons:
        reasons.append("bounded_change")
    conflict = (("new-boundary" in risks or args.route == "contract-first") and
                (args.route == "prototype-first" or args.requirements == "exploratory"))
    if conflict:
        reasons.append("resolve_route_conflict")
    if not missing and not conflict:
        if "new-boundary" in risks:
            recommended = "major/contract-first"
        elif args.requirements == "exploratory" and args.route in ("spec", "light"):
            recommended = ("major" if args.klass == "major" else "minor") + "/prototype-first"
        elif risks and args.route == "light":
            recommended = "minor/spec"
    return dict(advisory_only=True, current=current, recommended=recommended, reasons=reasons,
                insufficient_data=bool(missing) or conflict, matches=matches, files=len(paths), lines=args.lines)
