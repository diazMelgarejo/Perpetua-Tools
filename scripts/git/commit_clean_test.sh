#!/usr/bin/env bash
# Single top-level entry point for the commit-clean regression tests. It runs every child suite
# listed in CC_TEST_SUITES in its own process, keeps going after a failure, and prints
# "commit_clean_test: all checks passed" only when every child exits 0. To add a suite, create
# it next to this file and append its file name to CC_TEST_SUITES (and to GUARD_SYNC_EXECUTABLES
# in guard-sync-manifest.sh). Shared helpers live in commit_clean_test_lib.sh, which each child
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
  commit_clean_concurrency_test.sh
)

failures=0
for suite in "${CC_TEST_SUITES[@]}"; do
  suite_rc=0
  if [[ -f "$SCRIPT_DIR/$suite" ]]; then
    "$BASH" "$SCRIPT_DIR/$suite" || suite_rc=$?
  else
    suite_rc=127
  fi
  if [[ "$suite_rc" -ne 0 ]]; then
    echo "FAIL: ${suite} failed (exit ${suite_rc})" >&2
    failures=$((failures + 1))
  fi
done

if [[ "$failures" -gt 0 ]]; then
  echo "commit_clean_test: ${failures} suite(s) failed" >&2
  exit 1
fi
echo "commit_clean_test: all checks passed"
