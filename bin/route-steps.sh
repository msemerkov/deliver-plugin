#!/usr/bin/env bash
# Compatibility view of the engine's stable step IDs.
set -euo pipefail
exec "$(dirname "$0")/deliver-engine" steps "${1:-}" "${2:-code-first}"
