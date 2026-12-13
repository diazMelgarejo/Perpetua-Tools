#!/usr/bin/env bash
# Commit-mode cases for commit-clean (adversarial review, WP3b): --amend, first commit, merge in
# progress, --dry-run, linked worktrees, branch names, signals, alternate indexes, paths with
# spaces, stdout cleanliness and SHA-256 repositories. Run it directly or through
# commit_clean_test.sh. Shared helpers live in commit_clean_test_lib.sh.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=commit_clean_test_lib.sh
source "$SCRIPT_DIR/commit_clean_test_lib.sh"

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
install_identity_exempt_list "$i_dir"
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
run_in_repo "$k_dir" bash "$cc" --dry-run -m "dry msg" >"$w3b/k.out" 2>"$w3b/k.err" && k_rc=0 || k_rc=$?
k_out="$(cat "$w3b/k.out")"
if [[ "$k_rc" -eq 0 ]] && out_is "$w3b/k.out" "dry msg" && [[ "$(git -C "$k_dir" rev-parse HEAD)" == "$k_before" \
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
# Record that this stub really sent the signal, before it does (the record is evidence of reach).
printf 'sent %s\n' $sig >"\$(dirname "\$0")/../../signal-sent.log"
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
  # The helper must die of the signal itself: Bash reports that as 128 + the signal number.
  n_expected_rc=$((128 + $(kill -l "$sig")))
  if [[ "$n_rc" -eq "$n_expected_rc" && "$(cat "$n_dir/signal-sent.log" 2>/dev/null)" == "sent $sig" && -z "$n_out" && "$(git -C "$n_dir" rev-parse HEAD)" == "$n_tip" \
    && "$(index_sig "$n_dir")" == "$n_sig" && -z "$(leftover_private "$n_dir")" ]]; then
    pass "SIG${sig} mid-gate: no leftover private index, real index and branch untouched"
  else
    fail "SIG${sig} mid-gate (rc=${n_rc}, expected ${n_expected_rc}, leftover=[$(leftover_private "$n_dir")], out=[${n_out}])"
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
  install_identity_exempt_list "$s_dir"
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


lib_finish commit_clean_modes_test
