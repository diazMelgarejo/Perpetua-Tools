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
#
# Paths are handled literally: git's NUL-separated output is parsed record by record (a truncated
# stream fails the gate), the parent directory is derived with parameter expansion (a name that
# ends in a newline survives, unlike command substitution), glob metacharacters are escaped before
# a path reaches the linter, and the linter's own "Linting: N file(s)" line is compared with the
# number of staged files so that linting fewer files than were staged is never a pass.
set -uo pipefail
ROOT="$(git rev-parse --show-toplevel)"
cd "$ROOT" || exit 1

# Work area: NUL listings captured from git (so a failing git command is seen, which a process
# substitution would hide) and the snapshot dir the linter runs in.
WORK="$(mktemp -d "${TMPDIR:-/tmp}/check_markdown_lint.XXXXXX")" || exit 1
trap 'rm -rf -- "$WORK"' EXIT
SNAP="$WORK/snap"
mkdir -p "$SNAP" || exit 1

# Collect changed .md blobs: "<blob id> <path>" pairs, regular files only. An empty successful
# diff is a pass; a failing diff (for example an unreadable diff.orderFile) fails the gate.
git diff --cached --raw -z --no-abbrev --no-renames --no-ext-diff --diff-filter=ACMRT -- '*.md' >"$WORK/diff.z"
diff_rc=$?
if [ "$diff_rc" -ne 0 ]; then
  echo "check_markdown_lint: git diff could not list the staged Markdown (exit ${diff_rc}); not linting" >&2
  exit 1
fi
# Report a malformed NUL stream from git and stop (never lint a partial list).
malformed() {
  echo "check_markdown_lint: malformed git diff output (${1}); not linting" >&2
  exit 1
}
BLOBS=()
FILES=()
meta=""
while IFS= read -r -d '' meta; do
  IFS= read -r -d '' path || malformed "metadata without a path"
  meta="${meta#:}"
  # shellcheck disable=SC2086 # intentional split: <old mode> <new mode> <old id> <new id> <status>
  set -- $meta
  [ "$#" -eq 5 ] || malformed "unexpected metadata fields"
  new_mode="$2"
  new_id="$4"
  case "$new_id" in
    "" | *[!0-9a-f]*) malformed "object id is not hexadecimal" ;;
  esac
  [ "${#new_id}" -ge 40 ] || malformed "object id is abbreviated"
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
  meta=""
done <"$WORK/diff.z"
[ -z "$meta" ] || malformed "unterminated record"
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

# Write one blob into the snapshot dir at its repo-relative path: materialize <blob id> <path>.
# The parent comes from parameter expansion, not dirname inside $(...), which would drop a
# trailing newline of the last directory component.
materialize() {
  local dir="."
  [[ "$2" == */* ]] && dir="${2%/*}"
  mkdir -p -- "$SNAP/$dir" || return 1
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

git ls-files -s -z -- ':(glob)**/.markdownlint*' >"$WORK/cfg.z"
cfg_rc=$?
if [ "$cfg_rc" -ne 0 ]; then
  echo "check_markdown_lint: git ls-files could not list the markdownlint configs (exit ${cfg_rc}); not linting" >&2
  exit 1
fi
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
done <"$WORK/cfg.z"

# Escape the glob metacharacters of one path into ESC (the linter takes globs, we want the path).
glob_escape() {
  local in="$1" c i=0
  ESC=""
  while [ "$i" -lt "${#in}" ]; do
    c="${in:$i:1}"
    case "$c" in
      '\\'|'*'|'?'|'['|']'|'{'|'}'|'('|')') ESC="${ESC}\\${c}" ;;
      *) ESC="${ESC}${c}" ;;
    esac
    i=$((i + 1))
  done
}

# A path that starts with "-", "!", "#", "@" or "+" would read as an option, a negation, a comment
# or an extglob prefix: hand it over as ./path. (Backslash-escaping "!", "@" and "+" is wrong:
# the linter turns "\@x.md" into "/@x.md" and misses the file.)
LINT_ARGS=()
for f in "${FILES[@]}"; do
  glob_escape "$f"
  case "$f" in
    -*|'!'*|'#'*|'@'*|'+'*) LINT_ARGS+=("./$ESC") ;;
    *) LINT_ARGS+=("$ESC") ;;
  esac
done
LINT_OUT="$WORK/lint.out"
(cd "$SNAP" && "${LINT[@]}" "${LINT_ARGS[@]}") >"$LINT_OUT" 2>&1
lint_rc=$?
cat -- "$LINT_OUT" >&2
if [ "$lint_rc" -ne 0 ]; then
  echo "check_markdown_lint: staged markdown violates the CI lint rules (see above)." >&2
  echo "  Rule of thumb: wrap prose at 100 columns (tables, headings, code are exempt)." >&2
  exit 1
fi
# The linter says how many files it processed ("Linting: N file(s)" / "Linting: N files"). Fewer
# than the staged count means a path was silently not matched (for example one the glob engine
# cannot express): fail closed. A linter that prints no such line cannot be checked this way.
linted="$(sed -n 's/^Linting: \([0-9][0-9]*\) file.*/\1/p' "$LINT_OUT")"
sed_rc=$?
if [ "$sed_rc" -ne 0 ]; then
  echo "check_markdown_lint: cannot read the linter output; not trusting the result" >&2
  exit 1
fi
if [ -n "$linted" ] && [ "$linted" -ne "${#FILES[@]}" ]; then
  echo "check_markdown_lint: linted ${linted} of ${#FILES[@]} staged Markdown file(s); a path was not matched, refusing" >&2
  exit 1
fi
