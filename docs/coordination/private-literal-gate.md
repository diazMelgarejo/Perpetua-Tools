# Private-literal gate — standing runbook

**Effective:** 2026-12-07. Every agent that commits or publishes Perpetua-Tools
follows this file from this date forward. Do not copy the forbidden values
into this file, into tests, into hook output, into commit messages, or into
pull request text. The values live only in the gitignored local registry.

## Outcome

A workstation account, a machine stem, a home or workspace path, or a partial
LAN address must fail locally, before `git push`, and must not appear in any
commit that GitHub can store.

## Status (2026-12-09)

The gate code has landed. orama-system PR #540 owns
`scripts/git/private_literal_gate.py`, `commit-clean.sh`, and
`commit_clean_test.sh`; this repository carries byte-identical copies synced
with `sync-attribution-guard-scripts.sh`. This repository adds `--index` to
`check_episodic_append_only.py`, the `private-literal` gate in
`run_gates.sh` and `.githooks/pre-commit`, and delegation from
`repo_hygiene_core.py`. Behaviour that differs from the original text below:

- `owner_gmail` and `owner_name` are checked only when the caller passes
  `identity_exempt_paths`. `repo_hygiene.py` passes `IDENTITY_DOC_EXCEPTIONS`,
  and the staged gate run through `run_gates.sh private-literal` (pre-commit,
  `commit-clean.sh`) passes `--identity-exempt-list
  scripts/review/identity_exempt_paths.txt`, so the identity keys are checked
  against the staged blobs of every path not on that list. The list is the one
  source of truth: `IDENTITY_DOC_EXCEPTIONS` is loaded from it, and a missing
  list fails closed. The bare `--staged` CLI without the flag checks the
  strict keys only.
- `forbidden_attribution` is checked in every file, including the
  identity-document exemptions.
- `commit-clean.sh` and `.githooks/pre-commit` use
  `git merge-base origin/main HEAD` as the episodic base. When that fails they
  use `HEAD` and print `warning: origin/main unavailable; episodic append-only
  base is HEAD (CI re-checks against the merge base)` to stderr. With no `HEAD`
  they skip only the episodic gate, with a similar warning.
- CI checks `OPENCLAW_VERBOTEN_LITERALS_CONTENT` inside the shell step. A
  step's own `env` is not visible to its `if:`, so the earlier `if:` never ran
  the provisioning step.
- `repo_hygiene.py` leaves the path-fragment keys to
  `scan_agent_private_surface()`, which carries `TOPOLOGY_TOKEN_EXCEPTIONS`.
  The staged CLI, which has no such list, exempts exactly
  `.agent/memory/path_hygiene.py` from the path-fragment keys only; every other
  key still applies to that file. The earlier open item is resolved.
- Registry grammar in the shared gate: a full-line `#` is a comment. An
  unquoted value ends at a `#` that follows whitespace. A `#` with no
  whitespace before it is part of the value. `key="..."` stores a value that
  contains a space followed by `#`; inside the quotes `\"` is a quote and `\\` is a backslash.

## What already runs

`.githooks/pre-commit` dispatches `scripts/hooks/run_gates.sh`:

| Gate | What it blocks |
| --- | --- |
| `repo-hygiene` | Absolute personal home paths on macOS, Linux, and Windows; full RFC1918, loopback, ULA, and CGNAT addresses; exact fragments loaded from the local registry |
| `private-literal` | Registry literals in the full staged blob of every staged path; reports `<path>:<line>` only |
| `memory-records` | Shape of `.agent/memory` candidate records |
| `episodic-append-only` | Rewrites of historical JSONL rows |
| `lan-topology` | Optional earlier exit for the same address classes. Currently absent: `scripts/hooks/no_committed_lan_topology.py` does not exist in this repo, and `.githooks/pre-commit` skips the gate silently |
| markdownlint | Line length and markdown structure |

CI runs `python3 scripts/review/repo_hygiene.py .` on the same checker. The
checker is Perpetua-Tools only (`repo_hygiene_core.py`); orama-system has its
own, separate `scripts/review/repo_hygiene.py`, so the two are not one checker.
`scan_private_verboten_literals()` reports
`private verboten literal in tracked file: <path>:<line>` and never prints the
matched value.

## Why a clean hygiene run is not enough

1. `scripts/git/commit-clean.sh` builds the commit with `git commit-tree`.
   It does not run `.githooks/pre-commit`. A later manual hygiene run cannot
   pull a commit back off GitHub.
2. The registry is `.verboten-literals.local` at the OpenClaw workspace root
   (the directory that contains `orama-system/`), or the file named by
   `OPENCLAW_VERBOTEN_LITERALS`. It is gitignored. If that file is missing,
   the fragment lists are empty and the scan passes. An unreadable file
   (`OSError`) also returns an empty list, so it fails open the same way.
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
6. On the operator machine, every commit fails if the registry file is
   absent, unreadable, or lacks the required keys, including a commit that
   does not touch `.agent/`. CI may still no-op when the secret is unset.
   How the code recognizes "the operator machine" is an open operator
   decision in the plan; it must not be inferred from `GITHUB_ACTIONS` alone,
   because cloud and agent sandboxes also leave it unset.
7. Do not hand-edit `.agent/memory/semantic/LESSONS.md` or rewrite historical
   JSONL rows. Teach or supersede through `learn.py` / `graduate.py`.

## Local registry (operator machine only)

File: `<openclaw-workspace>/.verboten-literals.local`

Confirm `git check-ignore -v .verboten-literals.local` reports the ignore
when that file sits inside this repo. Do not `git add` it.

Add two lines. Type the real values. Do not paste them into chat, a commit,
or a pull request. Do not commit a copy of the file.

```text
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
`OPENCLAW_VERBOTEN_LITERALS_CONTENT_2026_12` to the same contents so CI matches
the operator machine. That is the reviewed list: when it is set, the
"Provision verboten-literals for CI" step in `.github/workflows/ci.yml`
enforces it and nothing else. The unsuffixed `OPENCLAW_VERBOTEN_LITERALS_CONTENT`
is only the fallback, used when the reviewed secret is absent; entries that
exist only there are not enforced and appear as warnings from the advisory step
("Private literals only in the previous list"). Updating only the unsuffixed
secret therefore leaves CI enforcing the old reviewed list.

Set the secret from the allowlist-filtered contents, the same keys the CI
`keep_keys()` step keeps, so no other line of the local file (for example an
API key) leaves the machine. Run it from the repository, with the registry path
in `REGISTRY`, and do not print the output:

```bash
grep -E '^[[:space:]]*(#|(forbidden_attribution|verboten_word|private_phone|owner_gmail|owner_name|local_path_fragment|local_workspace_fragment|verboten_path_fragment)[[:space:]]*=)' "$REGISTRY" \
  | gh secret set OPENCLAW_VERBOTEN_LITERALS_CONTENT_2026_12
```

Local enforcement does not depend on either secret. Leave the unsuffixed secret
as it is until the advisory step reports no extra hits, then retire it.

## Code the local agent implements

Orama-system owns the planned stdlib module `scripts/git/private_literal_gate.py`
and its entry in `scripts/git/guard-sync-manifest.sh`. Orama's checker, CI
secret provisioning and real commit-helper test land there first. PT then
stacks its implementation on #535, targeting `main`, and syncs the module
and helper byte-identically. Use the [implementation plan](../plans/2026-12-08-private-literal-gate.plan.md)
for repository-specific files and acceptance cases.

### 1. Load `verboten_word`

In the canonical module called by PT’s `scripts/review/repo_hygiene_core.py`:

- Read `verboten_word` through `private_literal_values()`.
- Compile each value as a whole-word, case-insensitive pattern.
- Run that scan from `scan_private_verboten_literals()` across every tracked
  file, and from `scan_agent_private_surface()` for `.agent/` files.
- On a hit, report `private verboten literal in tracked file: <path>:<line>`.
  Do not include the value. That line number is new. The function today
  reports the path only.

Scan the index, not the worktree. `scan_private_verboten_literals()` currently
reads the file on disk. A stem staged in the index and then deleted from the
worktree would pass and still be committed. At commit time, scan the full
staged blob (`git show :<path>`, the bytes `commit-tree` will record) of every
staged path, not only the added lines. CI has an empty index and keeps the
whole-tracked-file worktree scan.

### 2. Fail closed locally

When the registry file is missing, fail the scan for every commit, not only
commits that change `.agent/`. A machine stem in any other tracked file must
not pass just because the registry is empty.

- On the operator machine, exit non-zero with "private literal registry
  missing" when the registry is missing, unreadable, or lacks the required
  keys. Set the explicit marker in any one of three ways: run
  `bash scripts/git/install-local-hooks.sh --operator-machine` (supported once
  the canonical installer is synced from orama-system), run the equivalent
  `git config --global openclaw.privateLiteralsRequired true`, or export
  `OPENCLAW_PRIVATE_LITERALS_REQUIRED=1`. The installer flag only writes the
  Git config key.
- Without the marker, run the scan with whatever registry exists and report
  its status. CI and cloud agents stay no-op when no registry is provisioned.
- Print a status line that reveals no contents: `private-literal registry:
  configured (<n> keys)`, `missing`, `empty`, or `not provisioned (CI)`. A
  green check must be able to tell a configured scan from an empty one.

### 3. Call the gates from `commit-clean.sh`

`commit-clean.sh` uses `set -u` and the name `repo_root`. It does not define
`REPO_ROOT` or `BASE`. Assign the base, then run every pre-commit check
before `git commit-tree`. Markdown lint is a separate script, not a
`run_gates.sh` name. `script-mode` is a gate.

`commit-clean.sh`, `check_markdown_lint.sh`, and `verify-staged-for-commit.sh`
are orama-canonical, byte-identical copies listed in orama-system
`scripts/git/guard-sync-manifest.sh`. Land this change in orama-system first,
then run `bash ../orama-system/scripts/git/sync-attribution-guard-scripts.sh .`
(CLAUDE.md section 6). Never hand-edit the copy here. orama has no
`scripts/hooks/run_gates.sh`, so guard each call in the shared script, for
example `[[ -x "$repo_root/scripts/hooks/run_gates.sh" ]]`, so orama's
`commit_clean_test.sh` and PT's `verify-git-guards.sh` keep passing.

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
if [[ -f "$repo_root/scripts/hooks/no_committed_lan_topology.py" ]]; then
  bash scripts/hooks/run_gates.sh lan-topology
fi
```

Do not pass `--worktree`. That flag reads the file on disk, which can differ
from the index `commit-tree` records. `check_episodic_append_only.py --index`
reads the staged JSONL blob and compares it to `--base`; `run_gates.sh`
forwards `"$@"` to it. The base rule (merge base, else `HEAD` with a stderr
warning) is in the Status section above.
If any gate exits non-zero, do not create the commit. The address scan already
defaults to the index. Leave that path alone.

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
- Registry status line cases: configured operator, missing, empty, and
  unprovisioned fork CI each print the matching status and no contents.
- Acceptance test: stage a synthetic forbidden value, remove it from the
  worktree only, run the real `scripts/git/commit-clean.sh`. It must refuse,
  leave the branch tip unchanged, and print the path and line but not the
  value. Repeat through the ordinary `.githooks/pre-commit` path, and run the
  staged (`--index`) episodic check with a staged historical-row edit restored
  only in the worktree.
- Update the exact-string path-only assertions in `tests/test_repo_hygiene.py`
  (for example near line 940) when `:<line>` is added.
- Known gaps: the `owner_gmail`, `owner_name`, and `private_phone` keys stay
  as they are unless the operator asks otherwise. A registry value containing
  `#` is no longer truncated.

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

Stage the note first. Then search the staged diff (`git diff --cached`) for a
home path, a drive-letter path other than the `C:\c\` example, an account form
`name/name`, and a dotted octet move (`.N -> .N`). A search before `git add`
does not see the new note. Replace matches with the placeholders in rule 3.
If a scan fails, fix the line and stage it again. Do not weaken the pattern
to make the commit pass.

## Out of scope

Do not restate the scrubbed PR body. Do not force-push a branch to delete a
value that is only in this runbook, because this runbook must not contain
one. Historical rows already on `main` stay append-only. Correct a bad lesson
by superseding it, not by editing the old row in place.
