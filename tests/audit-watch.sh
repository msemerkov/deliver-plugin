# Exercise the real poll loop with local CLI fixtures and no network or delay.
test_pipeline_watch() {
  local dir="$TMPDIR_TEST/watch" script="$ROOT/bin/watch-pipeline.sh"
  local old=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa new="$watch_sha" rc result sha
  mkdir -p "$dir"
  local PATH="$dir:$PATH"
  cat > "$dir/glab" <<'MOCK'
#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")"
[ "$*" = "api projects/:fullpath/merge_requests/42/pipelines" ] || exit 1
poll=$(cat counter)
cat "$poll.json"
echo "$((poll + 1))" > counter
MOCK
  printf '#!/bin/sh\nexit 0\n' > "$dir/sleep"
  printf '#!/bin/sh\necho "$@"\n' > "$dir/gh"
  chmod +x "$dir/glab" "$dir/sleep" "$dir/gh"
  echo 1 > "$dir/counter"
  echo "[{\"id\":1,\"sha\":\"$old\",\"status\":\"success\",\"web_url\":\"old\"}]" > "$dir/1.json"
  jq --arg sha "$new" '. + [{id:2,sha:$sha,status:"running",web_url:"new"}]' "$dir/1.json" > "$dir/2.json"
  jq '.[1].status="failed"' "$dir/2.json" > "$dir/3.json"
  assert_eq "follow-up push waits for new SHA" "2 failed new" "$(bash "$script" gitlab 42 "$new" 1 3)"
  echo 1 > "$dir/counter"
  assert_eq "stale pipeline times out" "timeout: " "$(bash "$script" gitlab 42 "$new" 1 1)"
  jq -n --arg sha "$new" '{mr_id:"42",pushed_sha:$sha}' > "$dir/state.json"
  jq '. + [ (.[1] | .id=3 | .status="success" | .web_url="retry") ]' "$dir/3.json" > "$dir/4.json"
  echo 4 > "$dir/counter"
  result=$(bash "$script" gitlab "$(jq -r .mr_id "$dir/state.json")" "$(jq -r .pushed_sha "$dir/state.json")" 1 1)
  assert_eq "resume selects latest matching pipeline" "3 success retry" "$result"
  for sha in "" abc; do
    rc=0
    bash "$script" gitlab 42 "$sha" 1 1 >/dev/null 2>&1 || rc=$?
    assert_eq "reject absent or abbreviated GitLab SHA" 1 "$rc"
  done
  assert_eq "GitHub arguments unchanged" "pr checks 17 --watch --interval 5" "$(bash "$script" github 17 5 1)"
}
test_pipeline_watch
