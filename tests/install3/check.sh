#!/bin/sh
# Offline argument, bootstrap, verification and registration ordering checks.
set -eu
unset FAIL SWAP
here=$(CDPATH= cd -- "$(dirname "$0")" && pwd -P)
installer="$here/../../scripts/install.sh"
root=$(mktemp -d)
trap 'rm -rf "$root"' EXIT
export HOME="$root/home" CODEX_HOME="$root/codex" LOG="$root/calls"
mkdir "$HOME" "$CODEX_HOME" "$root/hostile"
# Expose only traps through PATH. Neither these tools nor the user's shell settings
# should be needed to validate a locally supplied release.
for name in python python3 bash jq sha256sum shasum; do
    printf '%s\n' '#!/bin/sh' 'echo unexpected >>"$LOG"; exit 91' >"$root/hostile/$name"
    chmod +x "$root/hostile/$name"
done
tool="$root/unsigned updater"
store="$root/private user's store"
kit="$root/trust kit"
bundle="$root/release bundle"
: >"$kit"
: >"$bundle"
cat >"$tool" <<'STUB'
#!/bin/sh
set -eu
printf '%s\n' "$@" >>"$LOG"
case "$1" in
    bootstrap)
        [ "$#" = 4 ] && [ ! -e "$2" ] || exit 11
        if [ -n "${SWAP:-}" ]; then printf '#!/bin/sh\nexit 83\n' >"$SWAP"; fi
        ;;
    install) [ "$#" = 3 ] || exit 12; printf '%s/releases/42\n' "$2" ;;
    register) [ "${DELIVER_EXPECTED_RELEASE:-}" = "$2/releases/42" ] || exit 13 ;;
    *) exit 14 ;;
esac
[ "${FAIL:-}" != "$1" ] || exit 15
STUB
chmod +x "$tool"
sha() {
    if [ -x /usr/bin/sha256sum ]; then /usr/bin/sha256sum; else /usr/bin/shasum -a 256; fi
}
hash=$(sha <"$tool")
hash=${hash%% *}
other=$(sha <"$kit")
other=${other%% *}
invoke() {
    PATH="$root/hostile" /bin/sh "$installer" "$@"
}
standard() {
    invoke --updater "$tool" --updater-sha256 "$hash" --store "$store" --bundle "$bundle" "$@"
}
fresh() {
    standard --kit "$kit" --kit-sha256 "$other" "$@"
}
reject() {
    : >"$LOG"
    if "$@" >"$root/out" 2>"$root/err"; then
        echo "Expected failure: $*" >&2
        exit 1
    fi
    [ ! -s "$LOG" ] || { cat "$LOG"; exit 1; }
}
invoke --help >"$root/help"
grep -q -- '--updater-sha256' "$root/help"
reject invoke --updater "$tool" --updater-sha256 "$other" --store "$store" --bundle "$bundle"
reject invoke --updater "$tool" --store "$store" --bundle "$bundle"
reject invoke --updater "$tool" --updater-sha256 "$hash" --store relative --bundle "$bundle"
reject standard --target unknown
reject standard --kit "$kit"
reject standard --kit-sha256 "$other"
reject standard --kit "$kit" --kit-sha256 x
reject standard --target
reject standard --bundle "$bundle"
reject standard --store "$store"
reject standard --target kimi --chat-approvals
reject standard --target codex --target all
reject standard --bad
reject standard --target ''
reject standard --kit /nonexistent --kit-sha256 "$other"
mkdir "$store"
reject fresh
rmdir "$store"
ln -s "$root/missing" "$store"
reject standard
unlink "$store"
ln -s "$tool" "$root/link"
reject invoke --updater "$root/link" --updater-sha256 "$hash" --store "$store" --bundle "$bundle"
: >"$LOG"
fresh --target codex --chat-approvals
printf '%s\n' bootstrap "$store" "$kit" "$other" install "$store" "$bundle" register "$store" codex --chat-approvals >"$root/expected"
cmp "$root/expected" "$LOG"
for target in all claude codex kimi-code antigravity; do
    : >"$LOG"
    if [ "$target" = all ]; then standard; else standard -t "$target"; fi
    printf '%s\n' install "$store" "$bundle" register "$store" "$target" >"$root/expected"
    cmp "$root/expected" "$LOG"
done
for step in bootstrap install register; do
    : >"$LOG"
    if (export FAIL="$step"; fresh) >"$root/out" 2>"$root/err"; then exit 1; fi
    case "$step" in
        bootstrap) ! grep -Fx install "$LOG" || exit 1 ;;
        install) ! grep -Fx register "$LOG" || exit 1 ;;
        register) grep -Fxq register "$LOG" ;;
    esac
done
# A replacement of the original media after bootstrap cannot change the
# executable used for signature verification or for registration.
: >"$LOG"
(export SWAP="$tool"; fresh)
grep -q 'exit 83' "$tool"
grep -Fxq register "$LOG"
[ -z "$(find "$root" -name '.deliver-install.*' -print)" ]
[ -z "$(find "$HOME" "$CODEX_HOME" -mindepth 1 -print)" ]
echo "Deliver 3 installer checks passed"
