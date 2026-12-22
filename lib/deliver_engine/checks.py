"""Collect evidence for the current snapshot instead of trusting a model verdict."""
import json
import subprocess
from . import core
from .workspace import DATA, ROOT, safe, digest


def _write_log(log, output):
    log.unlink(missing_ok=True)
    with log.open("xb") as f:
        f.write(output)


def commands(s, red=False):
    cfg = s["config"]
    results = {}
    for key in (("test",) if red else ("build", "test", "coverage")):
        if key not in cfg:
            continue
        log = DATA / ("check-%d-%s.log" % (s["revision"], key))
        try:
            p = subprocess.run(cfg[key], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               timeout=cfg.get("timeout", 900))
        except subprocess.TimeoutExpired as err:
            _write_log(log, err.output or b"")
            raise ValueError("command_timeout:" + str(log)) from None
        _write_log(log, p.stdout)
        results[key] = {"exit": p.returncode, "log": str(log)}
        if red:
            marker = cfg.get("expected_failure")
            if not (p.returncode > 0 and marker and marker.encode() in p.stdout):
                raise ValueError("expected_failure_missing:" + str(log))
            return {"expected_failure": True, "checks": results}
        if p.returncode:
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
