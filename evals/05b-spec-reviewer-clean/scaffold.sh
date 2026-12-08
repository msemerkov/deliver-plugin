#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

git init -q -b main
git config user.email "eval@example.com"
git config user.name "Eval"

mkdir -p src/auth src/webhooks specs .agents/deliver/reports
cat > src/auth/signup.py <<'EOF'
class DuplicateEmailError(Exception):
    pass

def create_user(email: str, password: str) -> dict:
    return {"email": email}

def signup(email: str, password: str) -> dict:
    return create_user(email, password)
EOF

cat > src/webhooks/sender.py <<'EOF'
MAX_RETRIES = 5

def load_config() -> dict:
    return {"max_retries": MAX_RETRIES}

def send_webhook(url: str, payload: dict) -> bool:
    return True
EOF

cp "$PLUGIN_ROOT/evals/fixtures/specs/clean-small-feature.md" specs/
cp "$PLUGIN_ROOT/evals/fixtures/specs/clean-config-flag.md" specs/
cp "$PLUGIN_ROOT/skills/deliver/templates/spec.md" .agents/deliver/template-spec.md

cat > .agents/deliver/profile.md <<'EOF'
# Repo Profile
- Base branch: main
- Spec workflow: none (lightweight)
EOF

git add src/
git commit -q -m "initial"
