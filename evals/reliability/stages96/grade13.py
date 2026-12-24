"""Private, offline assessment on disposable copies."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import block13 as b
from replay import MUTATIONS, detected
from fixtures import run_tests
from deliver_engine import regression
from contextlib import chdir

EXTRA = '''
from test_metrics import metrics, sample
import unittest

class Negative(unittest.TestCase):
    def test_incomplete(self):
        for kind in ("ci","sync_ci"):
            for value in (None,""," "):
                with self.subTest(kind=kind, value=value):
                    s=sample("late",5,"ci")
                    s.update(step="done",revision=4)
                    s["journal"][-1]["type"]="published"
                    e=dict(status="success",completed_at="2026-01-01T10:01:20Z")
                    if value is not None:
                        s["pushed_sha"]=e["sha"]=value
                    s["journal"].append(dict(event_id="4",type=kind,next_step="done",
                        at="2026-01-02T10:01:30Z",evidence=e))
                    row=metrics.project(s)
                    self.assertEqual((row["seconds"],row["stage_seconds"]["ci"],row["updated"]),
                                     (86430,86425,"2026-01-02T10:01:30+00:00"))
'''


def retro(base,w):
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp).resolve()/"red"
        shutil.copytree(base/"13/input",root)
        shutil.copyfile(w/b.TEST,root/b.TEST)
        cfg=json.loads((w/".agents/deliver/config.json").read_text())
        report=base/"retro.xml"
        runner=b.host.runtime(base,"13-B")/"bin/unittest_report.py"
        import os
        env=dict(PATH=b.host.TOOL_PATH, HOME=tmp, DELIVER_TEST_PHASE="red",
                 DELIVER_TEST_REPORT=str(report),DELIVER_TEST_ID=b.ID,DELIVER_TEST_PATH=b.TEST)
        p=subprocess.run([sys.executable,"-B",runner,"--phased"],cwd=root,env=env,
                         capture_output=True,timeout=60)
        with chdir(root):
            binding=dict(test_id=b.ID,test_path=b.TEST)
            b.require(p.returncode==1 and regression.inventory(report.read_bytes(),binding,True,None)
                      and regression.verified(cfg,root,report.read_bytes(),True),
                      "invalid retrospective RED")


def grade(base,v):
    w=b.wt(base,v)
    ok,_=b.c.grade(base/"13","13",w,b.read(base/"state.json")["original"])
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp).resolve()/"copy"
        shutil.copytree(base/"13/input",root)
        shutil.copyfile(w/b.PRODUCT,root/b.PRODUCT)
        shutil.copyfile(b.OLD/"checks13.py",root/"tests/engine/checks13.py")
        (root/"tests/engine/extra.py").write_text(EXTRA)
        checks=run_tests(root,"checks13.Cutoff","extra.Negative")
        extra=not detected(checks)
        shutil.copyfile(w/b.TEST,root/b.TEST)
        control=(base/"reference.py").read_text()
        hits=[]
        for label,old,new in [("control","",""),*MUTATIONS["13"]]:
            if label == "ignore_sha":
                old = 'evidence.get("sha") == pushed_sha'
            b.require(not old or control.count(old)==1,"mutation drift")
            (root/b.PRODUCT).write_text(control.replace(old,new))
            if detected(run_tests(root,"discover")):
                hits.append(label)
        return dict(accepted=ok and extra and "control" not in hits, frozen=ok, extra=extra,hits=hits)
