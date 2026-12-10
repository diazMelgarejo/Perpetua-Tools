#!/usr/bin/env bash
# Meta-tests for the commit-clean test harness itself (commit_clean_test_lib.sh): the case runner
# keeps errexit active inside a case, run_in_repo never runs its command in the caller's checkout
# when the fixture directory is missing, the NUL-record comparison checks every sort status, and
# the status-3 stdout check is byte exact. Run it directly or through commit_clean_test.sh.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=commit_clean_test_lib.sh
source "$SCRIPT_DIR/commit_clean_test_lib.sh"

# (h1) run_case: a failing setup step followed by a passing assertion is a FAILURE, the assertion
# after it never runs, and later cases still run. The probe runs in a child shell so its own
# FAIL/OK lines stay out of this suite's output.
probe="$tmp/runner-probe.sh"
cat >"$probe" <<'PROBE'
set -euo pipefail
SCRIPT_DIR="$1"
source "$SCRIPT_DIR/commit_clean_test_lib.sh"
# A case whose setup step fails before an assertion that would pass.
case_setup_fails() { false; pass "assertion after failed setup"; }
# A later case that must still run.
case_later() { pass "later case ran"; }
run_case setup_fails case_setup_fails
run_case later case_later
lib_finish probe
PROBE
probe_rc=0
bash "$probe" "$SCRIPT_DIR" >"$tmp/probe.out" 2>"$tmp/probe.err" || probe_rc=$?
if [[ "$probe_rc" -ne 0 ]] && grep -q 'case setup_fails aborted' "$tmp/probe.err" \
  && ! grep -q 'assertion after failed setup' "$tmp/probe.out" \
  && grep -q 'later case ran' "$tmp/probe.out" && grep -q 'probe: 1 failure' "$tmp/probe.err"; then
  pass "run_case: a failing setup step is a failure (errexit stays on) and later cases still run"
else
  fail "run_case errexit probe (rc=${probe_rc}): $(tr '\n' ' ' <"$tmp/probe.err" | cut -c1-300)"
fi

# (h2) run_in_repo: a missing fixture directory must not run the command in the caller's checkout,
# even when the caller's own errexit is suppressed by an OR-list.
guard_cwd="$tmp/guard-cwd"
mkdir -p "$guard_cwd"
(
  cd "$guard_cwd"
  run_in_repo "$guard_cwd/missing-fixture" touch sentinel.ran 2>/dev/null || true
) || true
if [[ ! -e "$guard_cwd/sentinel.ran" ]]; then
  pass "run_in_repo: a missing fixture directory never runs the command in the caller's cwd"
else
  fail "run_in_repo ran the sentinel in the caller's cwd after a failed cd"
fi
if run_in_repo "$guard_cwd" touch present.ran && [[ -e "$guard_cwd/present.ran" ]]; then
  pass "run_in_repo: an existing directory still runs the command there"
else
  fail "run_in_repo must run the command inside an existing directory"
fi

# (h3) same_nul_records: order-insensitive, detects a difference, and a failing sort is a failure
# (two failed sorts must not compare equal as two empty strings).
printf 'a\0b\0' >"$tmp/rec.a"
printf 'b\0a\0' >"$tmp/rec.b"
printf 'b\0c\0' >"$tmp/rec.c"
if same_nul_records "$tmp/rec.a" "$tmp/rec.b" && ! same_nul_records "$tmp/rec.a" "$tmp/rec.c"; then
  pass "same_nul_records: equal sets match regardless of order; different sets differ"
else
  fail "same_nul_records basic comparison"
fi
mkdir -p "$tmp/failing-sort"
printf '#!/bin/sh\nexit 1\n' >"$tmp/failing-sort/sort"
chmod 0755 "$tmp/failing-sort/sort"
if PATH="$tmp/failing-sort:$PATH" same_nul_records "$tmp/rec.a" "$tmp/rec.a"; then
  fail "same_nul_records must fail when sort fails (identical inputs reported equal)"
else
  pass "same_nul_records: a failing sort fails the check"
fi

# (h4) cleanup_pending_basics: the status-3 stdout must be byte for byte the new id plus one newline.
cp_dir="$tmp/pending"
make_fixture "$cp_dir"
git -C "$cp_dir" branch -M main
cp_tip="$(git -C "$cp_dir" rev-parse HEAD)"
printf 'x\n' >"$cp_dir/x.txt"; git -C "$cp_dir" add x.txt; git -C "$cp_dir" commit -q -m x
cp_new="$(git -C "$cp_dir" rev-parse HEAD)"
printf '%s %s\n' "$cp_tip" "$cp_new" >"$cp_dir.refs"
: >"$cp_dir.err"
cc_rc=3
printf '%s\n' "$cp_new" >"$cp_dir.out"
cp_ok=0; cleanup_pending_basics "$cp_dir" "$cp_tip" && cp_ok=1
printf '%s' "$cp_new" >"$cp_dir.out"
cp_nonl=0; cleanup_pending_basics "$cp_dir" "$cp_tip" && cp_nonl=1
printf '%s\n\n' "$cp_new" >"$cp_dir.out"
cp_blank=0; cleanup_pending_basics "$cp_dir" "$cp_tip" && cp_blank=1
if [[ "$cp_ok" -eq 1 && "$cp_nonl" -eq 0 && "$cp_blank" -eq 0 ]]; then
  pass "cleanup_pending_basics: only exactly '<id>\\n' passes (missing or extra newline fails)"
else
  fail "cleanup_pending_basics byte-exact stdout (exact=${cp_ok}, no newline=${cp_nonl}, extra blank=${cp_blank})"
fi

lib_finish commit_clean_harness_test
