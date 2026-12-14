# Round 5 lockstep synthesis and handoff (2026-12-10)

Pair: orama-system #540 (canonical) and Perpetua-Tools #535 (consumer). Merge approval stays with
the operator. Nothing in this note authorizes a merge.

## Inputs and how each was used

| Input | Kept | Dropped or corrected, and why |
| --- | --- | --- |
| v6 Round-5 plan | Two-phase merge contract; private-index `write-tree`; errexit-active case subshell; `cd \|\| exit 1`; split below 499 lines | MERGE_HEAD-only cleanup (would delete a concurrent MERGE_MSG); `[[ -f ]]` read (treats wrong type as absent); `run_case` that dropped per-case scratch, trap and log |
| Operator Round-5 decisions | Refuse mid-run merge-state changes before publication; exit 3 after publication; orama first, then PT; split below 499 | None |
| Reviewed execution plan | Start from live heads; pair-parity gate; linter-native Markdown eligibility; red-on-base verification; per-file merge checks | Relative `GIT_INDEX_FILE` claim: Git resolves it against the worktree root, so v6 was right on that point |

## What landed on orama #540 (`0c72caab..84a683a0`)

Each behaviour commit's new tests were copied onto `0c72caab` and failed there, then passed on the
branch (orchestrator-verified, protocol step 6).

| Commit | Change |
| --- | --- |
| `f1994ac0` | Literal POSIX backslash paths stay scanned; content-free registry metadata errors |
| `1aac1897` | Lexer: incremental command position (scan growth ~4x for 4x input), empty `case`, decoded `shopt` words; `gh` stub call log |
| `50ac6afa` | Harness split into suites under 499 lines; meta-tests for runner, `cd` guard, sorts, exact stdout |
| `2a33ddca` | Private index snapshot before `write-tree`; dry-run contract; `--` after the explicit base |
| `2b7e2f08` | `timeout` treated as a wrapper; acceptance coverage for the hook and installer roots |
| `8d22b91a` | Wire the private-index suite into the parent runner and manifest |
| `0f4cff98` | Every hygiene path rendered through one redactor per run |
| `cde0b9cf` | Markdown gate: linter-native enumeration, processed-set recorder, `extends` from the index |
| `f1ef1942` | One contract-faithful linter stub for every commit-clean suite |
| `84a683a0` | Awkward-path gate test aligned with snapshot enumeration |

Full orama suite on `84a683a0`: 5682 passed; the 4 remaining failures fail identically on the base
(two Markdown gate tests need `node_modules`; two IPv6 loopback tests).

## Perpetua-Tools #535 (consumer)

PT-only commits: one registry snapshot per hygiene run and NUL-safe tracked paths (`d72af507`); every
hygiene path through the run's redactor (`bfe1af2b`); nine provisional lessons from this round.
Canonical guard files are synced from orama `84a683a0` with explicit-target parity before the push.

## Merge-state contract (operator decision, implemented)

Before publication, the presence, type and bytes of MERGE_HEAD, MERGE_MODE and MERGE_MSG are compared
with the snapshot, and a change refuses the commit. After publication each file is removed only if it
is still identical; otherwise the commit SHA is printed and the helper exits 3 with "published <sha>;
merge-state cleanup pending: <files> (do not retry the commit)". No helper lock is used.

Precondition (the operator's, not enforced by the helper): exclusive ownership of the worktree and its
merge state while `scripts/git/commit-clean.sh` runs (see its header comment). The final validation
happens before commit-tree and ref publication, and cleanup reads each merge file separately before
removing it, so a concurrent merge or abort in that window is narrowed, not excluded.

## Residuals and limits

- Bash 3.2 behaviour is guarded statically; no native 3.2 binary was available.
- Markdown walker: names with `\n`, `\r`, U+2028 or U+2029 are routed as escaped static globs; an
  unmeasured combination would surface as a "not linted" notice rather than a refusal.
- Root-run containers cannot exercise permission-based unreadable files; a documented test seam is
  used instead.

## Resume pointers

- Reply to orama roots 4876378470, 4876378491, 4876378501, 4876378520, 4876378533, 4876378551,
  4876378563, 4876378571, 4876378582 and 4876378592, and to PT roots 4878078192, 4878078209 and
  4878078228, with repository-local fixing SHAs. Post one summary comment per PR for review-body
  findings. Correct PT #535's stale "documentation only" description in a comment, because its body
  contains raw HTML that the write path escapes.
- Lessons: `lesson_3ce681f617dd`, `lesson_b7753be142c9`, `lesson_335fa465bf28`,
  `lesson_e4de83e83cb2`, `lesson_cb65e0857392`, `lesson_14fd00970d23`, `lesson_5d9482b5e286`,
  `lesson_93b6a943f3f5`, `lesson_9f8db0af541a`; integration and verification: `lesson_2ba02e7ac7f8`,
  `lesson_a3a01b0a98d6`, `lesson_0278927beb06`, `lesson_ef34b54fcd98` (all provisional).
