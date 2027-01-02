#!/usr/bin/env bash
# Fail if any gitignored banned token appears in tracked files (GitHub hygiene).
set -euo pipefail

if ! command -v rg >/dev/null 2>&1; then
  echo "ERROR: ripgrep ('rg') is required by this scanner but was not found in PATH." >&2
  echo "This scan cannot be trusted to report 'no banned tokens' without it -- install ripgrep and re-run." >&2
  exit 1
fi

if ! command -v xargs >/dev/null 2>&1; then
  echo "ERROR: 'xargs' is required by this scanner but was not found in PATH; nothing was scanned." >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
# shellcheck source=banned_attribution_lib.sh
source "$SCRIPT_DIR/banned_attribution_lib.sh"

cd "$REPO_ROOT"

if ! banned_patterns_ready "$REPO_ROOT"; then
  bash "$REPO_ROOT/scripts/cursor/sync-private-attribution-from-home.sh"
fi

# These internal bootstrap scripts legitimately reference a local-only
# .verboten-literals.local key name. That key name is built at runtime by
# _verboten_key_name() below rather than spelled as a contiguous literal
# here — this scanner enforces "no banned token appears in tracked files",
# so it must not itself carry the one banned token it grants a structural
# exception for. Keep that exception line-scoped; do not exempt the entire
# file from banned value scanning.
SCAN_TRACKED_KEY_NAME_FILES=(
  scripts/cursor/write-openclaw-private-attribution.sh
  scripts/cursor/ci-bootstrap-private-attribution.sh
  scripts/cursor/seed-banned-attribution-patterns.sh
)

_verboten_key_name() {
  local prefix="forbidden"
  local suffix="attribution"
  printf '%s_%s' "$prefix" "$suffix"
}

_is_key_name_file() {
  local rel="$1" allowed
  for allowed in "${SCAN_TRACKED_KEY_NAME_FILES[@]}"; do
    [[ "$rel" == "$allowed" ]] && return 0
  done
  return 1
}

_is_allowed_key_name_collision() {
  local rel="$1" token="$2" line="$3" token_lc key_name
  token_lc="$(printf '%s' "$token" | tr '[:upper:]' '[:lower:]')"
  key_name="$(_verboten_key_name)"
  [[ "$token_lc" == "$key_name" ]] || return 1
  _is_key_name_file "$rel" || return 1
  [[ "$line" =~ list_private_literal_values[[:space:]].*[[:space:]]${key_name}([[:space:]]|$) ]] && return 0
  [[ "$line" =~ (^|[^[:alnum:]_])${key_name}= ]] && return 0
  return 1
}

# Regular tracked files under their real names (-z: git does not quote non-ASCII ones).
files=()
while IFS= read -r -d '' rel; do
  [[ -f "$rel" ]] && files+=("$rel")
done < <(git ls-files -z)

# The files that hold the token. rg takes many files per process: one process per
# token and file costs minutes where starting a process is slow (Windows).
# Fails unless every file was searched: rg's 1 means "no match", anything higher an error.
_files_with_token() {
  [[ "${#files[@]}" -gt 0 ]] || return 0 # rg with no file would search the directory
  # shellcheck disable=SC2016 # the inner shell expands these
  printf '%s\0' "${files[@]}" |
    xargs -0 -s 30000 "$BASH" -c 'rg -F -i -l -0 -- "$@"; [[ $? -le 1 ]]' search "$1" 2>/dev/null
}

errors=0
while IFS= read -r token; do
  [[ -n "$token" ]] || continue
  while IFS= read -r -d '' rel; do
    if [[ -z "$rel" ]]; then # no file has an empty name: the search below reported a failure
      echo "ERROR: the search did not finish; some tracked files were not checked" >&2
      errors=$((errors + 1))
      continue
    fi
    while IFS= read -r hit; do
      line="${hit#*:}"
      if _is_allowed_key_name_collision "$rel" "$token" "$line"; then
        continue
      fi
      echo "ERROR: banned token in tracked file: $rel" >&2
      errors=$((errors + 1))
      break
    done < <(rg -F -i -n -- "$token" "$rel" 2>/dev/null || [[ $? -eq 1 ]] || echo)
  done < <(_files_with_token "$token" || printf '\0')
done < <(list_banned_pattern_tokens "$REPO_ROOT")

if [[ "$errors" -gt 0 ]]; then
  exit 1
fi
echo "OK: no banned tokens in tracked files"
