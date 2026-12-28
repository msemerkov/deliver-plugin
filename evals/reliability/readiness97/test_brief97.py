"""Frozen task, base and phase boundaries for both pilot routes."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import brief97 as brief
import gate97
import prepare97 as pilot


def echo(request, files):
    return json.dumps(dict(request,content=files["task.md"].decode())).encode()


class Brief(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.work = self.root/"work"
        pilot.install(self.work)
        pilot.git(self.work,"switch","-qc","pilot97/01-light")
        self.data = self.work/".agents/deliver"
        self.data.mkdir(parents=True)

    def collect(self, callback=echo):
        brief.collect(self.work,"01","light","intake",callback)

    def test_scoped_intake(self):
        def respond(request, files):
            self.assertEqual(set(files), {*brief.PATHS,"task.md"})
            self.assertEqual(request["order"],"tests-first")
            self.assertEqual(request["target"],"test_01.Regression.test_total_type")
            return echo(request,files)
        self.collect(respond)
        self.assertEqual((self.data/"plan.md").read_bytes(),(pilot.SOURCE/"01.md").read_bytes())
        with self.assertRaises(ValueError):
            self.collect()

    def test_replay_and_coercion(self):
        saved = []
        def record(request, files):
            saved.append(echo(request,files))
            return None
        with self.assertRaises(ValueError):
            self.collect(record)
        for callback in (lambda r,f:saved[0], lambda r,f:echo(dict(r,arm="full"),f),
                         lambda r,f:echo(dict(r,order="code-first"),f),
                         lambda r,f:echo(dict(r,approve=True),f),
                         lambda r,f:echo(r,{"task.md":b"different task"})):
            with self.subTest(callback=callback),self.assertRaises(ValueError):
                self.collect(callback)
        self.assertFalse((self.data/"plan.md").exists())

    def test_drift_hidden_from_git(self):
        pilot.git(self.work,"update-index","--assume-unchanged","checks.py")
        def changed(request,files):
            (self.work/"checks.py").write_text("changed")
            return echo(request,files)
        with self.assertRaisesRegex(ValueError,"modified base"):
            self.collect(changed)
        self.assertFalse((self.data/"plan.md").exists())

    def test_untracked_or_staged(self):
        (self.work/"test_01.py").write_text("early")
        for staged in (False,True):
            if staged:
                pilot.git(self.work,"add","test_01.py")
            with self.subTest(staged=staged),self.assertRaisesRegex(ValueError,"starting tree"):
                self.collect(lambda r,f:self.fail("unexpected callback"))

    def test_changed_task_and_manifest(self):
        source = self.root/"cards"
        source.mkdir()
        (source/"manifest.json").write_bytes((pilot.SOURCE/"manifest.json").read_bytes())
        (source/"01.md").write_bytes((pilot.SOURCE/"02.md").read_bytes())
        with patch.object(pilot,"SOURCE",source):
            with self.assertRaisesRegex(ValueError,"changed task"):
                self.collect()
            (source/"manifest.json").write_text("{}")
            with self.assertRaisesRegex(ValueError,"manifest"):
                self.collect()

    def test_wrong_assignment(self):
        for pair,arm,role in (("01","full","intake"),("02","light","intake"),("01","light","spec")):
            with self.subTest(pair=pair,arm=arm),self.assertRaises(ValueError):
                brief.collect(self.work,pair,arm,role,echo)

    def test_spec_revision_and_exclusive_write(self):
        pilot.git(self.work,"switch","-qc","pilot97/01-full")
        brief.collect(self.work,"01","full","intake",echo)
        self.assertFalse((self.data/"plan.md").exists())
        def save(revision):
            state = dict(worktree=str(self.work),step="spec",revision=revision,branch="pilot97/01-full",
                         diff_base=brief.BASE,route="spec",config=dict(product=["deliver_engine/token_audit.py"],
                         tests=["test_01.py"],specs=[".agents/deliver/spec.md"]))
            (self.data/"state.json").write_text(json.dumps(dict(state,checksum=gate97.digest(state))))
        save(0)
        def changed(request, files):
            save(1)
            return echo(request,files)
        with self.assertRaisesRegex(ValueError,"stale"):
            brief.collect(self.work,"01","full","spec",changed)
        self.assertFalse((self.data/"spec.md").exists())
        brief.collect(self.work,"01","full","spec",echo)
        self.assertTrue((self.data/"spec.md").is_file())
        with self.assertRaisesRegex(ValueError,"already exists"):
            brief.collect(self.work,"01","full","spec",echo)
