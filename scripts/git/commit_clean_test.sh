#!/usr/bin/env bash
# Regression tests for commit-clean empty-commit guards and merge parent lineage.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
failures=0

# Isolate from the host: clear every inherited repository-local Git variable (GIT_INDEX_FILE,
# GIT_DIR, GIT_WORK_TREE, ...) so a caller's index is never touched by the fixtures; tests that
# need an alternate index set GIT_INDEX_FILE explicitly. No operator opt-in marker, no registry.
while IFS= read -r git_local_var; do
  unset "$git_local_var"
done < <(git rev-parse --local-env-vars)
export GIT_CONFIG_GLOBAL=/dev/null
unset OPENCLAW_PRIVATE_LITERALS_REQUIRED OPENCLAW_VERBOTEN_LITERALS OPENCLAW_ROOT GITHUB_ACTIONS

# Record a failed check: print FAIL with the reason and count it.
fail() {
  echo "FAIL: $*" >&2
  failures=$((failures + 1))
}

# Record a passed check: print OK with its description.
pass() {
  echo "OK: $*"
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

tmp="$(mktemp -d)"

# Hermetic default linter: fixtures that stage Markdown must never fall through to
# npx (with an empty HOME it has no cache and downloads from the network). This offline
# stub passes silently; cases that test lint behaviour put their own stub earlier on PATH.
mkdir -p "$tmp/default-bin"
printf '#!/usr/bin/env bash\nexit 0\n' >"$tmp/default-bin/markdownlint-cli2"
chmod 0755 "$tmp/default-bin/markdownlint-cli2"
export PATH="$tmp/default-bin:$PATH"
trap 'rm -rf -- "$tmp" ${merge_tmp:+"$merge_tmp"} ${octopus_tmp:+"$octopus_tmp"}' EXIT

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

git -C "$tmp" init -q
git -C "$tmp" config user.name "Test User"
git -C "$tmp" config user.email "codex@openai.com"
mkdir -p "$tmp/scripts/git"
for helper in commit-clean.sh verify-staged-for-commit.sh banned_attribution_lib.sh private_literal_gate.py; do
  install -m 0755 "$SCRIPT_DIR/$helper" "$tmp/scripts/git/$helper"
done
printf 'base\n' >"$tmp/README.md"
git -C "$tmp" add README.md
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
printf 'main\n' >"$merge_tmp/README.md"
git -C "$merge_tmp" add README.md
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
printf 'base\n' >"$octopus_tmp/README.md"
git -C "$octopus_tmp" add README.md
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

# Exercise the same nonempty Cline-authored range as the paired PT repository.
cline_tmp="$(mktemp -d)"
git -C "$cline_tmp" init -q
git -C "$cline_tmp" config user.name "cyre"
git -C "$cline_tmp" config user.email "Lawrence@cyre.me"
mkdir -p "$cline_tmp/scripts/git"
for helper in commit-clean.sh verify-staged-for-commit.sh banned_attribution_lib.sh private_literal_gate.py check_commit_message.sh audit_engine.py identity-policy.json; do
  install -m 0755 "$SCRIPT_DIR/$helper" "$cline_tmp/scripts/git/$helper"
done
printf 'base\n' >"$cline_tmp/base.txt"
git -C "$cline_tmp" add base.txt
git -C "$cline_tmp" commit -q -m "init"
printf 'cline\n' >"$cline_tmp/cline.txt"
git -C "$cline_tmp" add cline.txt
GIT_AUTHOR_NAME="cline-session-20260907" GIT_AUTHOR_EMAIL="agent@oramasys.local" \
  GIT_COMMITTER_NAME="cyre" GIT_COMMITTER_EMAIL="Lawrence@cyre.me" \
  git -C "$cline_tmp" commit -q -m "feat: cline session contribution"
if python3 "$SCRIPT_DIR/audit_engine.py" audit --repo "$cline_tmp" --range HEAD~1..HEAD >/dev/null 2>&1; then
  pass "audit_relaxed accepts valid Cline-authored commit in range"
else
  fail "audit_relaxed must accept valid Cline-authored commit"
fi
rm -rf "$cline_tmp"

# Private-literal gate: decisive acceptance test (fake values only, required mode).
gate_tmp="$(mktemp -d)"
gate_registry="$(mktemp)"
printf 'forbidden_attribution=zzmachinestem\nverboten_word=zzsample\n' >"$gate_registry"
git -C "$gate_tmp" init -q
git -C "$gate_tmp" config user.name "Test User"
git -C "$gate_tmp" config user.email "codex@openai.com"
mkdir -p "$gate_tmp/scripts/git"
for helper in commit-clean.sh verify-staged-for-commit.sh banned_attribution_lib.sh private_literal_gate.py; do
  install -m 0755 "$SCRIPT_DIR/$helper" "$gate_tmp/scripts/git/$helper"
done
printf 'base\n' >"$gate_tmp/README.md"
git -C "$gate_tmp" add README.md
git -C "$gate_tmp" commit -q -m "init"
gate_head="$(git -C "$gate_tmp" rev-parse HEAD)"

printf 'line one\nleaked ZZMachineStem here\n' >"$gate_tmp/notes.md"
git -C "$gate_tmp" add notes.md
printf 'clean worktree only\n' >"$gate_tmp/notes.md"   # staged blob still holds the literal
gate_out="$(run_in_repo "$gate_tmp" env OPENCLAW_PRIVATE_LITERALS_REQUIRED=1 OPENCLAW_VERBOTEN_LITERALS="$gate_registry" \
  bash "$SCRIPT_DIR/commit-clean.sh" -m "must be refused" 2>&1)" && gate_rc=0 || gate_rc=$?
if [[ "$gate_rc" -eq 0 ]]; then
  fail "commit-clean must refuse a staged private literal removed from the worktree"
else
  pass "commit-clean refuses a staged private literal (worktree already clean)"
fi
if [[ "$(git -C "$gate_tmp" rev-parse HEAD)" != "$gate_head" ]]; then
  fail "branch tip must be unchanged after a private-literal refusal"
else
  pass "branch tip unchanged after refusal"
fi
if [[ "$gate_out" == *"notes.md:2"* ]]; then
  pass "refusal output names the path and line"
else
  fail "refusal output must name notes.md:2"
fi
if printf '%s' "$gate_out" | grep -qi zzmachinestem; then
  fail "refusal output must not contain the matched value"
else
  pass "refusal output omits the matched value"
fi

# Required mode with no registry refuses even a clean change.
git -C "$gate_tmp" reset -q
git -C "$gate_tmp" checkout -q -- . 2>/dev/null || true
printf 'clean change\n' >"$gate_tmp/clean.md"
git -C "$gate_tmp" add clean.md
if run_in_repo "$gate_tmp" env OPENCLAW_PRIVATE_LITERALS_REQUIRED=1 OPENCLAW_VERBOTEN_LITERALS="$gate_tmp/absent" \
  bash "$SCRIPT_DIR/commit-clean.sh" -m "no registry" >/dev/null 2>&1; then
  fail "required mode with a missing registry must refuse"
else
  pass "required mode refuses when the registry is missing"
fi

# Bash 3.2 gate: a staged shell line using a bash-4 construct is refused, tip unchanged.
b32_tmp="$(mktemp -d)"
git -C "$b32_tmp" init -q
git -C "$b32_tmp" config user.name "Test User"
git -C "$b32_tmp" config user.email "codex@openai.com"
mkdir -p "$b32_tmp/scripts/git"
for helper in commit-clean.sh verify-staged-for-commit.sh banned_attribution_lib.sh private_literal_gate.py check_bash32_compat.py; do
  install -m 0755 "$SCRIPT_DIR/$helper" "$b32_tmp/scripts/git/$helper"
done
printf 'base\n' >"$b32_tmp/README.md"
git -C "$b32_tmp" add README.md
git -C "$b32_tmp" commit -q -m "init"
b32_tip="$(git -C "$b32_tmp" rev-parse HEAD)"
printf '#!/usr/bin/env bash\nx="${1,,}"\n' >"$b32_tmp/tool.sh"  # bash32: ok (fixture: the construct under test)
git -C "$b32_tmp" add tool.sh
if run_in_repo "$b32_tmp" bash "$SCRIPT_DIR/commit-clean.sh" -m "bash4" >/dev/null 2>"$b32_tmp/err.log"; then
  fail "commit-clean must refuse a staged bash-4 construct"
elif [[ "$(git -C "$b32_tmp" rev-parse HEAD)" == "$b32_tip" ]] && grep -q 'tool.sh:2' "$b32_tmp/err.log"; then
  pass "commit-clean refuses a staged bash-4 construct (tip unchanged, path:line reported)"
else
  fail "bash-4 refusal must keep the tip and report tool.sh:2"
fi
rm -rf "$b32_tmp"

# A clean staged change commits normally (orama path: no run_gates.sh).
gate_sha="$(run_in_repo "$gate_tmp" env OPENCLAW_PRIVATE_LITERALS_REQUIRED=1 OPENCLAW_VERBOTEN_LITERALS="$gate_registry" \
  bash "$SCRIPT_DIR/commit-clean.sh" -m "clean staged change" 2>/dev/null)" || gate_sha=""
if [[ -n "$gate_sha" && "$(git -C "$gate_tmp" rev-parse HEAD)" == "$gate_sha" ]]; then
  pass "clean staged change commits with the gate required"
else
  fail "clean staged change must commit when the registry is configured"
fi
rm -rf "$gate_tmp" "$gate_registry"

# PT-style block (stub scripts/hooks/run_gates.sh) with no origin/main: commit-clean must
# fall back to HEAD with a stderr warning and pass --base <HEAD sha> to the episodic gate.
base_tmp="$(mktemp -d)"
git -C "$base_tmp" init -q
git -C "$base_tmp" config user.name "Test User"
git -C "$base_tmp" config user.email "codex@openai.com"
mkdir -p "$base_tmp/scripts/git" "$base_tmp/scripts/hooks"
for helper in commit-clean.sh verify-staged-for-commit.sh banned_attribution_lib.sh private_literal_gate.py; do
  install -m 0755 "$SCRIPT_DIR/$helper" "$base_tmp/scripts/git/$helper"
done
cat >"$base_tmp/scripts/hooks/run_gates.sh" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$(dirname "$0")/../../gate-args.log"
STUB
chmod 0755 "$base_tmp/scripts/hooks/run_gates.sh"
printf 'base\n' >"$base_tmp/README.md"
git -C "$base_tmp" add README.md
git -C "$base_tmp" commit -q -m "init"
base_head="$(git -C "$base_tmp" rev-parse HEAD)"
if git -C "$base_tmp" rev-parse --verify -q origin/main >/dev/null 2>&1; then
  fail "fixture must have no origin/main"
fi
printf 'change\n' >"$base_tmp/change.md"
git -C "$base_tmp" add change.md
base_err="$base_tmp/stderr.log"
base_sha="$(run_in_repo "$base_tmp" bash "$SCRIPT_DIR/commit-clean.sh" -m "fallback base" 2>"$base_err")" && base_rc=0 || base_rc=$?
if [[ "$base_rc" -eq 0 && -n "$base_sha" && "$(git -C "$base_tmp" rev-parse HEAD)" == "$base_sha" ]]; then
  pass "commit-clean proceeds without origin/main (HEAD fallback)"
else
  fail "commit-clean must proceed without origin/main (rc=${base_rc})"
fi
if grep -q 'warning: origin/main unavailable; episodic append-only base is HEAD' "$base_err"; then
  pass "HEAD fallback warning appears on stderr"
else
  fail "HEAD fallback warning must appear on stderr"
fi
if grep -qx "episodic-append-only --base ${base_head} --index" "$base_tmp/gate-args.log"; then
  pass "episodic gate receives --base <HEAD sha>"
else
  fail "episodic gate must receive --base ${base_head}"
fi
rm -rf "$base_tmp"

# No HEAD at all (no commits yet): only the episodic gate is skipped, with a warning.
nohead_tmp="$(mktemp -d)"
git -C "$nohead_tmp" init -q
git -C "$nohead_tmp" config user.name "Test User"
git -C "$nohead_tmp" config user.email "codex@openai.com"
mkdir -p "$nohead_tmp/scripts/git" "$nohead_tmp/scripts/hooks"
for helper in commit-clean.sh verify-staged-for-commit.sh banned_attribution_lib.sh private_literal_gate.py; do
  install -m 0755 "$SCRIPT_DIR/$helper" "$nohead_tmp/scripts/git/$helper"
done
cat >"$nohead_tmp/scripts/hooks/run_gates.sh" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$(dirname "$0")/../../gate-args.log"
STUB
chmod 0755 "$nohead_tmp/scripts/hooks/run_gates.sh"
printf 'first\n' >"$nohead_tmp/first.md"
git -C "$nohead_tmp" add first.md
nohead_err="$nohead_tmp/stderr.log"
if run_in_repo "$nohead_tmp" bash "$SCRIPT_DIR/commit-clean.sh" -m "root commit" >/dev/null 2>"$nohead_err"; then
  pass "commit-clean proceeds with no HEAD"
else
  fail "commit-clean must proceed with no HEAD"
fi
if grep -q 'skipping episodic append-only gate' "$nohead_err" && ! grep -q 'episodic-append-only' "$nohead_tmp/gate-args.log"; then
  pass "no-HEAD case warns and skips only the episodic gate"
else
  fail "no-HEAD case must warn and skip the episodic gate"
fi
rm -rf "$nohead_tmp"

# --- Frozen-tree, stdout-contract and compare-and-swap cases (WP3) -------------------------
wp3="$tmp/wp3"
mkdir -p "$wp3/bin"
# Fake markdownlint-cli2 (no network): chatty on stdout, fails when a linted file contains
# BADLINT, and insists the tracked config files are materialized next to the linted files.
cat >"$wp3/bin/markdownlint-cli2" <<'STUB'
#!/usr/bin/env bash
echo "stub-lint: noisy stdout line"
[[ -e .markdownlint-cli2.jsonc ]] || { echo "stub-lint: root config missing" >&2; exit 3; }
for f in "$@"; do
  [[ -f "$f" ]] || { echo "stub-lint: $f not materialized" >&2; exit 2; }
  case "$f" in
    docs/*) [[ -e docs/.markdownlint.json ]] || { echo "stub-lint: nested config missing" >&2; exit 3; } ;;
  esac
  if grep -q BADLINT "$f"; then
    echo "stub-lint: $f has BADLINT" >&2
    exit 1
  fi
done
exit 0
STUB
chmod 0755 "$wp3/bin/markdownlint-cli2"

# Create a temp repo with the commit helpers installed and one base commit.
make_fixture() {
  local dir="$1"
  shift
  mkdir -p "$dir"
  git -C "$dir" init -q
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

# --- Adversarial-review cases (WP3b) ---------------------------------------------------------
cc="$SCRIPT_DIR/commit-clean.sh"
w3b="$tmp/w3b"
mkdir -p "$w3b"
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

# (g) --amend on a normal commit: parent becomes HEAD^, message replaced.
g_dir="$w3b/g"; make_fixture "$g_dir"
printf 'two\n' >"$g_dir/two.txt"; git -C "$g_dir" add two.txt
git -C "$g_dir" commit -q -m two
g_base="$(git -C "$g_dir" rev-parse HEAD^)"
printf 'amended\n' >"$g_dir/two.txt"; git -C "$g_dir" add two.txt
g_sha="$(run_in_repo "$g_dir" bash "$cc" --amend -m "two amended" 2>/dev/null)" && g_rc=0 || g_rc=$?
if [[ "$g_rc" -eq 0 && "$(git -C "$g_dir" rev-parse HEAD)" == "$g_sha" \
  && "$(git -C "$g_dir" rev-parse HEAD^)" == "$g_base" \
  && "$(git -C "$g_dir" log -1 --format=%s)" == "two amended" \
  && "$(git -C "$g_dir" show HEAD:two.txt)" == "amended" ]]; then
  pass "--amend replaces HEAD and keeps HEAD^ as parent"
else
  fail "--amend on a normal commit (rc=${g_rc})"
fi

# (h) --amend on a root commit yields another root commit.
h_dir="$w3b/h"; make_fixture "$h_dir"
printf '# rootfix\n' >"$h_dir/README.md"; git -C "$h_dir" add README.md
h_sha="$(run_in_repo "$h_dir" bash "$cc" --amend -m "root amended" 2>/dev/null)" && h_rc=0 || h_rc=$?
if [[ "$h_rc" -eq 0 && "$(git -C "$h_dir" rev-parse HEAD)" == "$h_sha" \
  && -z "$(git -C "$h_dir" rev-list --parents -n1 HEAD | cut -s -d' ' -f2-)" \
  && "$(git -C "$h_dir" rev-list --count HEAD)" -eq 1 ]]; then
  pass "--amend on a root commit yields a root commit"
else
  fail "--amend on a root commit (rc=${h_rc})"
fi

# (i) First commit in a brand-new repository (unborn branch, zero-oid CAS).
i_dir="$w3b/i"; mkdir -p "$i_dir/scripts/git"; git -C "$i_dir" init -q
git -C "$i_dir" config user.name "Test User"; git -C "$i_dir" config user.email "codex@openai.com"
for helper in commit-clean.sh verify-staged-for-commit.sh banned_attribution_lib.sh private_literal_gate.py; do
  install -m 0755 "$SCRIPT_DIR/$helper" "$i_dir/scripts/git/$helper"
done
printf 'first\n' >"$i_dir/f.txt"; git -C "$i_dir" add f.txt
i_sha="$(run_in_repo "$i_dir" bash "$cc" -m "first ever" 2>/dev/null)" && i_rc=0 || i_rc=$?
if [[ "$i_rc" -eq 0 && "$(git -C "$i_dir" rev-parse HEAD)" == "$i_sha" \
  && "$(git -C "$i_dir" rev-list --count HEAD)" -eq 1 && -z "$(leftover_private "$i_dir")" ]]; then
  pass "first commit in a new repository"
else
  fail "first commit in a new repository (rc=${i_rc})"
fi

# (j) Merge in progress: two parents, MERGE_HEAD removed only after success.
j_dir="$w3b/j"; make_fixture "$j_dir"
git -C "$j_dir" branch -M main
git -C "$j_dir" checkout -q -b side; printf 's\n' >"$j_dir/s.txt"; git -C "$j_dir" add s.txt
git -C "$j_dir" commit -q -m side; side_sha="$(git -C "$j_dir" rev-parse HEAD)"
git -C "$j_dir" checkout -q main; printf 'm\n' >"$j_dir/m.txt"; git -C "$j_dir" add m.txt
git -C "$j_dir" commit -q -m mainwork; main_tip="$(git -C "$j_dir" rev-parse HEAD)"
git -C "$j_dir" merge -q --no-commit --no-ff side >/dev/null 2>&1 || true
j_failstate=ok
[[ -f "$j_dir/.git/MERGE_HEAD" ]] || j_failstate="no MERGE_HEAD before"
# A failing gate must leave MERGE_HEAD in place.
install_gate_stub "$j_dir" <<'STUB'
#!/usr/bin/env bash
exit 1
STUB
run_in_repo "$j_dir" bash "$cc" -m "merge fail" >/dev/null 2>&1 && j_failstate="gate failure did not block"
[[ -f "$j_dir/.git/MERGE_HEAD" ]] || j_failstate="MERGE_HEAD removed after failed commit"
rm -rf "$j_dir/scripts/hooks"
j_sha="$(run_in_repo "$j_dir" bash "$cc" -m "merge side" 2>/dev/null)" && j_rc=0 || j_rc=$?
if [[ "$j_rc" -eq 0 && "$j_failstate" == ok && ! -e "$j_dir/.git/MERGE_HEAD" \
  && "$(git -C "$j_dir" rev-parse HEAD^1)" == "$main_tip" && "$(git -C "$j_dir" rev-parse HEAD^2)" == "$side_sha" \
  && "$(git -C "$j_dir" rev-parse HEAD)" == "$j_sha" ]]; then
  pass "merge in progress: two parents; MERGE_HEAD kept on failure, removed on success"
else
  fail "merge in progress (rc=${j_rc}, state=${j_failstate})"
fi

# (k) --dry-run: summary on stderr, message on stdout, no ref/index/leftover change.
k_dir="$w3b/k"; make_fixture "$k_dir"
printf 'k\n' >"$k_dir/k.txt"; git -C "$k_dir" add k.txt
k_before="$(git -C "$k_dir" rev-parse HEAD)"; k_sig="$(index_sig "$k_dir")"
k_out="$(run_in_repo "$k_dir" bash "$cc" --dry-run -m "dry msg" 2>"$w3b/k.err")" && k_rc=0 || k_rc=$?
if [[ "$k_rc" -eq 0 && "$k_out" == "dry msg" && "$(git -C "$k_dir" rev-parse HEAD)" == "$k_before" \
  && "$(index_sig "$k_dir")" == "$k_sig" && -z "$(leftover_private "$k_dir")" ]] \
  && grep -q 'dry-run — would create commit on tree' "$w3b/k.err" \
  && grep -q "dry-run — parents $k_before" "$w3b/k.err"; then
  pass "--dry-run output unchanged; no ref, index or leftover change"
else
  fail "--dry-run behaviour (rc=${k_rc}, stdout=[${k_out}])"
fi
help_out="$(run_in_repo "$k_dir" bash "$cc" --help)" && help_rc=0 || help_rc=$?
if [[ "$help_rc" -eq 0 && "$help_out" == Usage:* ]]; then pass "--help prints usage and exits 0"; else fail "--help (rc=${help_rc})"; fi

# (l) Linked worktree (.git is a file) committing from inside it.
l_dir="$w3b/l"; make_fixture "$l_dir"
git -C "$l_dir" branch -M main
l_wt="$w3b/l-wt"
git -C "$l_dir" worktree add -q -b wtbranch "$l_wt" >/dev/null 2>&1
mkdir -p "$l_wt/scripts/git"
for helper in commit-clean.sh verify-staged-for-commit.sh banned_attribution_lib.sh private_literal_gate.py; do
  install -m 0755 "$SCRIPT_DIR/$helper" "$l_wt/scripts/git/$helper"
done
printf 'wt\n' >"$l_wt/wt.txt"; git -C "$l_wt" add wt.txt
l_main_before="$(git -C "$l_dir" rev-parse main)"
l_sha="$(run_in_repo "$l_wt" bash "$cc" -m "from worktree" 2>/dev/null)" && l_rc=0 || l_rc=$?
if [[ -f "$l_wt/.git" && "$l_rc" -eq 0 && "$(git -C "$l_wt" rev-parse wtbranch)" == "$l_sha" \
  && "$(git -C "$l_dir" rev-parse main)" == "$l_main_before" && -z "$(leftover_private "$l_wt")" ]]; then
  pass "commit from a linked worktree moves only that worktree's branch"
else
  fail "linked worktree commit (rc=${l_rc})"
fi

# (m) Branch name with slashes.
m_dir="$w3b/m"; make_fixture "$m_dir"
git -C "$m_dir" checkout -q -b feature/a/b
printf 'm\n' >"$m_dir/m.txt"; git -C "$m_dir" add m.txt
m_sha="$(run_in_repo "$m_dir" bash "$cc" -m "slashed branch" 2>/dev/null)" && m_rc=0 || m_rc=$?
if [[ "$m_rc" -eq 0 && "$(git -C "$m_dir" rev-parse refs/heads/feature/a/b)" == "$m_sha" ]]; then
  pass "branch name containing slashes advances"
else
  fail "slashed branch (rc=${m_rc})"
fi

# (n) Interruption by SIGTERM / SIGINT mid-gate.
for sig in TERM INT; do
  n_dir="$w3b/n$sig"; make_fixture "$n_dir"
  install_gate_stub "$n_dir" <<STUB
#!/usr/bin/env bash
kill -$sig \$PPID
# A real Ctrl-C also kills the foreground child; bash only aborts if the child died of the signal.
kill -$sig \$\$
sleep 1
exit 0
STUB
  printf 'n\n' >"$n_dir/n.txt"; git -C "$n_dir" add n.txt
  n_tip="$(git -C "$n_dir" rev-parse HEAD)"; n_sig="$(index_sig "$n_dir")"
  # Reset the signal to its default disposition first: a backgrounded shell ignores SIGINT.
  n_out="$(run_in_repo "$n_dir" perl -e '$SIG{INT}="DEFAULT"; $SIG{TERM}="DEFAULT"; exec @ARGV' bash "$cc" -m "interrupted" 2>/dev/null)" && n_rc=0 || n_rc=$?
  if [[ "$n_rc" -ne 0 && -z "$n_out" && "$(git -C "$n_dir" rev-parse HEAD)" == "$n_tip" \
    && "$(index_sig "$n_dir")" == "$n_sig" && -z "$(leftover_private "$n_dir")" ]]; then
    pass "SIG${sig} mid-gate: no leftover private index, real index and branch untouched"
  else
    fail "SIG${sig} mid-gate (rc=${n_rc}, leftover=[$(leftover_private "$n_dir")], out=[${n_out}])"
  fi
done

# (o) Caller exports GIT_INDEX_FILE (alternate index): commit uses it; it is not deleted.
o_dir="$w3b/o"; make_fixture "$o_dir"
printf 'real-index-only\n' >"$o_dir/real.txt"
git -C "$o_dir" add real.txt # staged in the DEFAULT index only
GIT_INDEX_FILE="$o_dir/.git/alt-index" git -C "$o_dir" read-tree HEAD
printf 'alt\n' >"$o_dir/alt.txt"
GIT_INDEX_FILE="$o_dir/.git/alt-index" git -C "$o_dir" add alt.txt
GIT_INDEX_FILE="$o_dir/.git/alt-index" git -C "$o_dir" update-index -q --refresh
GIT_INDEX_FILE="$o_dir/.git/alt-index" git -C "$o_dir" write-tree >/dev/null  # settle cache-tree bytes
o_alt_sum="$(shasum "$o_dir/.git/alt-index" | cut -d' ' -f1)"
o_sha="$(run_in_repo "$o_dir" env GIT_INDEX_FILE="$o_dir/.git/alt-index" bash "$cc" -m "alt index" 2>/dev/null)" && o_rc=0 || o_rc=$?
if [[ "$o_rc" -eq 0 && "$(git -C "$o_dir" show "$o_sha:alt.txt" 2>/dev/null)" == "alt" \
  && -z "$(git -C "$o_dir" ls-tree -r --name-only "$o_sha" | grep '^real.txt$' || true)" \
  && "$(git -C "$o_dir" diff --cached --name-only --diff-filter=A)" == "real.txt" \
  && -f "$o_dir/.git/alt-index" && "$(shasum "$o_dir/.git/alt-index" | cut -d' ' -f1)" == "$o_alt_sum" \
  && -z "$(leftover_private "$o_dir")" ]]; then
  pass "caller GIT_INDEX_FILE content is committed and the file is preserved"
else
  fail "caller GIT_INDEX_FILE (rc=${o_rc})"
fi
# A relative GIT_INDEX_FILE: git itself resolves it against the worktree root, so must we.
p_dir="$w3b/p"; make_fixture "$p_dir"; mkdir -p "$p_dir/sub"
(cd "$p_dir/sub" && GIT_INDEX_FILE=rel-index git read-tree HEAD && printf 'r\n' >r.txt \
  && GIT_INDEX_FILE=rel-index git add r.txt)
p_sha="$(run_in_repo "$p_dir/sub" env GIT_INDEX_FILE=rel-index bash "$cc" -m "rel alt index" 2>"$w3b/p.err")" && p_rc=0 || p_rc=$?
if [[ "$p_rc" -eq 0 && "$(git -C "$p_dir" show "$p_sha:sub/r.txt" 2>/dev/null)" == "r" && -f "$p_dir/rel-index" ]]; then
  pass "relative caller GIT_INDEX_FILE (resolved by git against the worktree root) is honoured"
else
  fail "relative caller GIT_INDEX_FILE (rc=${p_rc}): $(head -3 "$w3b/p.err" | tr '\n' ' ')"
fi

# (q) Repository path containing spaces.
q_dir="$w3b/q space dir"; make_fixture "$q_dir"
printf 'q\n' >"$q_dir/q.txt"; git -C "$q_dir" add q.txt
q_sha="$(run_in_repo "$q_dir" bash "$cc" -m "spaces" 2>/dev/null)" && q_rc=0 || q_rc=$?
if [[ "$q_rc" -eq 0 && "$(git -C "$q_dir" rev-parse HEAD)" == "$q_sha" && -z "$(leftover_private "$q_dir")" ]]; then
  pass "repository path with spaces"
else
  fail "path with spaces (rc=${q_rc})"
fi

# (r) stdout is exactly the id even when verify-staged prints to stdout and stderr.
r_dir="$w3b/r"; make_fixture "$r_dir"
cat >"$r_dir/scripts/git/verify-staged-for-commit.sh" <<'STUB'
#!/usr/bin/env bash
echo "verify stdout noise"
echo "verify stderr noise" >&2
exit 0
STUB
printf 'r\n' >"$r_dir/r.txt"; git -C "$r_dir" add r.txt
run_in_repo "$r_dir" bash "$cc" -m "noisy verify" >"$w3b/r.out" 2>/dev/null && r_rc=0 || r_rc=$?
r_out="$(cat "$w3b/r.out")"
printf '%s\n' "$(git -C "$r_dir" rev-parse HEAD)" >"$w3b/r.expected"
if [[ "$r_rc" -eq 0 ]] && cmp -s "$w3b/r.out" "$w3b/r.expected"; then
  pass "stdout is exactly the id when verify-staged prints"
else
  fail "stdout with noisy verify-staged (rc=${r_rc}, stdout=[${r_out}])"
fi

# (s) SHA-256 repository: zero-oid CAS for an unborn branch must use 64 zeros.
s_dir="$w3b/s"; mkdir -p "$s_dir"
if git init -q --object-format=sha256 "$s_dir" 2>/dev/null; then
  git -C "$s_dir" config user.name "Test User"; git -C "$s_dir" config user.email "codex@openai.com"
  mkdir -p "$s_dir/scripts/git"
  for helper in commit-clean.sh verify-staged-for-commit.sh banned_attribution_lib.sh private_literal_gate.py; do
    install -m 0755 "$SCRIPT_DIR/$helper" "$s_dir/scripts/git/$helper"
  done
  printf 's\n' >"$s_dir/s.txt"; git -C "$s_dir" add s.txt
  s_sha="$(run_in_repo "$s_dir" bash "$cc" -m "sha256 first" 2>"$w3b/s.err")" && s_rc=0 || s_rc=$?
  if [[ "$s_rc" -eq 0 && "${#s_sha}" -eq 64 && "$(git -C "$s_dir" rev-parse HEAD)" == "$s_sha" ]]; then
    pass "SHA-256 repository: unborn-branch first commit"
  else
    fail "SHA-256 first commit (rc=${s_rc}): $(head -3 "$w3b/s.err" | tr '\n' ' ')"
  fi
else
  echo "NOTE: git here does not support --object-format=sha256; SHA-256 case skipped"
fi


# --- Round-3 cases: one snapshot, revalidated after the gates ----------------------------------
# A stub gate (the markdownlint-cli2 stub, reached whenever Markdown is staged) performs a
# concurrent action mid-run: CC_MID_ACTION names a script, run once from CC_ROOT against the REAL
# index. A refusal must keep the concurrent state, leave the caller's staging alone, and print
# nothing on stdout.
cr="$tmp/round3"
mkdir -p "$cr/bin"
cc_bin="$cr/bin"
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
cy_out="$(run_in_repo "$cy" bash "$cc" --amend -m "shallow amend" 2>"$cr/shallow.err")" && cy_rc=0 || cy_rc=$?
if [[ "$cy_rc" -ne 0 && -z "$cy_out" && "$(git -C "$cy" rev-parse HEAD)" == "$cy_tip" ]] \
  && grep -q 'not available' "$cr/shallow.err"; then
  pass "--amend at a shallow tip refuses (parent object unavailable); tip unchanged"
else
  fail "shallow --amend (rc=${cy_rc}, out=[${cy_out}]): $(tr '\n' ' ' <"$cr/shallow.err" | cut -c1-300)"
fi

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

# (aa) update-ref fails on a held ref lock although the tip did not move: Git's message stays
# and the text does not claim a moved tip.
ca2="$cr/lock"; make_fixture "$ca2"
git -C "$ca2" branch -M main
printf 'note\n' >"$ca2/note.md"; git -C "$ca2" add note.md
ca2_tip="$(git -C "$ca2" rev-parse HEAD)"
: >"$(git -C "$ca2" rev-parse --absolute-git-dir)/refs/heads/main.lock"
ca2_out="$(run_in_repo "$ca2" env PATH="$cc_bin:$PATH" bash "$cc" -m "locked" 2>"$cr/lock.err")" && ca2_rc=0 || ca2_rc=$?
if [[ "$ca2_rc" -ne 0 && -z "$ca2_out" && "$(git -C "$ca2" rev-parse HEAD)" == "$ca2_tip" ]] \
  && grep -q 'Unable to create' "$cr/lock.err" && grep -q 'did not move' "$cr/lock.err" \
  && ! grep -q 'tip moved\|moved during' "$cr/lock.err"; then
  pass "ref lock failure: Git's message kept, no false 'tip moved' claim"
else
  fail "ref lock failure (rc=${ca2_rc}): $(tr '\n' ' ' <"$cr/lock.err" | cut -c1-300)"
fi

# (ab) The Markdown gate fails when Git cannot enumerate its inputs, and passes on an empty diff.
mk="$cr/mdenum"; make_fixture "$mk"
printf 'note\n' >"$mk/note.md"; git -C "$mk" add note.md
git -C "$mk" config diff.orderFile missing-order-file
run_in_repo "$mk" env PATH="$cc_bin:$PATH" bash "$SCRIPT_DIR/check_markdown_lint.sh" >"$cr/mk.out" 2>"$cr/mk.err" && mk_rc=0 || mk_rc=$?
if [[ "$mk_rc" -ne 0 ]] && grep -q 'could not list' "$cr/mk.err"; then
  pass "markdown gate fails when git diff cannot enumerate the staged files"
else
  fail "markdown gate with a failing git diff (rc=${mk_rc}): $(tr '\n' ' ' <"$cr/mk.err" | cut -c1-200)"
fi
git -C "$mk" config --unset diff.orderFile
git -C "$mk" reset -q
printf 'plain\n' >"$mk/plain.txt"; git -C "$mk" add plain.txt
run_in_repo "$mk" env PATH="$cc_bin:$PATH" bash "$SCRIPT_DIR/check_markdown_lint.sh" >/dev/null 2>&1 && mk_rc=0 || mk_rc=$?
if [[ "$mk_rc" -eq 0 ]]; then
  pass "markdown gate passes on a successful, empty Markdown diff"
else
  fail "markdown gate on an empty diff must pass (rc=${mk_rc})"
fi
git -C "$mk" reset -q
printf 'note\n' >"$mk/note.md"; git -C "$mk" add note.md
real_git="$(command -v git)"
mkdir -p "$cr/gitshim"
printf '#!/bin/bash\nfor a in "$@"; do [ "$a" = ls-files ] && exit 1; done\nexec "%s" "$@"\n' "$real_git" >"$cr/gitshim/git"
chmod 0755 "$cr/gitshim/git"
run_in_repo "$mk" env PATH="$cr/gitshim:$cc_bin:$PATH" bash "$SCRIPT_DIR/check_markdown_lint.sh" >/dev/null 2>"$cr/mk2.err" && mk_rc=0 || mk_rc=$?
if [[ "$mk_rc" -ne 0 ]] && grep -q 'could not list' "$cr/mk2.err"; then
  pass "markdown gate fails when git ls-files cannot list the configs"
else
  fail "markdown gate with a failing git ls-files (rc=${mk_rc}): $(tr '\n' ' ' <"$cr/mk2.err" | cut -c1-200)"
fi

# (ac) A staged directory whose name starts with a dash is a path, not an option.
cd2="$cr/dash"; make_fixture "$cd2"
mkdir -p "$cd2/-drafts"; printf 'dash note\n' >"$cd2/-drafts/note.md"
git -C "$cd2" add -- -drafts/note.md
cd2_sha="$(run_in_repo "$cd2" env PATH="$wp3/bin:$PATH" bash "$cc" -m "dash dir" 2>"$cr/dash.err")" && cd2_rc=0 || cd2_rc=$?
if [[ "$cd2_rc" -eq 0 && "$(git -C "$cd2" show "$cd2_sha:-drafts/note.md" 2>/dev/null)" == "dash note" ]]; then
  pass "staged -drafts/note.md is linted as a path and committed"
else
  fail "leading-dash staged path (rc=${cd2_rc}): $(tr '\n' ' ' <"$cr/dash.err" | cut -c1-300)"
fi

# (ad) The verify step reads the frozen snapshot (a private index), and the PT-only block also
# runs the private-literal gate.
ce="$cr/order"; make_fixture "$ce"
cat >"$ce/scripts/git/verify-staged-for-commit.sh" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "${GIT_INDEX_FILE:-unset}" >"$(dirname "$0")/../../verify-index.txt"
exit 0
STUB
install_gate_stub "$ce" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$1" >>"$(cd "$(dirname "$0")/../.." && pwd)/gates.log"
exit 0
STUB
printf 'e\n' >"$ce/e.txt"; git -C "$ce" add e.txt
run_in_repo "$ce" bash "$cc" -m "gate order" >/dev/null 2>"$cr/order.err" && ce_rc=0 || ce_rc=$?
if [[ "$ce_rc" -eq 0 && "$(cat "$ce/verify-index.txt")" == */commit-clean.*/index ]]; then
  pass "verify-staged-for-commit runs against the private index of the frozen snapshot"
else
  fail "verify-staged must see the private index (rc=${ce_rc}, GIT_INDEX_FILE=$(cat "$ce/verify-index.txt" 2>/dev/null))"
fi
if grep -qx 'private-literal' "$ce/gates.log"; then
  pass "PT-only block runs the private-literal gate"
else
  fail "run_gates.sh must be called with private-literal (saw: $(tr '\n' ' ' <"$ce/gates.log"))"
fi

# (ae) The Bash 3.2 gate gets the recorded tip as its base; an unborn branch passes no base.
cf="$cr/b32"; make_fixture "$cf"
cat >"$cf/scripts/git/check_bash32_compat.py" <<'STUB'
import os
import sys

with open(os.environ["B32_LOG"], "a", encoding="utf-8") as log:
    log.write(" ".join(sys.argv[1:]) + "\n")
STUB
printf 'f\n' >"$cf/f.txt"; git -C "$cf" add f.txt
cf_tip="$(git -C "$cf" rev-parse HEAD)"
run_in_repo "$cf" env B32_LOG="$cr/b32.log" bash "$cc" -m "base passed" >/dev/null 2>&1 || true
if [[ "$(cat "$cr/b32.log" 2>/dev/null)" == "--staged --base $cf_tip" ]]; then
  pass "bash 3.2 gate is called with --staged --base <recorded tip>"
else
  fail "bash 3.2 gate args must be '--staged --base ${cf_tip}' (saw: $(cat "$cr/b32.log" 2>/dev/null))"
fi
cg="$cr/b32-unborn"; mkdir -p "$cg/scripts/git"
git -C "$cg" init -q; git -C "$cg" config user.name "Test User"; git -C "$cg" config user.email "codex@openai.com"
for helper in commit-clean.sh verify-staged-for-commit.sh banned_attribution_lib.sh private_literal_gate.py; do
  install -m 0755 "$SCRIPT_DIR/$helper" "$cg/scripts/git/$helper"
done
cp "$cf/scripts/git/check_bash32_compat.py" "$cg/scripts/git/check_bash32_compat.py"
printf 'g\n' >"$cg/g.txt"; git -C "$cg" add g.txt
run_in_repo "$cg" env B32_LOG="$cr/b32-unborn.log" bash "$cc" -m "unborn" >/dev/null 2>&1 || true
if [[ "$(cat "$cr/b32-unborn.log" 2>/dev/null)" == "--staged" ]]; then
  pass "bash 3.2 gate gets no --base on an unborn branch"
else
  fail "unborn bash 3.2 gate args must be '--staged' (saw: $(cat "$cr/b32-unborn.log" 2>/dev/null))"
fi

if [[ "$failures" -gt 0 ]]; then
  echo "commit_clean_test: $failures failure(s)" >&2
  exit 1
fi

echo "commit_clean_test: all checks passed"
