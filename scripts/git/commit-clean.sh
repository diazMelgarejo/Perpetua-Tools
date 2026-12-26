#!/usr/bin/env bash
# Create a commit without running git commit hooks (avoids Cursor co-author injection).
# Before commit-tree it runs the same gates as pre-commit; each names its canonical rule:
#   verify-staged-for-commit.sh  docs/wiki/12-cursor-cloud-commit-attribution.md
#   private_literal_gate.py      docs/wiki/08-git-hygiene-and-branching.md
#   check_markdown_lint.sh       bin/orama-system/references/markdown-editing-rule.md
#   check_bash32_compat.py       bin/orama-system/skills/git-history-surgery/references/bash-32-git-script-portability.md
#   scripts/hooks/run_gates.sh   (Perpetua-Tools only) see that dispatcher's gate table
#
# Exit status contract (when writable, stdout is exactly one line, the new commit id, on 0 and 3; one
# exception is a successful --dry-run, which exits 0, prints the message on stdout, and publishes
# no commit and changes no ref, index or merge file):
#   0  committed; the merge files of a finalized merge were removed (or were already gone)
#      (or a successful --dry-run: nothing was published and stdout is the message, not a commit id)
#   1  refused or failed; nothing was committed and the branch tip is unchanged. Safe to
#      re-stage and retry.
#   3  PUBLISHED, merge-state cleanup pending: the commit exists and the branch advanced
#      exactly once, but at least one of MERGE_HEAD, MERGE_MODE, MERGE_MSG no longer matched
#      the snapshot (or could not be removed) and was left in place. Do NOT retry the commit;
#      inspect the listed files. Stderr says: published <sha>; merge-state cleanup pending:
#      <files> (do not retry the commit). Status 3 also covers a published commit whose SHA
#      could not be written to stdout; stderr reports the SHA when available.
#
# Precondition (the operator's, not enforced here): exclusive ownership of the worktree and its
# merge state while commit-clean runs. Native Git does not honour any lock this script could
# take, so it cannot exclude a concurrent merge or abort. It narrows the window instead: it
# snapshots the ref, tip, tree and the exact bytes of the three merge files, revalidates them
# before publishing, publishes with a compare-and-swap, and afterwards removes each merge file
# only if it is still byte-identical to the snapshot.
#
# Test-only seam: COMMIT_CLEAN_TEST_READ_FAIL=<file name> makes reading that existing merge
# file fail (file permissions do not stop root, so tests cannot rely on chmod); with
# COMMIT_CLEAN_TEST_READ_FAIL_WHEN=<file> it fails only while that file exists. Never set either
# outside tests.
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

Exit status: 0 committed (stdout is the new commit id), except that a successful --dry-run also
exits 0, prints the message instead of a commit id and publishes nothing; 1 refused, nothing
committed; 3 published but merge-state cleanup or SHA delivery failed (do not retry; see the
script header).

Environment overrides: GIT_AUTHOR_NAME, GIT_AUTHOR_EMAIL, COMMIT_CLEAN_ALLOW_EMPTY=1
EOF
}

repo_root="$(git rev-parse --show-toplevel 2>/dev/null)" || {
  echo "error: not inside a git repository" >&2
  exit 1
}
# The index Git itself would read from here, resolved BEFORE changing directory: Git resolves an
# absolute, relative (against the worktree root, as Git does) or unset GIT_INDEX_FILE, and a
# linked worktree's own index. --git-path prints it relative to this directory when it is
# relative. From here on only a private copy of this file is ever read.
#
# Preserve exact path bytes: a bare $(...) strips every trailing newline, so a GIT_INDEX_FILE
# whose last character is a newline would collapse onto a shorter sibling path. Capture with a
# sentinel, then drop only the sentinel and Git's single output delimiter newline.
index_path="$(
  git rev-parse --git-path index || exit $?
  printf x
)" || {
  echo "error: cannot locate the index; nothing committed" >&2
  exit 1
}
index_path="${index_path%x}"
case "$index_path" in
  *$'\n') index_path="${index_path%$'\n'}" ;;
  *)
    echo "error: cannot locate the index (git --git-path index produced no trailing delimiter); nothing committed" >&2
    exit 1
    ;;
esac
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
unset GIT_INDEX_FILE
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
# One snapshot, taken before any check: {ref name or detached, tip, frozen tree, the exact bytes
# of MERGE_HEAD, MERGE_MODE and MERGE_MSG}. Every gate then reads only that snapshot (a private
# index built from the frozen tree, and the recorded tip as the explicit base). The caller's index
# is only ever COPIED (once, into a private directory) and the tree is written from that copy:
# git write-tree on the real index can rewrite it (its cache-tree) even when the commit is then
# refused. Before publishing, the live values are re-read; if any differ the script refuses and
# changes nothing (no retry, no write to the caller's index, no merge-file removal). Stdout contract: on success stdout is
# exactly one line, the new commit id. Every gate and helper therefore writes to stderr, and each
# exit status is checked.
#
# Merge-file bytes never pass through a Bash variable (NUL bytes would be dropped): every read
# goes to a private regular file and every comparison is `cmp` on two files.
merge_names=(MERGE_HEAD MERGE_MODE MERGE_MSG)
merge_paths=()
for merge_name in "${merge_names[@]}"; do
  merge_path="$(git rev-parse --git-path "$merge_name")" || {
    echo "error: cannot locate ${merge_name} in the git directory; nothing committed" >&2
    exit 1
  }
  merge_paths+=("$merge_path")
done

# Record one merge file: read_merge_file PATH OUT writes OUT.kind ("absent" or "file") and, for a
# file, OUT.bytes (its exact bytes). Status 0 read; 2 the path exists but is not a regular file (a
# directory, a symlink, ...); 3 the file or its directory cannot be read (or the copy failed).
read_merge_file() {
  local p="$1" out="$2" parent
  if [[ -n "${COMMIT_CLEAN_TEST_READ_FAIL:-}" && "${p##*/}" == "$COMMIT_CLEAN_TEST_READ_FAIL" && ( -e "$p" || -L "$p" ) ]] \
    && { [[ -z "${COMMIT_CLEAN_TEST_READ_FAIL_WHEN:-}" ]] || [[ -e "$COMMIT_CLEAN_TEST_READ_FAIL_WHEN" ]]; }; then
    return 3
  fi
  [[ -L "$p" ]] && return 2
  if [[ -e "$p" ]]; then
    [[ -f "$p" ]] || return 2
    cat -- "$p" >"$out.bytes" || return 3
    printf file >"$out.kind" || return 3
    return 0
  fi
  # Not there: that is "absent" only when the directory itself can be searched.
  parent="."
  [[ "$p" == */* ]] && parent="${p%/*}"
  [[ -d "$parent" && -x "$parent" ]] || return 3
  printf absent >"$out.kind" || return 3
}

# THE merge-metadata reader (capture, revalidation and cleanup all use it): record all three merge
# files in a new private directory, set merge_dir to it and merge_rc[i] to each file's
# read_merge_file status. Returns 0 only when every file was read; prints nothing.
read_merge_metadata() {
  local i=0
  merge_rc=(3 3 3)
  merge_dir="$(mktemp -d "$private_dir/merge.XXXXXX")" || return 1
  while [[ "$i" -lt "${#merge_names[@]}" ]]; do
    merge_rc[$i]=0
    read_merge_file "${merge_paths[$i]}" "$merge_dir/${merge_names[$i]}" || merge_rc[$i]=$?
    i=$((i + 1))
  done
  [[ "${merge_rc[0]}${merge_rc[1]}${merge_rc[2]}" == 000 ]]
}

# Read the merge metadata for a decision made BEFORE publication: on a wrong type or an unreadable
# file print why and exit 1, changing nothing.
read_merge_or_refuse() {
  local i=0
  read_merge_metadata && return 0
  while [[ "$i" -lt "${#merge_names[@]}" ]]; do
    if [[ "${merge_rc[$i]}" -eq 2 ]]; then
      echo "commit-clean: refusing to commit; ${merge_names[$i]} (${merge_paths[$i]}) is not a regular file; nothing committed (branch tip unchanged)." >&2
      exit 1
    elif [[ "${merge_rc[$i]}" -ne 0 ]]; then
      echo "commit-clean: refusing to commit; cannot read ${merge_names[$i]} (${merge_paths[$i]}); nothing committed (branch tip unchanged)." >&2
      exit 1
    fi
    i=$((i + 1))
  done
}

# Compare file NAME of two recorded directories byte for byte: merge_cmp A B NAME. Status 0 the
# same (type and bytes), 1 different, 2 the comparison itself failed (never read as "different").
merge_cmp() {
  local cmp_rc=0
  cmp -s -- "$1/$3.kind" "$2/$3.kind" || cmp_rc=$?
  if [[ "$cmp_rc" -eq 0 && -f "$1/$3.bytes" ]]; then
    cmp -s -- "$1/$3.bytes" "$2/$3.bytes" || cmp_rc=$?
  fi
  [[ "$cmp_rc" -le 1 ]] || return 2
  return "$cmp_rc"
}

# Private directory first, so the one cleanup trap covers the merge records, the index copy and
# the gate index.
git_dir="$(git rev-parse --absolute-git-dir)"
private_dir="$(mktemp -d "$git_dir/commit-clean.XXXXXX")" || {
  echo "error: cannot create a private index under the git directory" >&2
  exit 1
}
trap 'rm -rf -- "$private_dir"' EXIT
snap_ref="$(git symbolic-ref -q HEAD 2>/dev/null || true)" # empty = detached HEAD
orig_tip="$(git rev-parse --verify -q 'HEAD^{commit}' 2>/dev/null || true)" # empty = unborn
read_merge_or_refuse
snap_merge_dir="$merge_dir"
snap_index="$private_dir/snapshot-index"
# A truly absent index on an unborn branch is an empty index (nothing staged). Anywhere else a
# missing, non-regular, unreadable or uncopyable index is an error, never "empty".
if [[ -e "$index_path" || -L "$index_path" ]]; then
  if [[ ! -f "$index_path" ]] || ! cp -- "$index_path" "$snap_index"; then
    echo "error: cannot read the index ${index_path} (not a regular file or cannot be copied); nothing committed (branch tip unchanged)" >&2
    exit 1
  fi
elif [[ -n "$orig_tip" ]]; then
  echo "error: the index file is missing (${index_path}) although the branch has commits; refusing rather than committing a tree with everything deleted (branch tip unchanged)" >&2
  exit 1
fi
unmerged="$(GIT_INDEX_FILE="$snap_index" git ls-files -u)" || {
  echo "error: cannot read the index ${index_path} (corrupt or unsupported); nothing committed (branch tip unchanged)" >&2
  exit 1
}
if [[ -n "$unmerged" ]]; then
  echo "error: the index has unmerged entries; resolve and git add them first (branch tip unchanged)" >&2
  exit 1
fi
tree="$(GIT_INDEX_FILE="$snap_index" git write-tree)" || {
  echo "error: cannot read the index ${index_path}: git write-tree failed; nothing committed (branch tip unchanged)" >&2
  exit 1
}
# The ref the commit will advance (empty when HEAD is detached: HEAD itself is updated, never a branch).
commit_ref="$snap_ref"

# Refuse, changing nothing, when HEAD, its tip or the merge state differs from the snapshot:
# revalidate_snapshot WHEN. A merge file whose bytes differ is a change; one that cannot be read
# or compared is its own refusal, never a "match".
revalidate_snapshot() {
  local when="$1" now_ref now_tip i=0 cmp_rc changed="" failed=""
  now_ref="$(git symbolic-ref -q HEAD 2>/dev/null || true)"
  now_tip="$(git rev-parse --verify -q 'HEAD^{commit}' 2>/dev/null || true)"
  read_merge_or_refuse
  if [[ "$now_ref" != "$snap_ref" ]]; then
    echo "commit-clean: refusing to commit; HEAD switched from ${snap_ref:-a detached HEAD} to ${now_ref:-a detached HEAD} ${when}; nothing committed (branch tip unchanged). Re-stage and retry." >&2
    exit 1
  fi
  if [[ "$now_tip" != "$orig_tip" ]]; then
    echo "commit-clean: refusing to commit; the branch tip moved ${when} (was ${orig_tip:-unborn}, now ${now_tip:-unborn}); concurrent tip kept, nothing committed. Re-stage and retry." >&2
    exit 1
  fi
  while [[ "$i" -lt "${#merge_names[@]}" ]]; do
    cmp_rc=0
    merge_cmp "$snap_merge_dir" "$merge_dir" "${merge_names[$i]}" || cmp_rc=$?
    [[ "$cmp_rc" -eq 0 ]] || { [[ "$cmp_rc" -eq 1 ]] && changed="${changed:+$changed }${merge_names[$i]}" || failed="${failed:+$failed }${merge_names[$i]}"; }
    i=$((i + 1))
  done
  if [[ -n "$failed" ]]; then
    echo "commit-clean: refusing to commit; cannot compare the merge state (${failed}) ${when}; nothing committed, merge files left as found (branch tip unchanged)." >&2
    exit 1
  fi
  if [[ -n "$changed" ]]; then
    echo "commit-clean: refusing to commit; merge state (${changed}) changed ${when}; nothing committed, merge files left as found (branch tip unchanged). Re-stage and retry." >&2
    exit 1
  fi
}
revalidate_snapshot "while the snapshot was taken"

# Append every parent id listed in the snapshot's MERGE_HEAD copy ($1) to parents; refuse, changing
# nothing, when the file holds a NUL byte or an entry that is not a hex object id of a commit. This
# is the only place the bytes are interpreted; the byte comparison above never is.
parse_merge_head() {
  local file="$1" total kept merge_parent
  total="$(wc -c <"$file")" && kept="$(tr -d '\000' <"$file" | wc -c)" || {
    echo "commit-clean: refusing to commit; cannot inspect MERGE_HEAD; nothing committed (branch tip unchanged)." >&2
    exit 1
  }
  if [[ ! -s "$file" ]]; then
    echo "commit-clean: refusing to commit; MERGE_HEAD contains no parent; nothing committed (branch tip unchanged)." >&2
    exit 1
  fi
  if [[ "${total//[[:space:]]/}" != "${kept//[[:space:]]/}" ]]; then
    echo "commit-clean: refusing to commit; MERGE_HEAD contains a NUL byte; nothing committed (branch tip unchanged)." >&2
    exit 1
  fi
  while IFS= read -r merge_parent || [[ -n "$merge_parent" ]]; do
    if [[ ! "$merge_parent" =~ ^([0-9a-f]{40}|[0-9a-f]{64})$ ]] ||
      [[ "$(git cat-file --batch-check='%(objectname) %(objecttype)' <<<"$merge_parent")" != "$merge_parent commit" ]]; then
      echo "commit-clean: refusing to commit; MERGE_HEAD lists an entry that is not a commit id; nothing committed (branch tip unchanged)." >&2
      exit 1
    fi
    parents+=("$merge_parent")
  done <"$file"
}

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
  if [[ -f "$snap_merge_dir/MERGE_HEAD.bytes" ]]; then
    in_merge=1
    parse_merge_head "$snap_merge_dir/MERGE_HEAD.bytes"
  fi
fi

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

# Staged-delta check on the frozen tree (the private index), against the recorded tip passed as
# --base (verify-staged-for-commit.sh would otherwise read the live HEAD).
verify_args=()
[[ "$allow_empty" -eq 1 ]] && verify_args+=(--allow-empty)
[[ "$amend" -eq 1 ]] && verify_args+=(--amend)
# The base is the recorded tip, or the empty tree on an unborn branch: never the live HEAD.
verify_base="$orig_tip"
if [[ -z "$verify_base" ]]; then
  verify_base="$(git hash-object -t tree /dev/null)" || {
    echo "error: cannot compute the empty tree id; nothing committed" >&2
    exit 1
  }
fi
verify_args+=(--base "$verify_base")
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
literal_args=(--staged --repo "$repo_root" --identity-exempt-list scripts/review/identity_exempt_paths.txt)
# The PT dispatcher requires its indexed exemption policy. Where no dispatcher is
# present, an absent indexed policy grants no exemptions. Both paths scan once.
if [[ ! -x "$repo_root/scripts/hooks/run_gates.sh" ]]; then
  literal_args+=(--allow-missing-staged-exempt-list)
fi
run_gate_step "private-literal gate" python3 "$literal_gate" "${literal_args[@]}"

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

# Merge files are removed only after the ref advanced from an unchanged snapshot, and each only
# if it is still byte-identical to that snapshot. A file that is already gone is done; one that
# changed (another operation took over the merge state), changed type, cannot be read or cannot
# be removed is left alone and reported. The commit is published either way, so the outcome is
# then status 3, never "no commit" and never a prompt to retry.
pending=()
if [[ "$in_merge" -eq 1 ]]; then
  # The same reader as the snapshot, run once more: per-file status, no messages (the commit is
  # published, so nothing below may claim "nothing committed").
  read_merge_metadata || :
  i=0
  while [[ "$i" -lt "${#merge_names[@]}" ]]; do
    cleanup_name="${merge_names[$i]}"
    cleanup_path="${merge_paths[$i]}"
    cleanup_read="${merge_rc[$i]}"
    i=$((i + 1))
    [[ "$(cat "$snap_merge_dir/$cleanup_name.kind")" == absent ]] && continue # not ours: it did not exist at the snapshot
    if [[ "$cleanup_read" -ne 0 ]]; then
      pending+=("$cleanup_name")
      continue
    fi
    [[ "$(cat "$merge_dir/$cleanup_name.kind")" == absent ]] && continue # already gone
    cleanup_rc=0
    merge_cmp "$snap_merge_dir" "$merge_dir" "$cleanup_name" || cleanup_rc=$?
    if [[ "$cleanup_rc" -ne 0 ]]; then
      pending+=("$cleanup_name") # changed, changed type, or the comparison itself failed
      continue
    fi
    if ! rm -f -- "$cleanup_path" || [[ -e "$cleanup_path" || -L "$cleanup_path" ]]; then
      pending+=("$cleanup_name")
    fi
  done
fi

# Publication is irreversible. Turn a closed pipe or output size limit into a write error so a
# reporting failure can never masquerade as a refused commit, even if stderr is broken too.
trap '' PIPE
# Some Bash platforms have no file-size-limit signal.
trap '' XFSZ 2>/dev/null || :
result_status=0
if ! printf '%s\n' "$new_sha"; then
  printf 'commit-clean: published %s; could not write SHA to stdout (do not retry the commit)\n' "$new_sha" >&2 || :
  result_status=3
fi
if ((${#pending[@]} > 0)); then
  echo "commit-clean: published ${new_sha}; merge-state cleanup pending: ${pending[*]} (do not retry the commit)" >&2 || :
  result_status=3
fi
exit "$result_status"
