"""Offline gate and report binding regressions."""
import json
from pathlib import Path
import tempfile
import unittest

import batch97
import gate97
import repository97
import review97 as review
import suite97


def issue(severity="MAJOR", owner="implementer"):
    return dict(id="R1", severity=severity, owner=owner, location="test_01.py:1",
                rule="fixture", summary="Synthetic finding", fix="Adjust fixture",
                source=review.ROLE, confidence="CONFIRMED")


def reply(request, files, verdict="NO_OBJECTIONS", issues=None):
    return json.dumps(dict(request, verdict=verdict, issues=[] if issues is None else issues)).encode()


class Reports(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name).resolve()
        data = self.work/".agents/deliver"
        data.mkdir(parents=True)
        self.doc = data/"plan.md"
        self.doc.write_text("brief")
        self.paths = suite97.MODULES + ["checks.py", "test_01.py"]
        files = {}
        for name in self.paths:
            path = self.work/name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b"fixture")
            path.chmod(0o644)
            files[name] = "420:" + batch97.digest(path.read_bytes())
        fields = dict(flow_id="test", revision=7, snapshot=gate97.digest(files),
                      spec_hash="plan", diff_base=repository97.BASE)
        self.state = dict(fields, worktree=str(self.work), step="review", route="light",
                          branch="pilot97/01-light", before=dict(files=files),
                          config=dict(product=["deliver_engine/token_audit.py"], tests=["test_01.py"]))
        self.save()
        name = f".agents/deliver/reports/test-7-{review.ROLE}.json"
        self.view = dict(report_fields=fields, reports={review.ROLE:name})
        self.dest = self.work/name

    def save(self):
        (self.work/".agents/deliver/state.json").write_text(json.dumps(
            dict(self.state, checksum=gate97.digest(self.state))))

    def collect(self, respond=reply):
        return review.collect(self.work,"01","light",self.view,respond)

    def test_scoped_report(self):
        def respond(request, files):
            self.assertEqual(set(request), {"binding","reviewer"})
            self.assertEqual(set(files), {*self.paths, "plan.md"})
            return reply(request,files,issues=[issue("MINOR")])
        doc = self.collect(respond)
        self.assertEqual(doc,dict(self.view["report_fields"],reviewer=review.ROLE,
                                  verdict="NO_OBJECTIONS",issues=[issue("MINOR")]))
        self.assertEqual(json.loads(self.dest.read_bytes()),doc)
        with self.assertRaises(FileExistsError):
            self.collect()
        self.assertEqual(json.loads(self.dest.read_bytes()),doc)

    def test_objections_preserved(self):
        doc = self.collect(lambda r,f: reply(r,f,"OBJECTIONS",[issue()]))
        self.assertEqual(doc["issues"],[issue()])
        self.assertEqual(doc["verdict"],"OBJECTIONS")

    def test_incomplete_or_foreign(self):
        for callback in (lambda r,f:None,lambda r,f:b"",lambda r,f:b"{}",
                         lambda r,f:b"x"*(batch97.LIMIT+1),
                         lambda r,f:reply(r,f,"REFUSED"),
                         lambda r,f:reply(dict(r,reviewer="other"),f),
                         lambda r,f:reply(dict(r,binding="old"),f),
                         lambda r,f:reply(dict(r,path="../other"),f),
                         lambda r,f:reply(r,f)[:-1]+b',"issues":[]}'):
            with self.subTest(callback=callback),self.assertRaises(ValueError):
                self.collect(callback)
            self.assertFalse(self.dest.exists())

    def test_invalid_findings(self):
        for verdict, issues in (("NO_OBJECTIONS",[issue()]),("OBJECTIONS",[]),
                                ("OBJECTIONS",[issue("MINOR")]),("OBJECTIONS",[issue(),issue()]),
                                ("OBJECTIONS",[dict(issue(),confidence="PLAUSIBLE")]),
                                ("OBJECTIONS",[dict(issue(),source="other")]),
                                ("OBJECTIONS",[dict(issue(),fix="")]),("OBJECTIONS",[{}])):
            with self.subTest(issues=issues), self.assertRaises(ValueError):
                self.collect(lambda r,f:reply(r,f,verdict,issues))
            self.assertFalse(self.dest.exists())

    def test_stale_assignment(self):
        def stale(request, files):
            self.state["revision"] += 1
            self.save()
            return reply(request,files)
        with self.assertRaises(ValueError):
            self.collect(stale)
        self.assertFalse(self.dest.exists())

    def test_changed_input(self):
        for path in (self.doc, self.work/"checks.py",self.work/"test_01.py",
                     self.work/"deliver_engine/token_audit.py"):
            original = path.read_bytes()
            def changed(request, files):
                path.write_bytes(b"modified")
                return reply(request,files)
            with self.subTest(path=path),self.assertRaises(ValueError):
                self.collect(changed)
            self.assertFalse(self.dest.exists())
            path.write_bytes(original)

    def test_redirected_report(self):
        self.dest.parent.symlink_to(self.work)
        with self.assertRaises(ValueError):
            self.collect()
        self.assertFalse(self.dest.exists())

    def test_wrong_role_path(self):
        self.view["reports"][review.ROLE] = "../other"
        with self.assertRaises(ValueError):
            self.collect(lambda r,f:self.fail("must reject before callback"))

    def project(self, doc):
        import blind_review97
        return blind_review97.capture(self.work, "01", "light", self.view, doc)

    def test_blind_projection_drops_metadata(self):
        findings = [dict(issue("MINOR"), id="pilot97/01-light"), dict(issue("MINOR"), id="secret")]
        doc = self.collect(lambda r, f: reply(r, f, issues=findings))
        record = self.project(doc)
        self.assertEqual(record.claims, ("C1", "C1"))
        self.assertEqual(set(dict(record.files)), {"deliver_engine/token_audit.py", "test_01.py"})
        self.assertNotIn("secret", repr(record))
        self.assertEqual(json.loads(self.dest.read_bytes()), doc)

    def test_no_free_text_passthrough(self):
        doc = self.collect(lambda r, f: reply(r, f, issues=[issue("MINOR")]))
        for field in ("summary", "fix", "location", "rule"):
            bad = dict(doc, issues=[dict(doc["issues"][0], **{field: "secret: pilot97/01-light"})])
            self.dest.write_text(json.dumps(bad))
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "unmapped"):
                self.project(bad)

    def test_modified_review_or_snapshot(self):
        doc = self.collect()
        self.dest.write_text(json.dumps(dict(doc, issues=[issue("MINOR")])))
        with self.assertRaisesRegex(ValueError, "changed"):
            self.project(doc)
        self.dest.write_text(json.dumps(doc))
        (self.work/"test_01.py").write_text("stale")
        with self.assertRaises(ValueError):
            self.project(doc)

    def test_invalid_revision_type_and_duplicate_fields(self):
        doc = self.collect()
        for data in (json.dumps(dict(doc, revision=7.0)), json.dumps(doc)[:-1] + ', "issues": []}'):
            self.dest.write_text(data)
            with self.assertRaises(ValueError):
                self.project(doc)

    def test_blocked_reports_do_not_count_as_gate_b(self):
        import blind_review97
        from dataclasses import replace
        import score97
        doc = self.collect(lambda r, f: reply(r, f, "OBJECTIONS", [issue()]))
        record = self.project(doc)
        self.assertEqual(record.claims, ("C1",))
        records = [replace(record, key=k, commitment=str(i)) for i, k in enumerate(score97.ORDER)]
        with self.assertRaisesRegex(ValueError, "blocked"):
            blind_review97.start(records)

    def test_repeated_record_rejected(self):
        import blind_review97
        from dataclasses import replace
        import score97
        record = self.project(self.collect())
        records = [replace(record, key=k) for k in score97.ORDER]
        with self.assertRaisesRegex(ValueError, "incomplete"):
            blind_review97.start(records)
