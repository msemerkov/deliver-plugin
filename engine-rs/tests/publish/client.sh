#!/bin/sh
# POSIX fixture for local Git and static forge responses. No network tools in PATH.
set -eu
tools=${0%/*}
tool=${0##*/}
fault() {
    if [ "${DELIVER_TEST_PUBLICATION_FAULT-}" = "$1" ]; then
        kill -KILL "$PPID"
        exit 1
    fi
}
write() {
    printf '%s\n' "$1" >> "$tools/writes"
    fault "before-$1"
}
if [ "$tool" = git ]; then
    case "$1" in
        commit|push) write "$1"; "$REAL_GIT" "$@"; fault "$1"; exit 0 ;;
        ls-remote)
            "$REAL_GIT" "$@"
            if [ -f "$tools/switch" ] && [ -f "$tools/reads" ]; then
                "$REAL_GIT" remote set-url origin "$HOME/other.git"
            fi
            exit 0 ;;
        *) exec "$REAL_GIT" "$@" ;;
    esac
fi
tools=${0%/*}
sha=$("$REAL_GIT" rev-parse HEAD)
{
    printf '%s' "$tool"
    printf '\t%s' "$@"
    printf '\n'
} >> "$tools/reads"
if [ -f "$tools/override" ]; then
    IFS= read -r reply < "$tools/override"
    printf '%s\n' "$reply"
    exit 0
fi
created=$tools/created
if [ "$2" = create ]; then
    write request
    [ ! -f "$created" ]
    while [ "$1" != --label ]; do shift; done
    printf '%s\n' "$2" > "$created"
    fault request
    if [ -f "$tools/lost" ]; then
        printf 'HTTP 503\n' >&2
        exit 1
    fi
    exit 0
fi
for last in "$@"; do :; done
case "$tool:$last" in
    gh:number,headRefOid,isCrossRepository)
        if [ -f "$created" ]; then
            printf '[{"number":42,"headRefOid":"%s","isCrossRepository":false}]\n' "$sha"
        else printf '[]\n'; fi ;;
    glab:*merge_requests\?*)
        if [ -f "$created" ]; then
            printf '[{"iid":42,"sha":"%s","source_project_id":1,"target_project_id":1}]\n' "$sha"
        else printf '[]\n'; fi ;;
    glab:*/pipelines\?*) printf '[]\n' ;;
    gh:headRefOid,labels|glab:*/42)
        IFS= read -r labels < "$created"
        case "$labels" in
            "gate-change,team one") gh='[{"name":"gate-change"},{"name":"team one"}]'; gl='["gate-change","team one"]' ;;
            gate-change) gh='[{"name":"gate-change"}]'; gl='["gate-change"]' ;;
            *) exit 2 ;;
        esac
        if [ "$tool" = gh ]; then
            fault verified
            printf '{"headRefOid":"%s","labels":%s}\n' "$sha" "$gh"
        else
            printf '{"sha":"%s","target_branch":"main","labels":%s}\n' "$sha" "$gl"
        fi ;;
    gh:headRefOid,statusCheckRollup,state,mergedAt) printf '{"headRefOid":"%s","state":"OPEN","statusCheckRollup":[]}\n' "$sha" ;;
    *) exit 2 ;;
esac
