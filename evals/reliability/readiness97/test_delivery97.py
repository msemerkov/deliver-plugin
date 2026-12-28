"""Offline publication rehearsal. Synthetic operator and local bare Git only."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import unittest

import delivery97 as delivery
import staging97
from prepare97 import git
from test_gate97 import Fixture


class Forge:
    """No executable network transport. Each invocation is counted before acting."""
    def __init__(self, path):
        self.path = path
        self.repo = path/"remote.git"

    def record(self, action):
        with (self.path/"calls").open("a") as out:
            print(action,file=out,flush=True)
            os.fsync(out.fileno())

    def observe(self, branch):
        refs = dict(line.split(" ",1) for line in git(
            self.repo,"for-each-ref","--format=%(refname:short) %(objectname)","refs/heads"
        ).decode().splitlines())
        return dict(base=refs.get("main"), head=refs.get(branch),
                    requests=[json.loads(p.read_bytes()) for p in self.path.glob("pr-*.json")])

    def push(self, root, branch, head):
        self.record("push")
        ref = "refs/heads/"+branch
        git(root,"push","-q","--no-verify",f"--force-with-lease={ref}:",str(self.repo),head+":"+ref)

    def draft(self, branch, head, marker):
        self.record("draft")
        doc = dict(number=42,base="main",branch=branch,head=head,draft=True,
                   state="open",marker=marker)
        staging97.install(self.path,"pr-42.json",json.dumps(doc).encode())


def replay(root,pair,checkpoint=lambda point:None):
    with staging97.resume(root/"base",root/"private",root/"journal",pair,"flow",1) as candidate:
        return delivery.rehearse(candidate,Forge(root),checkpoint)


class Published(Fixture):
    def setup_pair(self,pair="01"):
        self.checkout(pair,commit=False)
        self.pair = pair
        self.tmp = self.root.parent
        self.forge = Forge(self.tmp)
        self.journal = self.tmp/"journal"
        private = self.tmp/"private"
        for folder in (private,self.journal):
            folder.mkdir(mode=0o700)
        self.pin = staging97.register(self.root,private,self.journal,self.binding)
        git(self.tmp,"init","--bare","--template=","-qb","main",self.forge.repo)
        git(self.root,"push","-q",self.forge.repo,"HEAD:refs/heads/main")

    def calls(self):
        path = self.tmp/"calls"
        return path.read_text().splitlines() if path.exists() else []


class Delivery(Published, unittest.TestCase):
    def crash(self,point):
        code = """
from test_delivery97 import *
def crash(point):
    if point == sys.argv[3]:
        os.kill(os.getpid(),signal.SIGKILL)
replay(Path(sys.argv[1]),sys.argv[2],crash)
"""
        result = subprocess.run([sys.executable,"-B","-c",code,self.tmp,self.pair,point],
                                cwd=staging97.HERE,capture_output=True,timeout=60)
        self.assertEqual(result.returncode,-signal.SIGKILL,result.stderr[-500:])

    def test_process_death_and_repeat(self):
        for pair in ("01","02"):
            with self.subTest(pair=pair):
                self.setup_pair(pair)
                self.crash("pushed")
                self.assertEqual(self.calls(),["push"])
                self.crash("opened")
                self.assertEqual(self.calls(),["push","draft"])
                self.crash("recorded")
                for _ in range(2):
                    result = replay(self.tmp,pair)
                    self.assertEqual(result["head"],self.pin.head)
                    self.assertEqual(result["number"],42)
                self.assertEqual(self.calls(),["push","draft"])

    def test_uncertain_push(self):
        self.setup_pair()
        self.crash("push_intent")
        with self.assertRaises(ValueError):
            replay(self.tmp,self.pair)
        self.assertEqual(self.calls(),[])

    def test_uncertain_draft(self):
        self.setup_pair()
        self.crash("draft_intent")
        with self.assertRaises(ValueError):
            replay(self.tmp,self.pair)
        self.assertEqual(self.calls(),["push"])

    def test_changed_approval(self):
        self.setup_pair()
        self.crash("pushed")
        self.state["revision"] += 1
        self.save()
        with self.assertRaises(ValueError):
            replay(self.tmp,self.pair)
        self.assertEqual(self.calls(),["push"])

    def test_conflicting_head(self):
        self.setup_pair()
        self.crash("pushed")
        git(self.forge.repo,"update-ref","refs/heads/pilot97/01-light","main")
        with self.assertRaises(ValueError):
            replay(self.tmp,self.pair)
        self.assertEqual(self.calls(),["push"])

    def test_wrong_request_after_restart(self):
        self.setup_pair()
        self.crash("opened")
        path = self.tmp/"pr-42.json"
        value = json.loads(path.read_bytes())
        path.write_text(json.dumps(dict(value,marker="foreign")))
        with self.assertRaises(ValueError):
            replay(self.tmp,self.pair)
        self.assertEqual(self.calls(),["push","draft"])

    def test_approval_changed_before_draft(self):
        self.setup_pair()
        def checkpoint(point):
            if point == "draft_intent":
                self.product.write_text("changed")
        with self.assertRaises(ValueError):
            replay(self.tmp,self.pair,checkpoint)
        self.assertEqual(self.calls(),["push"])

    def test_completed_receipt_is_not_authority(self):
        self.setup_pair()
        result = replay(self.tmp,self.pair)
        self.assertEqual(result["number"],42)
        path = self.tmp/"pr-42.json"
        value = json.loads(path.read_bytes())
        with staging97.resume(self.root,self.tmp/"private",self.journal,self.pair,"flow",1) as candidate:
            for changes in (dict(number=43),dict(draft=False),dict(state="closed"),
                            dict(branch="pilot97/02-light"),dict(base="other"),dict(head="x")):
                with self.subTest(changes=changes):
                    path.write_text(json.dumps(dict(value,**changes)))
                    with self.assertRaises(ValueError):
                        delivery.rehearse(candidate,self.forge)
            path.write_text(json.dumps(value))
            (self.tmp/"pr-43.json").write_text(json.dumps(dict(value,number=43)))
            with self.assertRaises(ValueError):
                delivery.rehearse(candidate,self.forge)
        self.assertEqual(self.calls(),["push","draft"])

    def test_two_writers(self):
        self.setup_pair()
        with delivery.exclusive(self.journal):
            with self.assertRaises(BlockingIOError):
                replay(self.tmp,self.pair)
        self.assertEqual(self.calls(),[])

    def test_unrelated_branch_without_intent(self):
        self.setup_pair()
        git(self.forge.repo,"update-ref","refs/heads/pilot97/01-light","main")
        with self.assertRaises(ValueError):
            replay(self.tmp,self.pair)
        self.assertEqual(self.calls(),[])

    def test_result_changed_before_return(self):
        self.setup_pair()
        def tamper(point):
            if point == "recorded":
                (self.journal/"01-fixture-result").write_text("{}")
        with self.assertRaises(ValueError):
            replay(self.tmp,self.pair,tamper)
        with self.assertRaises(ValueError):
            replay(self.tmp,self.pair)
        self.assertEqual(self.calls(),["push","draft"])
