"""Private, offline assessment on disposable copies."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import block17 as b
from replay import MUTATIONS, detected
from fixtures import run_tests
from deliver_engine import regression
from contextlib import chdir

def preflight(base):
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp).resolve()/"copy"
        shutil.copytree(base/"17/input",root)
        target=root/b.PRODUCT
        shutil.copyfile(b.OLD/"checks17.py",root/"tests/engine/checks17.py")
        b.require(not detected(run_tests(root,"discover")) and detected(run_tests(root,"checks17.Recurrence")), "bad starting fixture")
        shutil.copyfile(base/"reference.py",target)
        b.require(b.c.grade(base/"17","17",root,b.c.digest(base/"17"))[0] and
                  not detected(run_tests(root,"checks17.Recurrence")), "bad control")
        for label,old,new in MUTATIONS["17"]:
            control=(base/"reference.py").read_text()
            b.require(control.count(old)==1,"mutation drift")
            target.write_text(control.replace(old,new))
            b.require(detected(run_tests(root,"checks17.Recurrence")),label)


def retro(base,w):
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp).resolve()/"red"
        shutil.copytree(base/"17/input",root)
        shutil.copyfile(w/b.TEST,root/b.TEST)
        cfg=json.loads((w/".agents/deliver/config.json").read_text())
        report=base/"retro.xml"
        runner=b.host.runtime(base,"17-B")/"bin/unittest_report.py"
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
    ok,_=b.c.grade(base/"17","17",w,b.read(base/"state.json")["original"])
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp).resolve()/"copy"
        shutil.copytree(base/"17/input",root)
        shutil.copyfile(w/b.PRODUCT,root/b.PRODUCT)
        shutil.copyfile(b.OLD/"checks17.py",root/"tests/engine/checks17.py")
        checks=run_tests(root,"checks17.Recurrence")
        extra=not detected(checks)
        shutil.copyfile(w/b.TEST,root/b.TEST)
        control=(base/"reference.py").read_text()
        hits=[]
        for label,old,new in [("control","",""),*MUTATIONS["17"]]:
            b.require(not old or control.count(old)==1,"mutation drift")
            (root/b.PRODUCT).write_text(control.replace(old,new))
            if detected(run_tests(root,"discover")):
                b.require(label!="control","invalid clean control")
                hits.append(label)
        return dict(accepted=ok and extra and "control" not in hits, frozen=ok, extra=extra,hits=hits)
