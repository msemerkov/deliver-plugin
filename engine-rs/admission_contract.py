"""Non-engine admission against the Python #122 fixture and adversarial event streams."""

import hashlib
import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "evals/portability"))
import admission122 as reference
import test_admission122

RUST = HERE / "target/debug/deliver-engine"
CODE = "deliver-code-reviewer"
PAIR = CODE + ",deliver-correctness-reviewer"


def fixture(path, case):
    task = SimpleNamespace(**json.loads(path.read_bytes()))
    task.file = Path(task.file)
    task.repo = Path(task.repo)
    if case == "objections" and task.fields["reviewer"] != CODE:
        case = "valid"
    rows = test_admission122.Admission().review(task)
    start, opened, response, end, result = rows
    meta = json.loads(response["stderr"])
    if case == "abort" and task.fields["reviewer"] != CODE:
        os.kill(os.getpid(), signal.SIGKILL)
    if case == "crash":
        (path.parent / "ready").touch()
        for _ in range(500):
            if (path.parent / "finish").exists():
                break
            time.sleep(0.01)
        return
    if case == "skip":
        del rows[1:3]
    if case == "agent":
        end["task_id"] = "b"
    if case == "foreign":
        response["session_id"] = "other"
    if case == "refusal":
        response["stdout"] = '{"continue":false}'
    if case == "exit":
        response["exit_code"] = 127
    if case == "path":
        end["summary"] += ".other"
    if case == "silent":
        response["stderr"] = ""
    if case == "truncated":
        rows.pop()
    if case == "failed":
        rows.insert(0, dict(result, is_error=True))
    if case == "retry" or case in ("reused", "flag", "third", "order"):
        second = dict(response, hook_id="second", stderr=json.dumps(dict(meta, active=case != "flag")))
        response.update(exit_code=2, outcome="error")
        rows[3:3] = [dict(opened, hook_id="second"), second]
        if case == "reused":
            rows[3]["hook_id"] = second["hook_id"] = "h"
        if case == "third":
            rows[3:3] = [opened, response]
        if case == "order":
            rows[1], rows[2] = rows[2], rows[1]
    if case == "multi":
        rows.append(result)
    if case.startswith("meta-"):
        meta[case[5:]] = "other"
        response["stderr"] = json.dumps(meta)
    if case == "swap":
        task.file.write_bytes(task.file.read_bytes() + b" ")
    if case == "missing":
        task.file.unlink()
    if case == "link":
        task.file.symlink_to(task.file.rename(task.file.with_suffix(".other")))
    if case == "hardlink":
        os.link(task.file, task.file.with_suffix(".other"))
    if case == "fifo":
        task.file.unlink()
        os.mkfifo(task.file)
    if case == "snapshot":
        (path.parents[2] / "export" / "new").touch()
    if case == "candidate":
        (task.repo / "candidate/new").touch()
    if case in (
        "cycle",
        "snapshot_sha256",
        "job_id",
        "reviewer",
        "issues",
        "duplicate",
        "objections",
        "large",
    ):
        doc = json.loads(task.file.read_bytes())
        doc[case] = True if case == "cycle" else "wrong"
        if case == "objections":
            doc.update(
                verdict="OBJECTIONS",
                issues=[
                    dict(
                        id="1",
                        severity="MAJOR",
                        owner="tester",
                        location="",
                        rule="",
                        summary="defect",
                        fix="",
                        source="reviewer",
                    )
                ],
            )
        raw = json.dumps(doc).encode()
        if case == "duplicate":
            raw = b'{"verdict":"OBJECTIONS",' + raw[1:]
        if case == "large":
            raw += b" " * 1048576
        task.file.write_bytes(raw)
        response["stderr"] = json.dumps(dict(meta, digest=hashlib.sha256(raw).hexdigest()))
    for row in rows:
        print(json.dumps(row))


class Admission(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.job = self.root / "job"
        self.export = self.root / "export"
        self.export.mkdir()
        (self.export / "имя").write_bytes(bytes(range(256)))
        (self.export / "empty").touch()
        self.marker = self.root / "launched"
        self.launcher = self.root / "trusted"

    def command(self, case, roles=CODE, cycle=1):
        self.launcher.write_text(
            "#!/bin/sh\nexec "
            + shlex.join([sys.executable, "-IB", str(Path(__file__).resolve()), case])
            + ' "$1"\n'
        )
        self.launcher.chmod(0o700)
        return [
            RUST,
            "admit-review",
            self.job,
            self.export,
            str(cycle),
            roles,
            self.launcher,
            "--",
            "/bin/sh",
            "-ec",
            'cat >> "$1"',
            "_",
            self.marker,
        ]

    def attempt(self, case, reason=None, **kw):
        proc = subprocess.run(self.command(case, **kw), capture_output=True, timeout=12)
        self.assertEqual(proc.returncode, int(bool(reason)), proc)
        result = json.loads(proc.stderr or proc.stdout)
        self.assertEqual(result["accepted"], not reason)
        if reason:
            self.assertEqual(result["reason"], reason, case)
            self.assertFalse(self.marker.exists(), case)
        return result

    def denied(self, reason, cases):
        for case in cases.split():
            with self.subTest(case=case):
                self.job = self.root / ("job-" + case)
                self.attempt(case, reason)

    def test_spec_role(self):
        self.attempt("valid", roles="deliver-spec-reviewer")
        self.assertEqual(
            list(json.loads(self.marker.read_bytes())["reports"]), ["deliver-spec-reviewer"]
        )

    def test_major_collects_both_before_refusing(self):
        self.attempt("objections", "objections", roles=PAIR)
        for role in PAIR.split(","):
            report = json.loads((self.job / (role + ".json")).read_bytes())
            self.assertEqual(report["reviewer"], role)
        self.assertFalse((self.job / "bundle.json").exists())

    def test_complete_once(self):
        result = self.attempt("valid", roles=PAIR, cycle=3)
        data = json.loads(self.marker.read_bytes())
        expected = reference.snapshot(self.export)
        self.assertEqual(data["files"], expected)
        self.assertEqual(
            data["snapshot_sha256"],
            hashlib.sha256(json.dumps(expected, sort_keys=True).encode()).hexdigest(),
        )
        self.assertEqual(set(data["reports"]), set(PAIR.split(",")))
        for role, report in data["reports"].items():
            self.assertEqual(report["cycle"], 3)
            self.assertEqual(report["job_id"], result["job_id"])
            self.assertEqual(report["snapshot_sha256"], data["snapshot_sha256"])
            self.assertEqual(json.loads((self.job / (role + ".json")).read_bytes()), report)
        self.marker.unlink()
        self.attempt("valid", "spent or unavailable job")

    def test_parallel_claim(self):
        cmd = self.command("valid")
        with subprocess.Popen(cmd, stdout=-1, stderr=-1) as first:
            other = subprocess.run(cmd, capture_output=True, timeout=10)
            first.communicate(timeout=10)
        self.assertEqual(sorted([first.returncode, other.returncode]), [0, 1])
        self.assertEqual(set(json.loads(self.marker.read_bytes())["reports"]), {CODE})

    def test_crash_spends_job(self):
        with subprocess.Popen(self.command("crash"), stdout=-1, stderr=-1) as p:
            try:
                for _ in range(500):
                    if (self.job / CODE / "ready").exists():
                        break
                    time.sleep(0.01)
                else:
                    self.fail("launcher did not start")
            finally:
                p.kill()
                p.wait()
                (self.job / CODE / "finish").touch()
            self.assertEqual(p.returncode, -signal.SIGKILL)
        self.assertTrue((self.job / "spent").is_file())
        self.attempt("valid", "spent or unavailable job")

    def test_incomplete(self):
        self.attempt("abort", "launch failed", roles=PAIR)
        self.attempt("valid", "spent or unavailable job")

    def test_plan(self):
        for roles in ("", CODE + "," + CODE, "other"):
            self.attempt("valid", "bad plan", roles=roles)
        for cycle in (0, 4):
            self.attempt("valid", "bad plan", cycle=cycle)
        self.assertFalse(self.job.exists())

    def test_verdict(self):
        self.denied("objections", "objections")
        self.denied("schema", "issues")
        self.denied("invalid JSON", "duplicate")

    def test_binding(self):
        self.denied("stale report", "job_id cycle reviewer snapshot_sha256")
        self.denied("hook binding", "meta-session meta-role meta-agent silent flag")
        self.denied("assignment mismatch", "agent path")
        self.denied("unexpected report path", "meta-message")
        self.denied("foreign or incomplete session", "foreign")

    def test_stream(self):
        self.denied("hook refused", "refusal exit")
        self.denied("hook sequence", "skip third")
        self.denied("hook identity", "reused order")
        self.denied("incomplete CLI", "truncated failed")

    def test_evidence(self):
        self.denied("report replaced", "swap meta-digest")
        self.denied("unsafe report", "hardlink")
        self.denied("unavailable report", "link missing fifo")
        self.denied("oversize report", "large")

    def test_snapshot(self):
        self.denied("changed candidate", "candidate")
        self.denied("changed snapshot", "snapshot")
        (self.export / "link").symlink_to(self.export / "empty")
        self.denied("unsupported source entry", "source-link")

    def test_retry(self):
        self.attempt("retry")

    def test_multiple_results(self):
        self.attempt("multi")

    def test_consumer_failure(self):
        cmd = self.command("valid")
        cmd[cmd.index("--") + 1 :] = [
            "/usr/bin/false" if Path("/usr/bin/false").exists() else "/bin/false"
        ]
        result = subprocess.run(cmd, capture_output=True, timeout=10)
        self.assertEqual(json.loads(result.stderr)["reason"], "consumer failed")
        self.attempt("valid", "spent or unavailable job")

    def test_observer(self):
        report = self.root / reference.REPORT
        report.parent.mkdir(parents=True)
        event = dict(
            hook_event_name="SubagentStop",
            session_id="s",
            agent_id="a",
            agent_type="deliver:" + CODE,
            cwd=str(self.root),
            last_assistant_message="report_path: " + reference.REPORT,
            stop_hook_active=False,
        )

        def run(**changes):
            return subprocess.run(
                [RUST, "subagent-stop", "--admission"],
                cwd=self.root,
                capture_output=True,
                env={"PATH": "/nonexistent"},
                input=json.dumps(dict(event, **changes)).encode(),
                timeout=5,
            )

        self.assertEqual(run().returncode, 2)
        report.write_text("invalid")
        self.assertFalse(json.loads(run(stop_hook_active=True).stdout)["continue"])
        report.write_text('{"verdict":"NO_OBJECTIONS","issues":[]}')
        p = run(stop_hook_active=True)
        self.assertEqual((p.returncode, p.stdout), (0, b""))
        self.assertEqual(json.loads(p.stderr)["digest"], hashlib.sha256(report.read_bytes()).hexdigest())
        self.assertEqual(run(last_assistant_message="other").returncode, 2)
        self.assertFalse(json.loads(run(cwd="/").stdout)["continue"])


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[2].endswith("assignment.json"):
        fixture(Path(sys.argv[2]), sys.argv[1])
    else:
        unittest.main()
