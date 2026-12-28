#!/usr/bin/env bash
# Optional offline CLI test for macOS. Isolate settings and marketplace in a disposable HOME.
set -euo pipefail
client=${1:-claude}
case "$client" in claude|agy) ;; *) exit 2 ;; esac
cli=$(type -P "$client")
cd "$(dirname "$0")"
tmp=$(mktemp -d)
tmp=$(cd "$tmp" && pwd -P)
trap 'rm -rf "$tmp"' EXIT
python3 -B prepare122.py mac "$tmp"
cd "$tmp"
mkdir home tools old
tar -xzf current.tar.gz
tar -xzf previous.tar.gz -C old
cp -R deliver/runtime old/deliver/runtime
for tool in bash git jq dirname basename date stat sed cat cp mv ln mkdir mktemp rm true; do
  ln -s "$(type -P "$tool")" "tools/$tool"
done
ln -s "$cli" "tools/$client"
offline() {
  sandbox-exec -D ROOT="$tmp" -p '(version 1)(allow default)(deny network*)(deny file-write*)(allow file-write* (subpath (param "ROOT")) (literal "/dev/null"))' \
    /usr/bin/env -i HOME="$tmp/home" TMPDIR="$tmp" PATH="$tmp/tools" CLAUDE_CONFIG_DIR="$tmp/home/.claude" \
    CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 DISABLE_AUTOUPDATER=1 GIT_CONFIG_NOSYSTEM=1 GIT_ALLOW_PROTOCOL=file "$@"
}
verify_client() {
  local version=$1 plugin
  if [[ $client == agy ]]; then
    offline bash "$tmp/deliver/scripts/install.sh" --target antigravity
    offline agy plugin list --json > plugins.json
    plugin=$(jq -er --arg v "$version" '.[] | select(.name=="deliver" and .enabled and .version==$v
      and (.agents | sort)==["deliver-code-reviewer","deliver-correctness-reviewer",
        "deliver-implementer","deliver-spec-reviewer","deliver-tester"]) | .path' plugins.json)
  else
    offline bash "$tmp/deliver/scripts/install.sh" --target claude
    offline claude plugin list --json > list.json
    jq -c '.[] | {id,enabled,version}' list.json
    plugin=$(jq -er --arg v "$version" '.[] | select(.id=="deliver@deliver-local" and .enabled and .version==$v)
      | .installPath' list.json)
  fi
  [[ "$plugin" == "$tmp/home/"* ]]
  if [[ $client == claude ]]; then mv deliver offline-source; fi
  offline "$plugin/bin/deliver-engine" mode | jq -e '.mode=="legacy"'
  if [[ $client == claude ]]; then mv offline-source deliver; fi
  echo "$client $version ready"
}
if [[ $client == claude ]]; then offline claude --version; fi
if [[ ${2:-rollback} != upgrade ]]; then verify_client 2.8.0; fi
mv deliver current
mv old/deliver deliver
verify_client 2.7.0
mv deliver old/deliver
mv current deliver
verify_client 2.8.0
