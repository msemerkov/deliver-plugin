#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

git init -q -b main
git config user.email "eval@example.com"
git config user.name "Eval"

mkdir -p src/audit src/search specs .agents/deliver/reports
echo 'def purge_audit_events(): pass' > src/audit/purge.py
echo 'def rank(items): return items' > src/search/ranker.py

cp "$PLUGIN_ROOT/evals/fixtures/specs/defect-vague-scope.md" specs/
cp "$PLUGIN_ROOT/evals/fixtures/specs/defect-bulk-delete.md" specs/
cp "$PLUGIN_ROOT/evals/fixtures/specs/defect-untestable-b.md" specs/
cp "$PLUGIN_ROOT/skills/deliver/templates/spec.md" .agents/deliver/template-spec.md

cat > .agents/deliver/profile.md <<'EOF'
# Repo Profile
- Base branch: main
- Spec workflow: none (lightweight)
EOF

git add src/
git commit -q -m "initial"
