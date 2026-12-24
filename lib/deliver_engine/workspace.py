"""Filesystem evidence. Detect drift without cleaning or stashing user files."""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess

from . import local_checks, snapshot_cache

ROOT = Path(__file__).resolve().parents[2]
DATA = Path(".agents/deliver")
CACHE = DATA / "fingerprints.bin"
EXCLUDE = (str(DATA), ".agents/worktrees", ".claude/worktrees")


def git(*args, cwd="."):
    run = subprocess.run(["git", "--no-optional-locks", *args], cwd=cwd,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if run.returncode:
        raise ValueError("git_" + args[0] + "_failed")
    return run.stdout.decode(errors="surrogateescape").rstrip("\n")


def identity():
    here = Path.cwd()
    top, branch = git("rev-parse", "--show-toplevel", "--abbrev-ref", "HEAD").rsplit("\n", 1)
    if here != Path(top).resolve():
        raise ValueError("run_from_worktree_root")
    main = Path(git("worktree", "list", "--porcelain", "-z").split("\0")[0][9:]).resolve()
    if main == here:
        raise ValueError("linked_worktree_required")
    if DATA.resolve() != here / DATA:
        raise ValueError("unsafe_state_directory")
    if branch == "HEAD":
        raise ValueError("git_symbolic-ref_failed")
    return {"worktree": str(here), "main": str(main), "branch": branch}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def under(name, roots):
    return any(name == r or name.startswith(r + "/") for r in roots)


def safe(name):
    if not isinstance(name, str) or not name or Path(name).is_absolute() or any(
            x in ("", ".", "..", ".git") for x in name.split("/")):
        raise ValueError("unsafe_path")
    file = Path(name)
    if file.resolve() != Path.cwd() / file:
        raise ValueError("symlink_path:" + name)
    return file


def fingerprint(file):
    if file.parent.resolve() != file.absolute().parent:
        raise ValueError("symlink_parent:" + str(file))
    try:
        mode = file.lstat().st_mode
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(mode):
        return "link:" + os.readlink(file)
    if not stat.S_ISREG(mode):
        raise ValueError("unsupported_file:" + str(file))
    h = hashlib.sha256()
    with file.open("rb") as f:
        for chunk in iter(lambda: f.read(131072), b""):
            h.update(chunk)
    return str(mode & 0o777) + ":" + h.hexdigest()


def _names(root):
    names = git("ls-files", "-z", "-co", "--exclude-standard", cwd=root).split("\0")
    return (name for name in set(names) if name and not under(name, EXCLUDE))


def tree(root="."):
    result = {}
    for name in _names(root):
        value = fingerprint(Path(root) / name)
        if value is not None:
            result[name] = value
    return result


def checkout(root, *, capture=None, reuse=None, previous=None):
    head, ref = git("rev-parse", "HEAD", "--symbolic-full-name", "HEAD", cwd=root).split("\n")
    branch = ref.removeprefix("refs/heads/") if ref != "HEAD" else ""
    # Only the Git tag separates untracked names from stage records. A path
    # itself can contain tabs, newlines or even a complete stage record.
    tagged = git("ls-files", "-t", "-s", "-o", "-z", "--exclude-standard", cwd=root)
    stages, others = [], []
    for row in tagged.split("\0"):
        if row:
            (others if row.startswith("? ") else stages).append(row[2:])
    index = "\0".join(stages) + ("\0" if stages else "")
    entries = snapshot_cache.entries(stages, others)
    del tagged, stages, others
    names = ((name, record) for name, record in entries.items() if not under(name, EXCLUDE))
    files = snapshot_cache.scan(root, names, fingerprint, capture, reuse, previous)
    return dict(head=head, branch=branch, index=digest(index), files=files)


def changed(before, after):
    return sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))


def can_review_main(state):
    return (state.get("mode") == "enforce" and state.get("config", {}).get("main_checkout") == "interactive"
            and state["step"] not in ("aborted", "done")
            and (state["step"] != "ci" or state.get("ci_status") == "failed")
            and not state.get("publication", {}).get("intent"))


def inspect(state):
    if any(state[k] != v for k, v in identity().items()):
        raise ValueError("wrong_worktree_or_branch")
    reuse = None
    if state.get("step") != "publish":
        reuse = snapshot_cache.load(CACHE, state.get("fingerprint_cache"))
    main = checkout(state["main"], reuse=reuse, previous=state["main_before"]["files"])
    if main != state["main_before"]:
        if can_review_main(state):
            raise ValueError("main_confirmation_required")
        paths = changed(state["main_before"]["files"], main["files"])
        raise ValueError("main_checkout_changed:" + ",".join(paths or ["HEAD/index"]))
    return checkout(".", reuse=reuse, previous=state["before"]["files"] if reuse else None)


def check_writer_scopes(config):
    # Tests can carve out a subtree of product, never the reverse.
    tests = set(config["tests"])
    for product in config["product"]:
        root = product
        while root:
            if root in tests:
                raise ValueError(f"scope_conflict:product={product},tests={root}")
            root = root.rpartition("/")[0]


def config_check(c):
    if not isinstance(c, dict):
        raise ValueError("invalid_config")
    if c.get("main_checkout") == "isolated":
        raise ValueError("main_checkout_isolation_unavailable")
    if c.get("main_checkout", "strict") not in ("strict", "interactive"):
        raise ValueError("invalid_main_checkout")
    for key in ("auto_publish", "terminal_only", "notifications", "auto_labels"):
        if key in c and type(c[key]) is not bool:
            raise ValueError("invalid_" + key)
    if c.get("auto_publish") and (c.get("terminal_only") or
            not isinstance(c.get("message"), str) or not c["message"].strip() or "\0" in c["message"]):
        raise ValueError("invalid_auto_publication")
    if c.get("auto_labels") and not c.get("auto_publish"):
        raise ValueError("auto_labels_requires_publication_plan")
    labels = c.get("labels", [])
    if (not isinstance(labels, list) or any(
            not isinstance(x, str) or not x or x != x.strip() or not x.isprintable()
            or "," in x or x.startswith("-") for x in labels)
            or len(set(labels)) != len(labels)):
        raise ValueError("invalid_labels")
    for key in ("product", "tests", "specs", "contracts"):
        paths = c.get(key, [])
        if not isinstance(paths, list) or (key in ("product", "tests") and not paths):
            raise ValueError("invalid_scope:" + key)
        for name in paths:
            safe(name)
            if under(name, EXCLUDE) and not (key == "specs" and name in
                    (".agents/deliver/spec.md", ".agents/deliver/plan.md")):
                raise ValueError("reserved_scope")
    check_writer_scopes(c)
    if type(c.get("timeout", 900)) is not int or c.get("timeout", 900) < 1:
        raise ValueError("invalid_timeout")
    if "expected_failure" in c and not isinstance(c["expected_failure"], str):
        raise ValueError("invalid_expected_failure")
    local_checks.validate(c)


def evidence(s, files):
    def group(paths):
        return {p: fingerprint(safe(p)) for p in paths}
    return {"snapshot": digest(files), "spec_hash": digest(group(s["config"]["specs"])),
            "contract_hash": digest(group(s["config"].get("contracts", []))),
            "base": s["diff_base"]}


def guard(s, now, action):
    before = s["before"]
    if now["head"] != before["head"] or now["index"] != before["index"]:
        raise ValueError("HEAD_or_index_changed")
    c = s["config"]
    if action in ("implement", "red", "tests"):
        # Flows created before 2.5 may have passed intake with overlapping roots.
        check_writer_scopes(c)
    scope = {"implement": c["product"], "spike": c["product"] + c["tests"],
             "red": c["tests"], "tests": c["tests"], "spec": c["specs"],
             "contract": c.get("contracts", [])}.get(action, [])
    forbidden = []
    for path in changed(before["files"], now["files"]):
        if (not under(path, scope) or
                (action == "implement" and under(path, c["tests"])) or
                (action in ("implement", "tests", "red") and under(path, c["specs"] + c.get("contracts", []))) or
                any(t["files"].get(path, "").startswith("link:") for t in (before, now))):
            forbidden.append(path)
    if forbidden:
        raise ValueError("outside_scope:" + ",".join(forbidden))


def guard_invalidation(s, now):
    """Check the combined scope for invalidation outside a writer step."""
    allowed = s["config"]
    scope = sum((allowed.get(k, []) for k in ("product", "tests", "specs", "contracts")), [])
    guard(dict(s, config=dict(allowed, product=scope, tests=[])), now, "spike")
