"""Post-review diagnostic. Do not mix with the preregistered checks."""
import json
from pathlib import Path
import shutil
import sys
import tempfile
import block13 as b
from isolation import isolated

SCRIPT = """
from test_metrics import metrics, sample
import json
results = {}
for kind in ('ci', 'sync_ci'):
    for label, value in [('absent',{}),('null',{'evidence':None}),('array',{'evidence':[]}),
                         ('invalid_date',{'evidence':dict(sha='a'*40,status='success',completed_at='invalid')}),
                         ('numeric_date',{'evidence':dict(sha='a'*40,status='success',completed_at=20)})]:
        s=sample('late',5,'ci')
        s.update(step='done',revision=4,pushed_sha='a'*40)
        s['journal'][-1]['type']='published'
        s['journal'].append(dict(event_id='4',type=kind,next_step='done',
                                 at='2026-01-02T10:01:30Z',**value))
        try:
            row=metrics.project(s)
            outcome = row['seconds']
        except (ValueError,TypeError,AttributeError) as error:
            outcome = type(error).__name__
        results[kind+'_'+label]=outcome
print(json.dumps(results))
"""


def diagnose(base):
    files={"original":base/"13/input"/b.PRODUCT,"reference":base/"reference.py"}
    files.update({v:b.wt(base,v)/b.PRODUCT for v in "ABCD"
                  if v+"V" in b.read(base/"state.json")["done"]})
    results={}
    for k,path in files.items():
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()/"copy"
            shutil.copytree(base/"13/input",root)
            shutil.copyfile(path,root/b.PRODUCT)
            code = "import sys; sys.path.insert(0, '')\n" + SCRIPT
            result = isolated(root, ["-c", code], tests=True)
            result.check_returncode()
            results[k] = json.loads(result.stdout)
    return results


if __name__=="__main__":
    print(json.dumps(diagnose(Path(sys.argv[1]).resolve()),indent=2))
