"""Post-attempt diagnostic for frozen task 02 solutions. Local mock API only."""
import sys
from pathlib import Path
from datetime import datetime, timezone, timedelta

def observe(root):
    sys.path.insert(0, str(root.resolve() / 'tests/engine'))
    from test_ci import Checks
    t = Checks()
    t.setUp()
    t.checks[0].update(detailsUrl='https://example.invalid/check/1')
    a = t.observe()
    a['candidate_since'] = (datetime.now(timezone.utc)-timedelta(seconds=16)).isoformat()
    t.state['journal'].append(dict(evidence=a))
    stable = t.observe()['status']
    t.checks.append(dict(context='lint', state='SUCCESS', detailsUrl='https://example.invalid/check/2'))
    return stable, t.observe()['status']

if __name__ == '__main__':
    print(*observe(Path(sys.argv[1])))
