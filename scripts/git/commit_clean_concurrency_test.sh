#!/usr/bin/env bash
# Concurrency and ref-state cases for commit-clean (split out of commit_clean_test.sh).
# Run it directly or through commit_clean_test.sh (the single top-level entry point, which runs
# this file and aggregates its exit status). Each case is a function run in its own subshell with
# its own directory and EXIT trap (run_case), so one aborting case cannot hide the others.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=commit_clean_test_lib.sh
source "$SCRIPT_DIR/commit_clean_test_lib.sh"

# --- case t_merge_starts_mid_run ---
case_t_merge_starts_mid_run() {
# (t) A merge starts on the real index mid-run: the frozen tree predates it, so refuse; the
# merge belongs to the other operation and must stay.
ct="$cr/merge-start"; conc_fixture "$ct"
printf 'note\n' >"$ct/note.md"; git -C "$ct" add note.md
printf 'git reset -q\ngit merge --no-commit --no-ff feature >/dev/null\n' >"$ct.act"
ct_tip="$(git -C "$ct" rev-parse HEAD)"; ct_feature="$(git -C "$ct" rev-parse feature)"
conc_run "$ct" "$ct.act" -m "merge starts mid-run"
if conc_refused "$ct" "$ct.act" && [[ "$(git -C "$ct" rev-parse HEAD)" == "$ct_tip" ]] \
  && [[ "$(git -C "$ct" rev-parse -q --verify MERGE_HEAD || true)" == "$ct_feature" ]] \
  && git -C "$ct" diff --cached --name-only | grep -q '^feature.md$' \
  && grep -q 'MERGE_HEAD' "$ct.err"; then
  pass "merge started mid-run: refused, tip and the other merge's MERGE_HEAD and index kept"
else
  fail "merge started mid-run (rc=${conc_rc}, out=[$(cat "$ct.out")]): $(tr '\n' ' ' <"$ct.err" | cut -c1-300)"
fi
}
run_case t_merge_starts_mid_run case_t_merge_starts_mid_run

# --- case u_merge_aborted_mid_run ---
case_u_merge_aborted_mid_run() {
# (u) The merge is aborted mid-run: the frozen tree carried the merge, the parents must not
# silently shrink to one.
cu="$cr/merge-abort"; conc_fixture "$cu"
if require_merge "$cu" main feature; then
  printf 'git merge --abort\n' >"$cu.act"
  cu_tip="$(git -C "$cu" rev-parse HEAD)"
  conc_run "$cu" "$cu.act" -m "merge aborted mid-run"
  if conc_refused "$cu" "$cu.act" && [[ "$(git -C "$cu" rev-parse HEAD)" == "$cu_tip" ]] \
    && [[ ! -e "$cu/.git/MERGE_HEAD" ]] && git -C "$cu" diff --cached --quiet \
    && grep -q 'MERGE_HEAD' "$cu.err"; then
    pass "merge aborted mid-run: refused, tip kept, no one-parent commit, no merge files resurrected"
  else
    fail "merge aborted mid-run (rc=${conc_rc}, out=[$(cat "$cu.out")]): $(tr '\n' ' ' <"$cu.err" | cut -c1-300)"
  fi
fi
}
run_case u_merge_aborted_mid_run case_u_merge_aborted_mid_run

# --- case v_detached_then_branch ---
case_v_detached_then_branch() {
# (v) Detached at a commit, then a branch at the same commit is checked out mid-run: the write
# must not follow the new symref; the branch keeps its tip and the caller's staging is untouched.
cv="$cr/detached-switch"; conc_fixture "$cv"
git -C "$cv" checkout -q --detach
git -C "$cv" branch side
printf 'note\n' >"$cv/note.md"; git -C "$cv" add note.md
printf 'git checkout -q side\n' >"$cv.act"
cv_tip="$(git -C "$cv" rev-parse HEAD)"
conc_run "$cv" "$cv.act" -m "detached then switched"
if conc_refused "$cv" "$cv.act" && [[ "$(git -C "$cv" rev-parse side)" == "$cv_tip" ]] \
  && [[ "$(git -C "$cv" symbolic-ref -q HEAD || true)" == "refs/heads/side" ]] \
  && [[ "$(git -C "$cv" diff --cached --name-only)" == "note.md" ]]; then
  pass "detached HEAD replaced by a branch mid-run: refused, branch tip kept, staging untouched"
else
  fail "detached then branch checkout (rc=${conc_rc}, out=[$(cat "$cv.out")], side=$(git -C "$cv" rev-parse side))"
fi
}
run_case v_detached_then_branch case_v_detached_then_branch

# --- case w_index_reset_mid_run ---
case_w_index_reset_mid_run() {
# (w) The real index is reset to empty mid-run: the frozen tree still holds what was staged
# when commit-clean started, so the commit is that tree (never an empty commit), and the reset
# index is left exactly as the other operation made it.
cw="$cr/index-reset"; conc_fixture "$cw"
printf 'note\n' >"$cw/note.md"; git -C "$cw" add note.md
printf 'git read-tree --empty\n' >"$cw.act"
cw_tip="$(git -C "$cw" rev-parse HEAD)"
conc_run "$cw" "$cw.act" -m "index reset mid-run"
if [[ "$conc_rc" -eq 0 && -e "$cw.act.done" && ! -e "$cw.act.failed" ]] \
  && [[ "$(cat "$cw.out")" == "$(git -C "$cw" rev-parse HEAD)" ]] \
  && [[ "$(git -C "$cw" rev-parse HEAD^)" == "$cw_tip" ]] \
  && git -C "$cw" cat-file -e "HEAD:note.md" 2>/dev/null \
  && [[ -z "$(git -C "$cw" ls-files)" ]]; then
  pass "index reset mid-run: commit holds the frozen tree (not empty), reset index untouched"
else
  fail "index reset mid-run (rc=${conc_rc}): $(tr '\n' ' ' <"$cw.err" | cut -c1-300)"
fi
}
run_case w_index_reset_mid_run case_w_index_reset_mid_run

# --- case x_branch_advances_mid_run ---
case_x_branch_advances_mid_run() {
# (x) The branch advances mid-run (through the same stub-action route as the cases above).
cx="$cr/advance"; conc_fixture "$cx"
printf 'note\n' >"$cx/note.md"; git -C "$cx" add note.md
cat >"$cx.act" <<'ACT'
tip="$(git rev-parse HEAD)"
other="$(git commit-tree "${tip}^{tree}" -p "$tip" -m concurrent)"
git update-ref refs/heads/main "$other" "$tip"
ACT
conc_run "$cx" "$cx.act" -m "loses the race"
if conc_refused "$cx" "$cx.act" && [[ "$(git -C "$cx" log -1 --format=%s)" == "concurrent" ]] \
  && [[ "$(git -C "$cx" diff --cached --name-only)" == "note.md" ]] && grep -q 'moved' "$cx.err"; then
  pass "branch advanced mid-run: refused, concurrent tip kept, staging untouched"
else
  fail "branch advanced mid-run (rc=${conc_rc}): $(tr '\n' ' ' <"$cx.err" | cut -c1-300)"
fi
}
run_case x_branch_advances_mid_run case_x_branch_advances_mid_run

# --- case y_shallow_amend ---
case_y_shallow_amend() {
# (y) Shallow clone: the tip's parent header names an object this clone does not have.
cy_src="$cr/shallow-src"; make_fixture "$cy_src"
printf 'two\n' >"$cy_src/two.txt"; git -C "$cy_src" add two.txt; git -C "$cy_src" commit -q -m two
cy="$cr/shallow"
git clone -q --depth 1 "file://$cy_src" "$cy" 2>/dev/null
git -C "$cy" config user.name "Test User"; git -C "$cy" config user.email "codex@openai.com"
mkdir -p "$cy/scripts/git"
for helper in commit-clean.sh verify-staged-for-commit.sh banned_attribution_lib.sh private_literal_gate.py; do
  install -m 0755 "$SCRIPT_DIR/$helper" "$cy/scripts/git/$helper"
done
printf 'amended\n' >"$cy/two.txt"; git -C "$cy" add two.txt
cy_tip="$(git -C "$cy" rev-parse HEAD)"
run_in_repo "$cy" bash "$cc" --amend -m "shallow amend" >"$cr/shallow.out" 2>"$cr/shallow.err" && cy_rc=0 || cy_rc=$?
cy_out="$(cat "$cr/shallow.out")"
# A refusal prints exactly zero bytes on stdout (compared as raw bytes, not through $(...)).
if [[ "$cy_rc" -ne 0 && "$(wc -c <"$cr/shallow.out" | tr -d ' ')" -eq 0 && "$(git -C "$cy" rev-parse HEAD)" == "$cy_tip" ]] \
  && grep -q 'not available' "$cr/shallow.err"; then
  pass "--amend at a shallow tip refuses (parent object unavailable); tip unchanged"
else
  fail "shallow --amend (rc=${cy_rc}, out=[${cy_out}]): $(tr '\n' ' ' <"$cr/shallow.err" | cut -c1-300)"
fi
}
run_case y_shallow_amend case_y_shallow_amend

# --- case z_amend_merge_commit ---
case_z_amend_merge_commit() {
# (z) Amending a merge commit keeps every parent.
cz="$cr/amend-merge"; conc_fixture "$cz"
if require_merge "$cz" main feature; then
  run_in_repo "$cz" bash "$cc" -m "the merge" >/dev/null 2>&1 || fail "could not create the merge commit to amend"
  cz_parents="$(git -C "$cz" rev-list --parents -n1 HEAD | cut -d' ' -f2-)"
  printf 'more\n' >"$cz/more.txt"; git -C "$cz" add more.txt
  run_in_repo "$cz" bash "$cc" --amend -m "the merge, amended" >/dev/null 2>"$cr/amend-merge.err" && cz_rc=0 || cz_rc=$?
  if [[ "$cz_rc" -eq 0 && "$(git -C "$cz" rev-list --parents -n1 HEAD | cut -d' ' -f2-)" == "$cz_parents" \
    && "$(git -C "$cz" log -1 --format=%s)" == "the merge, amended" ]] \
    && [[ "$(printf '%s\n' "$cz_parents" | wc -w | tr -d ' ')" -eq 2 ]]; then
    pass "--amend of a merge commit keeps both parents"
  else
    fail "--amend of a merge commit (rc=${cz_rc}): $(tr '\n' ' ' <"$cr/amend-merge.err" | cut -c1-300)"
  fi
fi
}
run_case z_amend_merge_commit case_z_amend_merge_commit

# --- case aa_ref_lock_failure ---
case_aa_ref_lock_failure() {
# (aa) update-ref fails on a held ref lock although the tip did not move: Git's message stays
# and the text does not claim a moved tip.
# The loose-ref lock file only exists with the files ref backend: pin it where this Git can
# (probe --ref-format=files); on older Git the default backend is files already.
ca2="$cr/lock"
if git init -q --ref-format=files "$cr/lockprobe" 2>/dev/null; then
  FIXTURE_REF_FORMAT=files make_fixture "$ca2"
else
  make_fixture "$ca2"
fi
git -C "$ca2" branch -M main
printf 'note\n' >"$ca2/note.md"; git -C "$ca2" add note.md
ca2_tip="$(git -C "$ca2" rev-parse HEAD)"
: >"$(git -C "$ca2" rev-parse --absolute-git-dir)/refs/heads/main.lock"
run_in_repo "$ca2" env PATH="$cc_bin:$PATH" bash "$cc" -m "locked" >"$cr/lock.out" 2>"$cr/lock.err" && ca2_rc=0 || ca2_rc=$?
if [[ "$ca2_rc" -ne 0 && "$(wc -c <"$cr/lock.out" | tr -d ' ')" -eq 0 && "$(git -C "$ca2" rev-parse HEAD)" == "$ca2_tip" ]] \
  && grep -q 'Unable to create' "$cr/lock.err" && grep -q 'did not move' "$cr/lock.err" \
  && ! grep -q 'tip moved\|moved during' "$cr/lock.err"; then
  pass "ref lock failure: Git's message kept, no false 'tip moved' claim"
else
  fail "ref lock failure (rc=${ca2_rc}): $(tr '\n' ' ' <"$cr/lock.err" | cut -c1-300)"
fi
}
run_case aa_ref_lock_failure case_aa_ref_lock_failure

# --- WP-2 cases: snapshot-bound base, merge-state reads, cleanup-pending outcome ---------------
# Install a reference-transaction hook in DIR that runs ACTION (a sh script, once, from DIR as the
# worktree root against the real index) when refs/heads/main is committed, and appends
# "<old> <new>" to DIR.refs for every update that changes the value (so the log counts how many
# times the branch really advanced). This is the barrier between publishing the
# commit and the merge-state cleanup: no cooperation from commit-clean.sh is needed.
install_ref_hook() {
  local dir="$1" action="$2" gd
  gd="$(git -C "$dir" rev-parse --absolute-git-dir)"
  mkdir -p "$gd/hooks"
  cat >"$gd/hooks/reference-transaction" <<HOOK
#!/bin/sh
[ "\$1" = committed ] || exit 0
while read old new ref; do
  if [ "\$ref" = refs/heads/main ] && [ "\$old" != "\$new" ]; then
    echo "\$old \$new" >> "$dir.refs"
    if [ ! -e "$action.done" ]; then
      : > "$action.done"
      ( unset GIT_DIR GIT_INDEX_FILE GIT_WORK_TREE GIT_PREFIX; cd "$dir" && sh "$action" ) >&2 || : > "$action.failed"
    fi
  fi
done
exit 0
HOOK
  chmod 0755 "$gd/hooks/reference-transaction"
}

# Run commit-clean in DIR with no mid-run action; stdout/stderr go to DIR.out / DIR.err, status in cc_rc.
cc_run_plain() {
  local dir="$1"
  shift
  cc_rc=0
  run_in_repo "$dir" bash "$cc" "$@" >"$dir.out" 2>"$dir.err" || cc_rc=$?
}

# Common checks after a published-but-cleanup-pending outcome: status 3, stdout exactly the new
# commit id, the branch advanced exactly once to it.
cleanup_pending_basics() {
  local dir="$1" tip="$2" new
  new="$(git -C "$dir" rev-parse main)"
  [[ "$cc_rc" -eq 3 && "$new" != "$tip" ]] \
    && [[ "$(cat "$dir.out")" == "$new" && "$(grep -c '' "$dir.out")" -eq 1 ]] \
    && [[ "$(cat "$dir.refs" 2>/dev/null)" == "$tip $new" ]] \
    && [[ "$(git -C "$dir" rev-parse "${new}^")" == "$tip" ]] \
    && ! grep -q 'nothing committed\|no commit' "$dir.err"
}

# (ba) Merge files changed between the snapshot and the cleanup: published, cleanup pending.
case_ba_cleanup_pending_changed_file() {
cba="$cr/pend"; conc_fixture "$cba"
require_merge "$cba" main feature
cba_gd="$(git -C "$cba" rev-parse --absolute-git-dir)"
printf 'git rev-parse -q --git-path MERGE_MSG >/dev/null\nprintf "edited later\\n" >> "%s/MERGE_MSG"\nprintf "late\\n" > late.txt\ngit add late.txt\n' "$cba_gd" >"$cba.act"
install_ref_hook "$cba" "$cba.act"
cba_tip="$(git -C "$cba" rev-parse HEAD)"; cba_tree="$(git -C "$cba" write-tree)"
cba_head_bytes="$(cat "$cba_gd/MERGE_HEAD")"
{ cat "$cba_gd/MERGE_MSG"; printf 'edited later\n'; } >"$cba.msg.expected"
cc_run_plain "$cba" -m "merge, pending cleanup"
cba_new="$(git -C "$cba" rev-parse main)"
if cleanup_pending_basics "$cba" "$cba_tip" \
  && grep -qxF "commit-clean: published ${cba_new}; merge-state cleanup pending: MERGE_MSG (do not retry the commit)" "$cba.err" \
  && [[ "$(git -C "$cba" rev-parse "${cba_new}^{tree}")" == "$cba_tree" ]] \
  && [[ "$(git -C "$cba" rev-parse "${cba_new}^2")" == "$(git -C "$cba" rev-parse feature)" ]] \
  && [[ ! -e "$cba_gd/MERGE_HEAD" && ! -e "$cba_gd/MERGE_MODE" ]] \
  && cmp -s "$cba_gd/MERGE_MSG" "$cba.msg.expected" \
  && [[ "$(git -C "$cba" diff --cached --name-only)" == "late.txt" ]] \
  && ! git -C "$cba" cat-file -e "${cba_new}:late.txt" 2>/dev/null \
  && [[ -e "$cba.act.done" && ! -e "$cba.act.failed" && -n "$cba_head_bytes" ]]; then
  pass "merge file changed before cleanup: published once, status 3, changed file kept, later staging untouched"
else
  fail "cleanup pending, changed MERGE_MSG (rc=${cc_rc}, out=[$(cat "$cba.out")]): $(tr '\n' ' ' <"$cba.err" | cut -c1-300)"
fi
}
run_case ba_cleanup_pending_changed_file case_ba_cleanup_pending_changed_file

# (bb) Ordinary Git replaces the merge state at the barrier (abort, then a new merge): the new
# merge's files are never removed.
case_bb_cleanup_pending_new_merge() {
cbb="$cr/newmerge"; conc_fixture "$cbb"
git -C "$cbb" branch other "$(git -C "$cbb" rev-list --max-parents=0 HEAD)"
git -C "$cbb" checkout -q other; printf 'o\n' >"$cbb/other.txt"; git -C "$cbb" add other.txt
git -C "$cbb" commit -q -m other; git -C "$cbb" checkout -q main
require_merge "$cbb" main feature
printf 'git merge --abort\ngit merge --no-commit other >/dev/null\n' >"$cbb.act"
install_ref_hook "$cbb" "$cbb.act"
cbb_gd="$(git -C "$cbb" rev-parse --absolute-git-dir)"
cbb_tip="$(git -C "$cbb" rev-parse HEAD)"; cbb_tree="$(git -C "$cbb" write-tree)"
cc_run_plain "$cbb" -m "merge, replaced"
cbb_new="$(git -C "$cbb" rev-parse main)"
if cleanup_pending_basics "$cbb" "$cbb_tip" \
  && grep -qxF "commit-clean: published ${cbb_new}; merge-state cleanup pending: MERGE_HEAD MERGE_MODE MERGE_MSG (do not retry the commit)" "$cbb.err" \
  && [[ "$(git -C "$cbb" rev-parse "${cbb_new}^{tree}")" == "$cbb_tree" ]] \
  && [[ "$(git -C "$cbb" rev-parse -q --verify MERGE_HEAD)" == "$(git -C "$cbb" rev-parse other)" ]] \
  && grep -q 'other' "$cbb_gd/MERGE_MSG" && [[ -e "$cbb_gd/MERGE_MODE" && "$(cat "$cbb_gd/MERGE_MODE")" != "no-ff" ]] \
  && [[ -e "$cbb.act.done" && ! -e "$cbb.act.failed" ]]; then
  pass "merge state replaced by ordinary Git at the barrier: published once, status 3, new merge files kept"
else
  fail "cleanup pending, replaced merge (rc=${cc_rc}, out=[$(cat "$cbb.out")]): $(tr '\n' ' ' <"$cbb.err" | cut -c1-300)"
fi
}
run_case bb_cleanup_pending_new_merge case_bb_cleanup_pending_new_merge

# (bc) Ordinary Git aborts the merge at the barrier: the files are already gone, nothing is pending.
case_bc_cleanup_already_done() {
cbc="$cr/abort-after"; conc_fixture "$cbc"
require_merge "$cbc" main feature
printf 'git merge --abort\n' >"$cbc.act"
install_ref_hook "$cbc" "$cbc.act"
cbc_gd="$(git -C "$cbc" rev-parse --absolute-git-dir)"
cc_run_plain "$cbc" -m "merge, aborted after publish"
if [[ "$cc_rc" -eq 0 && "$(cat "$cbc.out")" == "$(git -C "$cbc" rev-parse main)" ]] \
  && ! grep -q 'cleanup pending' "$cbc.err" && [[ -e "$cbc.act.done" && ! -e "$cbc.act.failed" ]] \
  && [[ ! -e "$cbc_gd/MERGE_HEAD" && ! -e "$cbc_gd/MERGE_MSG" ]]; then
  pass "merge files already gone at cleanup: success, nothing pending"
else
  fail "merge aborted after publish (rc=${cc_rc}): $(tr '\n' ' ' <"$cbc.err" | cut -c1-300)"
fi
}
run_case bc_cleanup_already_done case_bc_cleanup_already_done

# (bd) A merge file that cannot be removed: published, cleanup pending (never a "no commit" claim).
case_bd_cleanup_pending_removal_fails() {
cbd="$cr/rmfail"; conc_fixture "$cbd"
require_merge "$cbd" main feature
mkdir -p "$cr/rmshim"
real_rm="$(command -v rm)"
printf '#!/bin/sh\ncase "$*" in *MERGE_MSG*) exit 1 ;; esac\nexec "%s" "$@"\n' "$real_rm" >"$cr/rmshim/rm"
chmod 0755 "$cr/rmshim/rm"
printf ':\n' >"$cbd.act"
install_ref_hook "$cbd" "$cbd.act"
cbd_gd="$(git -C "$cbd" rev-parse --absolute-git-dir)"
cbd_tip="$(git -C "$cbd" rev-parse HEAD)"
cc_rc=0
run_in_repo "$cbd" env PATH="$cr/rmshim:$PATH" bash "$cc" -m "merge, rm fails" >"$cbd.out" 2>"$cbd.err" || cc_rc=$?
cbd_new="$(git -C "$cbd" rev-parse main)"
if cleanup_pending_basics "$cbd" "$cbd_tip" \
  && grep -qxF "commit-clean: published ${cbd_new}; merge-state cleanup pending: MERGE_MSG (do not retry the commit)" "$cbd.err" \
  && [[ ! -e "$cbd_gd/MERGE_HEAD" && -f "$cbd_gd/MERGE_MSG" ]]; then
  pass "merge file removal failure: published once, status 3, the file is reported"
else
  fail "removal failure (rc=${cc_rc}): $(tr '\n' ' ' <"$cbd.err" | cut -c1-300)"
fi
}
run_case bd_cleanup_pending_removal_fails case_bd_cleanup_pending_removal_fails

# (be) MERGE_HEAD is a directory (wrong type): refuse, change nothing, nothing on stdout.
case_be_merge_head_wrong_type() {
cbe="$cr/wrongtype"; conc_fixture "$cbe"
printf 'note\n' >"$cbe/note.txt"; git -C "$cbe" add note.txt
mkdir "$cbe/.git/MERGE_HEAD"
cbe_tip="$(git -C "$cbe" rev-parse HEAD)"
cc_run_plain "$cbe" -m "must refuse"
if [[ "$cc_rc" -eq 1 && "$(wc -c <"$cbe.out" | tr -d ' ')" -eq 0 && "$(git -C "$cbe" rev-parse HEAD)" == "$cbe_tip" ]] \
  && grep -q 'MERGE_HEAD' "$cbe.err" && grep -q 'not a regular file' "$cbe.err" \
  && [[ -d "$cbe/.git/MERGE_HEAD" && "$(git -C "$cbe" diff --cached --name-only)" == "note.txt" ]] \
  && [[ -z "$(leftover_private "$cbe")" ]]; then
  pass "MERGE_HEAD of the wrong type (a directory): refused, zero stdout bytes, nothing changed"
else
  fail "wrong-type MERGE_HEAD (rc=${cc_rc}, out=[$(cat "$cbe.out")]): $(tr '\n' ' ' <"$cbe.err" | cut -c1-300)"
fi
}
run_case be_merge_head_wrong_type case_be_merge_head_wrong_type

# (bf) Existing merge metadata that cannot be read: refuse. The test-only seam
# COMMIT_CLEAN_TEST_READ_FAIL=<file name> makes the read of that file fail deterministically
# (permission bits do not stop root); a real unreadable file is also tried when that works here.
case_bf_merge_state_read_failure() {
for victim in MERGE_HEAD MERGE_MODE MERGE_MSG; do
  cbf="$cr/readfail-$victim"; conc_fixture "$cbf"
  require_merge "$cbf" main feature
  cbf_tip="$(git -C "$cbf" rev-parse HEAD)"
  cc_rc=0
  run_in_repo "$cbf" env COMMIT_CLEAN_TEST_READ_FAIL="$victim" bash "$cc" -m "must refuse" >"$cbf.out" 2>"$cbf.err" || cc_rc=$?
  if [[ "$cc_rc" -eq 1 && "$(wc -c <"$cbf.out" | tr -d ' ')" -eq 0 && "$(git -C "$cbf" rev-parse HEAD)" == "$cbf_tip" ]] \
    && grep -q "cannot read.*${victim}" "$cbf.err" \
    && [[ -f "$cbf/.git/MERGE_HEAD" && -f "$cbf/.git/MERGE_MSG" ]] && [[ -z "$(leftover_private "$cbf")" ]]; then
    pass "unreadable ${victim} (injected read failure): refused, zero stdout bytes, merge files kept"
  else
    fail "read failure on ${victim} (rc=${cc_rc}, out=[$(cat "$cbf.out")]): $(tr '\n' ' ' <"$cbf.err" | cut -c1-300)"
  fi
done
cbg="$cr/chmod"; conc_fixture "$cbg"
require_merge "$cbg" main feature
chmod 000 "$cbg/.git/MERGE_HEAD"
if cat "$cbg/.git/MERGE_HEAD" >/dev/null 2>&1; then
  echo "NOTE: file permissions do not block reads here (root?); real unreadable-file case skipped"
else
  cbg_tip="$(git -C "$cbg" rev-parse HEAD)"
  cc_run_plain "$cbg" -m "must refuse"
  chmod 0644 "$cbg/.git/MERGE_HEAD"
  if [[ "$cc_rc" -eq 1 && ! -s "$cbg.out" && "$(git -C "$cbg" rev-parse HEAD)" == "$cbg_tip" ]] && grep -q 'cannot read.*MERGE_HEAD' "$cbg.err"; then
    pass "chmod 000 MERGE_HEAD: refused"
  else
    fail "chmod 000 MERGE_HEAD (rc=${cc_rc})"
  fi
fi
}
run_case bf_merge_state_read_failure case_bf_merge_state_read_failure

# (bh) Trailing newlines in MERGE_HEAD are part of the snapshot: appending one mid-run is a change.
case_bh_merge_head_trailing_newline() {
cbh="$cr/trailing"; conc_fixture "$cbh"
require_merge "$cbh" main feature
printf '\n\n' >>"$cbh/.git/MERGE_HEAD"
printf 'printf "\\n" >> .git/MERGE_HEAD\n' >"$cbh.act"
cbh_tip="$(git -C "$cbh" rev-parse HEAD)"
conc_run "$cbh" "$cbh.act" -m "newline appended mid-run"
if conc_refused "$cbh" "$cbh.act" && [[ "$(git -C "$cbh" rev-parse HEAD)" == "$cbh_tip" ]] && grep -q 'MERGE_HEAD' "$cbh.err"; then
  pass "a trailing-newline-only change to MERGE_HEAD mid-run is detected: refused"
else
  fail "trailing newline change (rc=${conc_rc}): $(tr '\n' ' ' <"$cbh.err" | cut -c1-300)"
fi
}
run_case bh_merge_head_trailing_newline case_bh_merge_head_trailing_newline

# (bi) The staged-delta check gets the recorded tip as --base (the empty tree on an unborn branch),
# for a normal commit, an amend, a dry run and a detached HEAD.
case_bi_verify_receives_base() {
bi_log="$cr/verify-args.log"
bi_stub='#!/usr/bin/env bash
printf "%s\n" "$*" >> "$VERIFY_LOG"
exit 0'
bi_run() { # dir args...
  local d="$1"; shift
  run_in_repo "$d" env VERIFY_LOG="$bi_log" bash "$cc" "$@" >/dev/null 2>&1 || true
}
cbi="$cr/base-normal"; make_fixture "$cbi"; printf '%s\n' "$bi_stub" >"$cbi/scripts/git/verify-staged-for-commit.sh"
bi_tip="$(git -C "$cbi" rev-parse HEAD)"
printf 'n\n' >"$cbi/n.txt"; git -C "$cbi" add n.txt
bi_run "$cbi" -m normal
bi_normal="$(cat "$bi_log")"; : >"$bi_log"
printf 'n2\n' >"$cbi/n.txt"; git -C "$cbi" add n.txt
bi_amend_tip="$(git -C "$cbi" rev-parse HEAD)"
bi_run "$cbi" --amend -m amended
bi_amend="$(cat "$bi_log")"; : >"$bi_log"
printf 'n3\n' >"$cbi/n3.txt"; git -C "$cbi" add n3.txt
bi_dry_tip="$(git -C "$cbi" rev-parse HEAD)"
bi_run "$cbi" --dry-run -m dry
bi_dry="$(cat "$bi_log")"; : >"$bi_log"
git -C "$cbi" checkout -q --detach
bi_det_tip="$(git -C "$cbi" rev-parse HEAD)"
bi_run "$cbi" -m detached
bi_det="$(cat "$bi_log")"; : >"$bi_log"
cbu="$cr/base-unborn"; mkdir -p "$cbu/scripts/git"; git -C "$cbu" init -q
git -C "$cbu" config user.name "Test User"; git -C "$cbu" config user.email "codex@openai.com"
for helper in commit-clean.sh banned_attribution_lib.sh private_literal_gate.py; do
  install -m 0755 "$SCRIPT_DIR/$helper" "$cbu/scripts/git/$helper"
done
printf '%s\n' "$bi_stub" >"$cbu/scripts/git/verify-staged-for-commit.sh"
printf 'u\n' >"$cbu/u.txt"; git -C "$cbu" add u.txt
bi_empty="$(git -C "$cbu" hash-object -t tree /dev/null)"
bi_run "$cbu" -m unborn
bi_unborn="$(cat "$bi_log")"
if [[ "$bi_normal" == "--base $bi_tip" && "$bi_amend" == "--amend --base $bi_amend_tip" \
  && "$bi_dry" == "--base $bi_dry_tip" && "$bi_det" == "--base $bi_det_tip" && "$bi_unborn" == "--base $bi_empty" ]]; then
  pass "staged-delta check receives the recorded tip as --base (empty tree when unborn; amend, dry run, detached)"
else
  fail "verify --base args: normal=[$bi_normal] amend=[$bi_amend] dry=[$bi_dry] detached=[$bi_det] unborn=[$bi_unborn]"
fi
}
run_case bi_verify_receives_base case_bi_verify_receives_base

# (bj) A merge finalized inside a linked worktree: that worktree's own merge files are cleaned.
case_bj_linked_worktree_merge() {
cbj="$cr/lw-main"; conc_fixture "$cbj"
cbj_wt="$cr/lw-wt"
git -C "$cbj" worktree add -q -b lwbranch "$cbj_wt" main >/dev/null 2>&1
mkdir -p "$cbj_wt/scripts/git"
for helper in commit-clean.sh verify-staged-for-commit.sh banned_attribution_lib.sh private_literal_gate.py; do
  install -m 0755 "$SCRIPT_DIR/$helper" "$cbj_wt/scripts/git/$helper"
done
git -C "$cbj_wt" merge --no-commit --no-ff feature >/dev/null 2>&1 || true
cbj_gd="$(git -C "$cbj_wt" rev-parse --absolute-git-dir)"
cbj_main="$(git -C "$cbj" rev-parse main)"
cbj_sha="$(run_in_repo "$cbj_wt" bash "$cc" -m "merge in linked worktree" 2>"$cr/lw.err")" && cbj_rc=0 || cbj_rc=$?
if [[ -f "$cbj_wt/.git" && "$cbj_rc" -eq 0 && "$(git -C "$cbj_wt" rev-parse lwbranch)" == "$cbj_sha" ]] \
  && [[ "$(git -C "$cbj" rev-parse main)" == "$cbj_main" ]] \
  && [[ "$(git -C "$cbj" rev-list --parents -n1 "$cbj_sha" | wc -w | tr -d ' ')" -eq 3 ]] \
  && [[ ! -e "$cbj_gd/MERGE_HEAD" && ! -e "$cbj_gd/MERGE_MSG" && ! -e "$cbj_gd/MERGE_MODE" ]]; then
  pass "merge finalized in a linked worktree: two parents, that worktree's merge files cleaned"
else
  fail "linked worktree merge (rc=${cbj_rc}): $(tr '\n' ' ' <"$cr/lw.err" | cut -c1-300)"
fi
}
run_case bj_linked_worktree_merge case_bj_linked_worktree_merge

lib_finish commit_clean_concurrency_test
