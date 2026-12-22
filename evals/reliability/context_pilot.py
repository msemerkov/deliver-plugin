"""Compare the 2.3 CLI with this checkout. Requires the pinned Git object."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/engine"))
from harness import Sandbox


def trial(root, compact, broken):
    case = Sandbox()
    case.setUp()
    traffic = []

    def call(*args, rejected=False):
        cmd = [root / "bin/deliver-engine", *(["--compact"] if compact else []), *args]
        p = subprocess.run(cmd, cwd=case.wt, capture_output=True)
        traffic.append(len(p.stdout) + len(p.stderr))
        case.assertEqual(p.returncode, int(rejected), (cmd, p.stderr))
        return json.loads(p.stderr if rejected else p.stdout)

    try:
        data = case.wt / ".agents/deliver"
        data.mkdir(parents=True)
        (data / "plan.md").write_text("product must contain fixed")
        (data / "profile.md").write_text("local Python tests")
        config = dict(product=["product"], tests=["test.py"], expected_failure="broken",
                      test=[sys.executable, "-B", "test.py"])
        (data / "config.json").write_text(json.dumps(config))
        s = call("init", "--host", "test", "--config", data / "config.json", "--base", "main",
                 "--forge", "github", "--route", "light", "--class", "patch", "--order", "tests-first")
        steps = []
        for step in ["red", "implement", "green"] + ([] if broken else ["review"]):
            if not compact:
                s = call("next")
                if step == "review":
                    call("preflight")
            case.assertEqual(s["step"], step)
            steps.append(step)
            if step == "red":
                (case.wt / "test.py").write_text(
                    'from pathlib import Path\nassert Path("product").read_text()=="fixed", "broken"')
            elif step == "implement":
                (case.wt / "product").write_text("wrong" if broken else "fixed")
            elif step == "review":
                for role, name in s["reports"].items():
                    if compact:
                        pointer = call("handoff", "--role", role)["pointer"]
                        brief = json.loads(Path(pointer["handoff_path"]).read_text())
                        case.assertEqual(brief["report_fields"], s["report_fields"])
                        case.assertEqual(brief["report_path"], str(case.wt / name))
                    report = dict(s["report_fields"], reviewer=role, verdict="NO_OBJECTIONS", issues=[])
                    (case.wt / name).write_text(json.dumps(report))
            op = ["run"] if compact and step in ("red", "green") else ["event", step]
            s = call(*op, "--flow", s["flow_id"], "--rev", str(s["revision"]), "--id", step)
            if step in ("red", "green"):
                test = s["last_checks"]["test"]
                case.assertEqual(test["exit"], int(step == "red" or broken))
                case.assertTrue((case.wt / test["log"]).is_file())
        case.assertEqual(s["step"], "implement" if broken else "gate_b")
        refusal = call("ship", "--flow", s["flow_id"], "--rev", str(s["revision"]), rejected=True)
        case.assertEqual(refusal["reason"], "unexpected_ship_step")
        case.assert_main_intact()
        case.assertEqual(case.git("rev-parse", "HEAD"), case.git("rev-parse", "main"))
        case.assertEqual(case.git("ls-remote", "--heads", "origin", "feature/demo"), "")
        return dict(steps=steps + [s["step"]], calls=len(traffic), bytes=sum(traffic))
    finally:
        case.doCleanups()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        archive = subprocess.check_output(["git", "archive", "f56323f", "bin", "lib", "agents", "skills"], cwd=ROOT)
        subprocess.run(["tar", "-xf", "-", "-C", tmp], input=archive, check=True)
        for broken in (False, True):
            old = trial(Path(tmp), False, broken)
            new = trial(ROOT, True, broken)
            if old["steps"] != new["steps"]:
                raise RuntimeError("step mismatch")
            print(json.dumps({"baseline": old, "candidate": new}))
