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

# Isolate from the host: clear every inherited repository-local Git variable (GIT_INDEX_FILE,
# GIT_DIR, GIT_WORK_TREE, ...) so a caller's index is never touched by the fixtures; tests that
# need an alternate index set GIT_INDEX_FILE explicitly. No operator opt-in marker, no registry.
while IFS= read -r git_local_var; do
  unset "$git_local_var"
done < <(git rev-parse --local-env-vars)
export GIT_CONFIG_GLOBAL=/dev/null
unset OPENCLAW_PRIVATE_LITERALS_REQUIRED OPENCLAW_VERBOTEN_LITERALS OPENCLAW_ROOT GITHUB_ACTIONS

tmp="$(mktemp -d)"
failure_log="$tmp/failures.log"
: >"$failure_log"
trap 'rm -rf -- "$tmp"' EXIT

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
  (
    cr="$tmp/case-$name"
    mkdir -p "$cr"
    trap 'rm -rf -- "$cr"' EXIT
    "$func"
  ) || case_rc=$?
  if [[ "$case_rc" -ne 0 ]]; then
    fail "case ${name} aborted (exit ${case_rc})"
  fi
}

# Print the summary line for SUITE and exit 1 when any failure was recorded.
lib_finish() {
  local suite="$1" n
  n="$(failure_count)"
  if [[ "$n" -gt 0 ]]; then
    echo "${suite}: ${n} failure(s)" >&2
    exit 1
  fi
  echo "${suite}: all checks passed"
}

# Run a command from inside a repository directory without changing this shell's cwd.
run_in_repo() {
  local work="$1"
  shift
  (
    cd "$work"
    "$@"
  )
}

# Hermetic default linter: fixtures that stage Markdown must never fall through to
# npx (with an empty HOME it has no cache and downloads from the network). This offline
# stub passes silently; cases that test lint behaviour put their own stub earlier on PATH.
mkdir -p "$tmp/default-bin"
printf '#!/usr/bin/env bash\nexit 0\n' >"$tmp/default-bin/markdownlint-cli2"
chmod 0755 "$tmp/default-bin/markdownlint-cli2"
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
    private_literal_gate.py check_markdown_lint.sh "$@"; do
    install -m 0755 "$SCRIPT_DIR/$helper" "$dir/scripts/git/$helper"
  done
  printf '{"config":{"default":true}}\n' >"$dir/.markdownlint-cli2.jsonc"
  printf '{"default":true}\n' >"$dir/docs/.markdownlint.json"
  printf 'base\n' >"$dir/README.md"
  git -C "$dir" add README.md .markdownlint-cli2.jsonc docs/.markdownlint.json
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

# Round-3 helpers: a markdownlint stub that runs one concurrent action mid-gate, and the
# fixtures that use it. The stub dir is shared (read-only) by every case.
cr_stub="$tmp/round3-stub"
mkdir -p "$cr_stub"
cc_bin="$cr_stub"
cat >"$cc_bin/markdownlint-cli2" <<'STUB'
#!/usr/bin/env bash
# Offline linter stub that can run one concurrent action mid-gate (see CC_MID_ACTION).
if [[ -n "${CC_MID_ACTION:-}" && ! -e "$CC_MID_ACTION.done" ]]; then
  : >"$CC_MID_ACTION.done"
  ( unset GIT_INDEX_FILE; cd "$CC_ROOT" && bash "$CC_MID_ACTION" ) >&2 || : >"$CC_MID_ACTION.failed"
fi
exit 0
STUB
chmod 0755 "$cc_bin/markdownlint-cli2"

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
