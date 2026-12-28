"""Read-only Gate B binding for a private controller worktree, never a worker checkout."""
from dataclasses import dataclass
import hashlib
import json

import batch97
import candidate97
import prepare97
import repository97


def digest(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def read(root):
    path = root / ".agents/deliver/state.json"
    if path.resolve(strict=True) != path or path.stat().st_nlink != 1:
        raise ValueError("untrusted state location")
    state = json.loads(path.read_bytes())
    if state.pop("checksum",None) != digest(state) or state["worktree"] != str(root):
        raise ValueError("wrong state or worktree")
    return state


def approval(state, flow, revision, branch, base, *, route="light"):
    journal = state["journal"]
    if not (flow and state["flow_id"] == flow and state["branch"] == branch
            and state["version"] == 2 and state["host"] == "codex" and state["mode"] == "enforce"
            and route in ("light","spec") and state["route"] == route and state["spec_order"] == "tests-first"
            and state["config"]["terminal_only"] is True and state["diff_base"] == base
            and state["step"] == "publish" and state["gates"]["gate_b"] == "approved"
            and state["revision"] == revision == len(journal)-1 and revision > 0
            and journal[-2]["next_step"] == "gate_b" and journal[-2]["revision"] == revision-1):
        raise ValueError("stale or foreign Gate B")
    last = journal[-1]
    expected = dict(type="approve",step="gate_b",next_step="publish",source="operator",
                    outcome="accepted",revision=revision)
    if any(last.get(k) != v for k,v in expected.items()):
        raise ValueError("terminal Gate B required")
    evidence = last["evidence"]
    files = state["before"]["files"]
    if not (evidence["trusted"] is True and evidence["flow_id"] == flow
            and evidence["gate"] == "gate_b" and evidence["base"] == base
            and state["before"]["head"] == base and state["before"]["branch"] == branch
            and digest(files) == state["snapshot"] == evidence["snapshot"]
            and all(state[k] == evidence[k] for k in ("spec_hash","contract_hash"))):
        raise ValueError("wrong approval evidence")
    return files


@dataclass(frozen=True)
class Binding:
    pair: str
    flow: str
    revision: int
    state_hash: str
    edits: tuple


def capture(root, pair, flow, revision):
    """Call immediately after the trusted operator event. Retain the result privately."""
    state = read(root)
    branch = f"pilot97/{pair}-light"
    files = approval(state, flow, revision, branch, repository97.BASE)
    paths = (f"deliver_engine/{prepare97.PAIRS[pair][0]}.py", f"test_{pair}.py")
    edits = batch97.snapshot(root, paths)
    for name, body in edits:
        if not body or files[name] != "420:" + batch97.digest(body) or (root/name).stat().st_mode & 0o777 != 0o644:
            raise ValueError("edit no longer approved")
    return Binding(pair,flow,revision,digest(state),edits)


def verify_local(root, binding, head, checkout):
    """Compare the operator worktree and the proposed Git tree to the same decision."""
    branch = f"pilot97/{binding.pair}-light"
    if capture(root,binding.pair,binding.flow,binding.revision) != binding:
        raise ValueError("operator state changed")
    candidate97.verify(checkout,binding.pair,branch,head,binding.edits)
    def git(*args):
        return prepare97.git(checkout, "--no-replace-objects", *args)
    if git("symbolic-ref","--short","HEAD").decode().strip() != branch:
        raise ValueError("wrong branch")
    tree = {}
    for record in git("ls-tree","-r","-z",head).split(b"\0"):
        if not record:
            continue
        meta, name = record.split(b"\t",1)
        if not meta.startswith(b"100644 blob "):
            raise ValueError("unexpected file mode")
        data = git("cat-file","blob",meta.split()[2].decode())
        path = name.decode()
        for location in {root, checkout}:
            if (batch97.read(location, path) != data
                    or (location/path).stat().st_mode & 0o777 != 0o644):
                raise ValueError("working tree changed")
        tree[path] = "420:" + batch97.digest(data)
    state = read(root)
    if digest(state) != binding.state_hash or tree != state["before"]["files"]:
        raise ValueError("commit differs from Gate B")


def preflight(root, binding, head, remote=repository97.check):
    """Check immediately before each external action. Returns only a pinned SHA."""
    verify_local(root, binding, head, root)
    remote()
    verify_local(root, binding, head, root)
    return head
