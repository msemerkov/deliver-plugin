#!/usr/bin/env bash
# jq and a SHA utility prepare a v2 fixture. The reader's PATH contains only Git.
set -euo pipefail
reader=$(cd "$(dirname "$1")" && pwd -P)/$(basename "$1")
fixture=$(cd "$(dirname "$2")" && pwd -P)/$(basename "$2")
tmp=$(mktemp -d)
tmp=$(cd "$tmp" && pwd -P)
trap 'rm -rf "$tmp"' EXIT
export HOME="$tmp" GIT_CONFIG_NOSYSTEM=1 GIT_ALLOW_PROTOCOL=file
mkdir "$tmp/tools"
ln -s "$(type -P git)" "$tmp/tools/git"
git init -q -b main "$tmp/main"
cd "$tmp/main"
echo '.agents/' > .gitignore
printf initial > product
chmod 644 .gitignore product
git add .
git -c user.name=Fixture -c user.email=t@example.org commit -qm initial
git worktree add -qb feature/demo "$tmp/work"
printf 'unsaved user edits' > product
cd "$tmp/work"
mkdir -p .agents/deliver
state=.agents/deliver/state.json
head=$(git rev-parse HEAD)
data=$(jq -Sc --arg wt "$PWD" --arg main "$tmp/main" --arg head "$head" '
  del(.checksum) | .worktree=$wt | .main=$main | .before.head=$head |
  .main_before.head=$head | .diff_base=$head' "$fixture")
if command -v sha256sum >/dev/null; then
  sum=$(printf %s "$data" | sha256sum)
else
  sum=$(printf %s "$data" | shasum -a 256)
fi
jq --arg sum "${sum%% *}" '.checksum=$sum' <<<"$data" > "$state"
cp "$state" "$tmp/saved"
read_cli() {
  env -i HOME="$tmp" PATH="$tmp/tools" "$reader" "$@"
}
read_cli validate-state | jq -se 'length==1 and .[0].step=="implement"' >/dev/null
read_cli next | jq -se 'length==1 and .[0].expected==["implement","invalidate","abort"]' >/dev/null
read_cli snapshot > "$tmp/full"
read_cli snapshot --inspect > "$tmp/inspect"
cmp "$tmp/full" "$tmp/inspect"
jq -e --arg hash "$(jq -r .snapshot "$fixture")" '.count==2 and .snapshot==$hash' "$tmp/full" >/dev/null
if read_cli ship >"$tmp/out" 2>"$tmp/error"; then exit 1; fi
test ! -s "$tmp/out"
jq -e '.reason=="unsupported_command"' "$tmp/error" >/dev/null
cmp "$state" "$tmp/saved"
test "$(cat "$tmp/main/product")" = 'unsaved user edits'
echo "Read-only smoke passed on $(uname -sm)"
