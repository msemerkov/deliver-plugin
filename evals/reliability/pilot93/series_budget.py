"""Count only turns starting with the registered experiment boundary, across roots."""
import argparse
import fcntl
import json
from pathlib import Path
import time
from budget import ledger, admit, WINDOW


def collect(directory, roots, previous, expected=()):
    turns = set()
    for owner, first in roots.items():
        started = False
        for path in sorted(directory.rglob('*-' + owner + '.jsonl')):
            with path.open() as stream:
                for line in stream:
                    if 'token_usage_record' not in line:
                        continue
                    row = json.loads(line)
                    if row['type'] != 'token_usage_record':
                        continue
                    p = row['payload']
                    if p['thread_id'] == owner and p['turn_id'] == p['root_turn_id']:
                        started |= p['turn_id'] == first
                        if started:
                            turns.add(p['turn_id'])
        if not started:
            raise ValueError('missing start')
    seen = {}
    counts = ledger(directory.rglob('*.jsonl'), turns, seen)
    if (set(roots) | set(expected)) - counts.keys():
        raise ValueError('missing thread')
    if any(list(seen.get(k, ())) != v for k,v in previous.items()):
        raise ValueError('lost or changed telemetry')
    return counts, seen


def check(directory, state, allocation, windows, expected):
    with (state/'lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = state/'ledger.json'
        roots = json.loads((state/'roots.json').read_text())
        previous = json.loads(path.read_text())
        counts, seen = collect(directory, roots, previous, expected)
        if windows < 2:
            raise ValueError('reserve')
        used, ok = admit(counts, allocation, 50_000_000, windows*WINDOW)
        temp = state/'ledger.tmp'
        temp.write_text(json.dumps(seen))
        temp.replace(path)
        result = dict(used=used, remaining=52_000_000-used, admit=ok,
                      allocation=allocation, windows=windows, threads=counts)
        with (state/'usage.jsonl').open('a') as stream:
            stream.write(json.dumps(dict(time=time.time(), **result))+'\n')
        return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('state', type=Path)
    parser.add_argument('allocation', type=int)
    parser.add_argument('--windows', type=int, default=2)
    parser.add_argument('--expect', action='append', default=[])
    parser.add_argument('--watch', action='store_true')
    args = parser.parse_args()
    while True:
        r = check(Path.home()/'.codex/sessions', args.state, args.allocation,
                  args.windows, args.expect)
        if not args.watch or not r['admit']:
            print(json.dumps({k:v for k,v in r.items() if k!='threads'}))
        if not r['admit']:
            raise SystemExit(2)
        if not args.watch:
            break
        time.sleep(3)
