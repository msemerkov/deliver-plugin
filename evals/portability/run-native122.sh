#!/bin/bash
# One fresh guest or one fresh local Docker container per invocation.
set -euo pipefail
export LC_ALL=C
here=$(cd "$(dirname "$0")" && pwd -P)
target=${1:?target}
archive=${2:?kit}
instance=${3:?fresh instance ID}
image=${4:?base image ID}
out=${5:?new log path}
[[ $instance =~ ^[a-zA-Z0-9._-]+$ && $image =~ ^[a-zA-Z0-9._:-]+$ ]] || exit 4
umask 077
set -C
exec > "$out" 2>&1
set +C
trap 'echo "exit=$?"' EXIT
reject() { echo "$*" >&2; exit 4; }
case "$target" in
  darwin-arm64) expected="Darwin arm64" ;;
  darwin-x86_64) expected="Darwin x86_64" ;;
  linux-x86_64) expected="Linux x86_64" ;;
  *) reject "unknown target" ;;
esac
name=deliver-122-$target
actual=$(uname -sm)
echo "target=$target instance=$instance image=$image"
echo "host=$actual"
[[ $expected == "$actual" && $(id -u) != 0 ]] || reject "wrong architecture, OS or user"
tmp=$(mktemp -d)
trap 'rc=$?; rm -rf "$tmp"; echo "exit=$rc"' EXIT
cp "$archive" "$tmp/$name.tar"
cd "$tmp"
digest=$(awk -v kit="$name.tar" '$2==kit {print $1}' "$here/native122.sha256")
[[ $digest =~ ^[a-f0-9]{64}$ ]] || reject "missing or ambiguous checksum"
if [[ $actual == Linux* ]]; then
  sum=$(sha256sum "$name.tar")
else
  sum=$(shasum -a 256 "$name.tar")
fi
[[ ${sum%% *} == "$digest" ]] || reject "checksum mismatch"
echo "sha256=$digest"
if [[ $actual == Linux* ]]; then
  [[ $image =~ ^sha256:[a-f0-9]{64}$ ]] || reject "use a pinned image ID"
  unset DOCKER_CONTEXT DOCKER_HOST
  engine=(docker --host unix:///var/run/docker.sock)
  [[ $("${engine[@]}" info --format '{{.OSType}}/{{.Architecture}}') == linux/x86_64 ]] || reject "wrong Docker host"
  [[ $("${engine[@]}" image inspect --format '{{.Os}}/{{.Architecture}}' "$image") == linux/amd64 ]] || reject "wrong image"
  echo "isolation=local-docker-none"
  "${engine[@]}" run --rm -i --pull=never --network none --read-only --cap-drop ALL \
    --security-opt no-new-privileges --tmpfs /tmp:exec,mode=1777 "$image" \
    sh -ec 'tar -xf - && bash deliver-122-linux-x86_64/native122.sh' < "$name.tar"
else
  case " $(id -Gn) " in *" admin "*) reject "admin account" ;; esac
  [[ $(/usr/sbin/sysctl -in sysctl.proc_translated) != 1 ]] || reject "Rosetta"
  [[ ! -d /Library/Developer/CommandLineTools && ! -d /Applications/Xcode.app ]] || reject "developer tools installed"
  echo "isolation=mac-sandbox"
  /usr/bin/sandbox-exec -D ROOT="$(pwd -P)" -p '
    (version 1)(allow default)(deny network*)
    (deny file-write*)(allow file-write* (subpath (param "ROOT")) (literal "/dev/null"))
  ' /bin/bash -ec 'tar -xf "$1.tar" && bash "$1/native122.sh"' _ "$name"
fi
