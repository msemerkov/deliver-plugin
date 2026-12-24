"""Offline forecast at the seven-attempt checkpoint. Does not run attempts."""
from collections import Counter
import json
from pathlib import Path
from forecast import forecast

HERE = Path(__file__).resolve().parent
MODES = dict(P='plain', F='full', L='light')


def project(data):
    plan = [(key+'-'+MODES[letter], size, MODES[letter])
            for _, key, size, order in forecast()['plan'] for letter in order]
    measured, todo = plan[:7], plan[7:]
    rows = data['attempts']
    if [r['name'] for r in rows] != [key for key, _, _ in measured]:
        raise ValueError('expected first seven attempts in scheduled order')
    samples = {(size, mode): row['tokens'] for (_, size, mode), row in zip(measured, rows)}
    costs = Counter()
    for _, size, mode in todo:
        costs[size+'-'+mode] += samples[size, mode]
    snap = data['snapshot']
    used = snap['used']
    roles = sum(r['tokens'] for r in rows)
    root = sum(sum(snap['threads'][t]) for t in data['start'])
    auto = sum(x['total'] for x in data['automatic_checks'].values())
    audit = sum(sum(v['counts']) for k, v in data.items() if k.startswith('blind_audit_'))
    if roles + root + audit + auto != used:
        raise ValueError('unreconciled counters')
    remainder = sum(costs.values())
    overhead = round((used-roles)*len(todo)/len(rows))
    # Alternative: use the original planning targets for all future overhead.
    target = len(todo)*(120000+50000) + 100000*len({k.split('-')[0] for k,_,_ in todo})
    cheapest = sum(min(v for (_, m), v in samples.items() if m==mode)
                   for _, _, mode in todo)
    return dict(used=used, root=root, workers=roles, automatic=auto, audit=audit,
                remaining_to_stop=data['stop']-used,remaining_to_limit=data['limit']-used,
                pending=len(todo), counts=dict(Counter(m for _,_,m in todo)),
                remaining_by_group=dict(costs),remaining_roles=remainder,
                remaining_overhead=overhead, total_at_observed_rates=used+remainder+overhead,
                total_at_target_overhead=used+remainder+target,
                total_without_future_overhead=used+remainder,
                total_cheapest_roles_no_future_overhead=used+cheapest,
                stop=data['stop'],decision='budget_stop' if used+remainder+overhead>=data['stop'] else 'reassess')


if __name__ == '__main__':
    print(json.dumps(project(json.loads((HERE/'series.json').read_text())),indent=2))
