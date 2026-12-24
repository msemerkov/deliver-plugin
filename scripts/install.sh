#!/usr/bin/env bash
# Universal installer for the deliver skill/plugin across:
#   claude | antigravity | codex | kimi-code | all (default)
# Usage: bash scripts/install.sh [--target claude|antigravity|codex|kimi-code|all] [--chat-approvals]
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TARGET="all"
CHAT_APPROVALS=0

while [ $# -gt 0 ]; do
  case "$1" in
    --target|-t)
      TARGET="${2:-}"
      shift 2
      ;;
    --chat-approvals)
      CHAT_APPROVALS=1
      shift
      ;;
    -h|--help)
      echo "Usage: $0 [--target claude|antigravity|codex|kimi-code|all] [--chat-approvals]"
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      exit 1
      ;;
  esac
done

install_skill_dir() {
  local dest="$1"
  mkdir -p "$dest"
  if [ "${2:-}" = codex ]; then
    # Codex discovery skips a symlinked SKILL.md. Replace the old link
    # atomically without writing through it into the source checkout.
    local entry
    entry=$(mktemp "$dest/.SKILL.md.XXXXXX")
    cp "$ROOT/skills/deliver/SKILL.md" "$entry"
    mv -f "$entry" "$dest/SKILL.md"
  else
    ln -sfn "$ROOT/skills/deliver/SKILL.md" "$dest/SKILL.md"
  fi
  ln -sfn "$ROOT/skills/deliver/references" "$dest/references"
  ln -sfn "$ROOT/skills/deliver/templates" "$dest/templates"
  ln -sfn "$ROOT/agents" "$dest/agents"
  ln -sfn "$ROOT/bin" "$dest/bin"
  ln -sfn "$ROOT/lib" "$dest/lib"
  ln -sfn "$ROOT/schemas" "$dest/schemas"
  ln -sfn "$ROOT/docs" "$dest/docs"
}

install_claude() {
  echo "[claude] Installing/updating deliver@deliver-local..."
  if ! command -v claude >/dev/null 2>&1; then
    echo "[claude] SKIP: claude CLI not found in PATH" >&2
    return 0
  fi
  local err
  if ! err=$(claude plugin marketplace add "$ROOT" 2>&1); then
    if ! err=$(claude plugin marketplace update deliver-local 2>&1); then
      echo "[claude] ERROR updating marketplace: $err" >&2
      return 1
    fi
  fi
  if ! err=$(claude plugin install deliver@deliver-local 2>&1); then
    if ! err=$(claude plugin update deliver@deliver-local 2>&1); then
      echo "[claude] ERROR installing/updating plugin: $err" >&2
      return 1
    fi
  fi
  echo "[claude] OK (deliver@deliver-local)"
}

install_antigravity() {
  local dest="$HOME/.gemini/config/plugins/deliver"
  echo "[antigravity] Installing plugin at $dest..."
  mkdir -p "$dest"
  ln -sfn "$ROOT/adapters/antigravity/plugin.json" "$dest/plugin.json"
  ln -sfn "$ROOT/skills" "$dest/skills"
  bash "$ROOT/scripts/render-antigravity-agents.sh" "$ROOT/agents" "$dest/agents"
  ln -sfn "$ROOT/bin" "$dest/bin"
  ln -sfn "$ROOT/lib" "$dest/lib"
  ln -sfn "$ROOT/schemas" "$dest/schemas"
  ln -sfn "$ROOT/docs" "$dest/docs"
  echo "[antigravity] OK ($dest)"
}

install_codex() {
  local dest="${CODEX_HOME:-$HOME/.codex}/skills/deliver"
  echo "[codex] Installing skill at $dest..."
  install_skill_dir "$dest" codex
  if [ "$CHAT_APPROVALS" = 1 ]; then
    python3 -I "$ROOT/scripts/install-chat-hook.py"
  fi
  echo "[codex] OK ($dest)"
}

install_kimi_code() {
  local dest="$HOME/.kimi/skills/deliver"
  echo "[kimi-code] Linking skill at $dest..."
  install_skill_dir "$dest"
  echo "[kimi-code] OK ($dest)"
}

case "$TARGET" in
  claude)         install_claude ;;
  antigravity)    install_antigravity ;;
  codex)          install_codex ;;
  kimi-code|kimi) install_kimi_code ;;
  all)
    install_claude
    install_antigravity
    install_codex
    install_kimi_code
    ;;
  *)
    echo "Unknown target: $TARGET (expected: claude, antigravity, codex, kimi-code, all)" >&2
    exit 1
    ;;
esac
