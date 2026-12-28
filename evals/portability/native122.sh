#!/usr/bin/env bash
# Run in a freshly unpacked, verified kit on an offline target.
set -euo pipefail
cd "$(dirname "$0")"
target=$(cat target)
actual=$(uname -sm)
echo "expected=$target actual=$actual uid=$(id -u)"
[[ "$target" == "$actual" && $(id -u) != 0 ]] || exit 4
case "$actual" in
  Darwin*)
    # An Intel slice under Rosetta also reports x86_64.
    if [[ $(/usr/sbin/sysctl -in sysctl.proc_translated) == 1 ]]; then exit 4; fi
    if [[ $actual == 'Darwin x86_64' && $(/usr/sbin/sysctl -in hw.optional.arm64) == 1 ]]; then exit 4; fi
    case " $(id -Gn) " in *" admin "*) exit 4 ;; esac
    /usr/bin/sw_vers
    ;;
  'Linux x86_64') uname -r ;;
  *) exit 4 ;;
esac
for tool in git jq bash; do
  command -v "$tool"
  "$tool" --version
done
# Restrict the harness itself to a disposable environment. lifecycle.sh further
# limits the installed components to a separate allowlist of commands.
exec env -i HOME="$PWD" TMPDIR="$PWD" PATH="$PATH" bash lifecycle.sh
