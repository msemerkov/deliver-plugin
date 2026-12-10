#!/usr/bin/env bash
# Claude Code statusLine: model · dir · branch, plus a second line with the
# active /deliver flow progress from .agents/deliver/progress.json.
# Active-flow definition is shared with hooks via lib/active-flow.sh.
input=$(cat)
dir=$(jq -r '.workspace.current_dir // .cwd // empty' <<<"$input" 2>/dev/null || true)
model=$(jq -r '.model.display_name // empty' <<<"$input" 2>/dev/null || true)
[ -n "$dir" ] || dir=$PWD

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/active-flow.sh
source "$SCRIPT_DIR/../lib/active-flow.sh"

R=$'\e[0m' DIM=$'\e[2m' CYAN=$'\e[36m' GREEN=$'\e[32m' YELLOW=$'\e[33m' MAGENTA=$'\e[35m'
SEP="${DIM} · ${R}"

g() { git --no-optional-locks -C "$dir" "$@" 2>/dev/null; }

top=$(g rev-parse --show-toplevel)
branch=$(g branch --show-current)

line=""
if [ -n "$model" ]; then
  line="${MAGENTA}${model}${R}${SEP}"
fi
line+="${CYAN}${dir##*/}${R}"
[ -n "$branch" ] && line+="${SEP}${GREEN}${branch}${R}"
printf '%s\n' "$line"

[ -n "$top" ] || exit 0

progress=$(deliver_find_active_progress "$dir") || exit 0

# \x1f as separator: tabs are IFS whitespace and would collapse empty fields.
IFS=$'\x1f' read -r flow total cur step note < <(jq -r '
  (.current // 0) as $c |
  [ .flow // "deliver", (.steps // [] | length), $c,
    (if $c > 0 then ((.steps // [])[$c - 1] // "") else "" end), .note // "" ]
  | map(tostring) | join("\u001f")' "$progress" 2>/dev/null) || exit 0

bar=""
for ((i = 1; i <= total; i++)); do
  if (( i < cur )); then bar+="●"
  elif (( i == cur )); then bar+="◉"
  else bar+="○"; fi
done

if [[ $step == your* ]]; then
  line="${YELLOW}⏸ ${flow}${R} ${bar} ${YELLOW}[${cur}/${total}] ${step} — ждёт тебя${R}"
else
  line="${CYAN}▶ ${flow}${R} ${bar} [${cur}/${total}] ${step}"
fi
[ -n "$note" ] && line+="${SEP}${DIM}${note}${R}"

wt_root=${progress%/.agents/deliver/progress.json}
[ "$wt_root" != "$top" ] && line+="${DIM} (${wt_root##*/})${R}"
printf '%s\n' "$line"
