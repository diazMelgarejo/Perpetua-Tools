#!/usr/bin/env bash
# Regression tests for commit-clean empty-commit guards and merge parent lineage.
# Single top-level entry point: runs the cases below, then commit_clean_concurrency_test.sh
# (concurrency and ref-state cases) in a child process and aggregates its exit status. Shared
# helpers live in commit_clean_test_lib.sh.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=commit_clean_test_lib.sh
source "$SCRIPT_DIR/commit_clean_test_lib.sh"
trap 'rm -rf -- "$tmp" ${merge_tmp:+"$merge_tmp"} ${octopus_tmp:+"$octopus_tmp"}' EXIT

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
# --- Adversarial-review cases (WP3b) ---------------------------------------------------------
w3b="$tmp/w3b"
mkdir -p "$w3b"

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


# --- Round-3 cases that stay here: gate enumeration, ordering and the Bash 3.2 gate base ------
cr="$tmp/round3"
mkdir -p "$cr"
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

# --- WP-2 cases: verify-staged --base and the Markdown gate -------------------------------------
vs="$SCRIPT_DIR/verify-staged-for-commit.sh"
wp2="$tmp/wp2"
mkdir -p "$wp2"

# (af) verify-staged-for-commit.sh --base <oid> compares the index with <oid>, not the live HEAD;
# without --base nothing changes.
va="$wp2/vbase"; make_fixture "$va"
printf 'two\n' >"$va/two.txt"; git -C "$va" add two.txt; git -C "$va" commit -q -m two
va_init="$(git -C "$va" rev-parse HEAD^)"
run_in_repo "$va" bash "$vs" >/dev/null 2>&1 && va_plain=0 || va_plain=$?                 # index == HEAD
run_in_repo "$va" bash "$vs" --base "$va_init" >/dev/null 2>&1 && va_base=0 || va_base=$?  # index != init
if [[ "$va_plain" -ne 0 && "$va_base" -eq 0 ]]; then
  pass "verify-staged --base accepts a delta against the base although the index equals HEAD"
else
  fail "verify-staged --base delta (plain rc=${va_plain}, base rc=${va_base})"
fi
printf 'three\n' >"$va/three.txt"; git -C "$va" add three.txt
va_tree="$(git -C "$va" write-tree)"
va_same="$(git -C "$va" commit-tree "$va_tree" -p HEAD -m same)"
run_in_repo "$va" bash "$vs" >/dev/null 2>&1 && va_plain=0 || va_plain=$?
run_in_repo "$va" bash "$vs" --base "$va_same" >/dev/null 2>"$wp2/vbase.err" && va_base=0 || va_base=$?
if [[ "$va_plain" -eq 0 && "$va_base" -ne 0 ]] && grep -q 'nothing staged\|matches' "$wp2/vbase.err"; then
  pass "verify-staged --base refuses an index equal to the base tree (empty commit) although HEAD differs"
else
  fail "verify-staged --base empty (plain rc=${va_plain}, base rc=${va_base})"
fi
va_empty="$(git -C "$va" hash-object -t tree /dev/null)"
run_in_repo "$va" bash "$vs" --base "$va_empty" >/dev/null 2>&1 && va_e=0 || va_e=$?
run_in_repo "$va" bash "$vs" --base 0123456789abcdef0123456789abcdef01234567 >/dev/null 2>&1 && va_bad=0 || va_bad=$?
run_in_repo "$va" bash "$vs" --base >/dev/null 2>&1 && va_none=0 || va_none=$?
if [[ "$va_e" -eq 0 && "$va_bad" -ne 0 && "$va_none" -ne 0 ]]; then
  pass "verify-staged --base: empty tree accepted; unknown object and missing value refused"
else
  fail "verify-staged --base arguments (empty=${va_e}, unknown=${va_bad}, missing=${va_none})"
fi

# Markdown gate fixtures: a recording linter stub (argv in $MDREC, NUL separated; every file
# argument must exist) and a git shim that logs the object ids handed to "git cat-file blob".
mdbin="$wp2/mdbin"; mkdir -p "$mdbin"
cat >"$mdbin/markdownlint-cli2" <<'STUB'
#!/usr/bin/env bash
for f in "$@"; do
  plain="${f//\\/}" # the real linter unescapes glob backslashes
  [[ -f "$plain" ]] || { echo "stub-lint: $f is not a file here" >&2; exit 2; }
  printf '%s\0' "$f" >>"$MDREC"
done
echo "Linting: ${MDCOUNT:-$#} file(s)"
exit 0
STUB
chmod 0755 "$mdbin/markdownlint-cli2"
# Print the number of NUL-separated records in a file (0 when it does not exist).
nul_count() { if [[ -f "$1" ]]; then tr -cd '\0' <"$1" | wc -c | tr -d ' '; else echo 0; fi; }
# Run the Markdown gate in DIR with the recording stub: md_gate DIR [ENV=VAL ...]; sets md_rc.
md_gate() {
  local dir="$1"
  shift
  rm -f "$dir.rec"
  md_rc=0
  run_in_repo "$dir" env PATH="$mdbin:$PATH" MDREC="$dir.rec" "$@" bash "$SCRIPT_DIR/check_markdown_lint.sh" >"$dir.out" 2>"$dir.err" || md_rc=$?
}

# (ag) A root-level file, a leading-dash directory and a parent directory name ending in a
# newline are all linted: each is handed to the linter (recorded), and at least one file counts.
mg="$wp2/md-paths"; make_fixture "$mg"
nl_dir=$'nl\n'
mkdir -p "$mg/-drafts" "$mg/$nl_dir"
printf '# r\n' >"$mg/root.md"; printf '# d\n' >"$mg/-drafts/n.md"; printf '# n\n' >"$mg/${nl_dir}/x.md"
git -C "$mg" add -- root.md -drafts/n.md "${nl_dir}/x.md"
md_gate "$mg"
expected_rec="$wp2/md-paths.expected"
printf '%s\0' 'root.md' './-drafts/n.md' "${nl_dir}/x.md" >"$expected_rec"
if [[ "$md_rc" -eq 0 && "$(nul_count "$mg.rec")" -eq 3 ]] \
  && [[ "$(sort -z "$mg.rec" | tr '\0' '|')" == "$(sort -z "$expected_rec" | tr '\0' '|')" ]]; then
  pass "root file, leading-dash directory and newline-ending parent directory are all linted (3 files)"
else
  fail "markdown paths (rc=${md_rc}, linted=$(nul_count "$mg.rec")): $(tr '\n' ' ' <"$mg.err" | cut -c1-300)"
fi

# (ah) Glob metacharacters in a staged path are escaped so the path is matched literally.
mh="$wp2/md-glob"; make_fixture "$mh"
printf '# g\n' >"$mh/a[1].md"; git -C "$mh" add -- 'a[1].md'
md_gate "$mh"
if [[ "$md_rc" -eq 0 && "$(nul_count "$mh.rec")" -eq 1 && "$(tr '\0' '|' <"$mh.rec")" == 'a\[1\].md|' ]]; then
  pass "glob characters in a staged path are escaped (matched literally)"
else
  fail "markdown glob escaping (rc=${md_rc}, rec=$(tr '\0' '|' <"$mh.rec" 2>/dev/null))"
fi

# (ai) The raw diff uses full object ids: with core.abbrev=4 every blob id given to cat-file is
# a full-length id.
mi="$wp2/md-abbrev"; make_fixture "$mi"
git -C "$mi" config core.abbrev 4
printf '# a\n' >"$mi/a.md"; printf '# b\n' >"$mi/b.md"; git -C "$mi" add a.md b.md
mkdir -p "$wp2/idshim"
printf '#!/bin/bash\nif [ "$1" = cat-file ] && [ "$2" = blob ]; then echo "${#3}" >> "$GITIDS"; fi\nexec "%s" "$@"\n' "$(command -v git)" >"$wp2/idshim/git"
chmod 0755 "$wp2/idshim/git"
rm -f "$wp2/ids.log"
md_gate "$mi" PATH="$wp2/idshim:$mdbin:$PATH" GITIDS="$wp2/ids.log"
full_len="$(git -C "$mi" rev-parse HEAD | tr -d '\n' | wc -c | tr -d ' ')"
if [[ "$md_rc" -eq 0 && "$(sort -u "$wp2/ids.log" | tr '\n' ' ')" == "${full_len} " && "$(nul_count "$mi.rec")" -eq 2 ]]; then
  pass "raw diff ids are full length (core.abbrev=4): every blob lookup uses a ${full_len}-character id"
else
  fail "markdown full ids (rc=${md_rc}, id lengths=$(sort -u "$wp2/ids.log" 2>/dev/null | tr '\n' ' '))"
fi

# (aj) A truncated NUL stream from git diff (metadata with no path) fails the gate.
mj="$wp2/md-trunc"; make_fixture "$mj"
printf '# t\n' >"$mj/t.md"; git -C "$mj" add t.md
mkdir -p "$wp2/truncshim"
printf '#!/bin/bash\nfor a in "$@"; do if [ "$a" = diff ]; then printf ":100644 100644 %%s %%s M\\0" 1111111111111111111111111111111111111111 2222222222222222222222222222222222222222; exit 0; fi; done\nexec "%s" "$@"\n' "$(command -v git)" >"$wp2/truncshim/git"
chmod 0755 "$wp2/truncshim/git"
md_gate "$mj" PATH="$wp2/truncshim:$mdbin:$PATH"
if [[ "$md_rc" -ne 0 ]] && grep -q 'malformed' "$mj.err" && [[ "$(nul_count "$mj.rec")" -eq 0 ]]; then
  pass "a truncated NUL diff stream fails the gate instead of linting zero files"
else
  fail "truncated NUL stream (rc=${md_rc}): $(tr '\n' ' ' <"$mj.err" | cut -c1-200)"
fi

# (ak) Linting fewer files than were staged is not a pass: the linter's own count is checked.
mk2="$wp2/md-count"; make_fixture "$mk2"
printf '# c\n' >"$mk2/c.md"; git -C "$mk2" add c.md
md_gate "$mk2" MDCOUNT=0
md_zero_rc="$md_rc"; cp "$mk2.err" "$mk2.zero.err"
md_gate "$mk2" MDCOUNT=1
md_one_rc="$md_rc"
if [[ "$md_zero_rc" -ne 0 && "$md_one_rc" -eq 0 ]] && grep -q 'linted 0 of 1' "$mk2.zero.err"; then
  pass "a linter that reports linting zero of the staged files fails the gate; the full count passes"
else
  fail "markdown count check (zero rc=${md_zero_rc}, full rc=${md_one_rc})"
fi

# Concurrency and ref-state cases run in their own file; a failing child counts as a failure here.
conc_rc_all=0
"$BASH" "$SCRIPT_DIR/commit_clean_concurrency_test.sh" || conc_rc_all=$?
if [[ "$conc_rc_all" -ne 0 ]]; then
  fail "commit_clean_concurrency_test.sh failed (exit ${conc_rc_all})"
fi

lib_finish commit_clean_test
