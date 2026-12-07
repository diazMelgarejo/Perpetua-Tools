# Plan: Build the private-literal gate

**Status:** Not started. Waiting for confirmation before any code.
**Spec:** `docs/coordination/private-literal-gate.md` (PR #535, draft)
**Review that named the gap:**
[PR #535 review 6216037939](https://github.com/diazMelgarejo/Perpetua-Tools/pull/535#pullrequestreview-6216037939)
**Complexity:** Medium

## What is already true

PR #535 only documents the gate. It does not change the scanner or
`commit-clean.sh`. CodeRabbit's security finding stays open on purpose:
the scanner still reads worktree files, `commit-clean.sh` still skips the
hooks, and `--index` does not exist yet.

A later reply on that review confirmed the runbook text and said the same
thing: do not treat the finding as fixed until index scanning exists and a
test stages a literal, removes it from the worktree, and still fails.

## Requirements

- A machine stem is a case-insensitive substring. A short account token is a
  case-insensitive whole word. Both values stay only in gitignored
  `.verboten-literals.local`. They are not written into scanner source,
  tests, docs, commit messages, or pull request text.
- The scan that runs before `git commit-tree` reads the index, the bytes
  that will be committed. A literal staged in the index and then deleted
  from the worktree must still fail.
- `check_episodic_append_only.py` gains `--index` and compares the staged
  JSONL blob to `--base`. `--worktree` stays available. `commit-clean.sh`
  does not call it.
- On the operator machine, a missing registry fails the commit. CI with no
  `OPENCLAW_VERBOTEN_LITERALS` secret keeps today's no-op, so forks still
  run.
- Error text becomes `private verboten literal in tracked file: <path>:<line>`.
  Today the same function reports the path and no line number. The matched
  value is never printed.
- The `C:\c\` Git Bash example stays allowed.

## Patterns to mirror

| Category | Source | Pattern |
| --- | --- | --- |
| Index input | `scan_staged_prohibited_address_literals` in `scripts/review/repo_hygiene_core.py` | Default scan is `git diff --cached`. CI passes a three-dot range because a CI checkout has an empty index. Findings name the path and the class, never the literal. |
| Registry load | `private_literal_values()` | Keys come from `OPENCLAW_VERBOTEN_LITERALS` or `.verboten-literals.local`. A missing file returns an empty list. |
| Episodic bytes | `committed_log()` and `working_log()` in `scripts/review/check_episodic_append_only.py` | Regular blob, mode `100644`, exact prefix, new records validated. Git failures raise `IntegrityError` and do not print file contents. |
| Tests | `tests/test_repo_hygiene.py` | Temp registry via `OPENCLAW_VERBOTEN_LITERALS`. Fake tokens only. |
| Commit path | `scripts/git/commit-clean.sh` | `set -u`, variable name `repo_root`, `verify-staged-for-commit.sh`, then `git write-tree`. Gates go between those two. |

## Files to change

| File | Action | Why |
| --- | --- | --- |
| `scripts/review/repo_hygiene_core.py` | UPDATE | Whole-word key, line numbers, added-line index scan |
| `scripts/review/check_episodic_append_only.py` | UPDATE | `--index` reads the staged JSONL blob |
| `scripts/hooks/run_gates.sh` | UPDATE | Forward `--index` with the arguments it already accepts |
| `scripts/git/commit-clean.sh` | UPDATE | Run the gates before `write-tree` |
| `tests/test_repo_hygiene.py` | UPDATE | Fake-token and index-versus-worktree cases |
| `tests/test_episodic_append_only.py` | UPDATE | `--index` pass and fail |
| `docs/coordination/private-literal-gate.md` | UPDATE | Only if a landed step no longer matches this plan |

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

Add a staged-line reader next to `_address_scan_diff_spec`. No endpoints
means `git diff --cached`. Both endpoints mean the CI three-dot range.

Run the private-literal and `verboten_word` checks on added lines only. An
unchanged historical line must not fail a later edit of the same file. A
literal that exists only in the index still appears in `--cached`.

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

If the registry file is missing:

- Exit non-zero with `private literal registry missing` when this is not CI
  (`GITHUB_ACTIONS` unset) and a commit is being created locally.
- When `OPENCLAW_VERBOTEN_LITERALS` is unset on CI, keep the empty-list
  no-op.

Do not treat "operator identity configured" as "registry must exist" on a
cloud agent that has no registry. CI and cloud stay no-op unless the secret
is injected.

**Validate:** a local run with the env var unset fails. A run with
`GITHUB_ACTIONS=true` and no registry still returns an empty finding list.

### Task 5: Call the gates from `commit-clean.sh`

After `verify-staged-for-commit.sh` and before `git write-tree`:

```bash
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
```

Run `lan-topology` only when
`scripts/hooks/no_committed_lan_topology.py` exists. Any non-zero exit stops
the commit. Do not use `REPO_ROOT` or an unset `BASE`. `commit-clean.sh`
uses `set -u` and the name `repo_root`.

**Validate:** a staged fake stem aborts `commit-clean.sh` before
`commit-tree`. A clean staged doc still commits.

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

## Branch

Start from current `main` after PR #535 merges, or stack on
`cursor/private-literal-gate-handoff-f559` while that pull request is still
open. This plan file lives on the documentation pull request. The
implementation is a later pull request. Do not implement it inside the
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
| A missing registry blocks cloud and CI commits | Medium | No-op unless the secret is set or the machine is a local operator commit. Do not key this off git identity alone. |
| Scanning whole files re-flags literals already on `main` | Medium | Scan added index lines only, the same way the address gate does. |
| A word boundary misses a token next to punctuation | Low | Test the account form with the fake token on each side of a slash. |
| `commit-clean.sh` becomes slow | Low | These gates already run at pre-commit. This only closes the hook-free path. |

## Acceptance

- [ ] `verboten_word` is a whole-word, case-insensitive match
- [ ] Private-literal findings name `<path>:<line>` and omit the value
- [ ] Added index lines are scanned; a worktree-only deletion does not hide a staged literal
- [ ] `--index` exists and `commit-clean.sh` calls it
- [ ] A missing registry fails local commits and does not fail unprovisioned CI
- [ ] Tests use only fake tokens
- [ ] `C:\c\` still passes
- [ ] The commands in Validation pass

## Confirmation

No code for Tasks 1 through 6 is written until the operator replies yes,
proceed, or names a change.
