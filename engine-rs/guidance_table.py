"""Generate fixed, non-user-controlled diagnostic copy from the Python oracle."""
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "lib"))
from deliver_engine import guidance as g
from deliver_engine.gate_evidence import SECRET


def render():
    attempts = {}
    for key in sorted(set(g.CHECKS) | g.DRIFT | g.PROOF):
        item = g._attempt(key, "STEP", 0, 0, None)
        del item["attempt"], item["revision"]
        attempts[key] = item
    red = [g._attempt("expected_failure_missing", "red", 0, 0, n)["hint"] for n in range(3)]
    gate = dict(step="gate_b", mode="enforce")
    pauses = {}
    for issue in ("resume_required", "missing_cost", None):
        entry = g.pause(dict(reached=[], limits=["tokens"], unavailable=["tokens"] if issue else [],
                             usage_issue=issue))
        del entry["reached"], entry["unavailable"]
        pauses[issue or "reached"] = entry
    return dict(rejected={key: g.rejected(ValueError(key)) for key in sorted(g.DRIFT | g.PROOF)},
                attempts=attempts, red=red, drift=sorted(g.DRIFT), secret=SECRET.pattern,
                missing_ci=g.missing_ci(), pauses=pauses,
                workspace=g._drift("workspace_unavailable"),
                pending=g.current(dict(gate, publication=True), ["missing_review"]),
                incomplete=g.current(gate, ["missing_review"]))


if __name__ == "__main__":
    data = json.dumps(render(), indent=2, sort_keys=True) + "\n"
    path = HERE / "src/guidance.json"
    if sys.argv[1:] == ["--check"]:
        if path.read_text() != data:
            raise SystemExit("guidance drift")
    else:
        path.write_text(data)
