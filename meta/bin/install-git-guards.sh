#!/usr/bin/env bash
# Points the superrepo and every submodule, nested ones included, at meta/bin/githooks
# via core.hooksPath, so the pre-commit guard applies everywhere. Idempotent. In a clone
# that already uses the guards, wsgit-status re-runs it at every session start, so a new
# or nested submodule needs nothing by hand. See CONVENTIONS.md §9.
set -uo pipefail

_self="$(readlink -f "${BASH_SOURCE[0]}")"
WS="${WSGIT_ROOT:-$(cd "$(dirname "$_self")/../.." && pwd)}"
HOOKS="$WS/meta/bin/githooks"
DRY=false
[ "${1:-}" = "--dry-run" ] && DRY=true

[ -x "$HOOKS/pre-commit" ] || { echo "error: $HOOKS/pre-commit missing or not executable" >&2; exit 1; }

set_one() {
  local repo="$1" label="$2" cur
  cur=$(git -C "$repo" config --local --get core.hooksPath 2>/dev/null || true)
  if [ "$cur" = "$HOOKS" ]; then echo "  ok       $label"; return; fi
  if $DRY; then echo "  would set $label"; return; fi
  git -C "$repo" config --local core.hooksPath "$HOOKS" && echo "  set      $label"
}

echo "hooks dir: $HOOKS"
set_one "$WS" "(superrepo)"

n=0
# A nested submodule (a submodule of a submodule) is listed in its parent's .gitmodules,
# not the superrepo's: walk each checked-out repo's own file.
walk() {
  local repo="$1" prefix="$2" sm
  [ -f "$repo/.gitmodules" ] || return 0
  while read -r sm; do
    [ -n "$sm" ] || continue
    [ -e "$repo/$sm/.git" ] || { echo "  skip     $prefix$sm (not checked out)"; continue; }
    set_one "$repo/$sm" "$prefix$sm"
    n=$((n+1))
    walk "$repo/$sm" "$prefix$sm/"
  done < <(git config --file "$repo/.gitmodules" --get-regexp '^submodule\..*\.path$' 2>/dev/null | awk '{print $2}' | sort)
}
walk "$WS" ""

echo "submodules processed: $n"
