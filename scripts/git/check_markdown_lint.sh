#!/usr/bin/env bash
# Preventive markdown gate: lint every STAGED .md file with the same config CI uses
# Canonical rule: bin/orama-system/references/markdown-editing-rule.md (orama-system).
# (.markdownlint-cli2.jsonc, so its ignores apply). Fails closed: if markdownlint-cli2
# is missing the commit is rejected with install instructions, never silently skipped.
# Same script in orama-system and Perpetua-Tools; wired into .githooks/pre-commit.
#
# ONE STAGED UNIVERSE. The linter sees the INDEX, not the worktree (whatever GIT_INDEX_FILE points
# at, so commit-clean's frozen tree): the changed .md blobs plus the markdownlint configuration that
# governs them are materialized from the index into a temp dir at identical relative paths, and the
# pinned linter runs there. Unstaged edits can neither break nor mask a staged commit. The linter's
# stdout goes to stderr (commit-clean keeps stdout for the SHA).
#
# The pinned linter (markdownlint-cli2@0.17.2) is the only authority on which files are eligible:
#  * It enumerates the snapshot itself ('**/*.md', --no-globs so a config "globs" entry cannot add
#    files). The snapshot holds nothing but the staged Markdown and its configuration, so almost no
#    staged path is written as a glob: {a,b}.md or [x]/a.md need no escaping, and the linter's own
#    ignore handling (base ignores through its globby enumeration with dot:true, nested config
#    ignores per directory, inline disables) decides what is skipped. There is no second glob engine
#    here. (Handing explicit ':path' literals was rejected: the linter then applies its ignores with
#    micromatch without dot:true, which no longer ignores e.g. .claude/**/SKILL.md.)
#  * The one gap, measured: the linter's walker cannot see a path containing \n, \r, U+2028 or
#    U+2029. Those (and only those) are also handed as escaped static globs, the route CI takes. A
#    path that would need both that route and a character it cannot express is refused outright,
#    as is any path with a backslash (the linter rewrites it to '/' and then cannot open the file).
#  * A recorder rule, injected through --config, writes every path the linter really processed.
#    That set is verified against the staged set exactly: nothing outside it, nothing twice, never
#    more than the linter's own "Linting: N file(s)" count. The staged paths that were not
#    processed (ignored by the config, or disabled inline) are named on stderr.
#  * The count line must be present, well formed and unique, or the gate refuses. One exception: when
#    the staged ROOT options set noProgress (JavaScript truthiness), the linter prints no count. The
#    root options override the gate's --config, so progress cannot be forced back on; the gate then
#    decides from the exit code plus the recorder, which must have loaded (it loads even when every
#    file is ignored) and whose processed set is verified exactly as above. A count that appears
#    anyway is still validated.
#
# The index is copied ONCE at the start and every Git read (the staged blobs here, the configuration in
# markdown_lint_snapshot.py) uses that copy, so a concurrent `git add` cannot pair a document with a
# different version's configuration.
# Configuration dependencies are read from the same index, never from the worktree: for the root and
# every ancestor directory of a staged file, the active .markdownlint-cli2.{jsonc,yaml} and
# .markdownlint.{jsonc,json,yaml,yml} (plus a root package.json that carries a "markdownlint-cli2"
# key, which is handed to the linter as a root .markdownlint-cli2.jsonc so every release honors it) and
# the whole chain of repository-local `extends` files they name. A missing, deleted,
# unmerged or symlinked dependency, an `extends` that leaves the repository (absolute, ~, ../ above
# the root), a package-name `extends`, a cycle, and an executable config (.cjs/.mjs, which the linter
# would execute) are all refused with a message; nothing is guessed. So are a Markdown `extends`
# target that is not staged (the snapshot enumeration would lint it) and the options the snapshot
# cannot honor: an enabled "fix" (it would rewrite throwaway copies) and an enabled "gitignore" (the
# snapshot has no ignore files).
#
# ONE CONFIGURATION READER. Every staged configuration (JSONC, YAML, the package.json key, each
# `extends` dependency) is interpreted before the CLI runs by one reader per syntax, never by a
# pattern per spelling: JSON through the JSON decoder, YAML through a small subset that REFUSES by
# name every form it does not read (anchors, aliases, tags, directives, merge or complex keys, block
# scalars, several documents, tab indentation, multi-line scalars or flow collections, repeated keys).
# The reader decides the option keys, their value types, `extends`, and noProgress. A module-loading
# option (customRules, markdownItPlugins, outputFormatters) is refused whenever the key is PRESENT,
# whatever its value: even `[]` or null replaces the gate's recorder in the linter's option merge.
# The gate-owned recorder injected via --config is the only allowed custom rule.
# The embedded-Python work lives next to this script: markdown_lint_snapshot.py (materialize the
# configuration from the index, verify the linter's account of itself) and markdown_lint_config.py
# (the one configuration reader). This wrapper only drives git, the linter and those two steps.
set -uo pipefail
# Directory of this script, resolved before the cd below, so the Python modules are found next to it.
script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)" || exit 1
ROOT="$(git rev-parse --show-toplevel)"
cd "$ROOT" || exit 1

# Work area: NUL listings captured from git (so a failing git command is seen, which a process
# substitution would hide) and the snapshot dir the linter runs in.
WORK="$(mktemp -d "${TMPDIR:-/tmp}/check_markdown_lint.XXXXXX")" || exit 1
# A relative TMPDIR (it names a directory under the repository root, where this script now is) would
# leave WORK relative, and the linter runs after a cd into SNAP: resolve it once, before anything is
# derived from it, and point the cleanup trap at that same absolute directory.
if ! WORK_ABS="$(cd -- "$WORK" 2>/dev/null && pwd)" || [ -z "$WORK_ABS" ]; then
  rm -rf -- "$WORK"
  echo "check_markdown_lint: cannot resolve the scratch directory ${WORK}; not linting" >&2
  exit 1
fi
WORK="$WORK_ABS"
trap 'rm -rf -- "$WORK"' EXIT
SNAP="$WORK/snap"
mkdir -p "$SNAP" || exit 1

# One frozen index. The pre-commit hook does not freeze the index, so a concurrent `git add` between
# the blob listing below and the configuration read in markdown_lint_snapshot.py could pair a document
# with another version's configuration. Copy the index once (as commit-clean does) and point every
# later Git command, here and in the Python helper, at that private copy. This makes the gate's
# inputs coherent; it does not lock native Git out of later writes.
index_path="$(git rev-parse --git-path index)" || {
  echo "check_markdown_lint: cannot locate the index; not linting" >&2
  exit 1
}
# On Windows Git prints an absolute path with a drive (C:/...), always so in a linked worktree.
# Elsewhere "C:/..." is an ordinary relative path, so the platform decides.
case "$index_path" in
  /*) ;;
  [A-Za-z]:[/\\]*)
    case "${OSTYPE:-}" in
      msys* | cygwin*) ;;
      *) index_path="$PWD/$index_path" ;;
    esac
    ;;
  *) index_path="$PWD/$index_path" ;;
esac
if [ -e "$index_path" ] || [ -L "$index_path" ]; then
  if [ ! -f "$index_path" ] || ! cp -- "$index_path" "$WORK/snapshot-index"; then
    echo "check_markdown_lint: cannot read the index ${index_path}; not linting" >&2
    exit 1
  fi
elif git rev-parse --verify -q HEAD >/dev/null; then
  # A missing index would list no staged Markdown and pass; only an unborn branch may have none.
  echo "check_markdown_lint: the index file is missing (${index_path}); not linting" >&2
  exit 1
fi
export GIT_INDEX_FILE="$WORK/snapshot-index"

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
printf '%s\0' "${FILES[@]}" >"$WORK/staged.z" || exit 1

if command -v markdownlint-cli2 >/dev/null 2>&1; then
  LINT=(markdownlint-cli2)
elif command -v npx >/dev/null 2>&1; then
  LINT=(npx --yes markdownlint-cli2@0.17.2)
elif command -v npx.cmd >/dev/null 2>&1; then
  LINT=(npx.cmd --yes markdownlint-cli2@0.17.2) # a Windows Node without the npx shell script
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

# Materialize the configuration (and the recorder) from the index. See the header for the rules.
python3 -I "$script_dir/markdown_lint_snapshot.py" materialize "$SNAP" "$WORK" || exit 1

LINT_ARGS=()
while IFS= read -r -d '' arg; do
  LINT_ARGS+=("$arg")
done <"$WORK/args.z"
[ "${#LINT_ARGS[@]}" -ge 1 ] || { echo "check_markdown_lint: no linter arguments; not linting" >&2; exit 1; }
LINT_OUT="$WORK/lint.out"
: >"$WORK/linted.z"
(cd "$SNAP" && ORAMA_MDLINT_RECORD="$WORK/linted.z" ORAMA_MDLINT_LOADED="$WORK/recorder.loaded" \
  "${LINT[@]}" --no-globs \
  --config "$WORK/gate.markdownlint-cli2.jsonc" "${LINT_ARGS[@]}") >"$LINT_OUT" 2>&1
lint_rc=$?
cat -- "$LINT_OUT" >&2
if [ "$lint_rc" -ne 0 ]; then
  echo "check_markdown_lint: staged markdown violates the CI lint rules (see above)." >&2
  echo "  Rule of thumb: wrap prose at 100 columns (tables, headings, code are exempt)." >&2
  exit 1
fi

# Verify what the linter says it did against what was staged. Fails closed on a missing, malformed,
# repeated or impossible count line, on a processed path that was not staged, and on a duplicate.
python3 -I "$script_dir/markdown_lint_snapshot.py" verify "$SNAP" "$WORK" || exit 1

# Account for every skipped path: lint once more with all configuration removed and inline
# configuration off. A path that run processes was excluded by configuration; one it still skips is
# an eligible file the linter missed. Exit status and output of this run do not matter.
if [ -s "$WORK/skipped.z" ]; then
  python3 -I "$script_dir/markdown_lint_snapshot.py" unconfigure "$SNAP" "$WORK" || exit 1
  : >"$WORK/linted2.z"
  (cd "$SNAP" && ORAMA_MDLINT_RECORD="$WORK/linted2.z" ORAMA_MDLINT_LOADED="$WORK/recorder2.loaded" \
    "${LINT[@]}" --no-globs \
    --config "$WORK/gate.markdownlint-cli2.jsonc" "${LINT_ARGS[@]}") >"$WORK/lint2.out" 2>&1 || :
  python3 -I "$script_dir/markdown_lint_snapshot.py" classify "$SNAP" "$WORK" || exit 1
fi
