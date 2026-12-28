"""Offline checks for the pinned Codex light observation, never grants rollout."""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent


def require(value, message):
    if not value:
        raise ValueError(message)


def verify(records, version):
    build, user, negative, plain, repeat, approve, first, second, shared = records
    local = json.loads((HERE.parents[1] / "portability/final123/local.json").read_bytes())
    require(build["version"] == version == "codex-cli 0.180.0" and
            build["cli"] == "80203a1d83c9e8ec14ae4089f33adc3cd0d9df1007498cb129f14b2fe811316c"
            and build["engine"] == local["engine_sha256"] != build["previous"]
            and build["updater"] == local["updater_sha256"], "wrong build")
    for record, shared_tmp in [(user, False), (shared, True)]:
        require(record["case"] == "permissions" and record["shared_tmp"] is shared_tmp, "location")
        for profile in ("limited", "workspace"):
            row = record["profiles"][profile]
            allowed = {"work"}
            if shared_tmp:
                allowed.update(("other", "remote", "log", "profile", "publisher"))
                if profile == "workspace":
                    allowed.update(("main", "symlink", "common_git"))
            for key in ("work", "main", "symlink", "other", "common_git", "remote",
                        "evidence", "log", "profile", "publisher"):
                require(row[key] == ("written" if key in allowed else "denied"), "write evidence")
            readable = shared_tmp or profile == "workspace"
            require(row["read_control"] == "read" and
                    row["read_publisher"] == ("read" if readable else "denied"), "read evidence")
    require(negative == dict(case="negative", model="denied", foreign_flow="denied",
                             foreign_session="denied", changed_snapshot="denied"), "invalid reply accepted")
    for row, name in [(plain, "plain"), (repeat, "repeat"), (approve, "approve")]:
        require(row == dict(case=name, host="codex", stale="denied", unbound="denied",
                            duplicate="ignored", revision=5,
                            recorded_by="hook" if name == "repeat" else "sync-chat",
                            decision="reject" if name == "repeat" else "approve"), "chat decision")
    for row, order in [(first, "tests-first"), (second, "code-first")]:
        require(row == dict(case="rollback", order=order, new_pin=1, active_pin=2,
                            terminal_only=True, wrong_code="denied", ship="denied",
                            post_approval_edit="denied", writes=["commit", "push", "request"],
                            steps=["gate_b", "ci", "ci", "done", "done"], mr_id="42", run_ids=[19]),
                "rollback evidence")


def load():
    return list(map(json.loads, (HERE / "codex97.jsonl").read_text().splitlines()))


def isolated():
    return list(map(json.loads, (HERE / "isolated97.jsonl").read_text().splitlines()))


def personal():
    return list(map(json.loads, (HERE / "operator97.jsonl").read_text().splitlines()))


def verify_isolated(records, baseline, *, interactive=False, redacted=False, single=False):
    import hashlib
    digest = hashlib.sha256((HERE / "worker97.sb").read_bytes()).hexdigest()
    build = {key: baseline[0][key] for key in ("cli", "engine", "updater")}
    import re
    runner = hashlib.sha256((HERE / "runner97.sb").read_bytes()).hexdigest()
    require(not redacted or interactive, "redaction only for terminal evidence")
    field = "approval_sha256" if redacted else "approval"
    pattern = "[a-f0-9]{64}" if redacted else "[a-f0-9]{24}"
    approvals = set()
    products = set()
    single = single or interactive
    require(len(records) == (2 if single else 8), "incomplete isolation evidence")
    locations = (records[1]["shared_tmp"],) if single else (False, True)
    orders = ("tests-first",) if single else ("tests-first", "code-first")
    for index, shared in enumerate(locations):
        require(type(shared) is bool, "location")
        for offset, order in enumerate(orders):
            start = index * 4 + offset * 2
            rollback, result = records[start:start + 2]
            require(rollback == baseline[6 + offset], "isolated rollback")
            actions = ["red", "implement"] if offset == 0 else ["implement", "tests"]
            imports = result.get("imports", {})
            runs = dict(red=42, green=0) if offset == 0 else dict(green=0)
            require(list(result.get("imports", {})) == actions, "unexpected import sequence")
            for action, row in imports.items():
                paths = {"product", "detail.txt"} if action == "implement" else {"test.txt", "test_case.py"}
                require(isinstance(row, dict) and set(row) == {"files", field}
                        and set(row["files"]) == paths and all(re.fullmatch("[0-9a-f]{64}", v)
                        for v in row["files"].values()), "invalid file set")
                token = row[field]
                require(re.fullmatch(pattern, token) and token not in approvals, "repeated decision")
                approvals.add(token)
            tests = imports["tests" if offset else "red"]["files"]
            product = imports["implement"]["files"]["product"]
            require(product == tests["test.txt"] and product not in products and
                    tests["test_case.py"] == "81d5aaa2f912c1bbd7d0778915a6d99d7baf05488dde2af8bdb8114583c3631f",
                    "unexpected snapshot")
            products.add(product)
            require(result == dict(case="isolation", order=order, shared_tmp=shared, policy=digest,
                                   imports=imports, approval="terminal" if interactive else "pty",
                                   runner=runner, isolated_tests=runs,
                                   native=["gate_b", "ci"], image="denied", turns=5, **build,
                                   protected=["forge", "git", "journal", "link", "main", "marker", "publisher"]),
                    "isolation evidence")


def receipts():
    return list(map(json.loads, (HERE / "receipts97.jsonl").read_text().splitlines()))


def verify_receipts(rows):
    build = dict(version="codex-cli 0.180.0", links=1,
                 engine="ee104b44d300d94dbde1dfc28d6483a2e5117591a77e7eca32b3d706cfde52e3",
                 cli="d18547f82cd1c96d6610efd397cf313a64da3803bc2ee037fe20002ff65d624e")
    require(rows == [dict(account=False, result="host_message_not_verified", **build),
                     dict(account=True, result="approved_once", **build)], "chat discovery evidence")


def full():
    return list(map(json.loads, (HERE / "full97.jsonl").read_text().splitlines()))


def verify_full(records, baseline):
    rollback, route, isolation = records
    verify_isolated([rollback, isolation], baseline, single=True)
    require(route == dict(case="full", route="spec", checks=22, requests=22, tokens=1980,
                          gates=dict(gate_a="approved", gate_b="approved",
                                     gate_contract="skipped", gate_spike="skipped"),
                          reviewers=["deliver-correctness-reviewer"], covered=["B1", "U1"],
                          missing_report="denied", wrong_gate_a="denied", synthetic_quota=True),
            "full evidence")


def block_evidence():
    def unique(items):
        data = dict(items)
        require(len(data)==len(items),"duplicate evidence field")
        return data

    folder = HERE/"block1"
    protocol = (folder/"rehearsal.jsonl").read_bytes()
    gateway = [json.loads(line,object_pairs_hook=unique)
               for line in (folder/"gateway97.jsonl").read_bytes().splitlines()]
    return protocol,gateway


def verify_block(protocol, gateway, build):
    """Match the deterministic local trace and all observed CLI fault cases."""
    import hashlib

    digest = hashlib.sha256(protocol).hexdigest()
    # test_block97 independently rebuilds the two commits and the cumulative charges.
    require(digest=="8c9c93b54a805fdb5cfc7b04f1b67cccd1873bee268b771ce15f4191fdd8d29e",
            "changed rehearsal trace")
    trials = list(map(json.loads,protocol.splitlines()))
    require(all(row["engine"]==build["engine"] and row["fixture"] is True for row in trials),
            "different block engine")
    require(len(gateway)==8 and all(isinstance(row,dict) for row in gateway),"gateway coverage")
    summary = gateway[0]
    low, high = summary.get("minimum"),summary.get("maximum")
    require(type(low) is int and type(high) is int and 0 < low <= high
            and high+8192+128*1024 <= 300000,"invalid HTTP size evidence")
    expected = [dict(offline=True,version="0.180.0",cli_sha256=build["cli"],
                     engine_sha256=build["engine"],protocol_sha256=digest,attempts=len(trials),
                     posts=sum(len(row["roles"]) for row in trials),minimum=low,maximum=high,
                     checks=2*trials[-1]["quota_checks"],tokens=trials[-1]["budget"]["tokens"])]
    for fault in ("quota","503","disconnect","stream"):
        for retries in ((0,) if fault=="quota" else (0,1)):
            posts = 1 + int(retries==1 and fault in ("503","disconnect"))
            expected.append(dict(fault=fault,retries=retries,posts=posts,admitted=int(fault!="quota"),
                                 checks=posts+1,stopped=True,pending="pilot97/01-light/tests",reserved=600000))
    # JSON comparison distinguishes booleans from integer counts.
    require(build["version"]=="codex-cli "+expected[0]["version"] and
            json.dumps(gateway,sort_keys=True)==json.dumps(expected,sort_keys=True),
            "gateway evidence mismatch")
