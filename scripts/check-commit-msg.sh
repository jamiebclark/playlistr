#!/bin/sh
# Check commit messages follow Conventional Commits (https://www.conventionalcommits.org).
#   scripts/check-commit-msg.sh MSG_FILE      check one message (used by .githooks/commit-msg)
#   scripts/check-commit-msg.sh --range A..B  check every commit in a range (used by CI)

TYPES='feat|fix|docs|style|refactor|perf|test|build|ci|chore|revert'
PATTERN="^($TYPES)(\([a-z0-9._/-]+\))?!?: [^ ].*"
# Merges, git's own revert/fixup subjects pass through.
ALLOWED='^(Merge |Revert "|fixup! |squash! |amend! )'

check_subject() {
    if printf '%s\n' "$1" | grep -Eq "$PATTERN" || printf '%s\n' "$1" | grep -Eq "$ALLOWED"; then
        return 0
    fi
    echo "Not a Conventional Commit: \"$1\"" >&2
    return 1
}

usage_hint() {
    cat >&2 <<HINT

Use:  <type>(<optional scope>): <description>
Types: feat (minor bump), fix / perf (patch), docs style refactor test build ci chore revert (no release).
Breaking change: add "!" after the type/scope, or a "BREAKING CHANGE: ..." footer.
e.g.  feat(ui): add CSV export   fix(ytm): retry removals with stale setVideoIds
HINT
}

if [ "$1" = "--range" ]; then
    status=0
    for sha in $(git rev-list --no-merges "$2"); do
        check_subject "$(git log -1 --format=%s "$sha")" || status=1
    done
    [ $status -eq 0 ] || usage_hint
    exit $status
fi

subject=$(grep -v '^#' "$1" | sed -n '/[^[:space:]]/{p;q;}')
check_subject "$subject" || { usage_hint; exit 1; }
