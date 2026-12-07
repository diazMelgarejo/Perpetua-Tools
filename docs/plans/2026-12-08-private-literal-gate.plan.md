# Plan: Build the private-literal gate

**Status:** Implemented in this PR, canonical gate in orama-system #540.
**Spec:** `docs/coordination/private-literal-gate.md` (PR #535, open, not a draft)
**Review that named the gap:**
[PR #535 review 6216037939](https://github.com/diazMelgarejo/Perpetua-Tools/pull/535#pullrequestreview-6216037939)
**Complexity:** Medium

## What is already true

PR #535 only documents the gate. It does not change the scanner or
`commit-clean.sh`. All six review threads on the PR are resolved. The
enforcement gap that review 6216037939 identified stays open until the code
lands: the scanner still reads worktree files, `commit-clean.sh` still skips
the hooks, and `--index` does not exist yet.

**M1 position.** This gate is a parallel publication-hygiene lane. It is not
on the M1 (P0/T1/T2) critical path, needs no new Core pin, and does not reopen
the accepted m1-gen2 generation. It closes the gap that any commit made
through `commit-clean.sh`, including evidence or handoffs, is currently
unscanned.

A later reply on that review confirmed the runbook text and said the same
thing: do not treat the finding as fixed until index scanning exists and a
test stages a literal, removes it from the worktree, and still fails.

## Requirements

- A machine stem is a case-insensitive substring. A short account token is a
  case-insensitive whole word. Both values stay only in gitignored
  `.verboten-literals.local`. They are not written into scanner source,
  tests, docs, commit messages, or pull request text.
- The scan that runs before `git commit-tree` reads the index, the bytes
  that will be committed: the full staged blob of every staged path. A literal
  staged in the index and then deleted from the worktree must still fail. CI
  has an empty index and keeps the whole-tracked-file worktree scan.
- `check_episodic_append_only.py` gains `--index` and compares the staged
  JSONL blob to `--base`. `--worktree` stays available. `commit-clean.sh`
  does not call it.
- On the operator machine, a missing, unreadable, or incomplete registry
  fails the commit. The trigger is an open operator decision (below). CI with
  no registry secret keeps today's no-op, so forks still run.
- The scan prints a status line that reveals no contents:
  `private-literal registry: configured (<n> keys)`, `missing`, `empty`, or
  `not provisioned (CI)`.
- Error text becomes `private verboten literal in tracked file: <path>:<line>`.
  Today the same function reports the path and no line number. The matched
  value is never printed.
- The `C:\c\` Git Bash example stays allowed.

## Patterns to mirror

| Category | Source | Pattern |
| --- | --- | --- |
| Index input | `scan_staged_prohibited_address_literals` in `scripts/review/repo_hygiene_core.py` | Default scan is `git diff --cached` (added lines). CI passes a three-dot range because a CI checkout has an empty index. Findings name the path and the class, never the literal. The private-literal scan differs: it reads the full staged blob. |
| Registry load | `private_literal_values()` | Keys come from `OPENCLAW_VERBOTEN_LITERALS` or `.verboten-literals.local`. A missing or unreadable (`OSError`) file returns an empty list, which fails open. A `#` truncates a value. |
| Episodic bytes | `committed_log()` and `working_log()` in `scripts/review/check_episodic_append_only.py` | Regular blob, mode `100644`, exact prefix, new records validated. Git failures raise `IntegrityError` and do not print file contents. |
| Tests | `tests/test_repo_hygiene.py` | Temp registry via `OPENCLAW_VERBOTEN_LITERALS`. Fake tokens only. |
| Commit path | `scripts/git/commit-clean.sh` | `set -u`, variable name `repo_root`, `verify-staged-for-commit.sh`, then `git write-tree`. Gates go between those two. |

## Files to change

| File | Action | Why |
| --- | --- | --- |
| `scripts/review/repo_hygiene_core.py` | UPDATE | Whole-word key, line numbers, added-line index scan |
| `scripts/review/check_episodic_append_only.py` | UPDATE | `--index` reads the staged JSONL blob |
| `scripts/git/commit-clean.sh` | UPDATE, orama-system first | Run the gates before `write-tree`; orama-canonical, then synced here |
| `tests/test_repo_hygiene.py` | UPDATE | Fake-token and index-versus-worktree cases |
| `tests/test_episodic_append_only.py` | UPDATE | `--index` pass and fail |
| `docs/coordination/private-literal-gate.md` | UPDATE | Only if a landed step no longer matches this plan |

`scripts/hooks/run_gates.sh` needs no change: it already forwards `"$@"` to
`check_episodic_append_only.py`. `commit-clean.sh`, `check_markdown_lint.sh`,
and `verify-staged-for-commit.sh` are byte-identical orama-canonical copies
(`GUARD_SYNC_EXECUTABLES` in orama-system `scripts/git/guard-sync-manifest.sh`).
`repo_hygiene_core.py`, `run_gates.sh`, and `check_episodic_append_only.py` are
PT-only. orama's `scripts/review/repo_hygiene.py` is a separate scanner.

Do not add a real account token, a real machine name, or a real home path
to any of these files.

## Tasks

### Task 1: Whole-word key and line numbers

In `scripts/review/repo_hygiene_core.py`:

- Load `verboten_word` through `private_literal_values()`.
- Match each value as `\b` plus `re.escape(value)` plus `\b`, with
  `IGNORECASE`.
- Keep `forbidden_attribution` as a casefolded substring. Do not put the
  short account token on that key.
- Change `scan_private_verboten_literals()` so a hit reports
  `<path>:<line>`. Walk lines. Do not put the value in the message.

**Validate:** a fake whole-word token fails on its own line and passes when
it is only a prefix of a longer word.

### Task 2: Scan the index, not the worktree

Add a staged-blob reader. At commit time (non-empty index), scan the full
staged blob (`git show :<path>`) of every staged path for the private-literal
and `verboten_word` checks. That is the content `commit-tree` records, and
what the acceptance test below needs. With an empty index (CI), keep the
whole-tracked-file worktree scan.

A literal already on `main` in a file the commit touches will be flagged
again; that is intended, because the file is being republished.

Leave the address scan's own path alone.

**Validate:** stage a line that contains the fake stem, delete that line
from the worktree, and assert the index scan still fails.

### Task 3: `--index` for the episodic log

In `check_episodic_append_only.py`, add `--index` to the mutually exclusive
group that already has `--head` and `--worktree`.

`--index` reads
`git show :.agent/memory/episodic/AGENT_LEARNINGS.jsonl` when that path is
in the index, and otherwise the `HEAD` blob. Require mode `100644`. Compare
those bytes to `--base` with the existing `verify()`. If the path is not
staged and `HEAD` matches `--base`, the check passes.

`run_gates.sh` forwards the extra arguments it already accepts.
`commit-clean.sh` will call `--index`, never `--worktree`.

**Validate:** `--index` passes a prefix-preserving staged append and fails a
staged rewrite of a historical byte. `--worktree` still reads the disk file.

### Task 4: Fail closed only on the operator machine

**Open operator decision.** Keying on `GITHUB_ACTIONS` unset is wrong: cloud,
Codex, and Cursor agents also leave it unset, so they would fail while the
text says they stay no-op. Recommended option: an explicit opt-in marker (an
environment variable, or a file written by
`scripts/git/install-local-hooks.sh`) declares "this is the operator machine".

- With the marker: a missing registry, an unreadable registry (today
  `OSError` returns `[]`, `repo_hygiene_core.py` near lines 473-479), or a
  registry missing the required keys exits non-zero with
  `private literal registry missing` (or the matching status).
- Without the marker: run the scan with whatever registry exists and report
  its status. CI and cloud stay no-op when nothing is provisioned.
- Print the status line from Requirements in every case.

**Validate:** cases for configured operator, missing, empty, and unprovisioned
fork CI each print the matching status and no contents; the marker-present
cases without a usable registry fail.

### Task 5: Call the gates from `commit-clean.sh`

After `verify-staged-for-commit.sh` and before `git write-tree`:

```bash
if [[ -x "$repo_root/scripts/hooks/run_gates.sh" ]]; then
  if base="$(git merge-base origin/main HEAD 2>/dev/null)"; then
    :
  else
    base="$(git rev-parse HEAD)"
  fi
  bash scripts/git/check_markdown_lint.sh
  bash scripts/hooks/run_gates.sh repo-hygiene "$repo_root"
  bash scripts/hooks/run_gates.sh memory-records
  bash scripts/hooks/run_gates.sh script-mode
  bash scripts/hooks/run_gates.sh episodic-append-only --base "$base" --index
fi
```

The guard on `run_gates.sh` is required because this file is shared with
orama-system, which has no such script; orama's `commit_clean_test.sh` and
PT's `verify-git-guards.sh` must keep passing. The episodic base is the
merge base with `origin/main` when it resolves, else `HEAD` with a stderr
warning (no `HEAD`: skip only the episodic gate, with a warning). The same rule
applies in `commit-clean.sh` and `.githooks/pre-commit`; each commit is checked
against its parent and CI re-checks the whole PR against the merge base.
`lan-topology` is optional and currently absent from this repo
(`scripts/hooks/no_committed_lan_topology.py` does not exist); `run_gates.sh`
runs it only if the file appears. Any non-zero exit stops the commit.

Land this change in orama-system first, then sync it here with
`bash ../orama-system/scripts/git/sync-attribution-guard-scripts.sh .`.
Never hand-edit the copy in this repo. Do not use `REPO_ROOT` or an unset `BASE`. `commit-clean.sh`
uses `set -u` and the name `repo_root`.

**Validate:** a staged fake stem aborts `commit-clean.sh` before
`commit-tree`. A clean staged doc still commits. Orama's
`commit_clean_test.sh` still passes.

### Task 6: Tests

In `tests/test_repo_hygiene.py` and `tests/test_episodic_append_only.py`,
use a temp git repo and the fake tokens `zzsample` and `zzmachinestem`:

- `zzsample` and `ZZSAMPLE` are blocked. `zzsampleextra` is allowed.
- `zzmachinestem` as a substring is blocked.
- The finding text contains the path and line and does not contain either
  fake token.
- Stage a line containing `zzmachinestem`, delete it from the worktree, and
  assert the index scan still fails.
- The `C:\c\` sentence is allowed.
- `--index` passes a prefix-preserving staged append and fails a staged
  rewrite of a historical byte.
- `--worktree` still reads the disk file.
- An account form with the fake token on each side of a slash is blocked.
- Decisive acceptance test: stage a synthetic forbidden value, remove it from
  the worktree only, run the real `scripts/git/commit-clean.sh`. Assert it
  refuses, the branch tip is unchanged, and the diagnostics contain the path
  and line but not the value.
- Run the same case through the ordinary `.githooks/pre-commit` path.
- Run the staged (`--index`) episodic check with a staged historical-row edit
  restored only in the worktree.
- Registry status cases: configured operator, missing, empty, and
  unprovisioned fork CI.

Known test gaps to cover or record:

- Update the exact-string path-only assertions in `tests/test_repo_hygiene.py`
  (near line 940 and others) when `:<line>` is added.
- The episodic base falls back from the `origin/main` merge base to `HEAD` with
  a stderr warning (no `HEAD`: skip the episodic gate with a warning), so
  minimal clones are not blocked. Covered by `commit_clean_test.sh` and
  `tests/test_pre_commit_memory_gates.py`.
- A registry value containing `#` is truncated by the comment split.
- The `owner_gmail`, `owner_name`, and `private_phone` keys are not covered by
  this plan and stay as they are unless the operator decides otherwise.

## Branch

Branch the implementation from `origin/main` after PR #535 merges. The runbook
names the same base. This plan file lives on the documentation pull request.
The implementation is a later pull request, with the shared `scripts/git/`
change landing in orama-system first. Do not implement it inside the
documentation-only diff unless the operator asks for that.

## Validation

```bash
python3 -m pytest tests/test_repo_hygiene.py tests/test_episodic_append_only.py -q
python3 scripts/review/repo_hygiene.py .
bash scripts/git/verify-git-guards.sh
```

Commit with:

```bash
git add <paths>
bash scripts/git/verify-staged-for-commit.sh
bash scripts/git/commit-clean.sh -m "fix(hygiene): enforce private literals before commit-tree"
```

## Risks

| Risk | Likelihood | Mitigation |
| --- | --- | --- |
| A missing registry blocks cloud and CI commits | Medium | Fail only where the operator opt-in marker is present (open decision). Do not key this off git identity or `GITHUB_ACTIONS` alone. |
| Scanning full staged blobs re-flags literals already on `main` in touched files | Low | Intended: the touched file is being republished. CI keeps the worktree scan. |
| Shared `commit-clean.sh` change breaks orama or PT guard tests | Medium | Land in orama-system first; guard calls on `run_gates.sh` existing. |
| A word boundary misses a token next to punctuation | Low | Test the account form with the fake token on each side of a slash. |
| `commit-clean.sh` becomes slow | Low | These gates already run at pre-commit. This only closes the hook-free path. |

## Acceptance

- [ ] `verboten_word` is a whole-word, case-insensitive match
- [ ] Private-literal findings name `<path>:<line>` and omit the value
- [ ] Full staged blobs are scanned at commit time; a worktree-only deletion
      does not hide a staged literal
- [ ] `--index` exists and `commit-clean.sh` calls it, landed via orama-system first
- [ ] A missing, unreadable, or incomplete registry fails operator-marked
      commits and does not fail unprovisioned CI
- [ ] The registry status line prints and reveals no contents
- [ ] The `commit-clean.sh` and `.githooks/pre-commit` acceptance tests pass
- [ ] Tests use only fake tokens
- [ ] `C:\c\` still passes
- [ ] The commands in Validation pass

## Open operator decisions

- (a) Proceed with implementation. Approved by the operator; implemented in this PR,
  canonical gate in orama-system #540.
- (b) Orama-first landing order for the shared guards, then sync to PT.
- (c) The fail-closed trigger: recommended is an explicit operator-machine
  opt-in marker (environment variable, or a file written by
  `scripts/git/install-local-hooks.sh`). Not `GITHUB_ACTIONS` alone.
- (d) Orama parity. orama-system has its own scanner and commit helper, and
  its CI lacks PT's registry-secret provisioning step (PT
  `.github/workflows/ci.yml`, which writes
  `OPENCLAW_VERBOTEN_LITERALS_CONTENT` only when set). Decide whether both
  repos promise the same publication protection. If yes, both need the
  staged-content acceptance cases.

## Confirmation

Tasks 1 through 6: implemented in this PR, canonical gate in orama-system #540.
