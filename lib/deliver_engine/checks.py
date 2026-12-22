"""Collect evidence for the current snapshot instead of trusting a model verdict."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from . import check_logs, core, regression
from .workspace import DATA, ROOT, safe, digest, git, under, tree


@contextmanager
def _base(s, tests, head):
    """Check out the pre-implementation commit and overlay only current test files."""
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


def _run(cfg, folder, key, cwd, tests, binding, red=False):
    argv = cfg["test" if key == "recheck" else key]
    env = os.environ.copy()
    report = folder / (key + ".report")
    metadata = {}
    if binding:
        metadata.update(binding)
        argv = regression.command(cfg, tests)
        env["DELIVER_TEST_REPORT"] = str(report.absolute())
    try:
        p = subprocess.run(argv, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           timeout=cfg.get("timeout", 900))
    except (subprocess.TimeoutExpired, OSError) as err:
        reason = "command_timeout" if isinstance(err, subprocess.TimeoutExpired) else "command_start_failed"
        result = check_logs.record(folder, key, getattr(err, "output", None) or b"", None, reason, **metadata)
        raise ValueError(reason + ":" + result["log"]) from None

    reason = "command_failed" if p.returncode else "passed"
    if binding:
        data = b""
        if report.is_file() and not report.is_symlink():
            data = report.read_bytes()
            metadata.update(report=str(report), report_sha256=hashlib.sha256(data).hexdigest())
        if red:
            reason = "expected_failure_missing"
            if p.returncode == 1 and binding["test_sha256"] and regression.verified(cfg, cwd, data, True):
                reason = "expected_failure"
        elif not p.returncode and not (binding["test_sha256"] and regression.verified(cfg, cwd, data, False)):
            reason = "target_not_passed"
    result = check_logs.record(folder, key, p.stdout, p.returncode, reason, **metadata)
    if reason in ("expected_failure_missing", "target_not_passed"):
        raise ValueError(reason + ":" + result["log"])
    return result


def commands(s, red=False, files=None, folder=None):
    cfg = s["config"]
    folder = folder or check_logs.attempt(s)
    tests = regression.files(cfg, files if files is not None else s["before"]["files"])
    binding = regression.binding(cfg, tests) if red or s["spec_order"] == "tests-first" else None
    results = {}
    if binding:
        # Invalidation clears red_evidence, but the first accepted RED still
        # identifies the original implementation, even after a CI follow-up.
        first = next((row for row in s["journal"] if row["type"] == "red"), None)
        if red and first is None:
            results["test"] = _run(cfg, folder, "test", Path.cwd(), tests,
                                   dict(binding, base_head=s["before"]["head"]), red=True)
        elif red or any(s.get("red_evidence", {}).get(k) != v for k, v in binding.items()):
            original = (first or {}).get("evidence", {}).get("checks", {}).get("test", {})
            head = original.get("base_head", s["diff_base"])
            key = "test" if red else "recheck"
            with _base(s, tests, head) as (root, snapshot):
                results[key] = _run(cfg, folder, key, root, tests,
                                    dict(binding, base_head=head, snapshot=digest(snapshot)), red=True)
                if tree(root) != snapshot:
                    raise ValueError("changed_during_action")
        if red:
            return {"expected_failure": True, "checks": results}

    for key in ("build", "test", "coverage"):
        if key not in cfg:
            continue
        results[key] = _run(cfg, folder, key, Path.cwd(), tests, binding if key == "test" else None)
        if binding and key in ("build", "test") and regression.files(cfg, tree()) != tests:
            raise ValueError("changed_during_action")
        if results[key]["exit"]:
            owner = "tester" if key == "coverage" else "implementer"
            return {"passed": False, "owner": owner, "checks": results}
    return {"passed": True, "checks": results}


def reports(s):
    return {role: str(DATA / "reports" / f"{s['flow_id']}-{s['revision']}-{role}.json")
            for role in core.reviewers(s)}


def review(s):
    paths = reports(s)
    cfg = s["config"]
    docs = []
    validator = ROOT / "bin/validate-review-json.sh"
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
        if not path.is_file() or subprocess.run([validator, path]).returncode:
            raise ValueError("missing_or_invalid_report:" + name)
        doc = json.loads(path.read_text())
        if (doc.get("reviewer") != role or doc.get("diff_base") != s["diff_base"] or
                doc.get("snapshot") != s["snapshot"] or doc.get("revision") != s["revision"]
                or doc.get("flow_id") != s["flow_id"] or doc.get("spec_hash") != s["spec_hash"]):
            raise ValueError("stale_report:" + name)
        docs.append(doc)
    if s["step"] == "review" and len(paths) > 1:
        out = safe(str(DATA / "reports" / f"merged-{s['revision']}.json"))
        out.unlink(missing_ok=True)
        subprocess.run([ROOT / "bin/merge-review-reports.sh", out, *paths.values()], check=True)
        docs = [json.loads(out.read_text())]
    owners = sorted({i["owner"] for doc in docs for i in doc["issues"]
                     if i["severity"] in ("BLOCKER", "MAJOR")})
    return dict(reviewers=list(paths), owners=owners, reports_hash=digest(docs),
                verdict="OBJECTIONS" if owners else "NO_OBJECTIONS")
