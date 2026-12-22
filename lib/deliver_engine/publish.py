"""Publication protocol. Caller holds the flow lock and grants authority.

Each mutating call has a persisted intent. An unresolved intent may only be
completed by observing the expected postcondition, never by blindly retrying.
"""
import hashlib
import json
import re
import subprocess

from . import ci, github, gitlab

ADAPTERS = {"github": github, "gitlab": gitlab}


def supports(state, capability):
    adapter = ADAPTERS.get(state.get("forge"))
    return adapter is not None and capability in adapter.CAPABILITIES


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _run(*args):
    try:
        return subprocess.run(args, text=True, capture_output=True, check=True,
                              timeout=90, stdin=subprocess.DEVNULL).stdout.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"{args[0]} {args[1]} failed; verify remote state") from exc


def _api(*args):
    return json.loads(ci.read(_run, args))


def _git(*args):
    return _run("git", *args)


def _remote(branch):
    ref = "refs/heads/" + branch
    line = _git("ls-remote", "--refs", "origin", ref)
    if not line:
        return None
    cols = line.split()
    _require(len(cols) == 2 and cols[1] == ref, "ambiguous remote branch")
    return cols[0]


def _forge(state):
    forge = state["forge"]
    _require(forge in ADAPTERS, "unsupported forge")
    return forge


def _lookup(state, sha):
    candidates = ADAPTERS[_forge(state)].lookup(state, _api)
    if not candidates:
        return None
    _require(len(candidates) == 1, "ambiguous pull requests")
    number, head = candidates[0]
    _require(head == sha and str(number).isdigit(), "request head mismatch")
    return str(number)


_PATHS = (".", ":(exclude,glob)[.]agents/deliver/**", ":(exclude,glob)[.]agents/worktrees/**",
          ":(exclude,glob)[.]claude/worktrees/**")


def _check_local(state):
    _require(state["step"] == "publish", "publication not authorized at current step")
    approval = state["approvals"].get("gate_b", {})
    _require(state["gates"].get("gate_b") == "approved"
             and all(approval.get(key) == state[key]
                     for key in ("snapshot", "spec_hash", "diff_base", "flow_id")),
             "missing or obsolete Gate B")
    _require(_git("branch", "--show-current") == state["branch"] != state["base"],
             "wrong branch")
    _forge(state)


def origin_hash():
    origin = _git("remote", "get-url", "--push", "--all", "origin")
    _require(origin and "\n" not in origin and origin == _git("remote", "get-url", "origin"),
             "publication requires a single matching fetch and push URL")
    return hashlib.sha256(origin.encode()).hexdigest()


def plan(state):
    return dict(forge=_forge(state), origin_hash=origin_hash(), branch=state["branch"],
                base=state["base"], message=state["config"]["message"],
                labels=state["config"].get("labels", []))


def _check_labels(state, number, sha):
    wanted = state["config"].get("labels", [])
    if not wanted:
        return
    actual = ADAPTERS[_forge(state)].labels(number, sha, _api)
    _require(isinstance(actual, list) and set(wanted).issubset(actual), "missing request labels")


def verify(state, sha, mr_id):
    """Read-only check of an operator's publication in the current worktree."""
    _check_local(state)
    _require(_git("rev-parse", "HEAD") == sha == _remote(state["branch"]),
             "local and remote commits differ")
    _require(not _git("status", "--porcelain", "--untracked-files=all", "--", *_PATHS),
             "unpublished changes remain")
    number = _lookup(state, sha)
    _require(number and number == str(mr_id), "unexpected request")
    _check_labels(state, number, sha)
    return {"pushed_sha": sha, "mr_id": number}


def reconcile(state, save, snapshot):
    """Publish once. save() durably persists state['publication'] under the flow lock."""
    _check_local(state)
    branch, base = state["branch"], state["base"]
    message = state["config"].get("message")
    _require(isinstance(message, str) and message.strip(), "empty publication message")
    labels = state["config"].get("labels", [])
    binding = [state["flow_id"], state["snapshot"], branch, base, state["forge"], origin_hash()]
    pub = state.setdefault("publication", {})
    _require(pub.get("binding", binding) == binding, "publication binding changed")
    pub["binding"] = binding

    def check():
        _check_local(state)
        _require(snapshot() == state["snapshot"], "approved snapshot changed")

    check()
    head = _git("rev-parse", "HEAD")
    if "parent" not in pub:
        _require(head == state.get("before", {}).get("head", head), "unexpected local commit")
        _require(not _git("diff", "--cached", "--name-only", "--", ".agents/deliver",
                          ".agents/worktrees", ".claude/worktrees"), "private files staged")
        _git("add", "-A", "--", *_PATHS)
        tree = _git("write-tree")
        _require(tree != _git("rev-parse", "HEAD^{tree}"), "no changes to commit")
        check()
        pub.update(parent=head, tree=tree, intent="commit")
        save()
        check()
        _require(_git("write-tree") == tree, "index changed")
        _git("commit", "-m", message)
        head = _git("rev-parse", "HEAD")

    _require(head == pub.get("commit", head)
             and _git("show", "-s", "--format=%P", head) == pub["parent"]
             and _git("rev-parse", "HEAD^{tree}") == pub["tree"],
             "commit not confirmed; inspect local history")
    if "commit" not in pub:
        pub.update(commit=head, intent=None)
        save()
    check()
    if _remote(branch) != head:
        _require(not pub.get("intent") and not pub.get("pushed"),
                 "push not confirmed; inspect origin before retry")
        pub["intent"] = "push"
        save()
        check()
        _git("push", "origin", head + ":refs/heads/" + branch)
        _require(_remote(branch) == head, "push not visible")
    if "pushed" not in pub:
        pub.update(pushed=head, intent=None)
        save()

    check()
    number = _lookup(state, head)
    if not number:
        _require(not pub.get("intent") and not pub.get("mr_id"),
                 "request creation not confirmed; inspect forge")
        pub["intent"] = "request"
        save()
        check()
        title = message.strip().splitlines()[0]
        label_args = ["--label", ",".join(labels)] if labels else []
        ADAPTERS[_forge(state)].create(state, title, message, label_args, _run)
        number = _lookup(state, head)
    _require(number and number == pub.get("mr_id", number), "request not confirmed")
    pub.update(mr_id=number, intent=None)
    save()
    check()
    return verify(state, head, number)


def observe(state):
    """One bounded observation, with no transition on uncertain or stale evidence."""
    sha, number = state["pushed_sha"], str(state["mr_id"])
    _require(number.isdigit() and re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", sha),
             "invalid publication reference")
    return ADAPTERS[_forge(state)].observe(state, _api)


def poll(state):
    return observe(state)["status"]
