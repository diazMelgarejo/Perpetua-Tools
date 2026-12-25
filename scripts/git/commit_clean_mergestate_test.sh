#!/usr/bin/env bash
# Merge-state cases for commit-clean: the exact bytes of MERGE_HEAD, MERGE_MODE and MERGE_MSG are
# snapshotted, revalidated before publication and compared again before each file is removed.
# Each file is changed on its own (a message-only replacement included), NUL bytes are treated
# losslessly, a failed read or compare is not a mismatch, and fixture paths are data. Run it
# directly or through commit_clean_test.sh. Shared helpers live in commit_clean_test_lib.sh.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=commit_clean_test_lib.sh
source "$SCRIPT_DIR/commit_clean_test_lib.sh"

merge_victims=(MERGE_HEAD MERGE_MODE MERGE_MSG)

# Write the sh action FILE: it sets gd to the git directory, then runs BODY (static text).
ms_action() { printf '%s\n' 'gd="$(git rev-parse --absolute-git-dir)"' "$2" >"$1"; }
# Print the static action body that changes only victim $1 ($2 = text | nul).
ms_body() {
  case "$1.$2" in
    MERGE_HEAD.text) printf '%s' 'printf "\n" >> "$gd/MERGE_HEAD"' ;;
    MERGE_MODE.text) printf '%s' 'printf x >> "$gd/MERGE_MODE"' ;;
    MERGE_MSG.text) printf '%s' 'printf "replaced message\n" > "$gd/MERGE_MSG.new" && mv "$gd/MERGE_MSG.new" "$gd/MERGE_MSG"' ;;
    MERGE_HEAD.nul) printf '%s' 'printf "\0" >> "$gd/MERGE_HEAD"' ;;
    MERGE_MODE.nul) printf '%s' 'printf "\0" >> "$gd/MERGE_MODE"' ;;
    MERGE_MSG.nul) printf '%s' 'printf "\0" >> "$gd/MERGE_MSG"' ;;
  esac
}
# Build in $3 the bytes victim $1 must hold after ms_body $1 $2, from the original copy $4.
ms_expect() {
  case "$1.$2" in
    MERGE_HEAD.text) { cat "$4"; printf '\n'; } >"$3" ;;
    MERGE_MODE.text) { cat "$4"; printf x; } >"$3" ;;
    MERGE_MSG.text) printf 'replaced message\n' >"$3" ;;
    *.nul) { cat "$4"; printf '\0'; } >"$3" ;;
  esac
}
# Copy the three merge files of DIR to DIR.orig.<NAME> (the bytes before the run).
ms_save() {
  local gd n
  gd="$(git -C "$1" rev-parse --absolute-git-dir)"
  for n in "${merge_victims[@]}"; do cp -- "$gd/$n" "$1.orig.$n"; done
}
# Succeed when file NAME of DIR is byte-identical to its saved original.
ms_same() { cmp -s "$(git -C "$1" rev-parse --absolute-git-dir)/$2" "$1.orig.$2"; }
# Run commit-clean in DIR; extra environment words come before --, its arguments after:
# ms_run DIR [ENV=VAL ...] -- ARGS... (status in cc_rc, output in DIR.out / DIR.err).
ms_run() {
  local d="$1" e=()
  shift
  while [[ "$1" != -- ]]; do e+=("$1"); shift; done
  shift
  cc_rc=0
  run_in_repo "$d" env PATH="$cc_bin:$PATH" ${e[@]+"${e[@]}"} bash "$cc" "$@" >"$d.out" 2>"$d.err" || cc_rc=$?
}
# A refusal before publication in DIR: status 1, zero stdout bytes, ACT ran, nothing left over,
# and the branch is still at TIP. ms_refused DIR ACT TIP.
ms_refused() {
  [[ "$cc_rc" -eq 1 && ! -s "$1.out" && -e "$2.done" && ! -e "$2.failed" ]] \
    && [[ -z "$(leftover_private "$1")" && "$(git -C "$1" rev-parse main)" == "$3" ]]
}
# A merge fixture with the three merge files present.
ms_fixture() {
  conc_fixture "$1"
  require_merge "$1" main feature
}

# Each merge file is changed on its own while the gates run (MERGE_MSG: replaced by a different
# message only): the run refuses, names that file, advances nothing and leaves all three as found.
case_n_prepublish_change_each() {
for v in "${merge_victims[@]}"; do
  n="$cr/pre-$v"; ms_fixture "$n"; ms_save "$n"
  ms_action "$n.act" "$(ms_body "$v" text)"
  tip="$(git -C "$n" rev-parse main)"
  ms_run "$n" CC_MID_ACTION="$n.act" CC_ROOT="$n" -- -m "changed before publication"
  ms_expect "$v" text "$n.want" "$n.orig.$v"
  ok=1
  for o in "${merge_victims[@]}"; do
    [[ "$o" == "$v" ]] && continue
    ms_same "$n" "$o" || ok=0
  done
  if ms_refused "$n" "$n.act" "$tip" && [[ "$ok" -eq 1 ]] \
    && cmp -s "$(git -C "$n" rev-parse --absolute-git-dir)/$v" "$n.want" \
    && grep -q "merge state ($v) changed" "$n.err"; then
    pass "only ${v} changed before publication: refused naming it, nothing published, the others untouched"
  else
    fail "pre-publication change of ${v} (rc=${cc_rc}): $(tr '\n' ' ' <"$n.err" | cut -c1-300)"
  fi
done
}
run_case n_prepublish_change_each case_n_prepublish_change_each

# Each merge file is changed on its own after the ref advanced: published once, exit 3, stdout
# exactly the new id and a newline, only that file pending and left as changed, the others removed.
case_o_postpublish_change_each() {
for v in "${merge_victims[@]}"; do
  n="$cr/post-$v"; ms_fixture "$n"; ms_save "$n"
  ms_action "$n.act" "$(ms_body "$v" text)"
  install_ref_hook "$n" "$n.act"
  tip="$(git -C "$n" rev-parse main)"
  ms_run "$n" -- -m "changed after publication"
  new="$(git -C "$n" rev-parse main)"
  ms_expect "$v" text "$n.want" "$n.orig.$v"
  gone=1
  for o in "${merge_victims[@]}"; do
    [[ "$o" == "$v" ]] && continue
    [[ ! -e "$(git -C "$n" rev-parse --absolute-git-dir)/$o" ]] || gone=0
  done
  if cleanup_pending_basics "$n" "$tip" && [[ "$gone" -eq 1 ]] \
    && cmp -s "$(git -C "$n" rev-parse --absolute-git-dir)/$v" "$n.want" \
    && grep -qxF "commit-clean: published ${new}; merge-state cleanup pending: ${v} (do not retry the commit)" "$n.err"; then
    pass "only ${v} changed after publication: status 3, exactly the new id on stdout, that file kept, the others removed"
  else
    fail "post-publication change of ${v} (rc=${cc_rc}): $(tr '\n' ' ' <"$n.err" | cut -c1-300)"
  fi
done
}
run_case o_postpublish_change_each case_o_postpublish_change_each

# A single appended NUL byte is a change: it refuses before publication and, after publication,
# keeps the file and exits 3 (a Bash variable would drop the NUL and call the bytes equal).
case_p_nul_only_append() {
for v in "${merge_victims[@]}"; do
  n="$cr/nulpre-$v"; ms_fixture "$n"; ms_save "$n"
  ms_action "$n.act" "$(ms_body "$v" nul)"
  tip="$(git -C "$n" rev-parse main)"
  ms_run "$n" CC_MID_ACTION="$n.act" CC_ROOT="$n" -- -m "nul before publication"
  ms_expect "$v" nul "$n.want" "$n.orig.$v"
  if ms_refused "$n" "$n.act" "$tip" && grep -q "merge state ($v) changed" "$n.err" \
    && cmp -s "$(git -C "$n" rev-parse --absolute-git-dir)/$v" "$n.want"; then
    pass "a NUL-only append to ${v} while the gates run is a change: refused, nothing published"
  else
    fail "NUL append to ${v} before publication (rc=${cc_rc}): $(tr '\n' ' ' <"$n.err" | cut -c1-300)"
  fi
  n="$cr/nulpost-$v"; ms_fixture "$n"; ms_save "$n"
  ms_action "$n.act" "$(ms_body "$v" nul)"
  install_ref_hook "$n" "$n.act"
  tip="$(git -C "$n" rev-parse main)"
  ms_run "$n" -- -m "nul after publication"
  new="$(git -C "$n" rev-parse main)"
  ms_expect "$v" nul "$n.want" "$n.orig.$v"
  if cleanup_pending_basics "$n" "$tip" \
    && cmp -s "$(git -C "$n" rev-parse --absolute-git-dir)/$v" "$n.want" \
    && grep -qxF "commit-clean: published ${new}; merge-state cleanup pending: ${v} (do not retry the commit)" "$n.err"; then
    pass "a NUL-only append to ${v} after publication: status 3, file kept byte for byte"
  else
    fail "NUL append to ${v} after publication (rc=${cc_rc}): $(tr '\n' ' ' <"$n.err" | cut -c1-300)"
  fi
done
}
run_case p_nul_only_append case_p_nul_only_append

# Unchanged files that hold NUL bytes compare equal and are removed (status 0); a MERGE_HEAD that
# holds a NUL, or text that is not an object id, is refused before anything is published and
# every merge file is left byte for byte as found.
case_q_malformed_metadata() {
n="$cr/nul-clean"; ms_fixture "$n"
gd="$(git -C "$n" rev-parse --absolute-git-dir)"
printf 'a\0b\0\0' >>"$gd/MERGE_MSG"; printf '\0' >>"$gd/MERGE_MODE"
ms_run "$n" -- -m "NUL bytes in unchanged files"
if [[ "$cc_rc" -eq 0 && "$(cat "$n.out")" == "$(git -C "$n" rev-parse main)" ]] \
  && [[ ! -e "$gd/MERGE_HEAD" && ! -e "$gd/MERGE_MODE" && ! -e "$gd/MERGE_MSG" ]] \
  && ! grep -q 'cleanup pending' "$n.err"; then
  pass "unchanged merge files holding NUL bytes: published, removed, status 0"
else
  fail "NUL bytes in unchanged files (rc=${cc_rc}): $(tr '\n' ' ' <"$n.err" | cut -c1-300)"
fi
for bad in nul text empty whitespace embedded comment blank-line missing blob; do
  n="$cr/badhead-$bad"; ms_fixture "$n"
  gd="$(git -C "$n" rev-parse --absolute-git-dir)"
  parent="$(cat "$gd/MERGE_HEAD")"
  case "$bad" in
    nul) printf '\0' >>"$gd/MERGE_HEAD" ;;
    text) printf 'not-an-object-id\n' >"$gd/MERGE_HEAD" ;;
    empty) : >"$gd/MERGE_HEAD" ;;
    whitespace) printf ' \n' >"$gd/MERGE_HEAD" ;;
    embedded) printf '%s %s\n' "${parent:0:8}" "${parent:8}" >"$gd/MERGE_HEAD" ;;
    comment) printf '%s#comment\n' "$parent" >"$gd/MERGE_HEAD" ;;
    blank-line) printf '\n' >>"$gd/MERGE_HEAD" ;;
    missing) printf '%040d\n' 0 >"$gd/MERGE_HEAD" ;;
    blob) git -C "$n" hash-object -w --stdin <<<"not a commit" >"$gd/MERGE_HEAD" ;;
  esac
  ms_save "$n"
  tip="$(git -C "$n" rev-parse main)"
  ms_run "$n" -- -m "malformed MERGE_HEAD"
  if [[ "$cc_rc" -eq 1 && ! -s "$n.out" && "$(git -C "$n" rev-parse main)" == "$tip" ]] \
    && ms_same "$n" MERGE_HEAD && ms_same "$n" MERGE_MODE && ms_same "$n" MERGE_MSG \
    && [[ -z "$(leftover_private "$n")" ]] && grep -q 'MERGE_HEAD' "$n.err"; then
    pass "malformed MERGE_HEAD (${bad}): refused, zero stdout bytes, nothing published, merge files untouched"
  else
    fail "malformed MERGE_HEAD ${bad} (rc=${cc_rc}, out=[$(cat "$n.out")]): $(tr '\n' ' ' <"$n.err" | cut -c1-300)"
  fi
done
}
run_case q_malformed_metadata case_q_malformed_metadata

# A closed stdout after publication must still report the published SHA and any pending files.
case_closed_stdout() {
  local mode n rc tip new
  for mode in clean pending; do
    n="$cr/$mode"; ms_fixture "$n"
    if [[ "$mode" == pending ]]; then
      ms_action "$n.act" 'printf "replacement\n" >"$gd/MERGE_MSG"'
      install_ref_hook "$n" "$n.act"
    fi
    tip="$(git -C "$n" rev-parse HEAD)"
    rc=0
    # Rust coreutils env reopens closed standard descriptors on /dev/null. Launch Bash
    # directly so the publisher actually inherits a closed fd 1 on every runner.
    PATH="$cc_bin:$PATH" run_in_repo "$n" "$BASH" "$cc" -m "closed stdout" >&- 2>"$n.err" || rc=$?
    new="$(git -C "$n" rev-parse HEAD)"
    if [[ "$rc" -ne 3 || "$new" == "$tip" ]] ||
      ! grep -qxF "commit-clean: published $new; could not write SHA to stdout (do not retry the commit)" "$n.err"; then
      fail "closed stdout ($mode): rc=$rc, published SHA must be reported"
    elif [[ "$mode" == pending ]] &&
      ! grep -qxF "commit-clean: published $new; merge-state cleanup pending: MERGE_MSG (do not retry the commit)" "$n.err"; then
      fail "closed stdout must also identify the pending merge file"
    else
      pass "closed stdout ($mode): status 3 with the published SHA and any pending cleanup"
    fi
  done
}
run_case closed_stdout case_closed_stdout

# Exercise a real broken pipe as well as a closed descriptor: SIGPIPE must not terminate the
# publisher before it reports the irreversible update. The reader closes before gates finish.
case_broken_pipe() {
  local n tip new rc
  n="$cr/broken-pipe"; ms_fixture "$n"
  tip="$(git -C "$n" rev-parse HEAD)"
  rc=0
  run_in_repo "$n" env PATH="$cc_bin:$PATH" bash "$cc" -m "broken pipe" 2>"$n.err" | (exit 0) || rc=$?
  new="$(git -C "$n" rev-parse HEAD)"
  if [[ "$rc" -eq 3 && "$new" != "$tip" ]] &&
    grep -qxF "commit-clean: published $new; could not write SHA to stdout (do not retry the commit)" "$n.err"; then
    pass "broken pipe: status 3 with the published SHA"
  else
    fail "broken pipe: rc=$rc, published SHA must be reported"
  fi
}
run_case broken_pipe case_broken_pipe

# A compare that ERRORS is not a mismatch: a cmp that starts failing (status 2) once the flag file
# exists refuses before publication (naming the compare, not a change) and, after publication,
# keeps every merge file and exits 3 with the new id on stdout.
case_r_compare_error() {
mkdir -p "$cr/cmpshim"
cat >"$cr/cmpshim/cmp" <<'SHIM'
#!/bin/sh
if [ -e "$CMP_FAIL_FLAG" ]; then exit 2; fi
exec "$CMP_REAL" "$@"
SHIM
chmod 0755 "$cr/cmpshim/cmp"
real_cmp="$(command -v cmp)"
n="$cr/cmp-pre"; ms_fixture "$n"; ms_save "$n"
printf '%s\n' ': >"$CMP_FAIL_FLAG"' >"$n.act"
tip="$(git -C "$n" rev-parse main)"
ms_run "$n" PATH="$cr/cmpshim:$cc_bin:$PATH" CMP_FAIL_FLAG="$n.flag" CMP_REAL="$real_cmp" CC_MID_ACTION="$n.act" CC_ROOT="$n" -- -m "compare error before publication"
if ms_refused "$n" "$n.act" "$tip" && grep -q 'cannot compare' "$n.err" && ! grep -q 'merge state (.*) changed' "$n.err" \
  && ms_same "$n" MERGE_HEAD && ms_same "$n" MERGE_MODE && ms_same "$n" MERGE_MSG; then
  pass "compare error before publication: refused as a compare failure (not a change), nothing published"
else
  fail "compare error before publication (rc=${cc_rc}): $(tr '\n' ' ' <"$n.err" | cut -c1-300)"
fi
n="$cr/cmp-post"; ms_fixture "$n"; ms_save "$n"
printf '%s\n' ': >"$CMP_FAIL_FLAG"' >"$n.act"
install_ref_hook "$n" "$n.act"
tip="$(git -C "$n" rev-parse main)"
ms_run "$n" PATH="$cr/cmpshim:$cc_bin:$PATH" CMP_FAIL_FLAG="$n.flag" CMP_REAL="$real_cmp" -- -m "compare error after publication"
new="$(git -C "$n" rev-parse main)"
if cleanup_pending_basics "$n" "$tip" && ms_same "$n" MERGE_HEAD && ms_same "$n" MERGE_MODE && ms_same "$n" MERGE_MSG \
  && grep -qxF "commit-clean: published ${new}; merge-state cleanup pending: MERGE_HEAD MERGE_MODE MERGE_MSG (do not retry the commit)" "$n.err"; then
  pass "compare error after publication: status 3, new id on stdout, all three merge files kept"
else
  fail "compare error after publication (rc=${cc_rc}): $(tr '\n' ' ' <"$n.err" | cut -c1-300)"
fi
}
run_case r_compare_error case_r_compare_error

# A read that fails or finds a wrong type AFTER publication leaves only that file in place and
# pending (the injected read failure starts when the flag file exists; a symlink is a wrong type).
case_s_postpublish_unreadable() {
n="$cr/read-post"; ms_fixture "$n"
printf '%s\n' ': >"$RF_FLAG"' >"$n.act"
install_ref_hook "$n" "$n.act"
gd="$(git -C "$n" rev-parse --absolute-git-dir)"; ms_save "$n"
tip="$(git -C "$n" rev-parse main)"
ms_run "$n" COMMIT_CLEAN_TEST_READ_FAIL=MERGE_MSG COMMIT_CLEAN_TEST_READ_FAIL_WHEN="$n.flag" RF_FLAG="$n.flag" -- -m "unreadable after publication"
new="$(git -C "$n" rev-parse main)"
if cleanup_pending_basics "$n" "$tip" && ms_same "$n" MERGE_MSG && [[ ! -e "$gd/MERGE_HEAD" && ! -e "$gd/MERGE_MODE" ]] \
  && grep -qxF "commit-clean: published ${new}; merge-state cleanup pending: MERGE_MSG (do not retry the commit)" "$n.err"; then
  pass "MERGE_MSG unreadable after publication: status 3, only it pending and kept"
else
  fail "unreadable after publication (rc=${cc_rc}): $(tr '\n' ' ' <"$n.err" | cut -c1-300)"
fi
if on_windows && ! ln -s /nonexistent-merge-target "$cr/link-probe" 2>/dev/null; then
  skip "MERGE_MSG replaced by a symlink: this Windows account cannot create a dangling symlink"
  return 0
fi
n="$cr/link-post"; ms_fixture "$n"
ms_action "$n.act" 'rm -f "$gd/MERGE_MSG" && ln -s /nonexistent-merge-target "$gd/MERGE_MSG"'
install_ref_hook "$n" "$n.act"
gd="$(git -C "$n" rev-parse --absolute-git-dir)"
tip="$(git -C "$n" rev-parse main)"
ms_run "$n" -- -m "symlink after publication"
new="$(git -C "$n" rev-parse main)"
if cleanup_pending_basics "$n" "$tip" && [[ -L "$gd/MERGE_MSG" && ! -e "$gd/MERGE_HEAD" && ! -e "$gd/MERGE_MODE" ]] \
  && grep -qxF "commit-clean: published ${new}; merge-state cleanup pending: MERGE_MSG (do not retry the commit)" "$n.err"; then
  pass "MERGE_MSG replaced by a symlink after publication: status 3, the link is kept and pending"
else
  fail "symlink after publication (rc=${cc_rc}): $(tr '\n' ' ' <"$n.err" | cut -c1-300)"
fi
}
run_case s_postpublish_unreadable case_s_postpublish_unreadable

# A merge file replaced by equal bytes before the comparison is still identical: removed, status 0.
case_l_equal_content_replacement() {
l="$cr/l"; ms_fixture "$l"
gd="$(git -C "$l" rev-parse --absolute-git-dir)"
ms_action "$l.act" 'cat "$gd/MERGE_MSG" > "$gd/MERGE_MSG.new"; mv "$gd/MERGE_MSG.new" "$gd/MERGE_MSG"'
install_ref_hook "$l" "$l.act"
tip="$(git -C "$l" rev-parse HEAD)"
ms_run "$l" -- -m "equal-content replacement at the barrier"
new="$(git -C "$l" rev-parse main)"
if [[ "$cc_rc" -eq 0 && "$(cat "$l.out")" == "$new" && "$(cat "$l.refs")" == "$tip $new" ]] \
  && [[ -e "$l.act.done" && ! -e "$l.act.failed" ]] \
  && [[ ! -e "$gd/MERGE_HEAD" && ! -e "$gd/MERGE_MODE" && ! -e "$gd/MERGE_MSG" ]] \
  && ! grep -q 'cleanup pending' "$l.err"; then
  pass "merge file replaced by equal bytes before the comparison: still identical, removed, status 0"
else
  fail "equal-content replacement at the barrier (rc=${cc_rc}): $(tr '\n' ' ' <"$l.err" | cut -c1-300)"
fi
# The same swap between the comparison and the deletion, through a static rm shim that takes its
# paths from the environment (the unlink is the only step left after the comparison).
l2="$cr/l2"; ms_fixture "$l2"
gd2="$(git -C "$l2" rev-parse --absolute-git-dir)"
mkdir -p "$cr/rmshim"
cat >"$cr/rmshim/rm" <<'SHIM'
#!/bin/sh
for path do
  if [ "$path" = "$SHIM_TARGET" ]; then
    cat "$path" > "$path.new" && mv "$path.new" "$path" && printf 'match\n' >> "$SHIM_RAN" || exit 1
  fi
done
exec "$SHIM_REAL_RM" "$@"
SHIM
chmod 0755 "$cr/rmshim/rm"
ms_run "$l2" PATH="$cr/rmshim:$cc_bin:$PATH" SHIM_TARGET="$(git -C "$l2" rev-parse --git-path MERGE_MSG)" SHIM_RAN="$cr/shim.ran" SHIM_REAL_RM="$(command -v rm)" -- -m "equal-content replacement before unlink"
if [[ "$cc_rc" -eq 0 && "$(cat "$cr/shim.ran")" == match && "$(cat "$l2.out")" == "$(git -C "$l2" rev-parse main)" ]] \
  && [[ ! -e "$gd2/MERGE_HEAD" && ! -e "$gd2/MERGE_MODE" && ! -e "$gd2/MERGE_MSG" ]]; then
  pass "merge file replaced by equal bytes just before the unlink: removed, status 0"
else
  fail "equal-content replacement before unlink (rc=${cc_rc}): $(tr '\n' ' ' <"$l2.err" | cut -c1-300)"
fi
}
run_case l_equal_content_replacement case_l_equal_content_replacement

# The same barrier cases under a directory whose name a second shell parse would interpret
# ($VAR, quotes, a backtick and a command substitution that would create files): the generated
# hook, action and rm shim take every path as data, so nothing is expanded and nothing is created.
case_l2_metacharacter_paths() {
if on_windows; then
  skip "fixture path with shell metacharacters: Windows cannot create a folder with a double quote in its name"
  return 0
fi
w="$cr/w \$HOMEX \"q\" \`touch pwned\` \$(touch pwned2) x"
ms_fixture "$w"
gd="$(git -C "$w" rev-parse --absolute-git-dir)"
ms_action "$w.act" 'cat "$gd/MERGE_MSG" > "$gd/MERGE_MSG.new"; mv "$gd/MERGE_MSG.new" "$gd/MERGE_MSG"'
install_ref_hook "$w" "$w.act"
tip="$(git -C "$w" rev-parse HEAD)"
ms_run "$w" -- -m "metacharacter path"
new="$(git -C "$w" rev-parse main)"
if [[ "$cc_rc" -eq 0 && "$(cat "$w.out")" == "$new" && "$(cat "$w.refs")" == "$tip $new" ]] \
  && [[ -e "$w.act.done" && ! -e "$w.act.failed" && ! -e "$gd/MERGE_MSG" ]] \
  && [[ -z "$(find "$cr" -name 'pwned*' -print)" ]]; then
  pass "fixture paths with shell metacharacters are data: the hook runs once, logs to the right file, creates nothing"
else
  fail "metacharacter path (rc=${cc_rc}): $(tr '\n' ' ' <"$w.err" | cut -c1-300)"
fi
}
run_case l2_metacharacter_paths case_l2_metacharacter_paths

# Publication failure (the ref cannot be updated) versus cleanup failure (bd in the concurrency
# suite, status 3): a failed publish is status 1, publishes nothing and keeps all three merge files.
case_m_publication_failure_in_merge() {
m="$cr/m"
if git init -q --ref-format=files "$cr/mprobe" 2>/dev/null; then
  FIXTURE_REF_FORMAT=files conc_fixture "$m"
else
  conc_fixture "$m"
fi
require_merge "$m" main feature
gd="$(git -C "$m" rev-parse --absolute-git-dir)"
: >"$gd/refs/heads/main.lock"
ms_save "$m"
tip="$(git -C "$m" rev-parse main)"
ms_run "$m" -- -m "ref lock during a merge"
if [[ "$cc_rc" -eq 1 && ! -s "$m.out" && "$(git -C "$m" rev-parse main)" == "$tip" && -z "$(leftover_private "$m")" ]] \
  && grep -q 'did not move' "$m.err" && ms_same "$m" MERGE_HEAD && ms_same "$m" MERGE_MODE && ms_same "$m" MERGE_MSG \
  && ! grep -q 'published' "$m.err"; then
  pass "publication failure in a merge: status 1, no commit, all three merge files untouched, not status 3"
else
  fail "publication failure in a merge (rc=${cc_rc}): $(tr '\n' ' ' <"$m.err" | cut -c1-300)"
fi
}
run_case m_publication_failure_in_merge case_m_publication_failure_in_merge

lib_finish commit_clean_mergestate_test
