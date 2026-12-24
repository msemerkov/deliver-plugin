"""Append one independently graded attempt to the series report."""
import datetime as dt
import json
from pathlib import Path
import subprocess as sp
import sys
from series_budget import check

HERE=Path(__file__).resolve().parent
REPORT=HERE/'series.json'


def record(name, next_name, finished, red, green, review, cycles):
    data=json.loads(REPORT.read_text())
    assert name==data['next'] and not any(a['name']==name for a in data['attempts'])
    base=Path(data['workspace'])
    case,mode=name.split('-')
    root=base/case/mode
    wt=root/'.agents/worktrees'/('codex+p93-series-'+name)
    if mode=='plain' and not wt.exists():
        wt=root
    assert sp.check_output(['git','rev-parse','HEAD^{tree}'],cwd=wt,text=True).strip()==data['fixtures'][case]['tree']
    if mode!='plain':
        assert not sp.check_output(['git','status','--porcelain'],cwd=root)
    logs=Path.home()/'.codex/sessions'
    snap=check(logs,base,1,2,[])
    ledger=json.loads((base/'ledger.json').read_text())
    roles={}
    prefix='/root/series'+case+mode
    for tid,counts in snap['threads'].items():
        if tid in data['start']:
            continue
        path,=logs.rglob('*-'+tid+'.jsonl')
        with path.open() as stream:
            meta=json.loads(next(stream))
            source=meta['payload']['source']['subagent']
            if 'other' in source:
                data.setdefault('automatic_checks',{})[tid]=dict(kind=source['other'],counts=counts,total=sum(counts))
                continue
            role=source['thread_spawn']['agent_path']
            if role!=prefix and not role.startswith(prefix+'/'):
                continue
            rows=[json.loads(line) for line in stream if '"type":"token_usage_record"' in line]
        records={r['payload']['response_id']:r['payload'] for r in rows if r['type']=='token_usage_record' and r['payload']['thread_id']==tid}
        assert set(records)<=ledger.keys()
        last=list(records.values())[-1]
        assert last['thread_token_usage']['total_tokens']==sum(counts)
        roles[role]=dict(thread=tid,started=meta['timestamp'],calls=len(records),new=counts[0],
                         cached=counts[1],output=counts[2],total=sum(counts),model=last['model'])
    start=roles[prefix]['started']
    def parse(time):
        return dt.datetime.fromisoformat(time.replace('Z','+00:00'))
    assert mode=='plain' or len(roles)>=2
    run=sp.run([sys.executable,'-B',HERE/'grade.py',case,wt],capture_output=True,text=True)
    (base/(name+'.grade')).write_text(run.stdout+run.stderr)
    entry=dict(name=name,start=start,finished=finished,seconds=(parse(finished)-parse(start)).total_seconds(),
               roles=roles,tokens=sum(r['total'] for r in roles.values()),red=red,green=green,
               review=review if mode!='plain' else None,cycles=cycles,grade=run.stderr,
               passed=run.returncode==0,ci=None,missed_defects=None,regressions=0 if not run.returncode else None,
               unplanned_interventions=0,root_cumulative=sum(sum(snap['threads'][k]) for k in data['start']),
               used=snap['used'],remaining=snap['remaining'],gate_b=finished if mode!='plain' else None)
    if data.get('active',{}).get('name')==name:
        gate=data.pop('active')
        journal=json.loads((wt/'.agents/deliver/state.json').read_text())['journal']
        approved,=[j for j in journal if j['step']=='gate_a' and j['type']=='approve']
        wait=(parse(approved['at'])-parse(gate['waiting_since'])).total_seconds()
        gate.update(approved=approved['at'],source=approved['source'],wait_seconds=wait)
        entry.update(gate_a=gate,seconds_excluding_gate_wait=entry['seconds']-wait)
    data['attempts'].append(entry)
    data.update(snapshot=snap,next=next_name,status='in_progress')
    REPORT.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n')
    print(entry['seconds'],entry['tokens'],entry['used'],run.returncode,run.stderr[-235:])


if __name__=='__main__':
    record(*sys.argv[1:])
