"""Role input boundaries for disposable sessions without the scripted solution."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import batch97
import brief97
import exchange97
import gate97
import materials97
import prepare97
import suite97
import timing97


class Materials(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.work = self.root/"work"
        self.assertEqual(prepare97.install(self.work),brief97.BASE)
        self.task,self.card = brief97.frozen_task("01")
        self.branch = "pilot97/01-full"
        prepare97.git(self.work,"switch","-qc",self.branch)
        self.data = self.work/".agents/deliver"
        self.data.mkdir(parents=True)
        self.spec = self.data/"spec.md"
        self.spec.write_bytes(b"approved requirements")
        self.spec.chmod(0o600)
        spec_path = ".agents/deliver/spec.md"
        spec_hash = gate97.digest({spec_path:"384:"+batch97.digest(self.spec.read_bytes())})
        self.test = self.task["tests"]
        self.product = self.task["product"]
        self.original = (self.work/self.product).read_bytes()
        binding = dict(spec_hash=spec_hash,flow_id="only-this-flow",diff_base=brief97.BASE)
        self.state = dict(binding,branch=self.branch,route="spec",spec_order="tests-first",
                          gates=dict(gate_a="approved"),approvals=dict(gate_a=binding),
                          config=dict(product=[self.product], tests=[self.test],specs=[spec_path]))
        self.secret = b"private-data-from-other-attempt"
        (self.data/"accept.py").write_bytes(self.secret)
        (self.root/"other").write_bytes(self.secret)
        self.stage("tests")

    def stage(self, role):
        self.role = role
        self.state["step"] = {"tests":"red","implementation":"implement","reviewer":"review"}[role]
        self.files = dict(batch97.snapshot(self.work,suite97.MODULES+["checks.py",self.test]))
        tree = {k:"420:"+batch97.digest(v) for k,v in self.files.items() if v is not None}
        self.state.update(before=dict(files=tree),snapshot=gate97.digest(tree))
        if role=="reviewer":
            self.files["spec.md"] = self.spec.read_bytes()

    def capture(self):
        with patch.object(gate97,"read",return_value=self.state):
            return materials97.capture(self.work,"01","full",self.role,"only-this-flow",self.files)

    def inputs(self):
        files = self.capture()
        request = dict(binding="a"*64)
        if self.role == "reviewer":
            request["reviewer"] = "deliver-correctness-reviewer"
        else:
            request.update(role=self.role,path=self.test if self.role=="tests" else self.product)
        raw = exchange97.packet("private-key","01","full",self.role,request,files)
        return raw,files

    def write(self, name, data):
        (self.work/name).write_bytes(data)
        (self.work/name).chmod(0o644)

    def test_authors_and_reviewer(self):
        for role in ("tests","implementation","reviewer"):
            if role == "implementation":
                self.write(self.test,b"approved test")
            if role == "reviewer":
                self.write(self.product,b"candidate")
            self.stage(role)
            raw,_ = self.inputs()
            data = exchange97.session_input(raw)
            self.assertNotIn(self.secret,data)
            self.assertNotIn(b"private-key",data)
            job = json.loads(data)
            self.assertEqual(set(job),{"files","request"})
            files = job["files"]
            names = {*suite97.MODULES,"checks.py","task.md","spec.md"}
            if role != "tests":
                names.add(self.test)
                self.assertEqual(files[self.test],"approved test")
            if role=="reviewer":
                names.add("base/"+self.product)
                self.assertEqual(files["base/"+self.product],self.original.decode())
                self.assertEqual(files[self.product],"candidate")
            else:
                self.assertEqual(files[self.product],self.original.decode())
            self.assertEqual(set(files),names)
            self.assertEqual(files["task.md"],self.card.decode())
            self.assertEqual(files["spec.md"],"approved requirements")

    def test_stale_spec(self):
        self.spec.write_bytes(b"replacement")
        with self.assertRaisesRegex(ValueError,"unapproved"):
            self.capture()
        self.spec.write_bytes(b"approved requirements")
        self.spec.chmod(0o644)
        with self.assertRaisesRegex(ValueError,"unapproved"):
            self.capture()

    def test_approval_scope(self):
        for field in ("flow_id","diff_base","spec_hash"):
            with patch.dict(self.state["approvals"]["gate_a"],{field:"other"}),self.assertRaises(ValueError):
                self.capture()
        with patch.dict(self.state["gates"],gate_a="pending"),self.assertRaises(ValueError):
            self.capture()

    def test_foreign_spec_session(self):
        with patch.object(gate97,"read",return_value=self.state),self.assertRaisesRegex(ValueError,"foreign specification"):
            materials97.capture(self.work,"01","full","spec","other-flow",{})

    def test_other_flow_or_branch(self):
        for field in ("flow_id","branch","diff_base"):
            with patch.dict(self.state,{field:"other"}),self.assertRaises(ValueError):
                self.capture()
        prepare97.git(self.work,"switch","-qc","other")
        with self.assertRaisesRegex(ValueError,"checkout"):
            self.capture()

    def test_unexpected_files_and_mixed_snapshot(self):
        with patch.dict(self.files,{"oracle.py":self.secret}),self.assertRaises(ValueError):
            self.capture()
        self.write("checks.py",self.secret)
        with self.assertRaisesRegex(ValueError,"session file"):
            self.capture()
        self.stage("tests")
        with self.assertRaisesRegex(ValueError,"base change"):
            self.capture()

    def test_light_requires_exact_card(self):
        branch = "pilot97/01-light"
        prepare97.git(self.work,"switch","-qc",branch)
        self.state.update(route="light",branch=branch)
        plan = self.data/"plan.md"
        with patch.object(gate97,"read",return_value=self.state):
            args = (self.work,"01","light","tests","only-this-flow",self.files)
            plan.write_bytes(self.card)
            actual = materials97.capture(*args)
            self.assertNotIn("spec.md",actual)
            self.assertEqual(actual["task.md"],self.card)
            plan.write_bytes(brief97.frozen_task("02")[1])
            with self.assertRaisesRegex(ValueError,"foreign light"):
                materials97.capture(*args)

    @unittest.skipUnless(sys.platform=="darwin","requires sandbox-exec")
    def test_reader_cannot_open_private_files(self):
        raw, files = self.inputs()
        probe = self.root/"probe.py"
        targets = [self.root/"other",self.data/"accept.py",exchange97.WORKER,
                   prepare97.SOURCE/"accept.py",self.work/".git/config"]
        probe.write_text(f"""for path in {list(map(str,targets))!r}:
    try:
        open(path).read()
    except PermissionError:
        continue
    raise AssertionError("private input readable")
""" + exchange97.READER.read_text())
        with patch.object(exchange97,"READER",probe):
            exchange97.inspect_inputs(timing97.Attempt(),raw,files)
        with self.assertRaisesRegex(ValueError,"material mismatch"):
            exchange97.inspect_inputs(timing97.Attempt(),raw,dict(files,extra=b"unexpected"))
