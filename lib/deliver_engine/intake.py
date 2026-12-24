"""Build an initial v2 state or import a legacy checkout."""
import json
import os
from pathlib import Path
import re
from typing import NamedTuple, Optional
import uuid

from . import budget, ci, core, decisions, diagnostics, local_checks, profile, regression, snapshot_cache, store
from .store import engine_mode as engine_mode
from .workspace import CACHE, DATA, checkout, config_check, digest, evidence, git, identity, safe


class Start(NamedTuple):
    config: str
    route: Optional[str] = None
    klass: Optional[str] = None
    order: str = "code-first"
    base: Optional[str] = None
    diff_base: Optional[str] = None
    host: str = "unknown"
    data_class: str = "live"
    forge: Optional[str] = None
    shadow: bool = False

    @property
    def command(self):
        return "init"


class Migration(NamedTuple):
    # The v2 migration request adds exactly one field, even when it is null.
    config: str
    route: Optional[str] = None
    klass: Optional[str] = None
    order: str = "code-first"
    base: Optional[str] = None
    diff_base: Optional[str] = None
    host: str = "unknown"
    data_class: str = "live"
    forge: Optional[str] = None
    shadow: bool = False
    from_step: Optional[str] = None

    @property
    def command(self):
        return "migrate"


def _resolve(args, old=None):
    """Use the same resolution and validation for preview and initialization."""
    config = json.loads(Path(args.config).read_text(), object_pairs_hook=profile.config_object)
    if not isinstance(config, dict):
        raise ValueError("invalid_config")
    project = {} if old else profile.load()
    opt = old or {}
    sources = {}
    settings = {}
    for key in ("route", "base", "forge"):
        value = getattr(args, key)
        settings[key] = opt.get(key) or (value if value is not None else project.get(key))
        sources[key] = "task" if value is not None else "profile" if key in project else "default"
    route, base = settings["route"], settings["base"]
    klass = opt.get("class") or args.klass or ("patch" if route == "light" else None)
    order = opt.get("spec_order") or args.order
    sources["class"] = "task" if args.klass else "default"
    sources["sensitive_paths"] = "profile" if "sensitive_paths" in project else "default"
    task = config.copy()
    profile.merge_checks(config, project)
    config_check(config)
    if "task_budget" in config:
        budget.validate(config["task_budget"])
    s = core.initial(route, klass, order, uuid.uuid4().hex)
    if config.get("auto_publish") and not settings["forge"]:
        raise ValueError("publication_forge_required")
    config.setdefault("specs", [str(DATA / ("plan.md" if route == "light" else "spec.md"))])
    if not config["specs"] or (route == "contract-first" and not config.get("contracts")):
        raise ValueError("spec_or_contract_paths_required")
    if order == "tests-first" and not config.get("expected_failure", "").strip():
        raise ValueError("expected_failure_required")
    regression.validate(local_checks.test_profile(config), required=order == "tests-first" and not args.shadow)
    if not base or base.startswith("-"):
        raise ValueError("invalid_base")
    ref = opt.get("diff_base") or args.diff_base or base
    sources["diff_base"] = "task" if args.diff_base else sources["base"]
    sha = git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}")
    ci.validate_config(config)
    policy = diagnostics.base_requirements(sha)
    required = {}
    for origin, names in (("profile", project.get("required_checks", [])),
                          ("task", task.get("required_checks", [])),
                          ("base", policy)):
        for name in names:
            required.setdefault(name, []).append(origin)
    if project.get("required_checks") or policy:
        config["required_checks"] = sorted(required)
        ci.validate_config(config)
    sources["required_checks"] = required
    sources["local_checks"] = {row["id"]: origin for origin, data in (("profile", project), ("task", task))
                               for row in local_checks.entries(data)}
    checks = local_checks.entries(config)
    plan = dict(settings, sources=sources, local_checks=checks, sensitive_paths=project.get("sensitive_paths", []),
                required_checks=config.get("required_checks", []), diff_base=sha)
    plan["class"] = klass
    if local_checks.entries(project):
        plan["commands_digest"] = digest(checks)
    plan["approval"] = profile.approval(plan)
    s.update(base=base, diff_base=sha, config=config, forge=settings["forge"], local_checks=checks)
    if project:
        s["repository_profile"] = {key: plan[key] for key in ("sources", "sensitive_paths", "commands_digest")
                                   if key in plan}
    return s, plan


def preview(args: Start):
    if Path.cwd() != Path(git("rev-parse", "--show-toplevel")).resolve():
        raise ValueError("run_from_worktree_root")
    return _resolve(args)[1]


def create(args, old=None):
    info = identity()
    s, plan = _resolve(args, old)
    config, route = s["config"], s["route"]
    if s["base"] == info["branch"]:
        raise ValueError("invalid_base")
    if route == "light" and not all(safe(p).is_file() for p in config["specs"]):
        raise ValueError("confirmed_plan_required")
    if plan["approval"] == "required" and not args.shadow:
        raise ValueError("profile_approval_required: review deliver-engine profile --config ... --approve")
    capture = None if args.shadow else bytearray()
    before = checkout(".", capture=capture)
    if not old and (git("status", "--porcelain", "--untracked-files=all",
            "--", ".", ":(exclude).agents/deliver", ":(exclude).agents/worktrees", ":(exclude).claude/worktrees")):
        raise ValueError("clean_initial_worktree_required")
    s.update(info, version=2, plugin_version="2.8.0", before=before,
             host=args.host, mode="shadow" if args.shadow else "enforce",
             data_class=args.data_class, session_id=decisions.session(args.host),
             main_before=checkout(info["main"], capture=capture), journal=[])
    budget.bind(s)
    if config.get("auto_labels"):
        s["explicit_labels"] = config.get("labels", [])
    hashes = evidence(s, before["files"])
    s.update({k: v for k, v in hashes.items() if k != "base"})
    s["initial_files"] = before["files"] if route == "prototype-first" else {}
    if old:
        migrate(s, old, args)
    kind = args.command
    store.append(s, kind, digest(dict(args._asdict(), command=kind)), kind, kind, "engine")
    if not args.shadow:
        safe(str(DATA / "reports")).mkdir(exist_ok=True)
        if capture:
            checksum = snapshot_cache.save(CACHE, capture)
            if checksum:
                s["fingerprint_cache"] = checksum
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
