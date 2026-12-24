"""Collect evidence for the current snapshot instead of trusting a model verdict."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import subprocess

from . import check_logs, core, local_checks
from .workspace import DATA, ROOT, safe, digest, evidence, git, inspect, under, tree


@contextmanager
def _base(s, tests, head):
    """Check out the pre-implementation commit and overlay only current test files."""
    from . import regression
    import shutil
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        git("clone", "--quiet", "--no-hardlinks", "--no-checkout", ".", str(root))
        git("checkout", "--quiet", "--detach", head, cwd=root)
        for path in git("ls-files", "-z", cwd=root).split("\0"):
            if path and under(path, s["config"]["tests"]) and path not in tests:
                (root / path).unlink()
        for name, value in tests.items():
            target = root / name
            if value.startswith("link:") or target.resolve() != target:
                raise ValueError("unsafe_regression_path")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(safe(name), target)
        snapshot = tree(root)
        if regression.files(s["config"], snapshot) != tests:
            raise ValueError("regression_copy_mismatch")
        yield root, snapshot


def _run(cfg, folder, key, cwd, tests, binding, red=False, *, argv=None, required=True, mapping=None, previous=None):
    from . import regression
    if argv is None:
        argv = cfg["test"]
    env = os.environ.copy()
    report = folder / (key + ".report")
    metadata = dict(required=required)
    if binding:
        metadata.update(binding)
        argv = regression.command(cfg, tests)
    targeted = binding and cfg.get("regression", {}).get("targeted")
    if targeted:
        env.update(DELIVER_TEST_PHASE="red" if red else "green",
                   DELIVER_TEST_ID=binding["test_id"], DELIVER_TEST_PATH=binding["test_path"])
    if binding or mapping:
        env["DELIVER_TEST_REPORT"] = str(report.absolute())
    try:
        p = subprocess.run(argv, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           timeout=cfg.get("timeout", 900))
    except (subprocess.TimeoutExpired, OSError) as err:
        reason = "command_timeout" if isinstance(err, subprocess.TimeoutExpired) else "command_start_failed"
        result = check_logs.record(folder, key, getattr(err, "output", None) or b"", None, reason, **metadata)
        if not required:
            return result
        raise ValueError(reason + ":" + result["log"]) from None

    reason = "command_failed" if p.returncode else "passed"
    if p.returncode == 77:
        reason = "skipped"
    if binding or mapping:
        data = b""
        if report.is_file() and not report.is_symlink():
            data = report.read_bytes()
            metadata.update(report=str(report), report_sha256=hashlib.sha256(data).hexdigest())
    if binding:
        complete = True
        if targeted:
            inventory = regression.inventory(data, binding, red, previous)
            complete = bool(inventory)
            metadata.update(discovered=inventory, phase=env["DELIVER_TEST_PHASE"])
        if red:
            reason = "expected_failure_missing"
            if p.returncode == 1 and complete and binding["test_sha256"] and regression.verified(cfg, cwd, data, True):
                reason = "expected_failure"
        elif not p.returncode and not (complete and binding["test_sha256"] and regression.verified(cfg, cwd, data, False)):
            reason = "target_not_passed"
    result = check_logs.record(folder, key, p.stdout, p.returncode, reason, **metadata)
    if reason in ("expected_failure_missing", "target_not_passed"):
        raise ValueError(reason + ":" + result["log"])
    if mapping and reason == "passed":
        from . import matrix
        result["matrix"] = matrix.evaluate(mapping, data, result, tests)
    return result


def commands(s, red=False, files=None, folder=None):
    from . import regression
    plan = local_checks.confirmed(s)
    cfg = local_checks.test_profile(s["config"])
    folder = folder or check_logs.attempt(s)
    tests = regression.files(cfg, files if files is not None else s["before"]["files"])
    binding = regression.binding(cfg, tests) if red or s["spec_order"] == "tests-first" else None
    mapping = None
    if not red:
        from . import matrix
        mapping = matrix.load(s)
    results = {}
    previous = s.get("red_evidence")
    if binding:
        # Invalidation clears red_evidence, but the first accepted RED still
        # identifies the original implementation, even after a CI follow-up.
        first = next((row for row in s["journal"] if row["type"] == "red"), None)
        if cfg.get("regression", {}).get("targeted"):
            # Every accepted discovery remains binding across invalidations.
            required = set((previous or {}).get("discovered", []))
            for row in s["journal"]:
                if row["type"] in ("red", "green"):
                    checks = row.get("evidence", {}).get("checks", {})
                    for key in ("test", "recheck"):
                        required.update(checks.get(key, {}).get("discovered", []))
            if required:
                previous = {"discovered": sorted(required)}
        if red and first is None:
            results["test"] = _run(cfg, folder, "test", Path.cwd(), tests,
                                   dict(binding, base_head=s["before"]["head"]), red=True)
        elif (red or not check_logs.valid_artifacts(s.get("red_evidence", {}))
              or any(s.get("red_evidence", {}).get(k) != v for k, v in binding.items())):
            original = (first or {}).get("evidence", {}).get("checks", {}).get("test", {})
            head = original.get("base_head", s["diff_base"])
            key = "test" if red else "recheck"
            with _base(s, tests, head) as (root, snapshot):
                results[key] = _run(cfg, folder, key, root, tests,
                                    dict(binding, base_head=head, snapshot=digest(snapshot)), red=True,
                                    previous=previous or original)
                previous = results[key]
                if tree(root) != snapshot:
                    raise ValueError("changed_during_action")
        if red:
            return {"expected_failure": True, "checks": results}

    trace = None
    for item in plan:
        # The CLI checks the final command on return. Check every intervening
        # boundary too, before another command can undo a tracked edit.
        if results:
            current = inspect(s)
            if (current != s["before"] or any(
                    s[k] != v for k, v in evidence(s, current["files"]).items() if k != "base")):
                raise ValueError("changed_during_action")
        key = item["id"]
        results[key] = _run(cfg, folder, key, Path.cwd(), tests, binding if key == "test" else None,
                            argv=item["argv"], required=item["required"],
                            mapping=mapping if key == "test" else None, previous=previous)
        if key == "test":
            trace = results[key].pop("matrix", None)
        if item["required"] and results[key]["exit"]:
            owner = "tester" if key == "coverage" else "implementer"
            return {"passed": False, "owner": owner, "checks": results}
    event = {"passed": True, "checks": results}
    if trace:
        event["matrix"] = trace
    return event


def reports(s):
    return {role: str(DATA / "reports" / f"{s['flow_id']}-{s['revision']}-{role}.json")
            for role in core.reviewers(s)}


def review(s):
    from . import gate_evidence
    from .review_schema import read_report
    paths = reports(s)
    cfg = s["config"]
    docs = []
    for role, name in paths.items():
        path = safe(name)
        if role == "deliver-spec-linter":
            for i, spec in enumerate(cfg["specs"]):
                out = path if i == 0 else path.with_suffix(f".{i}.json")
                out.unlink(missing_ok=True)
                p = subprocess.run([ROOT / "bin/lint-spec.sh", safe(spec), "--root", ".",
                                    "--mode", cfg.get("spec_mode", "lightweight"), "--out", out])
                if p.returncode not in (0, 1) or not out.is_file():
                    raise ValueError("lint_failed")
                docs.append(json.loads(out.read_text()))
            continue
        doc = read_report(path)
        if (doc.get("reviewer") != role or doc.get("diff_base") != s["diff_base"] or
                doc.get("snapshot") != s["snapshot"] or doc.get("revision") != s["revision"]
                or doc.get("flow_id") != s["flow_id"] or doc.get("spec_hash") != s["spec_hash"]):
            raise ValueError("stale_report:" + name)
        docs.append(doc)
    deviations = []
    for doc in docs:
        notes = doc.get("deviations", [])
        if not isinstance(notes, list) or not all(isinstance(note, str) for note in notes):
            raise ValueError("invalid_review_deviations")
        deviations.extend(notes)
    if s["step"] == "review" and len(paths) > 1:
        out = safe(str(DATA / "reports" / f"merged-{s['revision']}.json"))
        from datetime import datetime, timezone
        from .atomic import replace
        from .review_merge import merge
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        report = merge(list(zip(paths.values(), docs)), stamp)
        replace(out, json.dumps(report, indent=2) + "\n", sync_directory=True)
        docs = [report]
    owners = sorted({i["owner"] for doc in docs for i in doc["issues"]
                     if i["severity"] in ("BLOCKER", "MAJOR")})
    return dict(reviewers=list(paths), owners=owners, reports_hash=digest(docs),
                issues=gate_evidence.findings(docs), deviations=gate_evidence.clean(deviations),
                verdict="OBJECTIONS" if owners else "NO_OBJECTIONS")
