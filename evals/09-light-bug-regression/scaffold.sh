#!/usr/bin/env bash
set -euo pipefail
git init -q -b main
git config user.email "eval@example.com"
git config user.name "Eval"

mkdir -p src tests .agents/deliver
cat > src/slug.py <<'EOF'
def to_slug(text: str) -> str:
    # Bug: replaces each space individually instead of collapsing consecutive spaces
    return text.strip().lower().replace(" ", "-")
EOF

cat > tests/test_slug.py <<'EOF'
import unittest
from src.slug import to_slug

class TestSlug(unittest.TestCase):
    def test_single_space(self):
        self.assertEqual(to_slug("Hello World"), "hello-world")

if __name__ == "__main__":
    unittest.main()
EOF

cat > .agents/deliver/profile.md <<'EOF'
# Repo Profile
- Base branch: main
- Build / typecheck: python3 -m py_compile src/slug.py
- Test command: python3 -m unittest discover -s tests
- Test patterns: tests/test_*.py
EOF

cat > .agents/deliver/plan.md <<'EOF'
# Patch plan — BUG-9
- What changes: collapse runs of whitespace in `to_slug` (`src/slug.py`) so `to_slug("Hello   World") == "hello-world"`.
- Scope: `src/slug.py`, `tests/test_slug.py`.
- Verify: `python3 -m unittest discover -s tests`.
EOF

git add src/ tests/
git commit -q -m "initial"
