#!/usr/bin/env bash
# Regression tests for commit-clean empty-commit guards and merge parent lineage.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
failures=0

# Isolate from the host: no operator opt-in marker, no real registry.
export GIT_CONFIG_GLOBAL=/dev/null
unset OPENCLAW_PRIVATE_LITERALS_REQUIRED OPENCLAW_VERBOTEN_LITERALS OPENCLAW_ROOT GITHUB_ACTIONS

fail() {
  echo "FAIL: $*" >&2
  failures=$((failures + 1))
}

pass() {
  echo "OK: $*"
}

run_in_repo() {
  local work="$1"
  shift
  (
    cd "$work"
    "$@"
  )
}

tmp="$(mktemp -d)"
trap 'rm -rf -- "$tmp" ${merge_tmp:+"$merge_tmp"} ${octopus_tmp:+"$octopus_tmp"}' EXIT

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

if [[ "$failures" -gt 0 ]]; then
  echo "commit_clean_test: $failures failure(s)" >&2
  exit 1
fi

echo "commit_clean_test: all checks passed"
