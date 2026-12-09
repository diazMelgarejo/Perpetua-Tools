#!/usr/bin/env bash
# Create a commit without running git commit hooks (avoids Cursor co-author injection).
# Before commit-tree it runs the same gates as pre-commit; each names its canonical rule:
#   verify-staged-for-commit.sh  docs/wiki/12-cursor-cloud-commit-attribution.md
#   private_literal_gate.py      docs/wiki/08-git-hygiene-and-branching.md
#   check_markdown_lint.sh       bin/orama-system/references/markdown-editing-rule.md
#   check_bash32_compat.py       bin/orama-system/skills/git-history-surgery/references/bash-32-git-script-portability.md
#   scripts/hooks/run_gates.sh   (Perpetua-Tools only) see that dispatcher's gate table
set -euo pipefail

# Print the synopsis and the mandatory add -> verify -> commit-clean sequence.
usage() {
  cat <<'EOF'
Usage: scripts/git/commit-clean.sh -m "message" [--amend] [--allow-empty] [--dry-run]

MANDATORY sequence (agents — never skip or reorder):
  1. git add <paths>              # this script NEVER stages for you
  2. bash scripts/git/verify-staged-for-commit.sh
  3. bash scripts/git/commit-clean.sh -m "type(scope): summary"

Unstaged edits are preserved but are NOT included in the commit.
Uses git commit-tree so Cursor commit-msg hooks never run.

During an in-progress merge (MERGE_HEAD present), parent lineage is preserved
automatically: HEAD is the first parent and every SHA listed in MERGE_HEAD is
added as an additional parent (two-parent merges and N-way octopus merges).

Options:
  --amend         Replace HEAD (its parents are kept; message-only amend allowed)
  --allow-empty   Allow intentional empty commits (rare)
  --dry-run       Verify and print summary; do not update the branch

Environment overrides: GIT_AUTHOR_NAME, GIT_AUTHOR_EMAIL, COMMIT_CLEAN_ALLOW_EMPTY=1
EOF
}

repo_root="$(git rev-parse --show-toplevel 2>/dev/null)" || {
  echo "error: not inside a git repository" >&2
  exit 1
}
cd "$repo_root"
SCRIPT_DIR="$repo_root/scripts/git"
# shellcheck source=banned_attribution_lib.sh
source "$SCRIPT_DIR/banned_attribution_lib.sh"

message=""
amend=0
allow_empty="${COMMIT_CLEAN_ALLOW_EMPTY:-0}"
dry_run=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    -m)
      message="${2:-}"
      shift 2
      ;;
    --amend)
      amend=1
      shift
      ;;
    --allow-empty)
      allow_empty=1
      shift
      ;;
    --dry-run)
      dry_run=1
      shift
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

[[ -n "$message" ]] || {
  echo "error: -m message is required" >&2
  usage
  exit 1
}

author_name="${GIT_AUTHOR_NAME:-$(git config user.name)}"
author_email="${GIT_AUTHOR_EMAIL:-$(git config user.email)}"
[[ -n "$author_name" && -n "$author_email" ]] || {
  echo "error: configure user.name and user.email or set GIT_AUTHOR_*" >&2
  exit 1
}
author_email_lc="$(printf '%s' "$author_email" | tr '[:upper:]' '[:lower:]')"
# Succeed when the author email's domain is a well-known AI or vendor domain: author_domain_ok <email>.
author_domain_ok() {
  local email_lc="$1"
  local domain="${email_lc#*@}"
  [[ -z "$domain" || "$domain" == "$email_lc" ]] && return 1
  case "$domain" in
    openai.com|*.openai.com|anthropic.com|*.anthropic.com|cursor.com|*.cursor.com|cursor.sh|*.cursor.sh|google.com|*.google.com|google.dev|*.google.dev|github.com|*.github.com|microsoft.com|*.microsoft.com|azure.com|*.azure.com|perplexity.ai|*.perplexity.ai|x.ai|*.x.ai)
      return 0
      ;;
  esac
  return 1
}
case "$author_email_lc" in
  diazmelgarejo@gmail.com|lawrence@cyre.me|codex@openai.com|cline@local.invalid)
    ;;
  *)
    if ! private_owner_email_ok "$author_email_lc" "$repo_root" && ! author_domain_ok "$author_email_lc"; then
      echo "error: commit author email must be one of the approved owner emails, codex@openai.com, cline@local.invalid, or a well-known AI/vendor domain" >&2
      exit 1
    fi
    ;;
esac


# --- Snapshot ---------------------------------------------------------------------------------
# One snapshot, taken before any check: {ref name or detached, tip, frozen tree, MERGE_HEAD bytes}.
# Every gate then reads only that snapshot (a private index built from the frozen tree, and the
# recorded tip as the explicit base). Before publishing, the live values are re-read; if any
# differ the script refuses and changes nothing (no retry, no write to the caller's index, no
# merge-file removal). Stdout contract: on success stdout is exactly one line, the new commit
# id. Every gate and helper therefore writes to stderr, and each exit status is checked.
merge_head_path="$(git rev-parse --git-path MERGE_HEAD)"

# Print the exact bytes of MERGE_HEAD followed by a sentinel "x" (absent file = just "x"), so
# trailing newlines survive command substitution: read_merge_state.
read_merge_state() {
  if [[ -f "$merge_head_path" ]]; then
    cat -- "$merge_head_path" 2>/dev/null || true
  fi
  printf x
}

snap_ref="$(git symbolic-ref -q HEAD 2>/dev/null || true)" # empty = detached HEAD
orig_tip="$(git rev-parse --verify -q 'HEAD^{commit}' 2>/dev/null || true)" # empty = unborn
snap_merge="$(read_merge_state)"
tree="$(git write-tree)" || {
  echo "error: git write-tree failed (unmerged paths?); branch tip unchanged" >&2
  exit 1
}
# The ref the commit will advance (empty when HEAD is detached: HEAD itself is updated, never a branch).
commit_ref="$snap_ref"

# Refuse, changing nothing, when HEAD, its tip or the merge state differs from the snapshot:
# revalidate_snapshot WHEN.
revalidate_snapshot() {
  local when="$1" now_ref now_tip now_merge
  now_ref="$(git symbolic-ref -q HEAD 2>/dev/null || true)"
  now_tip="$(git rev-parse --verify -q 'HEAD^{commit}' 2>/dev/null || true)"
  now_merge="$(read_merge_state)"
  if [[ "$now_ref" != "$snap_ref" ]]; then
    echo "commit-clean: refusing to commit; HEAD switched from ${snap_ref:-a detached HEAD} to ${now_ref:-a detached HEAD} ${when}; nothing committed (branch tip unchanged). Re-stage and retry." >&2
    exit 1
  fi
  if [[ "$now_tip" != "$orig_tip" ]]; then
    echo "commit-clean: refusing to commit; the branch tip moved ${when} (was ${orig_tip:-unborn}, now ${now_tip:-unborn}); concurrent tip kept, nothing committed. Re-stage and retry." >&2
    exit 1
  fi
  if [[ "$now_merge" != "$snap_merge" ]]; then
    echo "commit-clean: refusing to commit; merge state (MERGE_HEAD) changed ${when}; nothing committed, merge files left as found (branch tip unchanged). Re-stage and retry." >&2
    exit 1
  fi
}
revalidate_snapshot "while the snapshot was taken"

# Parents come from the snapshot only: the recorded tip (an immutable object) and the recorded
# MERGE_HEAD bytes, never a live re-read.
parents=()
in_merge=0
if [[ "$amend" -eq 1 ]]; then
  [[ -n "$orig_tip" ]] || {
    echo "error: --amend needs an existing commit" >&2
    exit 1
  }
  # Replace the tip: keep every parent recorded in its header (a merge keeps all of them). A
  # parentless amend is allowed only when the header names no parent; a parent object that
  # cannot be resolved (shallow clone) refuses before any ref is touched.
  tip_object="$(git cat-file commit "$orig_tip")" || {
    echo "error: cannot read commit ${orig_tip}; branch tip unchanged" >&2
    exit 1
  }
  while IFS= read -r header_line; do
    [[ -n "$header_line" ]] || break
    case "$header_line" in
      parent\ *)
        amend_parent="${header_line#parent }"
        if ! git cat-file -e "${amend_parent}^{commit}" 2>/dev/null; then
          echo "error: --amend refused: parent ${amend_parent} of ${orig_tip} is not available (shallow clone?); fetch more history first (branch tip unchanged)" >&2
          exit 1
        fi
        parents+=("$amend_parent")
        ;;
    esac
  done <<<"$tip_object"
else
  [[ -z "$orig_tip" ]] || parents+=("$orig_tip")
  merge_bytes="${snap_merge%x}"
  if [[ -n "$merge_bytes" ]]; then
    in_merge=1
    while IFS= read -r merge_parent || [[ -n "$merge_parent" ]]; do
      merge_parent="${merge_parent%%#*}"
      merge_parent="${merge_parent//[[:space:]]/}"
      [[ -n "$merge_parent" ]] || continue
      parents+=("$merge_parent")
    done <<<"$merge_bytes"
  fi
fi

git_dir="$(git rev-parse --absolute-git-dir)"
private_dir="$(mktemp -d "$git_dir/commit-clean.XXXXXX")" || {
  echo "error: cannot create a private index under the git directory" >&2
  exit 1
}
trap 'rm -rf -- "$private_dir"' EXIT
private_index="$private_dir/index"
GIT_INDEX_FILE="$private_index" git read-tree "$tree" || {
  echo "error: cannot populate the private index from tree ${tree}" >&2
  exit 1
}

# run_gate_step LABEL CMD...: run CMD against the private index, stdout to stderr, check status.
run_gate_step() {
  local label="$1" step_rc=0
  shift
  GIT_INDEX_FILE="$private_index" "$@" >&2 || step_rc=$?
  if [[ "$step_rc" -ne 0 ]]; then
    echo "commit-clean: refusing to commit; ${label} failed (branch tip unchanged)" >&2
    exit 1
  fi
}

# Staged-delta check on the frozen tree (the private index). verify-staged-for-commit.sh compares
# the index with the live HEAD; the final revalidation below proves HEAD is still the recorded
# tip, so that comparison is against the snapshot's base.
verify_args=()
[[ "$allow_empty" -eq 1 ]] && verify_args+=(--allow-empty)
[[ "$amend" -eq 1 ]] && verify_args+=(--amend)
run_gate_step "staged-delta check" bash "$SCRIPT_DIR/verify-staged-for-commit.sh" ${verify_args[@]+"${verify_args[@]}"}

# Private-literal gate: scan the FULL staged blob of every staged path (the bytes
# commit-tree will record), not the worktree. Fails closed on operator machines that
# opted in (OPENCLAW_PRIVATE_LITERALS_REQUIRED=1 or git config --global
# openclaw.privateLiteralsRequired true). Never prints the matched value.
literal_gate="$SCRIPT_DIR/private_literal_gate.py"
[[ -f "$literal_gate" ]] || {
  echo "error: private-literal gate missing: scripts/git/private_literal_gate.py (re-sync guards)" >&2
  exit 1
}
run_gate_step "private-literal gate" python3 "$literal_gate" --staged

if [[ -x "$SCRIPT_DIR/check_markdown_lint.sh" ]]; then
  run_gate_step "markdown lint" bash "$SCRIPT_DIR/check_markdown_lint.sh"
fi

# Bash 3.2 compatibility on lines this commit adds to shell scripts (forward-only), compared
# with the recorded tip (an unborn branch has no base to pass).
if [[ -f "$SCRIPT_DIR/check_bash32_compat.py" ]]; then
  if [[ -n "$orig_tip" ]]; then
    run_gate_step "bash 3.2 compatibility check" python3 "$SCRIPT_DIR/check_bash32_compat.py" --staged --base "$orig_tip"
  else
    run_gate_step "bash 3.2 compatibility check" python3 "$SCRIPT_DIR/check_bash32_compat.py" --staged
  fi
fi

# Repos that ship scripts/hooks/run_gates.sh (Perpetua-Tools) run the same gates as
# pre-commit before commit-tree; repos without it (orama-system) skip this block.
# Gates that read the index see the frozen tree; the repo-hygiene tracked-file scan reads the
# worktree and is an environment check, not part of the frozen-tree guarantee.
if [[ -x "$repo_root/scripts/hooks/run_gates.sh" ]]; then
  # Episodic append-only base (same rule as PT .githooks/pre-commit): merge-base with
  # origin/main when it resolves, else HEAD with a stderr warning (each commit is still
  # checked against its parent; CI re-checks the whole PR against the merge base).
  # With no HEAD (no commits yet) only the episodic gate is skipped, with a warning.
  base=""
  if base="$(git merge-base origin/main HEAD 2>/dev/null)" && [[ -n "$base" ]]; then
    :
  elif base="$(git rev-parse --verify -q HEAD 2>/dev/null)" && [[ -n "$base" ]]; then
    echo "warning: origin/main unavailable; episodic append-only base is HEAD (CI re-checks against the merge base)" >&2
  else
    base=""
    echo "warning: origin/main and HEAD unavailable; skipping episodic append-only gate (CI re-checks against the merge base)" >&2
  fi
  # Run one run_gates.sh gate against the frozen tree; refuse the commit if it fails.
  run_gate() {
    run_gate_step "gate '$1'" bash "$repo_root/scripts/hooks/run_gates.sh" "$@"
  }
  run_gate repo-hygiene "$repo_root"
  run_gate memory-records
  run_gate script-mode
  if [[ -n "$base" ]]; then
    run_gate episodic-append-only --base "$base" --index
  fi
  if [[ -f "$repo_root/scripts/hooks/no_committed_lan_topology.py" ]]; then
    run_gate lan-topology
  fi
  run_gate private-literal
fi

# Last look before anything is published: the live HEAD, tip and merge state must still be
# the snapshot. Any difference refuses with nothing changed.
revalidate_snapshot "while the gates ran"

if [[ "$dry_run" -eq 1 ]]; then
  echo "commit-clean: dry-run — would create commit on tree ${tree}" >&2
  if ((${#parents[@]} > 0)); then
    echo "commit-clean: dry-run — parents ${parents[*]}" >&2
  fi
  if [[ "$in_merge" -eq 1 ]]; then
    echo "commit-clean: dry-run — merge in progress; MERGE_HEAD parents retained" >&2
  fi
  printf '%s\n' "$message"
  exit 0
fi

commit_tree_args=("$tree")
# ${arr[@]+...}: an empty array is "unbound" under set -u in macOS bash 3.2 (root commit).
for parent_sha in ${parents[@]+"${parents[@]}"}; do
  commit_tree_args+=(-p "$parent_sha")
done

new_sha="$(
  printf '%s\n' "$message" |
    GIT_AUTHOR_NAME="$author_name" GIT_AUTHOR_EMAIL="$author_email" \
    git commit-tree "${commit_tree_args[@]}" -F -
)" || {
  echo "error: git commit-tree failed; branch tip unchanged" >&2
  exit 1
}

# Compare-and-swap: advance the ref only if it still holds the recorded tip. An unborn branch
# expects the all-zero object id, as long as this repository's object ids.
expected_old="$orig_tip"
if [[ -z "$expected_old" ]]; then
  expected_old="$(printf '%*s' "${#new_sha}" '' | tr ' ' '0')"
fi
if [[ -n "$commit_ref" ]]; then
  update_cmd=(update-ref "$commit_ref" "$new_sha" "$expected_old")
else
  # Detached: HEAD must still be direct and hold the recorded tip; --no-deref makes the write
  # land on HEAD itself and never follow a symref (so it can never advance a branch).
  if git symbolic-ref -q HEAD >/dev/null 2>&1 || [[ "$(git rev-parse --verify -q 'HEAD^{commit}' 2>/dev/null || true)" != "$orig_tip" ]]; then
    echo "commit-clean: refusing to commit; HEAD is no longer the detached tip ${orig_tip}; nothing committed (branch tip unchanged). Re-stage and retry." >&2
    exit 1
  fi
  update_cmd=(update-ref --no-deref HEAD "$new_sha" "$expected_old")
fi
# Git's own error stays on stderr: a held ref lock or a permission problem is not a moved tip.
if ! git "${update_cmd[@]}"; then
  now_tip="$(git rev-parse --verify -q "${commit_ref:-HEAD}^{commit}" 2>/dev/null || true)"
  if [[ "$now_tip" != "$orig_tip" ]]; then
    echo "commit-clean: refusing to advance ${commit_ref:-HEAD}: the tip moved during the gates (expected ${orig_tip:-unborn}, now ${now_tip:-unborn}); concurrent tip kept, nothing committed. Re-stage and retry." >&2
  else
    echo "commit-clean: refusing to advance ${commit_ref:-HEAD}: git could not update the ref (see git's message above); the tip did not move; nothing committed (branch tip unchanged)." >&2
  fi
  exit 1
fi

# Merge files are removed only after the ref advanced from an unchanged snapshot.
if [[ "$in_merge" -eq 1 ]]; then
  rm -f \
    "$merge_head_path" \
    "$(git rev-parse --git-path MERGE_MODE)" \
    "$(git rev-parse --git-path MERGE_MSG)"
fi

echo "$new_sha"
