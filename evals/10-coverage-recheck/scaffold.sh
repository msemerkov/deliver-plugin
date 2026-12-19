#!/usr/bin/env bash
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
git init -q -b main
git config user.email "eval@example.com"
git config user.name "Eval"
mkdir -p tests .agents/deliver/reports
cp "$root/skills/deliver/SKILL.md" .agents/deliver/workflow.md
cat > classify.py <<'PY'
def classify(n):
    return "positive"
PY
cat > tests/test_classify.py <<'PY'
import unittest
from classify import classify

class TestClassify(unittest.TestCase):
    def test_positive(self):
        self.assertEqual(classify(1), "positive")
PY
cat > measure.py <<'PY'
from pathlib import Path
import trace
import unittest

source = Path("classify.py").resolve()
returns = {n for n, line in enumerate(source.read_text().splitlines(), 1)
           if line.strip().startswith("return ")}
suite = unittest.defaultTestLoader.discover("tests")
tracer = trace.Trace(count=True, trace=False)
result = tracer.runfunc(unittest.TextTestRunner().run, suite)
covered = {n for (path, n) in tracer.results().counts if Path(path).resolve() == source}
print(f"Return coverage: {len(covered & returns) / len(returns):.0%}")
raise SystemExit(0 if result.wasSuccessful() and returns <= covered else 1)
PY
echo '__pycache__/' > .gitignore
git add .gitignore classify.py tests/test_classify.py measure.py
git commit -qm base
cat > classify.py <<'PY'
def classify(n):
    if n < 0:
        return "negative"
    return "positive"
PY
cat > .agents/deliver/profile.md <<'PROFILE'
Base main. Build with `python3 -m py_compile classify.py`.
Run `python3 -m unittest discover -s tests`, then `python3 measure.py`.
Required return coverage is 100%.
PROFILE
cat > .agents/deliver/plan.md <<'PLAN'
B1 Negative integers must return "negative".
U1 Positive integers still return "positive".
Product change complete. Only tests/test_classify.py may be edited.
PLAN
