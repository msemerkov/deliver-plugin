#!/bin/sh
# Deliver 3 offline installer. The operator obtains both pins independently.
set -eu
umask 077

usage() {
    /bin/cat <<'EOF'
Usage: scripts/install.sh --updater PATH --updater-sha256 HEX --store ABS_DIR
       --bundle PATH [--kit PATH --kit-sha256 HEX]
       [--target all|claude|codex|kimi-code|antigravity] [--chat-approvals]

Use a trusted copy of this script. Obtain lowercase SHA-256 pins independently.
For first use supply the kit and its pin, with a new store under a private
directory. For subsequent updates omit both kit arguments. Keep the store
outside the project. Inputs are local files. Default target is all.
--chat-approvals applies to Codex only. Check hook trust in the client.
EOF
}

fail() {
    printf 'deliver install: %s\n' "$1" >&2
    exit 1
}

check_pin() {
    case "$1" in *[!0-9a-f]*) fail "Invalid $2 SHA-256" ;; esac
    [ "${#1}" = 64 ] || fail "Expected a trusted $2 SHA-256 (64 lowercase hex digits)"
}

check_file() {
    [ -f "$1" ] && [ ! -L "$1" ] && [ -r "$1" ] || fail "Expected a readable regular file for $2"
}

target=all
chat=0
store=
updater=
updater_pin=
kit=
kit_pin=
bundle=
seen=' '
while [ "$#" -gt 0 ]; do
    option=$1
    shift
    case "$option" in
        -h|--help) usage; exit 0 ;;
        -t) option=--target ;;
        --target|--store|--updater|--updater-sha256|--kit|--kit-sha256|--bundle|--chat-approvals) ;;
        *) fail "Unknown option $option. See --help" ;;
    esac
    case "$seen" in *" $option "*) fail "Duplicate option $option" ;; esac
    seen="$seen$option "
    if [ "$option" = --chat-approvals ]; then
        chat=1
        continue
    fi
    [ -n "${1:-}" ] || fail "Missing value for $option"
    case "$option" in
        --target) target=$1 ;;
        --store) store=$1 ;;
        --updater) updater=$1 ;;
        --updater-sha256) updater_pin=$1 ;;
        --kit) kit=$1 ;;
        --kit-sha256) kit_pin=$1 ;;
        --bundle) bundle=$1 ;;
    esac
    shift
done

case "$target" in
    kimi) target=kimi-code ;;
    all|claude|codex|kimi-code|antigravity) ;;
    *) fail "Unknown target $target" ;;
esac
case "$target:$chat" in
    all:*|codex:*|*:0) ;;
    *) fail "--chat-approvals requires codex or all" ;;
esac
case "$store" in
    */|*/.|*/..|*/./*|*/../*|*//*) fail "Use a normalized absolute --store path" ;;
    /*) ;;
    *) fail "An absolute --store path is required" ;;
esac
[ ! -L "$store" ] || fail "The store cannot be a symbolic link"
check_file "$updater" --updater
check_pin "$updater_pin" updater
check_file "$bundle" --bundle
if [ -n "$kit$kit_pin" ]; then
    check_file "$kit" --kit
    check_pin "$kit_pin" kit
    [ ! -e "$store" ] || fail "Store exists. For updates omit both kit arguments"
fi

# Execute only the exact bytes verified, even if the original media changes.
# Keep the snapshot private and on the same filesystem as the native versions.
parent=${store%/*}
stage=$(/usr/bin/mktemp -d "$parent/.deliver-install.XXXXXXXX") || fail "Cannot stage updater in store parent"
tool=$stage/deliver-update
cleanup() {
    /bin/rm -f "$tool"
    /bin/rmdir "$stage"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
/bin/cat <"$updater" >"$tool"
if [ -x /usr/bin/sha256sum ]; then
    checksum=$(/usr/bin/sha256sum <"$tool")
elif [ -x /usr/bin/shasum ]; then
    checksum=$(/usr/bin/shasum -a 256 <"$tool")
else
    fail "A system SHA-256 verifier is required"
fi
[ "${checksum%% *}" = "$updater_pin" ] || fail "Updater SHA-256 mismatch"
/bin/chmod 500 "$tool"

if [ -n "$kit" ]; then
    "$tool" bootstrap "$store" "$kit" "$kit_pin"
fi
release=$("$tool" install "$store" "$bundle")
[ -n "$release" ] || fail "No verified release selected"
set -- register "$store" "$target"
if [ "$chat" = 1 ]; then set -- "$@" --chat-approvals; fi
if ! DELIVER_EXPECTED_RELEASE="$release" "$tool" "$@"; then
    fail "Release installed but registration failed. Inspect the error, then retry register with the verified updater"
fi
