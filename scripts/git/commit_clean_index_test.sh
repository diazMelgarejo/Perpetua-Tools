#!/usr/bin/env bash
# Index-snapshot, dry-run-contract, explicit-base and merge-cleanup cases for commit-clean
# (round 5, stream D1). Runs standalone (bash scripts/git/commit_clean_index_test.sh); the
# integrator wires it into commit_clean_test.sh. Each case is a function run in its own subshell
# (run_case). Shared helpers come from commit_clean_test_lib.sh, which is only sourced here.
#
# The invariant under test: a refused commit leaves the caller's index byte-identical (no
# cache-tree rewrite, no file created) and every ref unchanged, whatever index the caller selects.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=commit_clean_test_lib.sh
source "$SCRIPT_DIR/commit_clean_test_lib.sh"

# --- helpers ----------------------------------------------------------------------------------
# Raw content hash of a file ("absent" when missing): never refreshes or rewrites anything.
fsha() {
  if [[ -f "$1" ]]; then shasum <"$1" | cut -d' ' -f1; elif [[ -e "$1" ]]; then echo nonfile; else echo absent; fi
}
# All refs plus what HEAD points at, for one worktree.
refs_sig() {
  git -C "$1" for-each-ref --format='%(refname) %(objectname)'
  git -C "$1" symbolic-ref -q HEAD || echo detached
  git -C "$1" rev-parse -q --verify 'HEAD^{commit}' || echo unborn
}
# Record the caller's state before a run: snap_state DIR INDEX_FILE.
snap_state() { s_idx="$(fsha "$2")"; s_refs="$(refs_sig "$1")"; }
# Succeed when the index file and every ref are exactly as snap_state recorded them.
state_same() { [[ "$(fsha "$2")" == "$s_idx" && "$(refs_sig "$1")" == "$s_refs" ]]; }
cc_env=()
# Run commit-clean in WORKDIR (extra env in the array cc_env): status in cc_rc, output in LOG.out/.err.
cc_at() {
  local wd="$1" log="$2"
  shift 2
  cc_rc=0
  run_in_repo "$wd" env ${cc_env[@]+"${cc_env[@]}"} bash "$cc" "$@" >"$log.out" 2>"$log.err" || cc_rc=$?
}
# A clean refusal: status 1, empty stdout, no private directory left, caller state untouched,
# and stderr matching PATTERN: refused DIR INDEX LOG PATTERN.
refused() {
  [[ "$cc_rc" -eq 1 && ! -s "$3.out" && -z "$(leftover_private "$1")" ]] \
    && state_same "$1" "$2" && grep -q -- "$4" "$3.err"
}
# Stage a change to FILE, then stage the original content back: no delta against HEAD remains
# but the index cache-tree is invalid (the scenario a write-tree on the caller's index rewrites).
roundtrip() {
  printf 'changed\n' >"$1/$2"
  git -C "$1" add "$2"
  git -C "$1" show "HEAD:$2" >"$1/$2"
  git -C "$1" add "$2"
}
# Install the helper scripts into a linked worktree or bare directory.
install_helpers() {
  local d="$1" h
  mkdir -p "$d/scripts/git"
  for h in commit-clean.sh verify-staged-for-commit.sh banned_attribution_lib.sh private_literal_gate.py check_markdown_lint.sh \
    markdown_lint_snapshot.py markdown_lint_config.py; do
    install -m 0755 "$SCRIPT_DIR/$h" "$d/scripts/git/$h"
  done
}
# --- finding 1: the caller's index is never rewritten before a refusal --------------------------
# Contract: staging a change and then staging the original back leaves nothing to commit; the run is refused with the caller index and every ref byte-identical.
case_a_stage_then_restore() {
a="$cr/a"; make_fixture "$a"
roundtrip "$a" README.md
snap_state "$a" "$a/.git/index"
cc_at "$a" "$a.l" -m "no delta"
if refused "$a" "$a/.git/index" "$a.l" 'nothing staged'; then
  pass "stage then restage the original: refused, caller's index byte-identical, refs unchanged"
else
  fail "stage-then-restore (rc=${cc_rc}): $(tr '\n' ' ' <"$a.l.err" | cut -c1-300)"
fi
}
run_case a_stage_then_restore case_a_stage_then_restore

# Contract: run from a subdirectory, a no-delta run is refused without touching the index, and a real staged path is committed with its full path.
case_b_subdirectory() {
b="$cr/b"; make_fixture "$b"; mkdir -p "$b/sub/deep"
roundtrip "$b" README.md
snap_state "$b" "$b/.git/index"
cc_at "$b/sub/deep" "$b.l" -m "from a subdirectory"
if refused "$b" "$b/.git/index" "$b.l" 'nothing staged'; then
  pass "refusal from a subdirectory leaves the caller's index byte-identical"
else
  fail "subdirectory refusal (rc=${cc_rc}): $(tr '\n' ' ' <"$b.l.err" | cut -c1-300)"
fi
printf 'staged\n' >"$b/sub/s.txt"; git -C "$b" add sub/s.txt
cc_at "$b/sub/deep" "$b.m" -m "subdirectory commit"
if [[ "$cc_rc" -eq 0 ]] && [[ "$(git -C "$b" show HEAD:sub/s.txt)" == "staged" ]] \
  && out_is "$b.m.out" "$(git -C "$b" rev-parse HEAD)"; then
  pass "commit from a subdirectory records the staged path"
else
  fail "subdirectory commit (rc=${cc_rc}): $(tr '\n' ' ' <"$b.m.err" | cut -c1-300)"
fi
}
run_case b_subdirectory case_b_subdirectory

# Contract: the commit records the staged bytes (never the worktree bytes), and a dirty worktree with nothing staged is refused.
case_c_staged_differs_from_worktree() {
c="$cr/c"; make_fixture "$c"
printf 'staged bytes\n' >"$c/README.md"; git -C "$c" add README.md
printf 'worktree bytes\n' >"$c/README.md"
cc_at "$c" "$c.ok" -m "staged wins"
if [[ "$cc_rc" -eq 0 ]] && [[ "$(git -C "$c" show HEAD:README.md)" == "staged bytes" ]] \
  && [[ "$(cat "$c/README.md")" == "worktree bytes" ]]; then
  pass "different staged and working bytes: the commit records the staged bytes, worktree kept"
else
  fail "staged vs worktree (rc=${cc_rc}): $(tr '\n' ' ' <"$c.ok.err" | cut -c1-300)"
fi
c2="$cr/c2"; make_fixture "$c2"
roundtrip "$c2" README.md
printf 'dirty worktree\n' >"$c2/README.md"
snap_state "$c2" "$c2/.git/index"
cc_at "$c2" "$c2.l" -m "no staged delta"
if refused "$c2" "$c2/.git/index" "$c2.l" 'nothing staged'; then
  pass "no staged delta with a dirty worktree: refused, index and refs untouched"
else
  fail "dirty worktree refusal (rc=${cc_rc}): $(tr '\n' ' ' <"$c2.l.err" | cut -c1-300)"
fi
}
run_case c_staged_differs_from_worktree case_c_staged_differs_from_worktree

# Contract: a split index (shared index file) is read whole; a no-delta run is refused untouched and a staged change commits the full tree.
case_d_split_index() {
d="$cr/d"; make_fixture "$d"
printf 'x\n' >"$d/x.txt"; git -C "$d" add x.txt; git -C "$d" commit -q -m x
git -C "$d" update-index --split-index
roundtrip "$d" x.txt
if ! ls "$d"/.git/sharedindex.* >/dev/null 2>&1; then
  fail "split-index fixture did not create a shared index"
fi
snap_state "$d" "$d/.git/index"
cc_at "$d" "$d.l" -m "split index, no delta"
if refused "$d" "$d/.git/index" "$d.l" 'nothing staged'; then
  pass "split index: refused with the caller's index byte-identical"
else
  fail "split index refusal (rc=${cc_rc}): $(tr '\n' ' ' <"$d.l.err" | cut -c1-300)"
fi
printf 'split\n' >"$d/y.txt"; git -C "$d" add y.txt
cc_at "$d" "$d.m" -m "split index commit"
if [[ "$cc_rc" -eq 0 ]] && [[ "$(git -C "$d" show HEAD:y.txt)" == "split" ]] \
  && [[ "$(git -C "$d" show HEAD:x.txt)" == "x" ]]; then
  pass "split index: the commit records the whole staged tree"
else
  fail "split index commit (rc=${cc_rc}): $(tr '\n' ' ' <"$d.m.err" | cut -c1-300)"
fi
}
run_case d_split_index case_d_split_index

# Contract: in a linked worktree only that worktree's own index is read and kept; the main worktree's index never changes.
case_e_linked_worktree() {
e="$cr/e-main"; make_fixture "$e"; git -C "$e" branch -M main
ew="$cr/e-wt"
git -C "$e" worktree add -q -b ewbranch "$ew" main >/dev/null 2>&1
install_helpers "$ew"
ew_idx="$(git -C "$ew" rev-parse --path-format=absolute --git-path index)"
roundtrip "$ew" README.md
snap_state "$ew" "$ew_idx"; main_before="$(fsha "$e/.git/index")"
cc_at "$ew" "$ew.l" -m "linked, no delta"
if refused "$ew" "$ew_idx" "$ew.l" 'nothing staged' && [[ "$(fsha "$e/.git/index")" == "$main_before" ]] \
  && [[ "$ew_idx" != "$e/.git/index" ]]; then
  pass "linked worktree: that worktree's own index is untouched on refusal"
else
  fail "linked worktree refusal (rc=${cc_rc}): $(tr '\n' ' ' <"$ew.l.err" | cut -c1-300)"
fi
printf 'lw\n' >"$ew/lw.txt"; git -C "$ew" add lw.txt
cc_at "$ew" "$ew.m" -m "linked commit"
if [[ "$cc_rc" -eq 0 && "$(git -C "$ew" show ewbranch:lw.txt)" == "lw" ]]; then
  pass "linked worktree: commit uses that worktree's index"
else
  fail "linked worktree commit (rc=${cc_rc}): $(tr '\n' ' ' <"$ew.m.err" | cut -c1-300)"
fi
}
run_case e_linked_worktree case_e_linked_worktree

# Contract: the Markdown gate reads a linked worktree's own index, and never passes because the index is missing.
case_e2_linked_worktree_markdown() {
e2="$cr/main"; make_fixture "$e2"; git -C "$e2" branch -M main
e2w="$cr/wt"
git -C "$e2" worktree add -q -b e2branch "$e2w" main >/dev/null 2>&1
install_helpers "$e2w"
printf '# BADLINT\n' >"$e2w/bad.md"; git -C "$e2w" add bad.md
bad_rc=0
(cd "$e2w" && bash scripts/git/check_markdown_lint.sh) >"$cr/bad.out" 2>&1 || bad_rc=$?
if [[ "$bad_rc" -ne 0 ]] && grep -q 'bad.md has BADLINT' "$cr/bad.out"; then
  pass "linked worktree: the Markdown gate lints that worktree's staged file"
else
  fail "linked worktree Markdown gate (rc=${bad_rc}): $(tr '\n' ' ' <"$cr/bad.out" | cut -c1-300)"
fi
miss_rc=0
(cd "$e2w" && GIT_INDEX_FILE="$cr/no-such-index" bash scripts/git/check_markdown_lint.sh) >"$cr/miss.out" 2>&1 || miss_rc=$?
if [[ "$miss_rc" -ne 0 ]] && grep -q 'the index file is missing' "$cr/miss.out"; then
  pass "Markdown gate: a missing index is refused, not read as nothing to lint"
else
  fail "Markdown gate with a missing index (rc=${miss_rc}): $(tr '\n' ' ' <"$cr/miss.out" | cut -c1-300)"
fi
}
run_case e2_linked_worktree_markdown case_e2_linked_worktree_markdown

# Stage PATH TEXT pairs straight into the index of REPO: a worktree that ignores case cannot hold both spellings.
stage_blobs() {
  local repo="$1" blob
  shift
  while [[ "$#" -gt 0 ]]; do
    blob="$(printf '%s' "$2" | git -C "$repo" hash-object -w --stdin)" || return 1
    git -C "$repo" -c core.ignoreCase=false update-index --add --cacheinfo "100644,$blob,$1" || return 1
    shift 2
  done
}

# Contract: every staged path reaches the linter under its own name. Where the scratch volume treats two names as
# one file the gate refuses before the linter starts; where it keeps them apart the commit is linted as usual.
case_e3_names_the_volume_confuses() {
local name repo rc says ignores_case=0
: >"$cr/CaseProbe"
[[ ! -e "$cr/caseprobe" ]] || ignores_case=1
for name in config markdown folder alias shared directory; do
  repo="$cr/e3-$name"; make_fixture "$repo"
  says='under its own name'
  case "$name" in
    config) stage_blobs "$repo" x/a.md '# A' x/.markdownlint.json '{"extends":"./base.json"}' \
      x/base.json '{"extends":"./BASE.json"}' x/BASE.json '{}' ;;
    markdown) stage_blobs "$repo" x/a.md '# A' x/A.md '# B' ;;
    folder) stage_blobs "$repo" x/a.md '# A' X/b.md '# B' ;;
    alias) says='opens a staged file as'
      stage_blobs "$repo" x/a.md '# A' .markdownlint.json '{"extends":"./x/.MARKDOWNLINT.json"}' \
        x/.MARKDOWNLINT.json '{}' ;;
    shared) stage_blobs "$repo" x/a.md '# A' y/b.md '# B' x/.markdownlint.json '{"extends":"../base.json"}' \
      y/.markdownlint.json '{"extends":"../base.json"}' base.json '{}' ;; # one file, used twice: never a conflict
    directory) stage_blobs "$repo" x/a.md '# A' x/package.json/notes.md '# B' ;; # a folder is no configuration
  esac || { fail "$name: cannot stage the fixture"; continue; }
  rc=0
  (cd "$repo" && CC_LINT_ARGS="$repo.args" bash scripts/git/check_markdown_lint.sh) >"$repo.out" 2>&1 || rc=$?
  if [[ "$ignores_case" -eq 1 && "$name" != shared && "$name" != directory ]]; then
    [[ "$rc" -ne 0 && ! -e "$repo.args" ]] && grep -q "$says" "$repo.out"
  else
    [[ "$rc" -eq 0 && -e "$repo.args" ]]
  fi && pass "Markdown gate: $name names (volume ignores case: $ignores_case)" \
    || fail "Markdown gate: $name names (rc=${rc}): $(tr '\n' ' ' <"$repo.out" | cut -c1-300)"
done
# The same rule on every volume: a path that the snapshot holds under another spelling is refused.
mkdir -p "$cr/e3-snap/x" && : >"$cr/e3-snap/x/A.md"
rc=0
python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import markdown_lint_snapshot as m
assert m.require_own_names(sys.argv[2], ["x/A.md"]) == {"x/A.md"}
m.require_own_names(sys.argv[2], ["x/a.md"])' "$SCRIPT_DIR" "$cr/e3-snap" >"$cr/e3.out" 2>&1 || rc=$?
if [[ "$rc" -eq 1 ]] && grep -q "'x/a.md' under its own name" "$cr/e3.out"; then
  pass "Markdown gate: a path held under another spelling is refused on every volume"
else
  fail "Markdown gate: other spelling (rc=${rc}): $(tr '\n' ' ' <"$cr/e3.out" | cut -c1-300)"
fi
}
run_case e3_names_the_volume_confuses case_e3_names_the_volume_confuses

# Contract: unmerged index entries are refused with a specific message, leaving the index, refs and MERGE_HEAD untouched.
case_f_unmerged_entries() {
f="$cr/f"; make_fixture "$f"; git -C "$f" branch -M main
git -C "$f" checkout -q -b other
printf 'other\n' >"$f/README.md"; git -C "$f" commit -q -am other
git -C "$f" checkout -q main
printf 'mainline\n' >"$f/README.md"; git -C "$f" commit -q -am mainline
git -C "$f" merge other >/dev/null 2>&1 || true
git -C "$f" ls-files -u | grep -q . || fail "fixture must have unmerged entries"
snap_state "$f" "$f/.git/index"; head_bytes="$(fsha "$f/.git/MERGE_HEAD")"
cc_at "$f" "$f.l" -m "unmerged"
if refused "$f" "$f/.git/index" "$f.l" 'unmerged entries' && [[ "$(fsha "$f/.git/MERGE_HEAD")" == "$head_bytes" ]]; then
  pass "unmerged entries: refused with a specific message, index, refs and MERGE_HEAD untouched"
else
  fail "unmerged refusal (rc=${cc_rc}): $(tr '\n' ' ' <"$f.l.err" | cut -c1-300)"
fi
}
run_case f_unmerged_entries case_f_unmerged_entries

# Contract: an absent index is "nothing staged" only on an unborn branch; a missing, corrupt or uncopyable index elsewhere is refused, never read as empty.
case_g_absent_unborn() {
g="$cr/g"; mkdir -p "$g"; git init -q "$g"
git -C "$g" config user.name T; git -C "$g" config user.email codex@openai.com
install_helpers "$g"
[[ ! -e "$g/.git/index" ]] || fail "fresh unborn repository must have no index file"
snap_state "$g" "$g/.git/index"
cc_at "$g" "$g.l" -m "unborn, nothing staged"
if refused "$g" "$g/.git/index" "$g.l" 'nothing staged'; then
  pass "unborn with no index file: refused as nothing staged, no index file created"
else
  fail "unborn absent index (rc=${cc_rc}, idx=$(fsha "$g/.git/index")): $(tr '\n' ' ' <"$g.l.err" | cut -c1-300)"
fi
g2="$cr/g2"; make_fixture "$g2"
rm -f "$g2/.git/index"
snap_state "$g2" "$g2/.git/index"
cc_at "$g2" "$g2.l" -m "born, index missing"
if refused "$g2" "$g2/.git/index" "$g2.l" 'index file is missing'; then
  pass "born repository with a missing index: refused (not a silent delete-everything commit)"
else
  fail "born absent index (rc=${cc_rc}): $(tr '\n' ' ' <"$g2.l.err" | cut -c1-300)"
fi
g3="$cr/g3"; make_fixture "$g3"
printf 'not an index file at all\n' >"$g3/.git/index"
snap_state "$g3" "$g3/.git/index"
cc_at "$g3" "$g3.l" -m "corrupt index"
if refused "$g3" "$g3/.git/index" "$g3.l" 'cannot read the index'; then
  pass "corrupt index: refused as unreadable, bytes untouched"
else
  fail "corrupt index (rc=${cc_rc}): $(tr '\n' ' ' <"$g3.l.err" | cut -c1-300)"
fi
g4="$cr/g4"; make_fixture "$g4"
mkdir -p "$g4/.git/dir-index"
snap_state "$g4" "$g4/.git/dir-index"
cc_env=(GIT_INDEX_FILE="$g4/.git/dir-index")
cc_at "$g4" "$g4.l" -m "index is a directory"
cc_env=()
if refused "$g4" "$g4/.git/dir-index" "$g4.l" 'cannot read the index'; then
  pass "an index path that cannot be copied is refused, never treated as empty"
else
  fail "uncopyable index (rc=${cc_rc}): $(tr '\n' ' ' <"$g4.l.err" | cut -c1-300)"
fi
}
run_case g_absent_unborn case_g_absent_unborn

# Stage one named file using a separate index initialized from the fixture's current commit.
stage_in_separate_index() {
  local repo="$1" index="$2" name="$3"
  GIT_INDEX_FILE="$index" git -C "$repo" read-tree HEAD
  printf '%s\n' "$name" >"$repo/$name"
  GIT_INDEX_FILE="$index" git -C "$repo" add -- "$name"
}

# Contract: GIT_INDEX_FILE (absolute, relative, or ending in newlines) selects exactly the index Git itself would read; only that index is committed and no index file changes.
case_h_git_index_file() {
h="$cr/h"; make_fixture "$h"; mkdir -p "$h/sub"
# Default index carries a real staged delta; the alternate index carries none. Using the wrong
# index would commit default.txt; using the selected one must refuse.
printf 'default\n' >"$h/default.txt"; git -C "$h" add default.txt
alt="$h/.git/alt-index"
GIT_INDEX_FILE="$alt" git -C "$h" read-tree HEAD
(
  cd "$h"
  export GIT_INDEX_FILE="$alt"
  printf 'changed\n' >README.md; git add README.md; git show HEAD:README.md >README.md; git add README.md
)
snap_state "$h" "$alt"; def_before="$(fsha "$h/.git/index")"
cc_env=(GIT_INDEX_FILE="$alt")
cc_at "$h/sub" "$h.abs" -m "absolute alt index"
cc_env=()
if refused "$h" "$alt" "$h.abs" 'nothing staged' && [[ "$(fsha "$h/.git/index")" == "$def_before" ]]; then
  pass "absolute GIT_INDEX_FILE from a subdirectory: the selected index is used, refusal leaves both untouched"
else
  fail "absolute GIT_INDEX_FILE (rc=${cc_rc}): $(tr '\n' ' ' <"$h.abs.err" | cut -c1-300)"
fi
# Relative: Git resolves it against the worktree root even from a subdirectory (checked here
# against Git itself, not assumed): the file Git reads from sub/ is "$h/rel-index".
cp "$alt" "$h/rel-index"
git_sees="$(cd "$h/sub" && GIT_INDEX_FILE=rel-index git rev-parse --path-format=absolute --git-path index)"
# Git reports the physical path; on macOS the temp root (/var/folders/...) is a symlink to
# /private/var/..., so compare against the fixture's physical directory, not the spelled one.
h_phys="$(cd "$h" && pwd -P)"
# Git for Windows reports C:/..., Cygwin's Git a POSIX path: put both sides in the C:/ form.
if on_windows; then
  h_phys="$(cygpath -m "$h_phys")"
  [[ -z "$git_sees" ]] || git_sees="$(cygpath -m "$git_sees")" # empty stays empty and fails below
fi
snap_state "$h" "$h/rel-index"
cc_env=(GIT_INDEX_FILE=rel-index)
cc_at "$h/sub" "$h.rel" -m "relative alt index"
cc_env=()
if [[ "$git_sees" == "$h_phys/rel-index" ]] && refused "$h" "$h/rel-index" "$h.rel" 'nothing staged' \
  && [[ "$(fsha "$h/.git/index")" == "$def_before" ]]; then
  pass "relative GIT_INDEX_FILE selects the index a direct Git command from the same directory selects"
else
  fail "relative GIT_INDEX_FILE (git sees ${git_sees}, rc=${cc_rc}): $(tr '\n' ' ' <"$h.rel.err" | cut -c1-300)"
fi
# Positive: a staged delta in the alternate index only is what gets committed.
printf 'alt\n' >"$h/alt.txt"
GIT_INDEX_FILE="$alt" git -C "$h" add alt.txt
cc_env=(GIT_INDEX_FILE="$alt")
cc_at "$h/sub" "$h.ok" -m "alt delta"
cc_env=()
if [[ "$cc_rc" -eq 0 ]] && [[ "$(git -C "$h" show HEAD:alt.txt)" == "alt" ]] \
  && ! git -C "$h" cat-file -e HEAD:default.txt 2>/dev/null \
  && [[ -f "$alt" && "$(fsha "$h/.git/index")" == "$def_before" ]]; then
  pass "GIT_INDEX_FILE: only the selected index's staged tree is committed; the other index is untouched"
else
  fail "alt index commit (rc=${cc_rc}): $(tr '\n' ' ' <"$h.ok.err" | cut -c1-300)"
fi
# Trailing newlines in the selected index path must not collapse onto a shorter sibling: the
# selected path ends in TWO newlines, next to valid siblings with one and with no trailing newline
# that hold DIFFERENT staged trees. Run from a subdirectory; the committed tree is the selected
# index's tree, no index file changes, and stdout is exactly the new id and a newline.
if on_windows; then
  skip "newline index path: Windows cannot create a file with a newline in its name"
  return 0
fi
nl_short="$h/.git/idxb"
nl_mid="$h/.git/idxb"$'\n'
nl_sel="$h/.git/idxb"$'\n\n'
stage_in_separate_index "$h" "$nl_short" sib-short.txt
stage_in_separate_index "$h" "$nl_mid" sib-mid.txt
stage_in_separate_index "$h" "$nl_sel" nl.txt
nl_tree="$(GIT_INDEX_FILE="$nl_sel" git -C "$h" write-tree)"
def_before="$(fsha "$h/.git/index")"
nl_before="$(fsha "$nl_short")|$(fsha "$nl_mid")|$(fsha "$nl_sel")"
cc_env=(GIT_INDEX_FILE="$nl_sel")
cc_at "$h/sub" "$h.nl" -m "newline index path"
cc_env=()
if [[ "$cc_rc" -eq 0 && "$(git -C "$h" rev-parse 'HEAD^{tree}')" == "$nl_tree" ]] \
  && out_is "$h.nl.out" "$(git -C "$h" rev-parse HEAD)" \
  && [[ "$(git -C "$h" show HEAD:nl.txt)" == "nl.txt" ]] \
  && ! git -C "$h" cat-file -e HEAD:sib-short.txt 2>/dev/null && ! git -C "$h" cat-file -e HEAD:sib-mid.txt 2>/dev/null \
  && [[ "$(fsha "$h/.git/index")" == "$def_before" ]] \
  && [[ "$(fsha "$nl_short")|$(fsha "$nl_mid")|$(fsha "$nl_sel")" == "$nl_before" ]]; then
  pass "GIT_INDEX_FILE path ending in newlines selects that index, not a shorter sibling: its tree is committed, no index changed, stdout exact"
else
  fail "newline index path (rc=${cc_rc}): $(tr '\n' ' ' <"$h.nl.err" | cut -c1-300)"
fi
}
run_case h_git_index_file case_h_git_index_file

# --- finding 2: the dry-run exception is documented and real ------------------------------------
# Contract: a successful --dry-run exits 0, prints exactly the message on stdout, and publishes and changes nothing; the header and usage text say so.
case_i_dry_run_contract() {
i="$cr/i"; make_fixture "$i"; git -C "$i" branch -M main
printf 'dry\n' >"$i/d.txt"; git -C "$i" add d.txt
snap_state "$i" "$i/.git/index"
cc_at "$i" "$i.l" --dry-run -m "dry message"
help_text="$(run_in_repo "$i" bash "$cc" --help | tr '\n' ' ')"
header="$(sed -n '1,30p' "$SCRIPT_DIR/commit-clean.sh" | tr '\n#' '  ')"
if [[ "$cc_rc" -eq 0 ]] && out_is "$i.l.out" "dry message" && state_same "$i" "$i/.git/index"; then
  pass "successful --dry-run: status 0, the message on stdout, nothing published"
else
  fail "dry-run behaviour (rc=${cc_rc}, out=[$(cat "$i.l.out")])"
fi
if grep -Eq -- '--dry-run also exits 0.*publishes nothing' <<<"$help_text" \
  && grep -Eq -- 'successful --dry-run, which exits 0, prints the message.*publishes' <<<"$header"; then
  pass "header and usage text qualify the status-0 / commit-id contract with the dry-run exception"
else
  fail "dry-run exception missing from the header or the usage text"
fi
}
run_case i_dry_run_contract case_i_dry_run_contract

# --- finding 3: the base tree id is separated from paths ----------------------------------------
# Contract: the explicit base id is separated from paths, so untracked files named like the base ids never turn it into a path.
case_j_base_oid_named_file() {
j="$cr/j"; make_fixture "$j"; git -C "$j" branch -M main
tip="$(git -C "$j" rev-parse HEAD)"; tree="$(git -C "$j" rev-parse 'HEAD^{tree}')"
printf 'untracked\n' >"$j/$tree"; printf 'untracked\n' >"$j/$tip"
v="$SCRIPT_DIR/verify-staged-for-commit.sh"
v_rc=0; run_in_repo "$j" bash "$v" --base "$tip" >"$j.v0.out" 2>"$j.v0.err" || v_rc=$?
if [[ "$v_rc" -eq 1 ]] && grep -q 'nothing staged' "$j.v0.err" && ! grep -q 'ambiguous\|matches HEAD tree' "$j.v0.err"; then
  pass "explicit base, nothing staged, files named after the base ids: the quiet check reports nothing staged"
else
  fail "verify quiet path (rc=${v_rc}): $(tr '\n' ' ' <"$j.v0.err" | cut -c1-300)"
fi
printf 'staged\n' >"$j/s.txt"; git -C "$j" add s.txt
v_rc=0; run_in_repo "$j" bash "$v" --base "$tip" >"$j.v1.out" 2>"$j.v1.err" || v_rc=$?
v2_rc=0; run_in_repo "$j" bash "$v" --base "$tree" --amend >"$j.v2.out" 2>"$j.v2.err" || v2_rc=$?
if [[ "$v_rc" -eq 0 && "$v2_rc" -eq 0 ]] && grep -q 's.txt' "$j.v1.err" && grep -q 's.txt' "$j.v2.err"; then
  pass "explicit base (commit or tree id) with same-named files: the stat path lists the staged change"
else
  fail "verify stat path (rc=${v_rc}/${v2_rc}): $(tr '\n' ' ' <"$j.v1.err" | cut -c1-200)"
fi
cc_at "$j" "$j.cc" -m "base-named files"
if [[ "$cc_rc" -eq 0 && "$(git -C "$j" show HEAD:s.txt)" == "staged" ]] \
  && [[ "$(cat "$j/$tree")" == "untracked" && "$(cat "$j/$tip")" == "untracked" ]]; then
  pass "commit-clean end to end with untracked files named exactly the base ids"
else
  fail "commit-clean with base-named files (rc=${cc_rc}): $(tr '\n' ' ' <"$j.cc.err" | cut -c1-300)"
fi
}
run_case j_base_oid_named_file case_j_base_oid_named_file

# Contract: a Git error while diffing the index is reported as an error, never as "nothing staged" (with and without --amend).
case_k_git_error_is_not_empty() {
k="$cr/k"; make_fixture "$k"
tip="$(git -C "$k" rev-parse HEAD)"
printf 'garbage, not an index\n' >"$k/bad-index"
v="$SCRIPT_DIR/verify-staged-for-commit.sh"
rcs=""
for flags in "" "--amend"; do
  v_rc=0
  # shellcheck disable=SC2086
  run_in_repo "$k" env GIT_INDEX_FILE="$k/bad-index" bash "$v" --base "$tip" $flags >"$k.out" 2>"$k.err" || v_rc=$?
  rcs="$rcs $v_rc"
  if [[ "$v_rc" -eq 0 ]] || grep -q 'nothing staged\|message-only' "$k.err" || ! grep -q 'git diff --cached failed' "$k.err"; then
    fail "git error read as an empty diff (flags=[${flags}] rc=${v_rc}): $(tr '\n' ' ' <"$k.err" | cut -c1-200)"
  fi
done
if [[ "$(failure_count)" -eq 0 ]]; then pass "a Git error in the quiet diff is reported as an error, not as nothing staged (also with --amend)"; fi
}
run_case k_git_error_is_not_empty case_k_git_error_is_not_empty

lib_finish commit_clean_index_test
