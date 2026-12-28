#!/usr/bin/env bash
# Disposable clean target. Bash and jq drive assertions outside the product PATH.
set -euo pipefail
test "$(id -u)" != 0
for tool in python python3; do
    if command -v "$tool"; then exit 1; fi
done
mkdir /tmp/tools
ln -s /usr/bin/git /tmp/tools/git
export HOME=/tmp DELIVER_NOTIFY_DRY_RUN=1 GIT_ALLOW_PROTOCOL=file GIT_CONFIG_NOSYSTEM=1
verify_media() {
    (cd /tmp && printf '%s\n' "$MEDIA_HASHES" | /tmp/sha256sum -c -)
}
verify_media
store=/tmp/store
update() { PATH=/tmp/tools /tmp/deliver-update "$1" "$store" "${@:2}"; }
engine() { PATH=/tmp/tools "$release/plugin/bin/deliver-engine" "$@"; }
git init -qb main main
cd main
echo .agents/ >.gitignore
printf initial >product
git add .
git -c user.name=Fixture -c user.email=test@example.invalid commit -qm seed
test ! -e /tmp/secret && test ! -e /tmp/rescue
update bootstrap /tmp/bootstrap.kit "$KIT_PIN" >/tmp/receipt
test "$(update trust)" = "$(cat /tmp/receipt)"
jq -e '.first == 1 and (.recovery_sha256 | length) == 64' /tmp/receipt
first=$(update install /tmp/one.bundle)
check_flow() {
    local task=$1 release=$2
    shift 2
    local home id rev role path
    home=$(update profile "$task")
    test "$(update pin "$task")" = "$release"
    git worktree add -qb "feature/$task" "/tmp/$task"
    cd "/tmp/$task"
    mkdir -p .agents/deliver
    echo confirmed >.agents/deliver/plan.md
    echo '{"product":["product"],"tests":["test.txt"],"test":["/tmp/suite"],"expected_failure":"broken","regression":{"format":"junit","id":"target","path":"test.txt","targeted":true}}' >.agents/deliver/config.json
    export CODEX_HOME="$home/.codex" CODEX_THREAD_ID="$task" DELIVER_SESSION_ID="$task"
    id=$(engine init --host codex --config .agents/deliver/config.json --base main --route light --order tests-first | jq -er .flow_id)
    printf fixed >test.txt
    for step in red implement green review; do
        rev=$(engine next | jq -er .revision)
        case "$step" in
            implement) printf fixed >product ;;
            green)
                cp .agents/deliver/state.json /tmp/before
                update "$@"
                cmp /tmp/before .agents/deliver/state.json
                test "$(update resume-profile "$task")" = "$home"
                test "$(update pin "$task")" = "$release"
                ;;
            review)
                engine next >/tmp/view
                while read -r role path; do
                    mkdir -p "$(dirname "$path")"
                    jq --arg role "$role" '.report_fields + {reviewer:$role,verdict:"NO_OBJECTIONS",issues:[]}' /tmp/view >"$path"
                done < <(jq -r '.reports|to_entries[]|[.key,.value]|@tsv' /tmp/view)
                ;;
        esac
        engine event "$step" --flow "$id" --rev "$rev" --id "$step" >/tmp/result
    done
    engine resume | jq -e --arg id "$id" '.flow_id==$id and .step=="gate_b"'
    engine next | jq -e '.chat_binding != null'
    cd /tmp/main
}
check_flow one "$first" install /tmp/two.bundle
second=$(update verify)
test "$second" != "$first"
check_flow two "$second" select 1
test "$(update verify)" = "$first"
test "$(update pin three)" = "$first"
test "$(update pin two)" = "$second"
test "$(cat product)" = initial
echo "OK $(uname -sm) uid=$(id -u) no Python, Git-only PATH, 1 -> 2 -> 1, two Gate B"

# A cold restore uses only independently checked media, never a copy of the
# installation. Keep the two Git worktrees and both pending gate decisions.
for name in one two; do
    cp "/tmp/$name/.agents/deliver/state.json" "/tmp/$name.state"
    cp "$store/profiles/$name/.codex/hooks.json" "/tmp/$name.hooks"
done
cp "$store/key.der" /tmp/before-trust
mv "$store" /tmp/disconnected-store
test ! -e "$store"
cd /tmp
# The fixture supplied this inventory separately from the release files.
verify_media
update bootstrap /tmp/bootstrap.kit "$KIT_PIN" >/tmp/restored
cmp /tmp/receipt /tmp/restored
cmp /tmp/before-trust "$store/key.der"
for name in one two; do
    release=$(update install "/tmp/$name.bundle")
    home=$(update profile "$name")
    test "$(update pin "$name")" = "$release"
    cmp "/tmp/$name.hooks" "$home/.codex/hooks.json"
done
test "$(update select 1)" = "$first"
test "$(update verify)" = "$first"
for name in one two; do
    cd "/tmp/$name"
    home=$(update resume-profile "$name")
    export CODEX_HOME="$home/.codex" CODEX_THREAD_ID="$name" DELIVER_SESSION_ID="$name"
    release=$(update pin "$name")
    if [[ $name == one ]]; then test "$release" = "$first"; else test "$release" = "$second"; fi
    engine resume >/tmp/resumed
    jq -e --slurpfile state "/tmp/$name.state" '.step=="gate_b" and .flow_id==$state[0].flow_id and .revision==$state[0].revision' /tmp/resumed
    engine next | jq -e '.chat_binding != null'
    cmp "/tmp/$name.state" .agents/deliver/state.json
done
echo "OK cold restore, current=1, pins=1/2, both states and registrations unchanged"
