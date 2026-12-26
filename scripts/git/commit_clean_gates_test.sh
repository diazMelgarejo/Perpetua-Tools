#!/usr/bin/env bash
# Gate and Markdown integration cases for commit-clean: the audit range, the private-literal gate,
# the Bash 3.2 gate, the episodic base fallback, gate enumeration and ordering, verify-staged
# --base and the Markdown gate. Run it directly or through commit_clean_test.sh. Shared helpers
# live in commit_clean_test_lib.sh.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=commit_clean_test_lib.sh
source "$SCRIPT_DIR/commit_clean_test_lib.sh"

# Exercise the same nonempty Cline-authored range as the paired PT repository. Every fixture lives
# under $tmp so the library's EXIT trap removes it even when a setup step fails. The approved
# owner identity is read from the (scan-exempt) identity policy, never repeated in this file.
policy_field() { python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["human_identities"][0][sys.argv[2]])' "$SCRIPT_DIR/identity-policy.json" "$1"; }
owner_name="$(policy_field name)"
owner_email="$(policy_field email)"
cline_tmp="$tmp/cline"
mkdir -p "$cline_tmp"
git -C "$cline_tmp" init -q
git -C "$cline_tmp" config user.name "$owner_name"
git -C "$cline_tmp" config user.email "$owner_email"
mkdir -p "$cline_tmp/scripts/git"
for helper in commit-clean.sh verify-staged-for-commit.sh banned_attribution_lib.sh private_literal_gate.py check_commit_message.sh audit_engine.py identity-policy.json; do
  install -m 0755 "$SCRIPT_DIR/$helper" "$cline_tmp/scripts/git/$helper"
done
install_identity_exempt_list "$cline_tmp"
printf 'base\n' >"$cline_tmp/base.txt"
git -C "$cline_tmp" add base.txt scripts/review/identity_exempt_paths.txt
git -C "$cline_tmp" commit -q -m "init"
printf 'cline\n' >"$cline_tmp/cline.txt"
git -C "$cline_tmp" add cline.txt
GIT_AUTHOR_NAME="cline-session-20260907" GIT_AUTHOR_EMAIL="agent@oramasys.local" \
  GIT_COMMITTER_NAME="$owner_name" GIT_COMMITTER_EMAIL="$owner_email" \
  git -C "$cline_tmp" commit -q -m "feat: cline session contribution"
if python3 "$SCRIPT_DIR/audit_engine.py" audit --repo "$cline_tmp" --range HEAD~1..HEAD >/dev/null 2>&1; then
  pass "audit_relaxed accepts valid Cline-authored commit in range"
else
  fail "audit_relaxed must accept valid Cline-authored commit"
fi

# Private-literal gate: decisive acceptance test (fake values only, required mode).
gate_tmp="$tmp/gate"
gate_registry="$tmp/gate-registry"
mkdir -p "$gate_tmp"
printf 'forbidden_attribution=zzmachinestem\nverboten_word=zzsample\n' >"$gate_registry"
git -C "$gate_tmp" init -q
git -C "$gate_tmp" config user.name "Test User"
git -C "$gate_tmp" config user.email "codex@openai.com"
mkdir -p "$gate_tmp/scripts/git"
for helper in commit-clean.sh verify-staged-for-commit.sh banned_attribution_lib.sh private_literal_gate.py; do
  install -m 0755 "$SCRIPT_DIR/$helper" "$gate_tmp/scripts/git/$helper"
done
install_identity_exempt_list "$gate_tmp"
printf 'base\n' >"$gate_tmp/README.md"
git -C "$gate_tmp" add README.md scripts/review/identity_exempt_paths.txt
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

# Owner-identity keys must run through commit-clean (same as pre-commit via run_gates.sh).
id_tmp="$tmp/idgate"
id_registry="$tmp/idgate-registry"
mkdir -p "$id_tmp/scripts/git" "$id_tmp/scripts/review"
printf 'forbidden_attribution=zzmachinestem\nverboten_word=zzsample\nowner_gmail=zzownerstem@example.com\n' >"$id_registry"
install_identity_exempt_list "$id_tmp"
git -C "$id_tmp" init -q
git -C "$id_tmp" config user.name "Test User"
git -C "$id_tmp" config user.email "codex@openai.com"
for helper in commit-clean.sh verify-staged-for-commit.sh banned_attribution_lib.sh private_literal_gate.py; do
  install -m 0755 "$SCRIPT_DIR/$helper" "$id_tmp/scripts/git/$helper"
done
printf 'base\n' >"$id_tmp/README.md"
git -C "$id_tmp" add README.md scripts/review/identity_exempt_paths.txt
git -C "$id_tmp" commit -q -m "init"
id_tip="$(git -C "$id_tmp" rev-parse HEAD)"
printf 'reach zzownerstem@example.com here\n' >"$id_tmp/leak.md"
git -C "$id_tmp" add leak.md
printf 'clean worktree only\n' >"$id_tmp/leak.md"
id_out="$(run_in_repo "$id_tmp" env OPENCLAW_PRIVATE_LITERALS_REQUIRED=1 OPENCLAW_VERBOTEN_LITERALS="$id_registry" \
  bash "$SCRIPT_DIR/commit-clean.sh" -m "must refuse owner gmail" 2>&1)" && id_rc=0 || id_rc=$?
if [[ "$id_rc" -eq 0 ]]; then
  fail "commit-clean must refuse a staged owner_gmail literal (identity-exempt-list parity with pre-commit)"
elif [[ "$(git -C "$id_tmp" rev-parse HEAD)" != "$id_tip" ]]; then
  fail "branch tip must be unchanged after owner-identity refusal"
elif [[ "$id_out" != *"leak.md:1"* ]]; then
  fail "owner-identity refusal must name leak.md:1"
else
  pass "commit-clean refuses staged owner_gmail with identity-exempt-list (pre-commit parity)"
fi

# An untracked worktree list must never exempt a staged leak when the index has no list.
git -C "$id_tmp" rm -q --cached scripts/review/identity_exempt_paths.txt
printf 'leak.md\n' >"$id_tmp/scripts/review/identity_exempt_paths.txt"
id_out="$(run_in_repo "$id_tmp" env OPENCLAW_PRIVATE_LITERALS_REQUIRED=1 OPENCLAW_VERBOTEN_LITERALS="$id_registry" \
  bash "$SCRIPT_DIR/commit-clean.sh" -m "must refuse untracked exemption" 2>&1)" && id_rc=0 || id_rc=$?
if [[ "$id_rc" -ne 0 && "$id_out" == *"leak.md:1"* && "$(git -C "$id_tmp" rev-parse HEAD)" == "$id_tip" ]]; then
  pass "missing staged exemption list scans identity despite worktree exemptions"
else
  fail "missing staged exemption list must not trust worktree exemptions"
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
b32_tmp="$tmp/b32"
mkdir -p "$b32_tmp"
git -C "$b32_tmp" init -q
git -C "$b32_tmp" config user.name "Test User"
git -C "$b32_tmp" config user.email "codex@openai.com"
mkdir -p "$b32_tmp/scripts/git"
for helper in commit-clean.sh verify-staged-for-commit.sh banned_attribution_lib.sh private_literal_gate.py check_bash32_compat.py; do
  install -m 0755 "$SCRIPT_DIR/$helper" "$b32_tmp/scripts/git/$helper"
done
install_identity_exempt_list "$b32_tmp"
printf 'base\n' >"$b32_tmp/README.md"
git -C "$b32_tmp" add README.md scripts/review/identity_exempt_paths.txt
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

# A clean staged change commits normally (orama path: no run_gates.sh).
gate_sha="$(run_in_repo "$gate_tmp" env OPENCLAW_PRIVATE_LITERALS_REQUIRED=1 OPENCLAW_VERBOTEN_LITERALS="$gate_registry" \
  bash "$SCRIPT_DIR/commit-clean.sh" -m "clean staged change" 2>/dev/null)" || gate_sha=""
if [[ -n "$gate_sha" && "$(git -C "$gate_tmp" rev-parse HEAD)" == "$gate_sha" ]]; then
  pass "clean staged change commits with the gate required"
else
  fail "clean staged change must commit when the registry is configured"
fi

# PT-style block (stub scripts/hooks/run_gates.sh) with no origin/main: commit-clean must
# fall back to HEAD with a stderr warning and pass --base <HEAD sha> to the episodic gate.
base_tmp="$tmp/base"
mkdir -p "$base_tmp"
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
install_identity_exempt_list "$base_tmp"
printf 'base\n' >"$base_tmp/README.md"
git -C "$base_tmp" add README.md scripts/review/identity_exempt_paths.txt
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

# No HEAD at all (no commits yet): only the episodic gate is skipped, with a warning.
nohead_tmp="$tmp/nohead"
mkdir -p "$nohead_tmp"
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
install_identity_exempt_list "$nohead_tmp"
printf 'first\n' >"$nohead_tmp/first.md"
git -C "$nohead_tmp" add first.md scripts/review/identity_exempt_paths.txt
nohead_err="$nohead_tmp/stderr.log"
if run_in_repo "$nohead_tmp" bash "$SCRIPT_DIR/commit-clean.sh" -m "root commit" >/dev/null 2>"$nohead_err"; then
  pass "commit-clean proceeds with no HEAD"
else
  fail "commit-clean must proceed with no HEAD"
fi
# The gate log must be exactly the three non-episodic gates, once each and in dispatch order (this
# fixture has no LAN topology script); a missing log fails the comparison.
{
  printf 'repo-hygiene %s\n' "$(git -C "$nohead_tmp" rev-parse --show-toplevel)"
  printf '%s\n' memory-records script-mode
} >"$nohead_tmp/gate-args.expected"
if grep -q 'skipping episodic append-only gate' "$nohead_err" && cmp -s "$nohead_tmp/gate-args.log" "$nohead_tmp/gate-args.expected"; then
  pass "no-HEAD case warns and skips only the episodic gate (log is exactly repo-hygiene, memory-records, script-mode)"
else
  fail "no-HEAD case must warn and run exactly the three non-episodic gates (log: $(tr '\n' '|' <"$nohead_tmp/gate-args.log" 2>/dev/null))"
fi


# --- Round-3 cases: gate enumeration, ordering and the Bash 3.2 gate base ------------------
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
if on_windows; then
  skip "markdown gate with a failing git ls-files: Python on Windows starts git.exe, never this script"
elif [[ "$mk_rc" -ne 0 ]] && grep -q 'could not list' "$cr/mk2.err"; then
  pass "markdown gate fails when git ls-files cannot list the configs"
else
  fail "markdown gate with a failing git ls-files (rc=${mk_rc}): $(tr '\n' ' ' <"$cr/mk2.err" | cut -c1-200)"
fi


# (ad) The verify step and private-literal gate both read the frozen snapshot. Even when
# the PT dispatcher is installed, the private-literal gate must run exactly once.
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
python_bin="$(command -v python3)"
mkdir -p "$cr/pythonshim"
cat >"$cr/pythonshim/python3" <<'STUB'
#!/usr/bin/env bash
case "$1" in */private_literal_gate.py) printf '%s\n' "${GIT_INDEX_FILE:-unset}" >> "$SCAN_LOG" ;; esac
exec "$REAL_PYTHON" "$@"
STUB
chmod 0755 "$cr/pythonshim/python3"
run_in_repo "$ce" env PATH="$cr/pythonshim:$PATH" SCAN_LOG="$ce/scan.log" REAL_PYTHON="$python_bin" bash "$cc" -m "gate order" >/dev/null 2>"$cr/order.err" && ce_rc=0 || ce_rc=$?
if [[ "$ce_rc" -eq 0 && "$(cat "$ce/verify-index.txt")" == */commit-clean.*/index ]]; then
  pass "verify-staged-for-commit runs against the private index of the frozen snapshot"
else
  fail "verify-staged must see the private index (rc=${ce_rc}, GIT_INDEX_FILE=$(cat "$ce/verify-index.txt" 2>/dev/null))"
fi
if [[ "$(wc -l < "$ce/scan.log")" -eq 1 ]] && grep -q '/commit-clean\..*/index$' "$ce/scan.log" && ! grep -qx 'private-literal' "$ce/gates.log"; then
  pass "private-literal scans the frozen index exactly once with the PT dispatcher"
else
  fail "private-literal must scan the frozen index once, with no duplicate dispatch"
fi
# PT's dispatcher requires the exemption list in the indexed snapshot. A missing
# policy must still refuse even when the registry is available and contains no hit.
git -C "$ce" rm -q --cached scripts/review/identity_exempt_paths.txt
ce_tip="$(git -C "$ce" rev-parse HEAD)"
ce_rc=0
run_in_repo "$ce" env OPENCLAW_PRIVATE_LITERALS_REQUIRED=1 OPENCLAW_VERBOTEN_LITERALS="$id_registry" bash "$cc" -m "missing indexed policy" >/dev/null 2>"$cr/missing-policy.err" || ce_rc=$?
if [[ "$ce_rc" -ne 0 && "$(git -C "$ce" rev-parse HEAD)" == "$ce_tip" ]] && grep -q 'not found in the index' "$cr/missing-policy.err"; then
  pass "PT path refuses a missing indexed exemption policy without publishing"
else
  fail "PT path must reject a missing indexed exemption policy (rc=${ce_rc})"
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
install_identity_exempt_list "$cg"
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

# Markdown gate fixtures: the shared contract stub (install_md_lint_stub) with its observation
# knobs: CC_LINT_ARGS (the gate's globs, NUL separated) and CC_LINT_SEEN (the snapshot-relative
# files it processed), plus a git shim that logs the object ids handed to "git cat-file blob".
mdbin="$wp2/mdbin"
install_md_lint_stub "$mdbin"
# Print the number of NUL-separated records in a file (0 when it does not exist).
nul_count() { if [[ -f "$1" ]]; then tr -cd '\0' <"$1" | wc -c | tr -d ' '; else echo 0; fi; }
# Run the Markdown gate in DIR with the stub: md_gate DIR [ENV=VAL ...]; sets md_rc. The globs the
# gate passed land in DIR.args, the files processed in DIR.seen (both removed first).
md_gate() {
  local dir="$1"
  shift
  rm -f "$dir.args" "$dir.seen"
  md_rc=0
  run_in_repo "$dir" env PATH="$mdbin:$PATH" CC_LINT_ARGS="$dir.args" CC_LINT_SEEN="$dir.seen" "$@" bash "$SCRIPT_DIR/check_markdown_lint.sh" >"$dir.out" 2>"$dir.err" || md_rc=$?
}

# (ag) A root-level file, a leading-dash directory and a parent directory name ending in a
# newline are all linted: the linter's walker processes the first two, the newline name (which the
# walker cannot see) reaches it as an escaped static glob; every staged file is processed.
mg="$wp2/md-paths"; make_fixture "$mg"
mkdir -p "$mg/-drafts"
printf '# r\n' >"$mg/root.md"; printf '# d\n' >"$mg/-drafts/n.md"
mg_paths=(root.md -drafts/n.md) mg_globs=('**/*.md')
if on_windows; then
  skip "newline-ending parent directory: Windows cannot create it; the other two names are still checked"
else
  nl_dir=$'nl\n'
  mkdir -p "$mg/$nl_dir"; printf '# n\n' >"$mg/${nl_dir}/x.md"
  mg_paths+=("${nl_dir}/x.md"); mg_globs+=("${nl_dir}/x.md")
fi
git -C "$mg" add -- "${mg_paths[@]}"
md_gate "$mg"
expected_rec="$wp2/md-paths.expected"
printf '%s\0' "${mg_paths[@]}" >"$expected_rec"
expected_args="$wp2/md-paths.args.expected"
printf '%s\0' "${mg_globs[@]}" >"$expected_args"
if [[ "$md_rc" -eq 0 && "$(nul_count "$mg.seen")" -eq "${#mg_paths[@]}" ]] \
  && same_nul_records "$mg.seen" "$expected_rec" && cmp -s "$mg.args" "$expected_args"; then
  pass "root file, leading-dash directory and newline-ending parent directory are all linted (${#mg_paths[@]} files)"
else
  fail "markdown paths (rc=${md_rc}, linted=$(nul_count "$mg.seen")): $(tr '\n' ' ' <"$mg.err" | cut -c1-300)"
fi

# (ah) Glob metacharacters in a staged path never reach a glob engine: a plain name such as a[1].md
# or {a,b}.md is found by the linter's own enumeration (no argument but '**/*.md'), and a name that
# also needs the static route (newline + metacharacters) is handed escaped, so it is matched literally.
mh="$wp2/md-glob"; make_fixture "$mh"
printf '# g\n' >"$mh/a[1].md"; printf '# b\n' >"$mh/{a,b}.md"
mh_paths=('a[1].md' '{a,b}.md') mh_globs=('**/*.md')
if on_windows; then
  skip "newline name with glob characters: Windows cannot create it; the other two names are still checked"
else
  gnl=$'g*\n[1].md'
  printf '# n\n' >"$mh/$gnl"
  mh_paths+=("$gnl"); mh_globs+=('g\*'$'\n''\[1\].md')
fi
git -C "$mh" add -- "${mh_paths[@]}"
md_gate "$mh"
printf '%s\0' "${mh_paths[@]}" >"$wp2/md-glob.expected"
printf '%s\0' "${mh_globs[@]}" >"$wp2/md-glob.args.expected"
if [[ "$md_rc" -eq 0 && "$(nul_count "$mh.seen")" -eq "${#mh_paths[@]}" ]] && same_nul_records "$mh.seen" "$wp2/md-glob.expected" \
  && cmp -s "$mh.args" "$wp2/md-glob.args.expected"; then
  pass "glob characters in staged paths are enumerated, not globbed (static globs only for newline names, escaped)"
else
  fail "markdown glob handling (rc=${md_rc}, seen=$(tr '\0' '|' <"$mh.seen" 2>/dev/null), args=$(tr '\0' '|' <"$mh.args" 2>/dev/null))"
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
if [[ "$md_rc" -eq 0 && "$(sort -u "$wp2/ids.log" | tr '\n' ' ')" == "${full_len} " && "$(nul_count "$mi.seen")" -eq 2 ]]; then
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
if [[ "$md_rc" -ne 0 ]] && grep -q 'malformed' "$mj.err" && [[ "$(nul_count "$mj.seen")" -eq 0 ]]; then
  pass "a truncated NUL diff stream fails the gate instead of linting zero files"
else
  fail "truncated NUL stream (rc=${md_rc}): $(tr '\n' ' ' <"$mj.err" | cut -c1-200)"
fi

# (ak) The linter's own count line is checked and fails closed: a count below what was processed,
# and a missing, malformed or repeated count line, are refusals; the honest count passes.
mk2="$wp2/md-count"; make_fixture "$mk2"
printf '# c\n' >"$mk2/c.md"; git -C "$mk2" add c.md
md_gate "$mk2" CC_LINT_COUNT=0
md_zero_rc="$md_rc"; cp "$mk2.err" "$mk2.zero.err"
md_gate "$mk2" CC_LINT_MODE=lie-missing
md_miss_rc="$md_rc"; cp "$mk2.err" "$mk2.miss.err"
md_gate "$mk2" CC_LINT_MODE=lie-malformed
md_mal_rc="$md_rc"; cp "$mk2.err" "$mk2.mal.err"
md_gate "$mk2" CC_LINT_MODE=lie-dup
md_dup_rc="$md_rc"; cp "$mk2.err" "$mk2.dup.err"
md_gate "$mk2"
md_one_rc="$md_rc"
if [[ "$md_zero_rc" -ne 0 && "$md_miss_rc" -ne 0 && "$md_mal_rc" -ne 0 && "$md_dup_rc" -ne 0 && "$md_one_rc" -eq 0 ]] \
  && grep -q 'count 0 is inconsistent with 1 processed of 1' "$mk2.zero.err" \
  && grep -q 'count line is missing' "$mk2.miss.err" && grep -q 'count line is malformed' "$mk2.mal.err" \
  && grep -q 'count line is repeated' "$mk2.dup.err"; then
  pass "a linter whose count is wrong, missing, malformed or repeated fails the gate; the honest count passes"
else
  fail "markdown count check (zero=${md_zero_rc}, missing=${md_miss_rc}, malformed=${md_mal_rc}, dup=${md_dup_rc}, full=${md_one_rc})"
fi

lib_finish commit_clean_gates_test
