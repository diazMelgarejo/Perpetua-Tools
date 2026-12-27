#!/usr/bin/env bash
# Meta-tests for the commit-clean test harness itself (commit_clean_test_lib.sh and the parent
# runner commit_clean_test.sh): the case runner keeps errexit active inside a case, run_in_repo
# never runs its command in the caller's checkout when the fixture directory is missing, the
# NUL-record comparison checks each sort status on its own, the status-3 stdout check is byte
# exact, fixtures ignore system and user Git configuration, the shared linter stub fails closed,
# and the parent runner reports a missing, non-executable, early-exiting or failing child while
# still running the rest. Run it directly or through commit_clean_test.sh.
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

# (h3b) Each sort status is checked on its own: a shim that lets the FIRST sort succeed and fails
# only the SECOND must still fail the check (the helper returns at the first failure otherwise,
# so a removed second check would go unnoticed).
mkdir -p "$tmp/second-sort"
cat >"$tmp/second-sort/sort" <<'SHIM'
#!/bin/sh
# Succeed once (state file next to this shim), then fail every later call.
dir="$(dirname "$0")"
if [ -e "$dir/first-ok" ]; then
  : >"$dir/second-failed"
  exit 1
fi
real="$(PATH="${SHIM_REAL_PATH}" command -v sort)"
"$real" "$@" && : >"$dir/first-ok"
SHIM
chmod 0755 "$tmp/second-sort/sort"
: >"$tmp/empty.a"
: >"$tmp/empty.b"
if SHIM_REAL_PATH="$PATH" PATH="$tmp/second-sort:$PATH" same_nul_records "$tmp/empty.a" "$tmp/empty.b"; then
  fail "same_nul_records must fail when only the second sort fails (two empty inputs reported equal)"
elif [[ -e "$tmp/second-sort/first-ok" && -e "$tmp/second-sort/second-failed" ]]; then
  pass "same_nul_records: a failure of only the second sort fails the check"
else
  fail "same_nul_records second-sort shim was never reached"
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

# (h5) Fixtures ignore system and user Git configuration and inherited repository variables. The
# probe sources the library under a hostile environment (a system and a global config that force
# commit signing with a signer that always fails, plus the same setting injected through
# GIT_CONFIG_COUNT and GIT_CONFIG_PARAMETERS); make_fixture runs a normal `git commit`, which
# fails unless every one of those is ignored.
iso_cfg="$tmp/iso-hostile.cfg"
printf '[commit]\n\tgpgsign = true\n[gpg]\n\tprogram = /bin/false\n' >"$iso_cfg"
mkdir -p "$tmp/iso-home"
cp "$iso_cfg" "$tmp/iso-home/.gitconfig"
iso_probe="$tmp/iso-probe.sh"
cat >"$iso_probe" <<'PROBE'
set -euo pipefail
SCRIPT_DIR="$1"
source "$SCRIPT_DIR/commit_clean_test_lib.sh"
make_fixture "$tmp/iso-fixture"
git -C "$tmp/iso-fixture" log -1 --format=%s
[[ "$GIT_CONFIG_SYSTEM" == /dev/null && -n "$GIT_CONFIG_GLOBAL" && "$GIT_CONFIG_GLOBAL" != /dev/null ]]
case "$GIT_CONFIG_GLOBAL" in "$tmp"/*) ;; *) exit 9 ;; esac
PROBE
iso_rc=0
env GIT_CONFIG_SYSTEM="$iso_cfg" GIT_CONFIG_GLOBAL="$iso_cfg" HOME="$tmp/iso-home" \
  GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=commit.gpgsign GIT_CONFIG_VALUE_0=true \
  GIT_CONFIG_PARAMETERS="'commit.gpgsign=true'" GIT_DIR="$tmp/no-such-git-dir" \
  bash "$iso_probe" "$SCRIPT_DIR" >"$tmp/iso.out" 2>"$tmp/iso.err" || iso_rc=$?
if [[ "$iso_rc" -eq 0 && "$(cat "$tmp/iso.out")" == init ]]; then
  pass "fixtures ignore system and user Git configuration and inherited GIT_* variables"
else
  fail "fixture isolation (rc=${iso_rc}): $(tr '\n' ' ' <"$tmp/iso.err" | cut -c1-300)"
fi

# (h6) The shared markdownlint stub fails closed. Run it the way the gate does (cwd = a snapshot,
# `--no-globs --config FILE '**/*.md' [static globs]`).
stub_bin="$tmp/stub-probe-bin"
install_md_lint_stub "$stub_bin"
# Run the stub in DIR with extra environment words and static globs: stub_run DIR [ENV=VAL ...] -- [GLOB ...].
stub_run() {
  local dir="$1"
  shift
  local envs=()
  while [[ "$#" -gt 0 && "$1" != -- ]]; do envs+=("$1"); shift; done
  shift
  stub_rc=0
  run_in_repo "$dir" env ${envs[@]+"${envs[@]}"} "$stub_bin/markdownlint-cli2" --no-globs --config "$dir/.markdownlint-cli2.jsonc" '**/*.md' "$@" >"$dir.out" 2>"$dir.err" || stub_rc=$?
}
# (a) A leading-dash path is data: BADLINT in it is a violation, never an option error read as clean.
sd="$tmp/stub-dash"; mkdir -p "$sd/-drafts"
printf '{}\n' >"$sd/.markdownlint-cli2.jsonc"; printf 'BADLINT\n' >"$sd/-drafts/n.md"
stub_run "$sd" --
if [[ "$stub_rc" -eq 1 ]] && grep -q 'BADLINT' "$sd.err"; then
  pass "lint stub scans the content of a leading-dash path (BADLINT is a violation)"
else
  fail "lint stub leading-dash content scan (rc=${stub_rc}): $(tr '\n' ' ' <"$sd.err" | cut -c1-200)"
fi
# (b) A failing find is a failing linter, not 'Linting: 0 file(s)'.
mkdir -p "$tmp/stub-find-fail"
printf '#!/bin/sh\nexit 1\n' >"$tmp/stub-find-fail/find"
chmod 0755 "$tmp/stub-find-fail/find"
stub_run "$sd" PATH="$tmp/stub-find-fail:$PATH" --
if [[ "$stub_rc" -ne 0 ]] && ! grep -q '^Linting: 0 file' "$sd.out"; then
  pass "lint stub fails when find fails (never a clean zero-file run)"
else
  fail "lint stub with a failing find (rc=${stub_rc}, out=[$(cat "$sd.out")])"
fi
# (c) U+2028 and U+2029 names reach the stub only as static globs, so each is processed once.
ss="$tmp/stub-sep"; mkdir -p "$ss"
printf '{}\n' >"$ss/.markdownlint-cli2.jsonc"
sep1=$'a\xe2\x80\xa8b.md'; sep2=$'c\xe2\x80\xa9d.md'
printf '# a\n' >"$ss/$sep1"; printf '# c\n' >"$ss/$sep2"; printf '# p\n' >"$ss/plain.md"
printf '%s\0' plain.md "$sep1" "$sep2" >"$tmp/stub-sep.expected"
rm -f "$tmp/stub-sep.seen"
stub_run "$ss" CC_LINT_SEEN="$tmp/stub-sep.seen" -- "$sep1" "$sep2"
if [[ "$stub_rc" -eq 0 ]] && same_nul_records "$tmp/stub-sep.seen" "$tmp/stub-sep.expected" \
  && grep -qx 'Linting: 3 file(s)' "$ss.out"; then
  pass "lint stub excludes U+2028 and U+2029 names from traversal (processed once, via the static glob)"
else
  fail "lint stub separator names (rc=${stub_rc}): $(tr '\0' '|' <"$tmp/stub-sep.seen" 2>/dev/null | cut -c1-200) / $(cat "$ss.out")"
fi

# (h7) The parent runner. A copy of it runs beside fake children that source the real library:
# one missing, one not executable (it would pass if run), one that exits 0 before its assertions,
# one that fails, and the rest passing. Every bad child must be reported by name and aggregation
# must still run the passing ones; an all-good control run must pass.
rdir="$tmp/runner"
mkdir -p "$rdir"
cp "$SCRIPT_DIR/commit_clean_test.sh" "$rdir/commit_clean_test.sh"
cp "$SCRIPT_DIR/commit_clean_test_lib.sh" "$rdir/commit_clean_test_lib.sh"
chmod 0755 "$rdir/commit_clean_test.sh"
# Write fake child NAME with mode MODE; its body is read from stdin after the library is sourced.
write_child() {
  {
    printf '#!/usr/bin/env bash\nset -euo pipefail\n'
    printf 'SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"\n'
    printf 'source "$SCRIPT_DIR/commit_clean_test_lib.sh"\n'
    cat
  } >"$rdir/$1"
  chmod "$2" "$rdir/$1"
}
runner_names=()
while IFS= read -r runner_name; do
  runner_names+=("$runner_name")
done < <(sed -n 's/^  \(commit_clean_[a-z_]*_test\.sh\)$/\1/p' "$rdir/commit_clean_test.sh")
if [[ "${#runner_names[@]}" -lt 5 ]]; then
  fail "runner meta-test needs at least five child suites (found ${#runner_names[@]})"
else
  # Run the copied runner; its status in runner_rc, output in $rdir.out / $rdir.err.
  run_runner() {
    runner_rc=0
    env -u CC_TEST_COMPLETION_RECORD -u CC_TEST_COMPLETION_TOKEN bash "$rdir/commit_clean_test.sh" >"$rdir.out" 2>"$rdir.err" || runner_rc=$?
  }
  # Control: every child reaches its completion check.
  for runner_name in "${runner_names[@]}"; do
    write_child "$runner_name" 0755 <<<"pass \"child ran\"; lib_finish child"
  done
  run_runner
  if [[ "$runner_rc" -eq 0 ]] && grep -q 'commit_clean_test: all checks passed' "$rdir.out" && ! grep -q 'FAIL' "$rdir.err"; then
    pass "parent runner: all-good children pass (control)"
  else
    fail "parent runner control (rc=${runner_rc}): $(tr '\n' ' ' <"$rdir.err" | cut -c1-300)"
  fi
  rm -f "$rdir/${runner_names[0]}"
  write_child "${runner_names[1]}" 0644 <<<'pass "child ran"; lib_finish child'
  write_child "${runner_names[2]}" 0755 <<<'pass "child ran"; exit 0; lib_finish child'
  write_child "${runner_names[3]}" 0755 <<<'fail "deliberate child failure"; lib_finish child'
  # Some Windows shells ignore chmod, so ask the shell whether the 0644 child is executable.
  child_is_exec=0
  [[ ! -x "$rdir/${runner_names[1]}" ]] || child_is_exec=1
  run_runner
  bad_children=(0 1 2 3)
  if [[ "$child_is_exec" -eq 1 ]]; then
    if on_windows; then
      skip "non-executable child: this Windows shell calls a 0644 script with a #! line executable"
      bad_children=(0 2 3)
    else
      fail "chmod 0644 left the child executable"
    fi
  fi
  runner_ok=1
  [[ "$runner_rc" -ne 0 ]] || runner_ok=0
  grep -q "commit_clean_test: ${#bad_children[@]} suite(s) failed" "$rdir.err" || runner_ok=0
  for i in "${bad_children[@]}"; do
    grep -q "FAIL: ${runner_names[$i]} " "$rdir.err" || runner_ok=0
  done
  # The not-executable child never ran; the early-exit child ran but must not count as complete.
  grep -q 'FAIL: .* is missing' "$rdir.err" || runner_ok=0
  [[ "$child_is_exec" -eq 1 ]] || grep -q 'FAIL: .* is not executable' "$rdir.err" || runner_ok=0
  grep -q 'FAIL: .* without reaching its completion check' "$rdir.err" || runner_ok=0
  ! grep -q "FAIL: ${runner_names[4]} " "$rdir.err" || runner_ok=0
  # Aggregation continued: every child ran except the missing, the failing and the non-executable one.
  # Where the shell calls the 0644 child executable it runs too, so it must be counted.
  [[ "$(grep -c '^OK: child ran' "$rdir.out")" -eq "$(( ${#runner_names[@]} - 3 + child_is_exec ))" ]] || runner_ok=0
  ! grep -q 'commit_clean_test: all checks passed' "$rdir.out" || runner_ok=0
  if [[ "$runner_ok" -eq 1 ]]; then
    pass "parent runner reports a missing, non-executable, early-exiting and failing child and still runs the rest"
  else
    fail "parent runner meta-test (rc=${runner_rc}): $(tr '\n' ' ' <"$rdir.err" | cut -c1-400)"
  fi
fi


lib_finish commit_clean_harness_test
