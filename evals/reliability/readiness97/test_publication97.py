"""Offline publication decision and one-use action checks, never a GitHub writer."""
import shutil
import unittest

import block97
import gate97
import prepare97
import publication97
import staging97
import test_pair97


class Publication(unittest.TestCase):
    stage = test_pair97.BothDecisions.stage
    restart = test_pair97.BothDecisions.restart

    def setUp(self):
        test_pair97.BothDecisions.setUp(self)
        self.light = self.stage("light")
        self.full = self.stage("full")
        self.path = self.light.parent
        self.forge = block97.PairForge(self.path,self.book,"01")
        self.repo = self.forge.repo
        self.trial = block97.Trial(self.path,"01","light",self.book)

    def prepare(self):
        private,journal = self.path/"private",self.path/"journal"
        private.mkdir(mode=0o700)
        journal.mkdir(mode=0o700)
        prepare97.git(self.path,"init","--bare","--template=","-qb","main",self.repo)
        prepare97.git(self.repo,"fetch","-q","--no-tags",self.light,"refs/heads/main:refs/heads/main")
        binding = gate97.capture(self.light,"01","01-light",1)
        self.pin = staging97.register(self.light,private,journal,binding)
        self.args = (self.light,private,journal,"01","01-light",1)
        return staging97.resume(*self.args)

    def decide(self,candidate,ask=block97.fixture_publication):
        return publication97.decide(self.book,"01",self.repo,candidate,ask)

    def test_declined(self):
        with self.assertRaisesRegex(ValueError,"declined"):
            block97.publish_local(self.trial,lambda prompt:"reject\n")
        self.assertFalse((self.path/"calls").exists())
        self.restart()
        self.assertFalse(self.book.data["local_publications"]["01"]["approved"])
        with self.assertRaisesRegex(ValueError,"rejected"):
            publication97.verify(self.book,"01",self.repo)

    def test_missing_and_stale_response(self):
        with self.prepare() as candidate:
            with self.assertRaisesRegex(ValueError,"missing"):
                self.forge.push(candidate.root,self.trial.branch,self.pin.head)
            captured = []
            def refuse(prompt):
                self.assertIn(self.pin.head,prompt)
                self.assertIn("01-full",prompt)
                self.assertIn(str(self.repo),prompt)
                captured.append(prompt.splitlines()[-1]+"\n")
                return "approve\n"
            with self.assertRaisesRegex(ValueError,"invalid publication"):
                self.decide(candidate,refuse)
            with self.assertRaisesRegex(ValueError,"invalid publication"):
                self.decide(candidate,lambda prompt:captured[0])
        self.assertFalse((self.path/"calls").exists())

    def test_changed_during_prompt(self):
        with self.prepare() as candidate:
            def drift(prompt):
                (self.full/"test_01.py").write_text("replaced")
                return block97.fixture_publication(prompt)
            with self.assertRaisesRegex(ValueError,"changed Gate B"):
                self.decide(candidate,drift)
        self.assertNotIn("local_publications",self.book.data)

    def test_replaced_destination(self):
        with self.prepare() as candidate:
            self.decide(candidate)
            previous = self.repo.rename(self.path/"previous.git")
            shutil.copytree(previous,self.repo)
            with self.assertRaisesRegex(ValueError,"stale"):
                self.forge.push(candidate.root,self.trial.branch,self.pin.head)
        self.assertFalse((self.path/"calls").exists())

    def test_wrong_head_branch_or_order(self):
        with self.prepare() as candidate:
            self.decide(candidate)
            with self.assertRaisesRegex(ValueError,"already decided"):
                self.decide(candidate)
            for branch,head in (("other",self.pin.head),(self.trial.branch,"f"*40)):
                with self.assertRaisesRegex(ValueError,"wrong or duplicate"):
                    self.forge.push(candidate.root,branch,head)
            with self.assertRaisesRegex(ValueError,"wrong or duplicate"):
                self.forge.draft(self.trial.branch,self.pin.head,"marker")
        self.assertFalse((self.path/"calls").exists())

    def test_restart_and_single_use(self):
        with self.prepare() as candidate:
            self.decide(candidate)
        self.restart()
        self.forge.book = self.book
        with staging97.resume(*self.args) as candidate:
            self.forge.push(candidate.root,self.trial.branch,self.pin.head)
            with self.assertRaisesRegex(ValueError,"duplicate"):
                self.forge.push(candidate.root,self.trial.branch,self.pin.head)
        self.restart()
        self.forge.book = self.book
        self.forge.draft(self.trial.branch,self.pin.head,"fixture")
        with self.assertRaisesRegex(ValueError,"duplicate"):
            self.forge.draft(self.trial.branch,self.pin.head,"fixture")
        self.assertEqual((self.path/"calls").read_text(),"push\ndraft\n")

    def test_missing_decision_stops_before_staging(self):
        with self.assertRaisesRegex(ValueError,"separate publication"):
            block97.publish_local(self.trial)
        self.assertFalse(self.repo.exists())

    def test_recover_after_decision_before_push(self):
        with self.prepare() as candidate:
            self.decide(candidate)
        self.restart()
        self.trial.book = self.book
        result = block97.publish_local(self.trial,lambda _:self.fail("decision repeated"))
        self.assertEqual(result["calls"],["push","draft"])
