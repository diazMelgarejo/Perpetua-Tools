#!/usr/bin/env bash
# Mandatory pre-commit gate: fail unless the index has a real delta vs HEAD.
# Run AFTER git add and BEFORE commit-clean.sh.
# Canonical rule: docs/wiki/12-cursor-cloud-commit-attribution.md (orama-system).
set -euo pipefail

# Print the command synopsis for --help and argument errors.
usage() {
  cat <<'EOF'
Usage: scripts/git/verify-staged-for-commit.sh [--amend] [--allow-empty] [--base <oid>]

Mandatory agent sequence (never skip steps):
  1. git add <paths>              # commit-clean NEVER stages for you
  2. bash scripts/git/verify-staged-for-commit.sh
  3. bash scripts/git/commit-clean.sh -m "type(scope): summary"

Fails when:
  - nothing is staged (unless --amend for message-only amend)
  - staged index would produce the same tree as HEAD (empty commit)

Options:
  --amend         Allow message-only amend (staged tree may match HEAD)
  --allow-empty   Rare escape hatch for intentional empty commits
  --base <oid>    Compare the index with this commit or tree instead of the live HEAD
                  (commit-clean.sh passes its recorded tip, or the empty tree on an unborn
                  branch). Without --base the behaviour is exactly the live-HEAD comparison.

Prints git diff --cached --stat on success.
EOF
}

allow_empty="${COMMIT_CLEAN_ALLOW_EMPTY:-0}"
amend=0
base=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --allow-empty)
      allow_empty=1
      shift
      ;;
    --amend)
      amend=1
      shift
      ;;
    --base)
      [[ $# -ge 2 && -n "$2" ]] || {
        echo "error: --base needs an object id" >&2
        exit 1
      }
      base="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "error: unknown argument: $1" >&2
      usage
      exit 1
      ;;
  esac
done

repo_root="$(git rev-parse --show-toplevel 2>/dev/null)" || {
  echo "error: not inside a git repository" >&2
  exit 1
}
cd "$repo_root"

# Print the required add -> verify -> commit-clean sequence to stderr after a refusal.
mandatory_sequence() {
  cat >&2 <<'EOF'

MANDATORY sequence (agents — do not skip or reorder):
  1. git add <paths>              # commit-clean NEVER stages for you
  2. bash scripts/git/verify-staged-for-commit.sh
  3. bash scripts/git/commit-clean.sh -m "type(scope): summary"

Before step 3, confirm: git diff --cached --stat is non-empty.
EOF
}

# The comparison point: the live HEAD, or the explicit --base. diff_base is empty for HEAD (git's
# default) and holds the base otherwise; ${diff_base[@]+...} keeps an empty array safe on bash 3.2.
head_tree=""
diff_base=()
if [[ -n "$base" ]]; then
  if ! head_tree="$(git rev-parse --verify -q "${base}^{tree}" 2>/dev/null)" || [[ -z "$head_tree" ]]; then
    echo "error: --base ${base} is not a commit or tree in this repository" >&2
    exit 1
  fi
  # "--" ends the revisions: a file named exactly like the base id must never read as a path.
  diff_base=("$head_tree" --)
elif git rev-parse HEAD >/dev/null 2>&1; then
  head_tree="$(git rev-parse HEAD^{tree})"
fi

# Exit 0 = no difference, 1 = a difference; anything else is a Git error (for example 128 for an
# unreadable index) and must never be read as "nothing staged" or as "something staged".
quiet_rc=0
git diff --cached --quiet ${diff_base[@]+"${diff_base[@]}"} || quiet_rc=$?
if [[ "$quiet_rc" -gt 1 ]]; then
  echo "error: git diff --cached failed (exit ${quiet_rc}); cannot tell what is staged" >&2
  exit 1
fi
if [[ "$quiet_rc" -eq 0 ]]; then
  if [[ "$amend" -eq 1 ]]; then
    echo "verify-staged-for-commit: amend with no staged file changes (message-only)" >&2
    exit 0
  fi
  echo "error: nothing staged to commit" >&2
  mandatory_sequence
  if ! git diff --quiet 2>/dev/null; then
    echo "" >&2
    echo "Unstaged edits exist (NOT included unless you git add them):" >&2
    git status --short >&2
  fi
  exit 1
fi

index_tree="$(git write-tree)"
if [[ "$allow_empty" -eq 0 && "$amend" -eq 0 && -n "$head_tree" && "$index_tree" == "$head_tree" ]]; then
  echo "error: staged index matches HEAD tree — would create an empty commit" >&2
  echo "hint: run git add on the paths you intend to commit" >&2
  mandatory_sequence
  git diff --cached --stat ${diff_base[@]+"${diff_base[@]}"} >&2
  exit 1
fi

echo "verify-staged-for-commit: OK — staged changes:" >&2
git diff --cached --stat ${diff_base[@]+"${diff_base[@]}"} >&2
