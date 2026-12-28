#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
target=${1:?expected mac, intel, amd64 or arm64}
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
python3 -B prepare122.py "$target" "$tmp"
case "$target" in
  mac|intel)
    if [[ $target == intel ]]; then
      # On Apple Silicon /usr/bin/git dispatches through an arm64-only libxcrun.
      export PATH="/Library/Developer/CommandLineTools/usr/bin:$PATH"
      file "$tmp/reader"
    fi
    cd "$tmp"
    sandbox-exec -D ROOT="$(pwd -P)" -p '
      (version 1)(allow default)(deny network*)
      (deny file-write*)(allow file-write* (subpath (param "ROOT")) (literal "/dev/null"))
      (deny process-exec (regex #"^/(usr|opt|Library|Users)/.*/(python[0-9.]*|pip[0-9.]*|cargo|rustc|clang|gcc|cc|brew|sudo)$"))
    ' /bin/bash -ec '
      if /usr/bin/python3 -V >/dev/null 2>&1; then exit 1; fi
      exec /bin/bash lifecycle.sh' ;;
  amd64|arm64)
    docker build --network none --platform "linux/$target" --build-arg "ARCH=$target" \
      -t "deliver-122:$target" - < Dockerfile.122
    COPYFILE_DISABLE=1 tar -cf - -C "$tmp" reader current.tar.gz previous.tar.gz lifecycle.sh |
      docker run -i --rm --platform "linux/$target" --pull=never --network none --cap-drop ALL \
        --security-opt no-new-privileges --read-only --tmpfs /tmp:exec,mode=1777 "deliver-122:$target" \
        sh -ec 'tar -xf - && bash lifecycle.sh' ;;
  *) exit 2 ;;
esac
