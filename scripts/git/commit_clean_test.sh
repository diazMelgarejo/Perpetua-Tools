#!/usr/bin/env bash
# Single top-level entry point for the commit-clean regression tests. It runs every child suite
# listed in CC_TEST_SUITES in its own process, keeps going after a failure, and prints
# "commit_clean_test: all checks passed" only when every child is a regular, executable file,
# exits 0 AND reached its completion check. The completion check is a unique per-child record:
# the parent hands each child a private record path and a one-off token in the environment, and
# the child's finalizer (lib_finish in commit_clean_test_lib.sh) writes the token only after all
# of its assertions ran, so a child that exits 0 early is a failure. To add a suite, create it
# next to this file and append its file name to CC_TEST_SUITES (and to GUARD_SYNC_EXECUTABLES in
# guard-sync-manifest.sh). Shared helpers live in commit_clean_test_lib.sh, which each child
# sources; this parent deliberately does not.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Child suites, run in this order. A missing or non-executable child is a failure, not a skip.
CC_TEST_SUITES=(
  commit_clean_harness_test.sh
  commit_clean_core_test.sh
  commit_clean_modes_test.sh
  commit_clean_gates_test.sh
  commit_clean_index_test.sh
  commit_clean_mergestate_test.sh
  commit_clean_concurrency_test.sh
)

record_dir="$(mktemp -d)"
trap 'rm -rf -- "$record_dir"' EXIT

failures=0
for suite in "${CC_TEST_SUITES[@]}"; do
  suite_rc=0
  suite_why=""
  record="$record_dir/$suite.done"
  token="$suite.$$.$RANDOM.$RANDOM"
  if [[ ! -f "$SCRIPT_DIR/$suite" ]]; then
    suite_rc=127
    suite_why="is missing"
  elif [[ ! -x "$SCRIPT_DIR/$suite" ]]; then
    suite_rc=126
    suite_why="is not executable"
  else
    CC_TEST_COMPLETION_RECORD="$record" CC_TEST_COMPLETION_TOKEN="$token" \
      "$BASH" "$SCRIPT_DIR/$suite" || suite_rc=$?
    if [[ "$suite_rc" -ne 0 ]]; then
      suite_why="failed (exit ${suite_rc})"
    elif [[ ! -f "$record" ]] || [[ "$(cat "$record")" != "$token" ]]; then
      suite_rc=125
      suite_why="exited 0 without reaching its completion check"
    fi
  fi
  if [[ "$suite_rc" -ne 0 ]]; then
    echo "FAIL: ${suite} ${suite_why}" >&2
    failures=$((failures + 1))
  fi
done

if [[ "$failures" -gt 0 ]]; then
  echo "commit_clean_test: ${failures} suite(s) failed" >&2
  exit 1
fi
echo "commit_clean_test: all checks passed"
