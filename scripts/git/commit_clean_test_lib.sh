# Shared helpers for the commit-clean test files. SOURCED, never executed (no shebang; the guard
# manifest lists it under the data files). The sourcing script sets `set -euo pipefail`.
#
# Sourcing creates one private temp root ($tmp, removed by the EXIT trap this file installs; the
# sourcing script may replace the trap if it keeps extra directories), an offline default
# markdownlint stub, the isolated Git environment, and the shared fixtures below. Failures are
# recorded in a file under $tmp so they survive case subshells (run_case); lib_finish prints the
# summary and the exit status.

: "${SCRIPT_DIR:=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
cc="$SCRIPT_DIR/commit-clean.sh"

tmp="$(mktemp -d)"
failure_log="$tmp/failures.log"
: >"$failure_log"
trap 'rm -rf -- "$tmp"' EXIT

# Completion handshake with the parent runner (commit_clean_test.sh): it hands each child a
# private record path and a one-off token in the environment. Capture them here, then remove
# them from the environment so no nested library user (a probe, a fixture script) can write the
# parent's record. lib_finish writes the token only after every assertion of the child ran.
cc_completion_record="${CC_TEST_COMPLETION_RECORD:-}"
cc_completion_token="${CC_TEST_COMPLETION_TOKEN:-}"
unset CC_TEST_COMPLETION_RECORD CC_TEST_COMPLETION_TOKEN

# Isolate from the host before the first fixture Git call: clear every inherited repository-local
# Git variable (GIT_INDEX_FILE, GIT_DIR, GIT_WORK_TREE, GIT_CONFIG_PARAMETERS, GIT_CONFIG_COUNT,
# ...) so a caller's index is never touched by the fixtures; tests that need an alternate index
# set GIT_INDEX_FILE explicitly. System configuration is off (a host signing policy must not
# reach fixture commits) and user configuration is a private empty file under $tmp. No operator
# opt-in marker, no registry.
while IFS= read -r git_local_var; do
  unset "$git_local_var"
done < <(git rev-parse --local-env-vars)
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_SYSTEM=/dev/null
: >"$tmp/gitconfig-global"
export GIT_CONFIG_GLOBAL="$tmp/gitconfig-global"
unset OPENCLAW_PRIVATE_LITERALS_REQUIRED OPENCLAW_VERBOTEN_LITERALS OPENCLAW_ROOT GITHUB_ACTIONS

# Record a failed check: print FAIL with the reason and count it (the count lives in a file so
# a case running in a subshell is still counted).
fail() {
  echo "FAIL: $*" >&2
  printf 'x\n' >>"$failure_log"
}

# Record a passed check: print OK with its description.
pass() {
  echo "OK: $*"
}

# True on Windows (Git Bash), where file names and program start follow other rules.
on_windows() {
  case "$(uname -s)" in MINGW* | MSYS* | CYGWIN*) return 0 ;; *) return 1 ;; esac
}

# Record a check that this platform cannot run, with the reason.
skip() {
  echo "SKIP: $*"
}

# Number of failures recorded so far.
failure_count() {
  local n
  n="$(grep -c '' "$failure_log" || true)"
  printf '%s' "${n:-0}"
}

# Run one case function in its own subshell with its own directory and EXIT trap, so a case that
# aborts (set -e) is reported as one failure and the remaining cases still run: run_case NAME FUNC.
# The case directory is $cr inside the case.
run_case() {
  local name="$1" func="$2" case_rc=0
  # Keep the case subshell outside an OR-list: as the left operand of `||`, Bash would
  # ignore `set -e` inside the case and an unchecked setup failure could still pass.
  set +e
  (
    set -euo pipefail
    cr="$tmp/case-$name"
    mkdir -p "$cr"
    trap 'rm -rf -- "$cr"' EXIT
    "$func"
  )
  case_rc=$?
  set -e
  if [[ "$case_rc" -ne 0 ]]; then
    fail "case ${name} aborted (exit ${case_rc})"
  fi
}

# Print the summary line for SUITE and exit 1 when any failure was recorded. As the very last
# step, after every assertion has run, hand the parent runner its completion token (when it
# asked for one): a child that exits early never reaches this line.
lib_finish() {
  local suite="$1" n
  n="$(failure_count)"
  if [[ "$n" -gt 0 ]]; then
    echo "${suite}: ${n} failure(s)" >&2
    exit 1
  fi
  if [[ -n "$cc_completion_record" ]]; then
    printf '%s\n' "$cc_completion_token" >"$cc_completion_record" || {
      echo "${suite}: cannot write the completion record" >&2
      exit 1
    }
  fi
  echo "${suite}: all checks passed"
}

# Run a command from inside a repository directory without changing this shell's cwd.
run_in_repo() {
  local work="$1"
  shift
  (
    # `|| exit 1` keeps a missing fixture directory from running the command in the caller's
    # checkout when the caller's errexit is suppressed (OR-list, `if`, `&&`).
    cd "$work" || exit 1
    "$@"
  )
}

# The one contract-faithful stand-in for markdownlint-cli2, shared by every suite. The gate
# (check_markdown_lint.sh) runs the linter with cwd = a staged snapshot, as
# `--no-globs --config <file> '**/*.md' [escaped static globs]`, and demands exactly one
# "Linting: N file(s)" line plus the recorder's NUL-terminated list of processed absolute paths.
# The stub enumerates *.md under its cwd the way the real walker does (it cannot see a name with a
# newline, CR, U+2028 or U+2029; those arrive only as escaped static globs, whose backslashes it
# removes), fails when its enumeration fails, treats every path as data (a leading dash is not an
# option), and does NOT model config ignores (every enumerated file is processed). It prints
# exactly one count line, and appends each processed absolute path, NUL-terminated, to
# $ORAMA_MDLINT_RECORD when set, and writes the recorder load marker to $ORAMA_MDLINT_LOADED when set. Always: any processed file containing BADLINT, or whose path
# equals $CC_LINT_BAD_FILE, is a violation (message on stderr, exit 1); the root config must be in
# the snapshot (docs/* also needs docs/.markdownlint.json). Observation knobs (environment):
#   CC_LINT_ARGS=file   the gate's argv after --no-globs/--config, NUL-terminated
#   CC_LINT_SEEN=file   processed paths relative to the snapshot, NUL-terminated
#   CC_LINT_COUNT=N     number printed in the count line (default: files processed)
#   CC_MID_ACTION=script run once from $CC_ROOT mid-gate (concurrency cases)
# Modes (argument, overridable per run with $CC_LINT_MODE):
#   clean          exit 0
#   noisy          also prints a chatty line on STDOUT (it must end up on stderr)
#   violation      prints a violation message and exits 1 (after the count line)
#   lie-missing    prints no count line        lie-malformed  prints "Linting: many files"
#   lie-dup        prints the count line twice
# install_md_lint_stub DIR [MODE] writes DIR/markdownlint-cli2 (default mode: clean).
install_md_lint_stub() {
  local dir="$1" mode="${2:-clean}"
  mkdir -p "$dir"
  {
    printf '#!/usr/bin/env bash\nCC_LINT_DEFAULT_MODE=%s\n' "$mode"
    cat <<'STUB'
mode="${CC_LINT_MODE:-$CC_LINT_DEFAULT_MODE}"
if [[ -n "${CC_MID_ACTION:-}" && ! -e "$CC_MID_ACTION.done" ]]; then
  : >"$CC_MID_ACTION.done"
  ( unset GIT_INDEX_FILE; cd "$CC_ROOT" && bash "$CC_MID_ACTION" ) >&2 || : >"$CC_MID_ACTION.failed"
fi
[[ "${1:-}" == "--no-globs" ]] || { echo "stub-lint: gate must pass --no-globs first" >&2; exit 2; }
[[ "${2:-}" == "--config" && -f "${3:-}" ]] || { echo "stub-lint: gate must pass --config FILE" >&2; exit 2; }
shift 3
[[ "${1:-}" == '**/*.md' ]] || { echo "stub-lint: first glob must be **/*.md" >&2; exit 2; }
[[ -e .markdownlint-cli2.jsonc ]] || { echo "stub-lint: root config missing" >&2; exit 3; }
# Like the real recorder rule, note that the lint stage was reached (the verifier requires the marker).
[[ -z "${ORAMA_MDLINT_LOADED:-}" ]] || printf '1' >"$ORAMA_MDLINT_LOADED"
[[ -z "${CC_LINT_ARGS:-}" ]] || for a in "$@"; do printf '%s\0' "$a" >>"$CC_LINT_ARGS"; done
# Like the real linter, report a native path on Windows (C:/...); only that bash knows pwd -W.
here="$(pwd -W 2>/dev/null)" || here="$(pwd -P)"
found=()
list="$(mktemp)" || exit 2
trap 'rm -f -- "$list"' EXIT
find . -type f -name '*.md' -print0 >"$list" || { echo "stub-lint: find failed" >&2; exit 2; }
while IFS= read -r -d '' f; do
  f="${f#./}"
  case "$f" in *$'\n'* | *$'\r'* | *$'\xe2\x80\xa8'* | *$'\xe2\x80\xa9'*) continue ;; esac
  found+=("$f")
done <"$list"
first=1
for a in "$@"; do
  [[ "$first" -eq 1 ]] && { first=0; continue; }
  f="${a//\\/}"
  f="${f#./}"
  [[ -f "$f" ]] || { echo "stub-lint: static glob $a matches no file" >&2; exit 2; }
  found+=("$f")
done
status=0
n=0
for f in ${found[@]+"${found[@]}"}; do
  n=$((n + 1))
  [[ -z "${ORAMA_MDLINT_RECORD:-}" ]] || printf '%s\0' "$here/$f" >>"$ORAMA_MDLINT_RECORD"
  [[ -z "${CC_LINT_SEEN:-}" ]] || printf '%s\0' "$f" >>"$CC_LINT_SEEN"
  case "$f" in docs/*) [[ -e docs/.markdownlint.json ]] || { echo "stub-lint: nested config missing" >&2; exit 3; } ;; esac
  grep_rc=0
  grep -q -- BADLINT "$f" || grep_rc=$?
  [[ "$grep_rc" -le 1 ]] || { echo "stub-lint: cannot scan $f" >&2; exit 2; }
  if [[ "$grep_rc" -eq 0 || "$f" == "${CC_LINT_BAD_FILE:-}" ]]; then
    echo "stub-lint: $f has BADLINT" >&2
    status=1
  fi
done
[[ "$mode" != noisy ]] || echo "stub-lint: noisy stdout line"
count="${CC_LINT_COUNT:-$n}"
case "$mode" in
  lie-missing) ;;
  lie-malformed) echo "Linting: many files" ;;
  lie-dup) printf 'Linting: %s file(s)\nLinting: %s file(s)\n' "$count" "$count" ;;
  *) echo "Linting: ${count} file(s)" ;;
esac
if [[ "$mode" == violation ]]; then
  echo "stub-lint: violation (MD013)" >&2
  status=1
fi
exit "$status"
STUB
  } >"$dir/markdownlint-cli2"
  chmod 0755 "$dir/markdownlint-cli2"
}

# Hermetic default linter: fixtures that stage Markdown must never fall through to npx (with an
# empty HOME it has no cache and downloads from the network). Cases that test lint behaviour put
# another installation of the stub earlier on PATH.
install_md_lint_stub "$tmp/default-bin"
export PATH="$tmp/default-bin:$PATH"


# Start a --no-commit merge of <branch> onto <onto> and require MERGE_HEAD to exist.
require_merge() {
  local repo="$1"
  local onto="$2"
  local branch="$3"
  git -C "$repo" checkout -q "$onto"
  if ! git -C "$repo" merge --no-commit --no-ff "$branch" >/dev/null 2>&1; then
    fail "merge --no-commit --no-ff ${branch} must succeed on ${onto}"
    return 1
  fi
  if [[ ! -f "$repo/.git/MERGE_HEAD" ]]; then
    fail "merge must create MERGE_HEAD for ${branch} onto ${onto}"
    return 1
  fi
}

# Track the identity-exempt list so commit-clean's staged private-literal gate can load it.
install_identity_exempt_list() {
  local repo="$1"
  mkdir -p "$repo/scripts/review"
  printf '# fixture exemptions\ndocs/identity.md\n' >"$repo/scripts/review/identity_exempt_paths.txt"
}

# Create a temp repo with the commit helpers installed and one base commit.
make_fixture() {
  local dir="$1"
  shift
  mkdir -p "$dir"
  # FIXTURE_REF_FORMAT=files pins the ref backend (only for callers that probed support).
  git init -q ${FIXTURE_REF_FORMAT:+--ref-format="$FIXTURE_REF_FORMAT"} "$dir"
  git -C "$dir" config user.name "Test User"
  git -C "$dir" config user.email "codex@openai.com"
  mkdir -p "$dir/scripts/git" "$dir/docs"
  local helper
  for helper in commit-clean.sh verify-staged-for-commit.sh banned_attribution_lib.sh \
    private_literal_gate.py check_markdown_lint.sh markdown_lint_snapshot.py markdown_lint_config.py "$@"; do
    install -m 0755 "$SCRIPT_DIR/$helper" "$dir/scripts/git/$helper"
  done
  printf '{"config":{"default":true}}\n' >"$dir/.markdownlint-cli2.jsonc"
  printf '{"default":true}\n' >"$dir/docs/.markdownlint.json"
  printf 'base\n' >"$dir/README.md"
  install_identity_exempt_list "$dir"
  git -C "$dir" add README.md .markdownlint-cli2.jsonc docs/.markdownlint.json \
    scripts/review/identity_exempt_paths.txt
  git -C "$dir" commit -q -m "init"
}

# Install a run_gates.sh stub (body read from stdin) into a fixture repo.
install_gate_stub() {
  local dir="$1"
  mkdir -p "$dir/scripts/hooks"
  cat >"$dir/scripts/hooks/run_gates.sh"
  chmod 0755 "$dir/scripts/hooks/run_gates.sh"
}

# Count the lines in a string (0 for an empty string).
line_count() { printf '%s' "$1" | grep -c '' || true; }

# Content signature of a repo's index: ls-files -s plus a hash of the index file itself.
index_sig() { # (stat cache refreshed first:
  # git may rewrite the index bytes to refresh stat data; content is what must not change)
  local d="$1"
  git -C "$d" update-index -q --refresh
  # git write-tree stores a cache-tree extension in the index; take it now so that only real
  # content changes can alter the file bytes afterwards.
  git -C "$d" write-tree >/dev/null
  git -C "$d" ls-files -s
  shasum "$(git -C "$d" rev-parse --absolute-git-dir)/index" | cut -d' ' -f1
}
# Print any commit-clean private index directory left behind in the git dir.
leftover_private() {
  local gd
  gd="$(git -C "$1" rev-parse --absolute-git-dir)"
  find "$gd" -maxdepth 1 -name 'commit-clean.*' 2>/dev/null
}

# Install, in DIR's git directory, a reference-transaction hook that runs ACTION (a sh script,
# once, from DIR as the worktree root against the real index) when refs/heads/main is committed,
# and appends "<old> <new>" to DIR.refs for every update that changes the value: a deterministic
# barrier between publishing and the merge-state cleanup that needs no cooperation from
# commit-clean.sh. The hook is static text; DIR, ACTION and the log path go into a data file next
# to it and are read back as data, so a path with a space, $, a quote or a backtick is never
# parsed a second time. install_ref_hook DIR ACTION
install_ref_hook() {
  local dir="$1" action="$2" gd
  gd="$(git -C "$dir" rev-parse --absolute-git-dir)"
  mkdir -p "$gd/hooks"
  printf '%s\n%s\n%s\n' "$dir.refs" "$action" "$dir" >"$gd/hooks/reference-transaction.data"
  cat >"$gd/hooks/reference-transaction" <<'HOOK'
#!/bin/sh
[ "$1" = committed ] || exit 0
data="$(dirname "$0")/reference-transaction.data"
{ IFS= read -r refs_log && IFS= read -r action && IFS= read -r dir; } <"$data" || exit 1
while read old new ref; do
  if [ "$ref" = refs/heads/main ] && [ "$old" != "$new" ]; then
    echo "$old $new" >> "$refs_log"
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

# Round-3 helpers: the shared stub (its CC_MID_ACTION knob runs one concurrent action mid-gate)
# and the fixtures that use it. The stub dir is shared (read-only) by every case.
cr_stub="$tmp/round3-stub"
mkdir -p "$cr_stub"
cc_bin="$cr_stub"
install_md_lint_stub "$cc_bin"

# Fixture on branch main plus a "feature" branch that adds feature.md and feature.txt.
conc_fixture() {
  make_fixture "$1"
  git -C "$1" branch -M main
  git -C "$1" checkout -q -b feature
  printf 'feature\n' >"$1/feature.md"
  printf 'feature\n' >"$1/feature.txt"
  git -C "$1" add feature.md feature.txt
  git -C "$1" commit -q -m feature
  git -C "$1" checkout -q main
}

# Run commit-clean in DIR with ACTION run once mid-gate; stdout/stderr go to DIR.out / DIR.err.
conc_run() {
  local dir="$1" action="$2"
  shift 2
  conc_rc=0
  run_in_repo "$dir" env PATH="$cc_bin:$PATH" CC_MID_ACTION="$action" CC_ROOT="$dir" \
    bash "$cc" "$@" >"$dir.out" 2>"$dir.err" || conc_rc=$?
}

# Common refusal checks: non-zero exit, empty stdout, the action really ran, no private index left.
conc_refused() {
  local dir="$1" action="$2"
  [[ "$conc_rc" -ne 0 && ! -s "$dir.out" && -e "$action.done" && ! -e "$action.failed" \
    && -z "$(leftover_private "$dir")" ]]
}

# Compare two NUL-separated record files as unordered sets: each sort goes to its own file, both
# exit statuses are checked independently (a failing sort must fail the check, never compare as
# two empty strings), then the sorted files are compared byte for byte.
same_nul_records() {
  local sorted_a sorted_b
  sorted_a="$(mktemp "$tmp/sorted.XXXXXX")" || return 1
  sorted_b="$(mktemp "$tmp/sorted.XXXXXX")" || return 1
  sort -z "$1" >"$sorted_a" || return 1
  sort -z "$2" >"$sorted_b" || return 1
  cmp -s "$sorted_a" "$sorted_b"
}

# Succeed when file FILE holds exactly TEXT and one newline, byte for byte (no command
# substitution, so a missing or extra trailing newline fails): out_is FILE TEXT.
out_is() { printf '%s\n' "$2" | cmp -s - "$1"; }

# Common checks after a published-but-cleanup-pending outcome of the commit-clean run in DIR
# (status in cc_rc): status 3, stdout byte for byte the new commit id plus one newline, the branch
# advanced exactly once from TIP to it. cleanup_pending_basics DIR TIP.
cleanup_pending_basics() {
  local dir="$1" tip="$2" new
  new="$(git -C "$dir" rev-parse main)"
  printf '%s\n' "$new" >"$dir.expected"
  [[ "$cc_rc" -eq 3 && "$new" != "$tip" ]] \
    && cmp -s "$dir.out" "$dir.expected" \
    && [[ "$(cat "$dir.refs" 2>/dev/null)" == "$tip $new" ]] \
    && [[ "$(git -C "$dir" rev-parse "${new}^")" == "$tip" ]] \
    && ! grep -q 'nothing committed\|no commit' "$dir.err"
}
