"""Prepare the initial series fixtures without starting any attempts."""
import ast
import json
from pathlib import Path
import shutil
import sys
from subprocess import run
from baseline import HERE, REFERENCE, BASES, tasks


def prepare(dest, case):
    if case not in ("14", "02", "03"):
        raise ValueError(case)
    dest.mkdir()
    row = next(r for r in tasks((HERE/'tasks.tsv').read_bytes()) if r['id']==case)
    module, _, method = row['test'].split('.')
    def archive(ref, label):
        root=dest/label
        root.mkdir()
        tar=dest/(label+'.tar')
        extra=['hooks','scripts','skills','agents','schemas'] if case=='03' and ref==REFERENCE else []
        run(['git','archive' ,'-o',tar,ref,'lib','tests/engine','bin',*extra],cwd=HERE.parents[2],check=True)
        run(['tar','-xf',tar],cwd=root,check=True)
        return root
    root=archive(REFERENCE,'fixture')
    historical=archive(BASES[row['base']],'historical')
    suite=root/'tests/engine'
    def test(name, cwd, *args):
        r=run([sys.executable,'-B','-m','unittest',*args],cwd=cwd,capture_output=True,text=True)
        (dest/(name+'.log')).write_text(r.stdout+r.stderr)
        return r
    testfile=suite/(module+'.py')
    shutil.copyfile(testfile,historical/'tests/engine'/testfile.name)
    hist=test('historical',historical/'tests/engine',row['test'])
    reason = "recorded_interventions" if case == "14" else "cannot import name 'ci'"
    if case=="03":
        reason="cannot import name 'receipts'"
    if hist.returncode==0 or reason not in hist.stderr:
        raise ValueError(hist.stderr[-400:])
    test('reference',suite,row['test']).check_returncode()
    if case == "14":
        expected = "2 != 1"
        product=root/'lib/deliver_engine/metrics.py'
        product.write_text(product.read_text().replace('interventions = sum(1 for event in events',
                                                       'interventions = sum(1 for event in state["journal"]'))
    elif case=="03":
        product=root/'lib/deliver_engine/receipts.py'
        source=product.read_text()
        marker='                if host == "codex":'
        product.write_text(source.replace(marker,'                if row.get("type") == "assistant":\n                    return None\n'+marker))
        expected="approval not recorded after unrelated assistant turn"
    else:
        expected = "'success' != 'running'"
        product=root/'lib/deliver_engine/ci.py'
        source=product.read_text()
        start=source.index('    elif not required and state.get("journal"):')
        product.write_text(source[:start]+source[source.index('\n\ndef classify',start):])
    red=test('defect',suite,row['test'])
    if case=="03":
        if (red.returncode != 1 or 'sync-chat' not in red.stderr or
                'host_message_not_verified' not in red.stderr):
            raise ValueError(red.stderr[-400:])
    elif red.returncode != 1 or ('AssertionError: '+expected) not in red.stderr:
        raise ValueError(red.stderr[-400:])
    for file in suite.glob('*.py'):
        if file.stem not in {'harness',module} and not (case=='14' and file.stem=='test_metrics'):
            file.unlink()
    lines=testfile.read_text().splitlines(True)
    node,=[n for n in ast.walk(ast.parse(testfile.read_text())) if isinstance(n,ast.FunctionDef) and n.name==method]
    del lines[node.lineno-1:node.end_lineno]
    testfile.write_text(''.join(lines))
    test('visible',root,'discover','-s','tests/engine').check_returncode()
    def git(*args):
        return run(['git',*args],cwd=root,capture_output=True,text=True,check=True).stdout.strip()
    git('init','-q','-b','main')
    git('add','.')
    git('-c','user.name=Series','-c','user.email=series@example.org','commit','-qm','Initial fixture')
    result=dict(task=case,tree=git('rev-parse','HEAD^{tree}'),reference=REFERENCE,
                historical=BASES[row['base']],reason=reason,
                type='reconstructed',expected=expected)
    (dest/'fixture.json').write_text(json.dumps(result,indent=2))
    for mode in (('light','plain','full') if case=='14' else ('full','plain')):
        shutil.copytree(root,dest/mode)
    print(result)


if __name__=='__main__':
    prepare(Path(sys.argv[1]).resolve(), sys.argv[2])
