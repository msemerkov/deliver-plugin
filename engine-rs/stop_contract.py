"""Rust reviewer schema, standalone validator and bounded Claude retry protocol."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from context_contract import ROOT, RUST
from deliver_engine import review_schema

CLEAN = dict(verdict="NO_OBJECTIONS", issues=[])
ROLE = "deliver-correctness-reviewer"
ISSUE = dict(
    id="A",
    summary="Проверка",
    rule="",
    location="",
    fix="",
    owner="tester",
    severity="MAJOR",
    source="reviewer",
)
BAD = dict(verdict="NO_OBJECTIONS", issues=[ISSUE])
VALIDATOR = ROOT / "bin/validate-review-json.sh"


def rust(*args, data=None):
    return subprocess.run(
        [RUST, *args],
        input=data,
        capture_output=True,
        timeout=5,
        env=dict(os.environ, PATH="/nonexistent"),
    )


class Reports(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.rel = "My Project/.agents/deliver/reports/check one.json"
        self.path = self.root / self.rel
        self.path.parent.mkdir(parents=True)
        self.write(CLEAN)

    def write(self, doc):
        self.path.write_text(json.dumps(doc, ensure_ascii=False))

    def pair(self, doc):
        self.write(doc)
        rc = 0 if review_schema.valid_report(doc) else 1
        legacy = subprocess.run(["bash", VALIDATOR, self.path], capture_output=True, timeout=5)
        new = rust("validate-review-json", self.path)
        self.assertEqual((legacy.returncode, new.returncode), (rc, rc), doc)
        self.assertEqual(new.stdout, b"")
        self.assertEqual(new.stderr, legacy.stderr)

    def test_metadata(self):
        for doc in (
            None,
            False,
            {},
            [],
            CLEAN,
            BAD,
            dict(CLEAN, verdict="OBJECTIONS"),
            dict(CLEAN, issues=[None]),
            dict(CLEAN, issues=None),
            dict(CLEAN, extra={"k": True}),
        ):
            self.pair(doc)
        for key in ("reviewer", "mode", "diff_base", "created_at", "positive_notes", "merged_from"):
            for value in (None, False, 42, "", ["a"], [None]):
                with self.subTest(key=key, value=value):
                    self.pair(dict(CLEAN, **{key: value}))

    def test_required_fields(self):
        for key in ISSUE:
            for value in (None, 42, ""):
                issue = dict(ISSUE, **{key: value})
                if value is None:
                    del issue[key]
                with self.subTest(key=key, value=value):
                    self.pair(dict(verdict="OBJECTIONS", issues=[issue]))

    def test_severity_and_confidence(self):
        for severity in ("BLOCKER", "MAJOR", "MINOR"):
            for confidence in ("CONFIRMED", "PLAUSIBLE", "unknown", None):
                for verdict in ("NO_OBJECTIONS", "OBJECTIONS"):
                    issue = dict(ISSUE, severity=severity, confidence=confidence)
                    self.pair(dict(verdict=verdict, reviewer=ROLE, issues=[issue]))
        self.pair(dict(verdict="OBJECTIONS", reviewer=ROLE, issues=[ISSUE]))
        self.pair(dict(verdict="OBJECTIONS", issues=[dict(ISSUE, source=ROLE)]))
        for sources in ([], ["ok"], [""], [None], False, None):
            self.pair(dict(verdict="OBJECTIONS", issues=[dict(ISSUE, sources=sources)]))

    def test_invalid_documents(self):
        for raw in (
            b"",
            b"{}",
            b"[",
            b"\xff",
            b'{"verdict":"NO_OBJECTIONS","issues":[]}{}',
            *[
                b'{"verdict":"NO_OBJECTIONS","issues":[],"value":' + value + b"}"
                for value in (b"NaN", b"Infinity", b"1e999", rb'"\ud800"')
            ],
        ):
            self.path.write_bytes(raw)
            with self.assertRaises(ValueError):
                review_schema.read_report(self.path)
            self.assertEqual(rust("validate-review-json", self.path).returncode, 1)

    def test_duplicate_keys(self):
        for raw in (
            '{"verdict":"OBJECTIONS","verdict":"NO_OBJECTIONS","issues":[]}',
            '{"verdict":"NO_OBJECTIONS","issues":[],"ext":{"a":1,"a":2}}',
        ):
            self.path.write_text(raw)
            self.assertEqual(rust("validate-review-json", self.path).returncode, 1)

    def test_unsafe_files(self):
        self.path.unlink()
        for path in (self.path, self.path.parent):
            self.assertEqual(rust("validate-review-json", path).returncode, 1)
        os.mkfifo(self.path)
        self.assertEqual(rust("validate-review-json", self.path).returncode, 1)
        self.path.unlink()
        target = self.root / "file"
        target.write_text(json.dumps(CLEAN))
        self.path.symlink_to(target)
        self.assertEqual(rust("validate-review-json", self.path).returncode, 1)
        self.path.unlink()
        self.write(CLEAN)
        link = self.root / "link"
        link.symlink_to(self.root / "My Project")
        self.assertEqual(
            rust("validate-review-json", link / ".agents/deliver/reports/check one.json").returncode, 1
        )

    def test_usage(self):
        for args in ([], [""], [self.path, self.path]):
            self.assertEqual(rust("validate-review-json", *args).returncode, 1)


class Stop(unittest.TestCase):
    setUp = Reports.setUp
    write = Reports.write

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        kit = Path(tmp.name)
        hooks = kit / "hooks"
        hooks.mkdir()
        (kit / "bin").mkdir()
        shutil.copyfile(VALIDATOR, kit / "bin" / VALIDATOR.name)
        # Reproduce #121's adapter with retry validation, without building its TAR.
        body = (ROOT / "hooks" / VALIDATOR.name).read_text()
        body = body[: body.index("stop_hook_active=")] + body[body.index("agent_type=") :]
        (hooks / VALIDATOR.name).write_text(body)
        cls.reference = hooks / "review_stop.py"
        shutil.copyfile(ROOT / "evals/portability/review_stop.py", cls.reference)

    def event(self, msg=None, **extra):
        event = dict(
            hook_event_name="SubagentStop",
            cwd=str(self.root),
            agent_type="deliver:deliver-code-reviewer",
            last_assistant_message=self.rel if msg is None else msg,
        )
        event.update(extra)
        return json.dumps(event).encode()

    def compare(self, expected, msg=None, **extra):
        data = self.event(msg, **extra)
        ref = subprocess.run(
            [sys.executable, "-IB", self.reference], input=data, capture_output=True, timeout=10
        )
        value = rust("subagent-stop", data=data)
        self.assertIn(ref.returncode, (0, 42), ref)
        self.assertEqual(value.returncode, 2 if ref.returncode == 42 else 0)
        self.assertEqual(json.loads(value.stdout or b"null"), json.loads(ref.stdout or b"null"))
        if expected == "reject":
            self.assertFalse(json.loads(value.stdout)["continue"])
        elif expected == "retry":
            self.assertEqual(value.returncode, 2)
            self.assertIn(b"Correct the report", value.stderr)
        else:
            self.assertEqual((value.returncode, value.stdout, value.stderr), (0, b"", b""))

    def test_paths(self):
        for msg in (
            self.rel,
            str(self.path),
            f"Report: file://{self.path}",
            f"report_path={self.rel}",
            f"Report: **{self.path}**",
            f"- report_path: `{self.path}` NO_OBJECTIONS",
            f"OK\n* REPORT: {self.rel}.",
            f'"{self.path}"',
        ):
            with self.subTest(msg=msg):
                self.compare("accept", msg)

    def test_roles(self):
        for role in (ROLE, "deliver-code-reviewer", "deliver-spec-reviewer"):
            self.compare("retry", "missing", agent_type="plugin:" + role)
        self.compare("accept", "missing", agent_type="deliver-implementer")

    def test_retry_reopens_same_file(self):
        self.write(BAD)
        self.compare("retry")
        self.compare("reject", stop_hook_active=True)
        self.write(CLEAN)
        self.compare("accept", stop_hook_active=True)
        self.path.unlink()
        self.compare("reject", stop_hook_active=True)

    def test_invalid_flag(self):
        for flag in (1, "false", None):
            self.compare("reject", stop_hook_active=flag)

    def test_bad_path(self):
        for msg in ("", "NO_OBJECTIONS", f"`{self.path} missing.json`", self.rel.replace("My", "Other")):
            self.compare("retry", msg)
            self.compare("reject", msg, stop_hook_active=True)

    def test_objections_are_valid(self):
        self.write(dict(verdict="OBJECTIONS", issues=[ISSUE]))
        self.compare("accept")

    def test_malformed(self):
        self.path.write_bytes(b"{")
        self.compare("retry")
        self.compare("reject", stop_hook_active=True)

    def test_ambiguous_or_unsafe(self):
        for path in (
            self.rel + "\n" + self.rel,
            self.rel + ".bak",
            self.rel.replace("check", "../reports/check"),
        ):
            self.assertEqual(rust("subagent-stop", data=self.event(path)).returncode, 2)
        for event in (
            b"{",
            b"{}",
            b'{"agent_type":"a","agent_type":"a"}',
            self.event(hook_event_name="Stop"),
        ):
            p = rust("subagent-stop", data=event)
            self.assertEqual(p.returncode, 0)
            self.assertFalse(json.loads(p.stdout)["continue"])


if __name__ == "__main__":
    unittest.main()
