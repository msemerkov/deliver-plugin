"""Cross-check native x86_64 admission evidence against raw GitHub job logs."""
import hashlib
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_actions123 import clean, require

EXPECTED = {
    "valid": ("spec", "accepted", [[0]]),
    "malformed": ("combined", "hook refused", [[2, 0]]),
    "schema": ("combined", "hook refused", [[2, 0]]),
    "missing-file": ("spec", "hook refused", [[2, 0]]),
    "corrected": ("combined", "accepted", [[2, 0]]),
    "stale": ("combined", "stale report", [[0]]),
    "objections": ("combined", "objections", [[0]]),
    "two-roles": ("major", "accepted", [[0], [0]]),
    "second-invalid": ("major", "hook refused", [[0], [2, 0]]),
}


def verify(result, host, arch="x86_64"):
    require(result["host"] == host and host in ("Linux", "Darwin")
            and arch in ("x86_64", "arm64" if host == "Darwin" else "aarch64")
            and result["arch"] == arch, "wrong platform")
    require(result["version"] == "2.1.358 (Claude Code)", "wrong client")
    require(set(result["cases"]) == set(EXPECTED), "incomplete run")
    for case, (stage, decision, codes) in EXPECTED.items():
        row = result["cases"][case]
        require(row["launched"] is (decision == "accepted") and
                (row["stage"], row["decision"], row["hooks"]) == (stage, decision, codes),
                "inconsistent " + case)
    for name in ("engine", "updater", "cli"):
        require(re.fullmatch("[a-f0-9]{64}", result[name]), "invalid digest")


def extract(raw, host):
    lines = clean(raw)
    reports = [json.loads(line.split("CLAUDE123 ", 1)[1]) for line in lines if "CLAUDE123 {" in line]
    require(len(reports) == 1, "expected one report")
    result = reports[0]
    verify(result, host)
    require(host + " x86_64" in lines, "missing architecture")
    for key, path in (("engine", "engine-rs/target/release/deliver-engine"),
                      ("updater", "updater-rs/target/release/deliver-update")):
        require(result[key] + "  " + path in lines, "wrong " + key)
    require(f"{host.lower()}-x64 claude {result['cli']}" in lines, "wrong CLI hash")
    expected = "OK" if host == "Linux" else "OK (skipped=2)"
    start = next(i for i, line in enumerate(lines) if "CLAUDE123 {" in line)
    total = 9 if "test_first_reviewer_objects (__main__.Installed.test_first_reviewer_objects) ... ok" in lines else 8
    require(expected in lines[start:] and any(line.startswith(f"Ran {total} tests in ") for line in lines[start:])
            and not any(line.startswith(("FAILED (", "FAIL:", "ERROR:")) for line in lines),
            "incomplete tests")
    if host == "Linux":
        require(lines.count("test_isolation_unavailable (__main__.Installed.test_isolation_unavailable) ... ok") == 2
                and "test_isolation (__main__.Installed.test_isolation) ... ok" in lines,
                "missing isolation checks")
    return dict(result, log_sha256=hashlib.sha256(raw).hexdigest())


if __name__ == "__main__":
    print(json.dumps(extract(Path(sys.argv[1]).read_bytes(), sys.argv[2]), indent=2))
