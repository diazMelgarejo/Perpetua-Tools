#!/usr/bin/env bash
# Core commit mechanics for commit-clean: empty-commit guards, merge and octopus parent lineage,
# the frozen tree, the stdout contract and compare-and-swap (WP3), and leading-dash paths.
# Run it directly or through commit_clean_test.sh (the single top-level entry point). Shared
# helpers live in commit_clean_test_lib.sh.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=commit_clean_test_lib.sh
source "$SCRIPT_DIR/commit_clean_test_lib.sh"
trap 'rm -rf -- "$tmp" ${merge_tmp:+"$merge_tmp"} ${octopus_tmp:+"$octopus_tmp"}' EXIT

git -C "$tmp" init -q
git -C "$tmp" config user.name "Test User"
git -C "$tmp" config user.email "codex@openai.com"
mkdir -p "$tmp/scripts/git"
for helper in commit-clean.sh verify-staged-for-commit.sh banned_attribution_lib.sh private_literal_gate.py; do
  install -m 0755 "$SCRIPT_DIR/$helper" "$tmp/scripts/git/$helper"
done
install_identity_exempt_list "$tmp"
printf 'base\n' >"$tmp/README.md"
git -C "$tmp" add README.md scripts/review/identity_exempt_paths.txt
git -C "$tmp" commit -q -m "init"

printf 'unstaged only\n' >"$tmp/README.md"

if run_in_repo "$tmp" bash "$SCRIPT_DIR/commit-clean.sh" -m "should fail unstaged" >/dev/null 2>&1; then
  fail "commit-clean must reject unstaged-only working tree"
else
  pass "blocks commit when edits are unstaged"
fi

if run_in_repo "$tmp" bash "$SCRIPT_DIR/verify-staged-for-commit.sh" >/dev/null 2>&1; then
  fail "verify-staged must reject empty index"
else
  pass "verify-staged rejects empty index"
fi

git -C "$tmp" add README.md
if run_in_repo "$tmp" env GIT_AUTHOR_NAME=Cline GIT_AUTHOR_EMAIL=cline@local.invalid bash "$SCRIPT_DIR/commit-clean.sh" --dry-run -m "cline test" >/dev/null 2>&1; then
  pass "commit-clean accepts the approved Cline identity"
else
  fail "commit-clean must accept the approved Cline identity"
fi
if ! run_in_repo "$tmp" bash "$SCRIPT_DIR/verify-staged-for-commit.sh" >/dev/null 2>&1; then
  fail "verify-staged must accept staged delta"
else
  pass "verify-staged accepts staged delta"
fi

sha="$(run_in_repo "$tmp" bash "$SCRIPT_DIR/commit-clean.sh" -m "staged commit")"
if [[ -z "$sha" ]]; then
  fail "commit-clean must return a sha for staged commit"
else
  pass "commit-clean succeeds with staged changes"
fi

if [[ "$(git -C "$tmp" rev-parse HEAD)" != "$sha" ]]; then
  fail "branch tip must advance after commit-clean"
else
  pass "branch tip advances"
fi

if ! git -C "$tmp" diff --quiet HEAD -- README.md; then
  fail "committed file must match staged content"
else
  pass "committed tree includes staged content"
fi

merge_tmp="$(mktemp -d)"
git -C "$merge_tmp" init -q
git -C "$merge_tmp" config user.name "Test User"
git -C "$merge_tmp" config user.email "codex@openai.com"
mkdir -p "$merge_tmp/scripts/git"
for helper in commit-clean.sh verify-staged-for-commit.sh banned_attribution_lib.sh private_literal_gate.py; do
  install -m 0755 "$SCRIPT_DIR/$helper" "$merge_tmp/scripts/git/$helper"
done
install_identity_exempt_list "$merge_tmp"
printf 'main\n' >"$merge_tmp/README.md"
git -C "$merge_tmp" add README.md scripts/review/identity_exempt_paths.txt
git -C "$merge_tmp" commit -q -m "main init"
git -C "$merge_tmp" branch -M main
main_sha="$(git -C "$merge_tmp" rev-parse HEAD)"

git -C "$merge_tmp" checkout -q -b feature
printf 'feature\n' >"$merge_tmp/README.md"
git -C "$merge_tmp" add README.md
git -C "$merge_tmp" commit -q -m "feature change"
feature_sha="$(git -C "$merge_tmp" rev-parse HEAD)"

git -C "$merge_tmp" checkout -q main
if require_merge "$merge_tmp" main feature; then
printf 'merged\n' >"$merge_tmp/README.md"
git -C "$merge_tmp" add README.md

pre_dry_head="$(git -C "$merge_tmp" rev-parse HEAD)"
dry_out="$(run_in_repo "$merge_tmp" bash "$SCRIPT_DIR/commit-clean.sh" --dry-run -m "dry-run merge" 2>&1)"
if [[ "$(git -C "$merge_tmp" rev-parse HEAD)" != "$pre_dry_head" ]]; then
  fail "dry-run must not move branch tip"
else
  pass "dry-run leaves branch tip unchanged"
fi
if [[ ! -f "$merge_tmp/.git/MERGE_HEAD" ]]; then
  fail "dry-run must preserve MERGE_HEAD during in-progress merge"
else
  pass "dry-run preserves MERGE_HEAD"
fi
case "$dry_out" in
  *"merge in progress"*) pass "dry-run reports merge-aware parent retention" ;;
  *) fail "dry-run must mention merge in progress" ;;
esac

merge_sha="$(run_in_repo "$merge_tmp" bash "$SCRIPT_DIR/commit-clean.sh" -m "merge: feature into main")"
parent_count="$(git -C "$merge_tmp" show -s --format=%P "$merge_sha" | wc -w | tr -d ' ')"
if [[ "$parent_count" -ne 2 ]]; then
  fail "merge commit must retain two parents (got ${parent_count})"
else
  pass "merge commit retains two parents"
fi

first_parent="$(git -C "$merge_tmp" rev-parse "${merge_sha}^1")"
second_parent="$(git -C "$merge_tmp" rev-parse "${merge_sha}^2")"
if [[ "$first_parent" != "$main_sha" || "$second_parent" != "$feature_sha" ]]; then
  fail "merge parents must be main (${main_sha}) and feature (${feature_sha})"
else
  pass "merge parents match HEAD and MERGE_HEAD lineage"
fi

if [[ -f "$merge_tmp/.git/MERGE_HEAD" ]]; then
  fail "MERGE_HEAD must be cleared after commit-clean merge finalization"
else
  pass "MERGE_HEAD cleared after merge commit"
fi
fi

git -C "$merge_tmp" checkout -q -b mode-cleanup "$main_sha"
git -C "$merge_tmp" checkout -q -b feature2 "$feature_sha"
git -C "$merge_tmp" checkout -q mode-cleanup
if require_merge "$merge_tmp" mode-cleanup feature2; then
printf 'mode cleanup\n' >"$merge_tmp/README.md"
printf 'merge msg\n' >"$merge_tmp/.git/MERGE_MSG"
git -C "$merge_tmp" add README.md
run_in_repo "$merge_tmp" bash "$SCRIPT_DIR/commit-clean.sh" -m "merge: verify mode cleanup" >/dev/null
for artifact in MERGE_HEAD MERGE_MODE MERGE_MSG; do
  if [[ -f "$merge_tmp/.git/$artifact" ]]; then
    fail "$artifact must be cleared after commit-clean merge finalization"
  else
    pass "$artifact cleared after merge commit"
  fi
done
fi

git -C "$merge_tmp" checkout -q -b amend-target "$main_sha"
printf 'amend me\n' >"$merge_tmp/README.md"
git -C "$merge_tmp" add README.md
run_in_repo "$merge_tmp" bash "$SCRIPT_DIR/commit-clean.sh" -m "first" >/dev/null
printf '%s\n' "$feature_sha" >"$merge_tmp/.git/MERGE_HEAD"
printf 'amended\n' >"$merge_tmp/README.md"
git -C "$merge_tmp" add README.md
amend_sha="$(run_in_repo "$merge_tmp" bash "$SCRIPT_DIR/commit-clean.sh" --amend -m "amended")"
amend_parent_count="$(git -C "$merge_tmp" show -s --format=%P "$amend_sha" | wc -w | tr -d ' ')"
if [[ "$amend_parent_count" -ne 1 ]]; then
  fail "--amend must ignore MERGE_HEAD and keep a single parent (got ${amend_parent_count})"
else
  pass "--amend ignores MERGE_HEAD during merge state"
fi

rm -f \
  "$merge_tmp/.git/MERGE_HEAD" \
  "$merge_tmp/.git/MERGE_MODE" \
  "$merge_tmp/.git/MERGE_MSG"

git -C "$merge_tmp" checkout -q -b preserve-unstaged "$main_sha"
if require_merge "$merge_tmp" preserve-unstaged feature2; then
printf 'staged merge\n' >"$merge_tmp/README.md"
printf 'leave unstaged\n' >"$merge_tmp/UNSTAGED.txt"
git -C "$merge_tmp" add README.md
run_in_repo "$merge_tmp" bash "$SCRIPT_DIR/commit-clean.sh" -m "merge: preserve unstaged" >/dev/null
if [[ ! -f "$merge_tmp/UNSTAGED.txt" ]]; then
  fail "unstaged file must survive commit-clean merge commit"
elif git -C "$merge_tmp" ls-files --error-unmatch UNSTAGED.txt >/dev/null 2>&1; then
  fail "commit-clean must not stage unstaged files during merge commit"
else
  pass "unstaged untracked file preserved across merge commit-clean"
fi
if [[ "$(cat "$merge_tmp/UNSTAGED.txt")" != "leave unstaged" ]]; then
  fail "unstaged file contents must remain intact"
else
  pass "unstaged file contents intact"
fi
fi

single_parent_count="$(git -C "$tmp" show -s --format=%P "$sha" | wc -w | tr -d ' ')"
if [[ "$single_parent_count" -ne 1 ]]; then
  fail "non-merge commit must have exactly one parent (got ${single_parent_count})"
else
  pass "non-merge commit retains single parent"
fi

octopus_tmp="$(mktemp -d)"
git -C "$octopus_tmp" init -q
git -C "$octopus_tmp" config user.name "Test User"
git -C "$octopus_tmp" config user.email "codex@openai.com"
mkdir -p "$octopus_tmp/scripts/git"
for helper in commit-clean.sh verify-staged-for-commit.sh banned_attribution_lib.sh private_literal_gate.py; do
  install -m 0755 "$SCRIPT_DIR/$helper" "$octopus_tmp/scripts/git/$helper"
done
install_identity_exempt_list "$octopus_tmp"
printf 'base\n' >"$octopus_tmp/README.md"
git -C "$octopus_tmp" add README.md scripts/review/identity_exempt_paths.txt
git -C "$octopus_tmp" commit -q -m "base"
git -C "$octopus_tmp" branch -M main
octopus_main="$(git -C "$octopus_tmp" rev-parse HEAD)"

git -C "$octopus_tmp" checkout -q -b branch-a
printf 'a\n' >"$octopus_tmp/a.txt"
git -C "$octopus_tmp" add a.txt
git -C "$octopus_tmp" commit -q -m "branch a"
branch_a="$(git -C "$octopus_tmp" rev-parse HEAD)"

git -C "$octopus_tmp" checkout -q -b branch-b
printf 'b\n' >"$octopus_tmp/b.txt"
git -C "$octopus_tmp" add b.txt
git -C "$octopus_tmp" commit -q -m "branch b"
branch_b="$(git -C "$octopus_tmp" rev-parse HEAD)"

git -C "$octopus_tmp" checkout -q main
printf 'ab\n' >"$octopus_tmp/a.txt"
printf 'ab\n' >"$octopus_tmp/b.txt"
git -C "$octopus_tmp" add a.txt b.txt
{
  printf '%s\n' "$branch_a"
  printf '%s\n' "$branch_b"
} >"$octopus_tmp/.git/MERGE_HEAD"

octopus_sha="$(run_in_repo "$octopus_tmp" bash "$SCRIPT_DIR/commit-clean.sh" -m "merge: octopus")"
octopus_parent_count="$(git -C "$octopus_tmp" show -s --format=%P "$octopus_sha" | wc -w | tr -d ' ')"
if [[ "$octopus_parent_count" -ne 3 ]]; then
  fail "octopus merge commit must retain three parents (got ${octopus_parent_count})"
else
  pass "octopus merge retains three parents"
fi

if [[ "$(git -C "$octopus_tmp" rev-parse "${octopus_sha}^1")" != "$octopus_main" ]]; then
  fail "octopus first parent must be pre-merge HEAD"
else
  pass "octopus first parent is HEAD"
fi


# --- Frozen-tree, stdout-contract and compare-and-swap cases (WP3) -------------------------
wp3="$tmp/wp3"
mkdir -p "$wp3"
# The shared contract stub in noisy mode (no network): chatty on stdout, fails when a linted file
# contains BADLINT, and insists the tracked config files are materialized in the snapshot.
install_md_lint_stub "$wp3/bin" noisy

# (a) Noisy gates and a noisy linter must not leak onto stdout: exactly one line, the new SHA.
a_dir="$wp3/a"
make_fixture "$a_dir"
install_gate_stub "$a_dir" <<'STUB'
#!/usr/bin/env bash
echo "stub gate stdout: status noise for $1"
echo '{"episodic":"ok"}'
exit 0
STUB
printf 'a note\n' >"$a_dir/note.md"
git -C "$a_dir" add note.md
run_in_repo "$a_dir" env PATH="$wp3/bin:$PATH" bash "$SCRIPT_DIR/commit-clean.sh" -m "noisy gates" >"$wp3/a.out" 2>"$wp3/a.err" && a_rc=0 || a_rc=$?
a_head="$(git -C "$a_dir" rev-parse HEAD)"
a_out="$(cat "$wp3/a.out")"
printf '%s\n' "$a_head" >"$wp3/a.expected"
if [[ "$a_rc" -eq 0 ]] && cmp -s "$wp3/a.out" "$wp3/a.expected"; then
  pass "stdout is exactly the new commit id even with noisy gates and linter"
else
  fail "stdout must be exactly one line equal to HEAD (rc=${a_rc}, stdout=[${a_out}])"
fi
if grep -q 'stub gate stdout' "$wp3/a.err" && grep -q 'stub-lint: noisy stdout line' "$wp3/a.err"; then
  pass "gate and linter stdout is forwarded to stderr"
else
  fail "gate and linter stdout must appear on stderr"
fi

# (b) A failing helper: stdout empty and branch tip unchanged.
b_dir="$wp3/b"
make_fixture "$b_dir"
install_gate_stub "$b_dir" <<'STUB'
#!/usr/bin/env bash
echo "stub gate stdout before failing"
exit 1
STUB
b_tip="$(git -C "$b_dir" rev-parse HEAD)"
printf 'b change\n' >"$b_dir/b.txt"
git -C "$b_dir" add b.txt
b_out="$(run_in_repo "$b_dir" env PATH="$wp3/bin:$PATH" bash "$SCRIPT_DIR/commit-clean.sh" -m "must fail" 2>/dev/null)" && b_rc=0 || b_rc=$?
if [[ "$b_rc" -ne 0 && -z "$b_out" && "$(git -C "$b_dir" rev-parse HEAD)" == "$b_tip" ]]; then
  pass "failing gate: stdout empty, tip unchanged, non-zero exit"
else
  fail "failing gate must give empty stdout, unchanged tip, non-zero exit (rc=${b_rc}, stdout=[${b_out}])"
fi

# (c) Markdown is linted from the index snapshot, not the worktree.
c_dir="$wp3/c"
make_fixture "$c_dir"
c_tip="$(git -C "$c_dir" rev-parse HEAD)"
printf 'good staged text\n' >"$c_dir/docs/n.md"
git -C "$c_dir" add docs/n.md
printf 'BADLINT unstaged edit\n' >"$c_dir/docs/n.md"
c_sha="$(run_in_repo "$c_dir" env PATH="$wp3/bin:$PATH" bash "$SCRIPT_DIR/commit-clean.sh" -m "staged good" 2>"$wp3/c1.err")" && c_rc=0 || c_rc=$?
if [[ "$c_rc" -eq 0 && "$(git -C "$c_dir" rev-parse HEAD)" == "$c_sha" ]]; then
  pass "staged-good markdown commits although the worktree copy is bad"
else
  fail "staged-good/worktree-bad markdown must commit (rc=${c_rc}); $(tr '\n' ' ' <"$wp3/c1.err")"
fi
if [[ "$(cat "$c_dir/docs/n.md")" == "BADLINT unstaged edit" ]]; then
  pass "unstaged markdown edit is preserved"
else
  fail "unstaged markdown edit must be preserved"
fi
c_tip="$(git -C "$c_dir" rev-parse HEAD)"
printf 'BADLINT staged text\n' >"$c_dir/docs/m.md"
git -C "$c_dir" add docs/m.md
printf 'good worktree text\n' >"$c_dir/docs/m.md"
if run_in_repo "$c_dir" env PATH="$wp3/bin:$PATH" bash "$SCRIPT_DIR/commit-clean.sh" -m "staged bad" >/dev/null 2>"$wp3/c2.err"; then
  fail "staged-bad/worktree-good markdown must be refused"
elif [[ "$(git -C "$c_dir" rev-parse HEAD)" == "$c_tip" ]] && grep -q 'm.md has BADLINT' "$wp3/c2.err"; then
  pass "staged-bad markdown is refused (tip unchanged)"
else
  fail "staged-bad refusal must keep the tip and name the staged file"
fi

# (d) A gate that stages another file mid-run: the commit holds only the frozen tree.
d_dir="$wp3/d"
make_fixture "$d_dir"
install_gate_stub "$d_dir" <<'STUB'
#!/usr/bin/env bash
# Simulate a concurrent writer touching the REAL index while the gates run.
root="$(cd "$(dirname "$0")/../.." && pwd)"
if [[ ! -f "$root/late-done" ]]; then
  : >"$root/late-done"
  printf 'late\n' >"$root/late.txt"
  ( unset GIT_INDEX_FILE; git -C "$root" add late.txt )
fi
exit 0
STUB
printf 'frozen\n' >"$d_dir/frozen.txt"
git -C "$d_dir" add frozen.txt
d_sha="$(run_in_repo "$d_dir" env PATH="$wp3/bin:$PATH" bash "$SCRIPT_DIR/commit-clean.sh" -m "frozen tree" 2>/dev/null)" && d_rc=0 || d_rc=$?
if [[ "$d_rc" -eq 0 && "$(git -C "$d_dir" rev-parse HEAD)" == "$d_sha" ]] \
  && git -C "$d_dir" cat-file -e "${d_sha}:frozen.txt" 2>/dev/null \
  && ! git -C "$d_dir" cat-file -e "${d_sha}:late.txt" 2>/dev/null; then
  pass "commit contains only the frozen tree, not the late-staged file"
else
  fail "commit must hold frozen.txt and not late.txt (rc=${d_rc})"
fi
if [[ "$(git -C "$d_dir" diff --cached --name-only)" == "late.txt" ]]; then
  pass "late-staged file stays staged in the real index"
else
  fail "late.txt must remain staged in the real index"
fi

# (e) The branch advances during the gates: refuse and keep the concurrent tip.
e_dir="$wp3/e"
make_fixture "$e_dir"
install_gate_stub "$e_dir" <<'STUB'
#!/usr/bin/env bash
root="$(cd "$(dirname "$0")/../.." && pwd)"
if [[ ! -f "$root/moved" ]]; then
  : >"$root/moved"
  ref="$(git -C "$root" symbolic-ref HEAD)"
  tip="$(git -C "$root" rev-parse HEAD)"
  other="$(git -C "$root" commit-tree "${tip}^{tree}" -p "$tip" -m concurrent)"
  git -C "$root" update-ref "$ref" "$other" "$tip"
fi
exit 0
STUB
printf 'mine\n' >"$e_dir/mine.txt"
git -C "$e_dir" add mine.txt
e_out="$(run_in_repo "$e_dir" env PATH="$wp3/bin:$PATH" bash "$SCRIPT_DIR/commit-clean.sh" -m "loses the race" 2>"$wp3/e.err")" && e_rc=0 || e_rc=$?
e_msg="$(git -C "$e_dir" log -1 --format=%s)"
if [[ "$e_rc" -ne 0 && -z "$e_out" && "$e_msg" == "concurrent" ]] && [[ "$(git -C "$e_dir" log --format=%s | wc -l | tr -d ' ')" -eq 2 ]]; then
  pass "concurrent branch advance is refused and the concurrent tip is kept"
else
  fail "concurrent advance must refuse and keep the concurrent tip (rc=${e_rc}, tip subject=${e_msg})"
fi
if grep -qi 'branch moved\|moved during\|compare-and-swap\|concurrent' "$wp3/e.err"; then
  pass "concurrent advance prints a clear error"
else
  fail "concurrent advance must print a clear stderr error"
fi

# (f) Detached HEAD still commits (expected old value is HEAD itself).
f_dir="$wp3/f"
make_fixture "$f_dir"
git -C "$f_dir" checkout -q --detach
printf 'detached\n' >"$f_dir/d.txt"
git -C "$f_dir" add d.txt
f_sha="$(run_in_repo "$f_dir" bash "$SCRIPT_DIR/commit-clean.sh" -m "detached commit" 2>/dev/null)" && f_rc=0 || f_rc=$?
if [[ "$f_rc" -eq 0 && "$(git -C "$f_dir" rev-parse HEAD)" == "$f_sha" ]] \
  && ! git -C "$f_dir" symbolic-ref -q HEAD >/dev/null; then
  pass "detached HEAD commit advances HEAD only"
else
  fail "detached HEAD commit must advance HEAD (rc=${f_rc})"
fi


# --- Round-3 case that stays with the commit mechanics: a leading-dash staged directory ------
cr="$tmp/round3"
mkdir -p "$cr"
# (ac) A staged directory whose name starts with a dash is a path, not an option.
cd2="$cr/dash"; make_fixture "$cd2"
mkdir -p "$cd2/-drafts"; printf 'dash note\n' >"$cd2/-drafts/note.md"
git -C "$cd2" add -- -drafts/note.md
cd2_sha="$(run_in_repo "$cd2" env PATH="$wp3/bin:$PATH" CC_LINT_SEEN="$cr/dash.seen" bash "$cc" -m "dash dir" 2>"$cr/dash.err")" && cd2_rc=0 || cd2_rc=$?
printf '%s\0' '-drafts/note.md' >"$cr/dash.seen.expected"
if [[ "$cd2_rc" -eq 0 && "$(git -C "$cd2" show "$cd2_sha:-drafts/note.md" 2>/dev/null)" == "dash note" ]] \
  && same_nul_records "$cr/dash.seen" "$cr/dash.seen.expected"; then
  pass "staged -drafts/note.md reaches the linter as a path and is committed"
else
  fail "leading-dash staged path (rc=${cd2_rc}): $(tr '\n' ' ' <"$cr/dash.err" | cut -c1-300)"
fi
# The linter must also scan the CONTENT of that path: a violation in it refuses the commit.
cd3="$cr/dash-bad"; make_fixture "$cd3"
mkdir -p "$cd3/-drafts"; printf 'BADLINT\n' >"$cd3/-drafts/note.md"
git -C "$cd3" add -- -drafts/note.md
cd3_tip="$(git -C "$cd3" rev-parse HEAD)"
run_in_repo "$cd3" env PATH="$wp3/bin:$PATH" bash "$cc" -m "dash dir bad" >"$cr/dash-bad.out" 2>"$cr/dash-bad.err" && cd3_rc=0 || cd3_rc=$?
if [[ "$cd3_rc" -ne 0 && ! -s "$cr/dash-bad.out" && "$(git -C "$cd3" rev-parse HEAD)" == "$cd3_tip" ]] \
  && grep -q -- '-drafts/note.md has BADLINT' "$cr/dash-bad.err"; then
  pass "a violation inside staged -drafts/note.md is scanned and refused (nothing committed)"
else
  fail "leading-dash path content scan (rc=${cd3_rc}): $(tr '\n' ' ' <"$cr/dash-bad.err" | cut -c1-300)"
fi

lib_finish commit_clean_core_test
