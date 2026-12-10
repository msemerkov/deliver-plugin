#!/usr/bin/env bash
# Render Claude Code agent definitions (agents/*.md) into Antigravity-native
# subagent markdown files (subagent: true, mainAgent: false, native tools).
# Usage: render-antigravity-agents.sh <src_agents_dir> <dest_agents_dir>
set -euo pipefail

src_dir="${1:-}"
dest_dir="${2:-}"

if [ -z "$src_dir" ] || [ -z "$dest_dir" ]; then
  echo "Usage: render-antigravity-agents.sh <src_agents_dir> <dest_agents_dir>" >&2
  exit 1
fi

if [ ! -d "$src_dir" ]; then
  echo "Missing source agents directory: $src_dir" >&2
  exit 1
fi

if [ -L "$dest_dir" ]; then
  rm -f "$dest_dir"
fi
mkdir -p "$dest_dir"

python3 - "$src_dir" "$dest_dir" <<'PYEOF'
from __future__ import annotations

import glob
import json
import os
import sys

TOOL_MAP = {
    "Read": ["read_file"],
    "Glob": ["read_file"],
    "Grep": ["read_file"],
    "Edit": ["edit_file"],
    "MultiEdit": ["edit_file"],
    "Write": ["write_file"],
    "Bash": ["run_command", "manage_task"],
    "WebSearch": ["search_web"],
    "WebFetch": ["search_web"],
    "LSP": [],
}


def parse_frontmatter(text: str, filename: str) -> tuple[dict[str, str], str]:
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        raise ValueError(f"{filename}: missing opening YAML frontmatter delimiter '---'")
    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        raise ValueError(f"{filename}: missing closing YAML frontmatter delimiter '---'")

    meta: dict[str, str] = {}
    for line in lines[1:end_idx]:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if ":" not in stripped:
            continue
        key, val = stripped.split(":", 1)
        meta[key.strip()] = val.strip()

    body = "".join(lines[end_idx + 1 :])
    return meta, body


def map_tools(raw_tools: str) -> list[str]:
    mapped: list[str] = []
    seen: set[str] = set()
    cleaned = raw_tools.strip()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    for token in cleaned.split(","):
        tool = token.strip().strip('"').strip("'")
        if not tool:
            continue
        targets = TOOL_MAP.get(tool)
        if targets is None:
            targets = [tool]
        for t in targets:
            if t not in seen:
                seen.add(t)
                mapped.append(t)
    return mapped


def strip_quotes(val: str) -> str:
    if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
        return val[1:-1]
    return val


src_dir = sys.argv[1]
dest_dir = sys.argv[2]

src_files = sorted(glob.glob(os.path.join(src_dir, "*.md")))
if not src_files:
    raise SystemExit(f"No agent markdown files found in {src_dir}")

expected_names = {os.path.basename(p) for p in src_files}
for existing in glob.glob(os.path.join(dest_dir, "*.md")):
    if os.path.basename(existing) not in expected_names:
        os.remove(existing)

for path in src_files:
    fname = os.path.basename(path)
    with open(path, "r", encoding="utf-8") as fh:
        content = fh.read()
    meta, body = parse_frontmatter(content, fname)
    name = strip_quotes(meta.get("name", os.path.splitext(fname)[0]))
    desc = strip_quotes(meta.get("description", ""))
    tools = map_tools(meta.get("tools", ""))

    frontmatter = (
        "---\n"
        f"name: {name}\n"
        f"description: {json.dumps(desc, ensure_ascii=False)}\n"
        "subagent: true\n"
        "mainAgent: false\n"
        f"tools: [{', '.join(tools)}]\n"
        "---\n"
    )
    out_path = os.path.join(dest_dir, fname)
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write(frontmatter)
        fh.write(body)
PYEOF
