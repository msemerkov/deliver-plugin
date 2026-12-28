import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

import candidate97 as candidate
import prepare97 as pilot
from test_prepare97 import solution


class Candidate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "base"
        pilot.install(self.root)
        self.product, text = solution(self.root, "01")
        self.product.write_text(text)
        self.approved = tuple((name, (self.root/name).read_bytes()) for name in
                              ("deliver_engine/token_audit.py", "test_01.py"))
        self.commit()

    def commit(self):
        pilot.git(self.root, "add", "-A")
        pilot.git(self.root, "commit", "-qm", "candidate", "--allow-empty")
        self.sha = pilot.git(self.root, "rev-parse", "HEAD").decode().strip()

    def check(self, **kw):
        args = dict(pair="01", branch="pilot97/01-light", head=self.sha, approved=self.approved)
        return candidate.verify(self.root, **(args | kw))

    def test_exact_commit(self):
        self.assertEqual(self.check(), self.sha)

    def test_wrong_scope(self):
        for args in (dict(pair="02"), dict(branch="pilot97/01-full"), dict(head="HEAD"),
                     dict(approved=self.approved[:1]), dict(approved=self.approved*2),
                     dict(approved=(self.approved[0],("test_01.py",b"other")))):
            with self.subTest(args=list(args)), self.assertRaises(ValueError):
                self.check(**args)

    def test_extra_parent_and_stale_head(self):
        old = self.sha
        self.commit()
        for sha in (old,self.sha):
            with self.assertRaises(ValueError):
                self.check(head=sha)

    def test_workflow_substitution(self):
        workflow = self.root/".github/workflows/pilot97.yml"
        workflow.write_text("changed")
        pilot.git(self.root,"add","-A")
        pilot.git(self.root,"commit","--amend","--no-edit","-q")
        self.sha = pilot.git(self.root,"rev-parse","HEAD").decode().strip()
        with self.assertRaises(ValueError):
            self.check()

    def test_executable(self):
        os.chmod(self.product,0o755)
        pilot.git(self.root,"add","--chmod=+x","--",self.approved[0][0])
        pilot.git(self.root,"commit","--amend","--no-edit","-q")
        self.sha = pilot.git(self.root,"rev-parse","HEAD").decode().strip()
        with self.assertRaises(ValueError):
            self.check()

    def test_local_replacement_cannot_mask_commit(self):
        original = self.sha
        self.product.write_text("changed")
        pilot.git(self.root,"add","-A")
        pilot.git(self.root,"commit","--amend","--no-edit","-q")
        self.sha = pilot.git(self.root,"rev-parse","HEAD").decode().strip()
        pilot.git(self.root,"replace",self.sha,original)
        with self.assertRaises(ValueError):
            self.check()

    def test_head_changed_during_remote_check(self):
        fetch = Mock(side_effect=lambda: self.commit())
        with self.assertRaises(ValueError):
            candidate.preflight(self.root,"01","pilot97/01-light",self.sha,self.approved,fetch)
        fetch.assert_called_once()
