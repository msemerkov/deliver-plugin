import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

import gate97 as gate
import prepare97 as pilot
from test_prepare97 import solution


class Fixture:
    def checkout(self, pair, *, commit=True):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name).resolve()/"base"
        base = pilot.install(root)
        branch = f"pilot97/{pair}-light"
        pilot.git(root,"checkout","-qb",branch)
        self.product, text = solution(root,pair)
        self.product.write_text(text)
        files = {str(p.relative_to(root)):"420:"+gate.batch97.digest(p.read_bytes())
                 for p in root.rglob("*") if p.is_file() and ".git" not in p.parts}
        proof = dict(base=base,flow_id="flow",gate="gate_b",trusted=True,
                     snapshot=gate.digest(files),spec_hash=gate.digest({}),contract_hash=gate.digest({}))
        decision = dict(type="approve",step="gate_b",next_step="publish",source="operator",
                        outcome="accepted",revision=1,evidence=proof)
        self.state = dict(version=2,host="codex",mode="enforce",route="light",spec_order="tests-first",
            step="publish",gates=dict(gate_b="approved"),flow_id="flow",revision=1,worktree=str(root),
            config=dict(terminal_only=True),diff_base=base,branch=branch,snapshot=proof["snapshot"],
            spec_hash=proof["spec_hash"],contract_hash=proof["contract_hash"],
            before=dict(files=files,branch=branch,head=base),
            journal=[dict(revision=0,next_step="gate_b"),decision])
        self.path = root/".agents/deliver/state.json"
        self.path.parent.mkdir(parents=True)
        self.save()
        self.binding = gate.capture(root,pair,"flow",1)
        if not commit:
            return
        pilot.git(root,"add","--",self.product.relative_to(root),f"test_{pair}.py")
        pilot.git(root,"commit","-qm","fixture")
        self.head = pilot.git(root,"rev-parse","HEAD").decode().strip()

    def save(self):
        self.path.write_text(json.dumps(dict(self.state,checksum=gate.digest(self.state))))


class Gate(Fixture, unittest.TestCase):
    def test_both(self):
        for pair in ("01","02"):
            self.checkout(pair)
            remote = Mock()
            self.assertEqual(gate.preflight(self.root,self.binding,self.head,remote),self.head)
            remote.assert_called_once()

    def test_mutation_after_remote(self):
        self.checkout("01")
        with self.assertRaises(ValueError):
            gate.preflight(self.root,self.binding,self.head,lambda:self.product.write_text("changed"))

    def test_state_after_remote(self):
        self.checkout("02")
        def changed():
            self.state["revision"] += 1
            self.save()
        with self.assertRaises(ValueError):
            gate.preflight(self.root,self.binding,self.head,changed)

    def test_foreign(self):
        self.checkout("01")
        for flow,rev in (("other",1),("flow",2)):
            with self.assertRaises(ValueError):
                gate.capture(self.root,"01",flow,rev)
        self.state["journal"][-1]["source"] = "chat_hook"
        self.save()
        with self.assertRaises(ValueError):
            gate.capture(self.root,"01","flow",1)

    def test_changed_unchanged_file_in_proof(self):
        self.checkout("01")
        self.state["before"]["files"]["checks.py"] = "420:"+"0"*64
        self.state["snapshot"] = gate.digest(self.state["before"]["files"])
        self.state["journal"][-1]["evidence"]["snapshot"] = self.state["snapshot"]
        self.save()
        binding = gate.capture(self.root,"01","flow",1)
        remote = Mock()
        with self.assertRaises(ValueError):
            gate.preflight(self.root,binding,self.head,remote)
        remote.assert_not_called()

    def test_base_changed_in_checkout(self):
        self.checkout("02")
        with self.assertRaises(ValueError):
            gate.preflight(self.root,self.binding,self.head,
                           lambda:(self.root/"checks.py").write_text("changed"))
