#!/usr/bin/env bash
# Preventive markdown gate: lint every STAGED .md file with the same config CI uses
# Canonical rule: bin/orama-system/references/markdown-editing-rule.md (orama-system).
# (.markdownlint-cli2.jsonc, so its ignores apply). Fails closed: if markdownlint-cli2
# is missing the commit is rejected with install instructions, never silently skipped.
# Same script in orama-system and Perpetua-Tools; wired into .githooks/pre-commit.
#
# The linter sees the INDEX, not the worktree: the changed .md blobs plus every tracked
# markdownlint config file (any depth) are materialized from the index (whatever
# GIT_INDEX_FILE points at, so commit-clean's frozen tree) into a temp dir with identical
# relative paths, and the linter runs there. Unstaged edits can neither break nor mask a
# staged commit. The linter's stdout goes to stderr (commit-clean keeps stdout for the SHA).
set -uo pipefail
ROOT="$(git rev-parse --show-toplevel)"
cd "$ROOT" || exit 1

# Collect changed .md blobs: "<blob id> <path>" pairs, regular files only.
BLOBS=()
FILES=()
while IFS= read -r -d '' meta && IFS= read -r -d '' path; do
  meta="${meta#:}"
  # shellcheck disable=SC2086 # intentional split: <old mode> <new mode> <old id> <new id> <status>
  set -- $meta
  new_mode="$2"
  new_id="$4"
  case "$new_mode" in
    100644|100755) ;;
    120000)
      echo "check_markdown_lint: skipping symlink ${path} (not linted)" >&2
      continue
      ;;
    *) continue ;;
  esac
  case "$path" in
    *.md) ;;
    *) continue ;;
  esac
  BLOBS+=("$new_id")
  FILES+=("$path")
done < <(git diff --cached --raw -z --full-index --no-renames --no-ext-diff --diff-filter=ACMRT -- '*.md')
[ "${#FILES[@]}" -eq 0 ] && exit 0

if command -v markdownlint-cli2 >/dev/null 2>&1; then
  LINT=(markdownlint-cli2)
elif command -v npx >/dev/null 2>&1; then
  LINT=(npx --yes markdownlint-cli2@0.17.2)
else
  echo "check_markdown_lint: markdownlint-cli2 not found." >&2
  echo "  install: npm install -g markdownlint-cli2@0.17.2" >&2
  exit 1
fi

SNAP="$(mktemp -d "${TMPDIR:-/tmp}/check_markdown_lint.XXXXXX")" || exit 1
trap 'rm -rf -- "$SNAP"' EXIT

# Write one blob into the snapshot dir at its repo-relative path: materialize <blob id> <path>.
materialize() {
  mkdir -p "$SNAP/$(dirname "$2")" || return 1
  git cat-file blob "$1" >"$SNAP/$2" || return 1
}

i=0
while [ "$i" -lt "${#FILES[@]}" ]; do
  materialize "${BLOBS[$i]}" "${FILES[$i]}" || {
    echo "check_markdown_lint: cannot read staged blob for ${FILES[$i]}" >&2
    exit 1
  }
  i=$((i + 1))
done

# Every tracked markdownlint config (names starting .markdownlint), nested ones included.
while IFS= read -r -d '' entry; do
  cfg_path="${entry#*$'\t'}"
  cfg_meta="${entry%%$'\t'*}"
  case "${cfg_path##*/}" in
    .markdownlint*) ;;
    *) continue ;;
  esac
  # shellcheck disable=SC2086 # intentional split: <mode> <blob id> <stage>
  set -- $cfg_meta
  case "$1" in
    100644|100755) ;;
    *) continue ;;
  esac
  materialize "$2" "$cfg_path" || {
    echo "check_markdown_lint: cannot read staged config ${cfg_path}" >&2
    exit 1
  }
done < <(git ls-files -s -z -- ':(glob)**/.markdownlint*')

if ! (cd "$SNAP" && "${LINT[@]}" "${FILES[@]}") >&2; then
  echo "check_markdown_lint: staged markdown violates the CI lint rules (see above)." >&2
  echo "  Rule of thumb: wrap prose at 100 columns (tables, headings, code are exempt)." >&2
  exit 1
fi
