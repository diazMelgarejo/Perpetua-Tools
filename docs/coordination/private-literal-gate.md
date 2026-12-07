# Private-literal gate — standing runbook

**Effective:** 2026-12-07. Every agent that commits or publishes Perpetua-Tools
follows this file from this date forward. Do not copy the forbidden values
into this file, into tests, into hook output, into commit messages, or into
pull request text. The values live only in the gitignored local registry.

## Outcome

A workstation account, a machine stem, a home or workspace path, or a partial
LAN address must fail locally, before `git push`, and must not appear in any
commit that GitHub can store.

## What already runs

`.githooks/pre-commit` dispatches `scripts/hooks/run_gates.sh`:

| Gate | What it blocks |
| --- | --- |
| `repo-hygiene` | Absolute personal home paths on macOS, Linux, and Windows; full RFC1918, loopback, ULA, and CGNAT addresses; exact fragments loaded from the local registry |
| `memory-records` | Shape of `.agent/memory` candidate records |
| `episodic-append-only` | Rewrites of historical JSONL rows |
| `lan-topology` | Optional earlier exit for the same address classes |
| markdownlint | Line length and markdown structure |

CI runs `python3 scripts/review/repo_hygiene.py .` on the same checker.
Error text is `private verboten literal in <path>:<line>`. It must stay that
way. Never print the matched value.

## Why a clean hygiene run is not enough

1. `scripts/git/commit-clean.sh` builds the commit with `git commit-tree`.
   It does not run `.githooks/pre-commit`. A later manual hygiene run cannot
   pull a commit back off GitHub.
2. The registry is `.verboten-literals.local` at the OpenClaw workspace root
   (the directory that contains `orama-system/`), or the file named by
   `OPENCLAW_VERBOTEN_LITERALS`. It is gitignored. If that file is missing,
   the fragment lists are empty and the scan passes.
3. CI writes `OPENCLAW_VERBOTEN_LITERALS_CONTENT` to a temp file only when
   the secret is set. Forks and unprovisioned runners scan nothing. The
   operator machine must fail closed.
4. A substring check is the wrong tool for a short account token. It also
   matches ordinary English words that merely contain those letters.

The drive-root Git Bash example `C:\c\` is the documented failure mode of
MSYS path conversion. Do not ban that example.

## Rules from 2026-12-07 forward

1. Do not commit a machine name, a Windows or Unix account, a home path, a
   workspace path, or a LAN address (full or last-octet form).
2. Do not put those values in the scanner source, in `FORBIDDEN_TOKENS`, in
   fixtures, in docs, or in this runbook.
3. Memory notes use only these placeholders: `$EVIDENCE_ROOT`, `$REPO_ROOT`,
   `$OPENCLAW_ROOT`, `~`, "the operator's own Windows logon", "owned by the
   operator account", "the Mac host moved to a different LAN address".
4. The machine stem is a substring rule. The short account token is a whole
   word rule. Both are case-insensitive. Both are stored only in the local
   registry.
5. `commit-clean.sh` must run the same gates as pre-commit before
   `commit-tree`. `--no-verify` is not the way around a missing registry.
6. A commit that touches `.agent/` on the operator machine fails if the
   registry file is absent. CI may still no-op when the secret is unset.
7. Do not hand-edit `.agent/memory/semantic/LESSONS.md` or rewrite historical
   JSONL rows. Teach or supersede through `learn.py` / `graduate.py`.

## Local registry (operator machine only)

File: `<openclaw-workspace>/.verboten-literals.local`

Confirm `git check-ignore -v .verboten-literals.local` reports the ignore
when that file sits inside this repo. Do not `git add` it.

Add two lines. Type the real values. Do not paste them into chat, a commit,
or a pull request. Do not commit a copy of the file.

```
forbidden_attribution=<machine stem, any case>
verboten_word=<short account token, any case>
```

Matching rules the code must implement:

- `forbidden_attribution` — casefold, substring, every tracked file. Already
  implemented. Use it for the machine stem only.
- `verboten_word` — case-insensitive whole word: `\b` + `re.escape(value)` +
  `\b` with `IGNORECASE`. Use it for the short account token. A longer word
  that merely contains the token must pass.

`local_path_fragment`, `local_workspace_fragment`, and `verboten_path_fragment`
remain substring checks and apply only under `.agent/`. Do not put the short
account token on those keys.

After editing the file, set the GitHub Actions secret
`OPENCLAW_VERBOTEN_LITERALS_CONTENT` to the same contents so CI matches the
operator machine. Do not print the secret while setting it.

## Code the local agent implements

Work on a branch from current `origin/main`. Do not put real registry values
in the diff.

### 1. Load `verboten_word`

In `scripts/review/repo_hygiene_core.py`:

- Read `verboten_word` through `private_literal_values()`.
- Compile each value as a whole-word, case-insensitive pattern.
- Run that scan from `scan_private_verboten_literals()` across every tracked
  file, and from `scan_agent_private_surface()` for `.agent/` files.
- On a hit, append the existing path-and-line error. Do not include the value.

### 2. Fail closed locally

When the staged or committed paths include anything under `.agent/` and the
registry file is missing:

- On a machine where the operator identity is configured, exit non-zero with
  "private literal registry missing".
- On CI, when `OPENCLAW_VERBOTEN_LITERALS` is unset, keep today's no-op so
  forks without the secret still run.

### 3. Call the gates from `commit-clean.sh`

Before `git commit-tree`, run:

```bash
bash scripts/hooks/run_gates.sh repo-hygiene "$REPO_ROOT"
bash scripts/hooks/run_gates.sh memory-records
bash scripts/hooks/run_gates.sh episodic-append-only --base "$BASE" --worktree
```

`BASE` is `git merge-base origin/main HEAD` when that ref exists, otherwise
`HEAD`. If any gate exits non-zero, do not create the commit.

### 4. Tests

In `tests/test_repo_hygiene.py`, point the scanner at a temporary registry.
Use a fake token such as `zzsample` and a fake stem such as `zzmachinestem`.

- `zzsample` alone is blocked.
- `zzsample` inside `zzsampleextra` is allowed.
- `ZZSAMPLE` is blocked.
- `zzmachinestem` as a substring is blocked.
- A hit report contains the path and line number and does not contain
  `zzsample` or `zzmachinestem`.
- The `C:\c\` Git Bash sentence is allowed.

Do not use a real account token, a real machine name, or a real home path
as the fixture.

### 5. Verify

```bash
python3 -m pytest tests/test_repo_hygiene.py -q
python3 scripts/review/repo_hygiene.py .
bash scripts/git/verify-git-guards.sh
```

Then commit with the mandatory sequence, not a raw `git commit`:

```bash
git add <paths>
bash scripts/git/verify-staged-for-commit.sh
bash scripts/git/commit-clean.sh -m "fix(hygiene): enforce private literals before commit-tree"
```

Confirm `git show --stat --oneline HEAD` and push. Open the pull request
against `main`.

## Writing memory after this date

Before staging a memory note, search the staged diff for a home path, a
drive-letter path other than the `C:\c\` example, an account form
`name/name`, and a dotted octet move (`.N -> .N`). Replace them with the
placeholders in rule 3. If a scan fails, fix the line. Do not weaken the
pattern to make the commit pass.

## Out of scope

Do not restate the scrubbed PR body. Do not force-push a branch to delete a
value that is only in this runbook, because this runbook must not contain
one. Historical rows already on `main` stay append-only. Correct a bad lesson
by superseding it, not by editing the old row in place.
