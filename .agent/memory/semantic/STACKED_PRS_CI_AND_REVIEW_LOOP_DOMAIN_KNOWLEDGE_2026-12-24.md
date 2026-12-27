# Stacked PRs, CI Lanes, Lying Tests, Review Loop - Domain Knowledge (2026-12-24)

Scope: oramasys PRs 107, 109, 114 (merged) and 112, 110, 108, 111 (drafts on 2026-12-24).
SHAs are the originals; the host rewrote the draft stack that day, so see "Stacked drafts".

## What we got wrong first

- Tested the first commit of a split series in a worktree that still held later files: 53 failures.
  Its own exported tree (`git archive` into an empty folder) passed 381 tests. (`5838636`)
- The production fix moved header validation after the transport check. The header-attached test
  mode still patched the body parser, so in that mode the header was validated before the check.
  The full suite in that mode did not test the order. A read-only second-model review found it;
  the authors' own new test supplied its own validator and passed. (8167f4a, f7a6df6, PR 108)
- The same hook first patched only the pytest process. Four subprocess workers parsed headerless
  requests while the run was reported as header mode. (a6d7672)
- New platform-gated tests in the shared suite broke six compatibility jobs although every test
  passed: 3 skipped against an allowance of 1, and 7 against 5. (c8f179c, run 51585131966,
  fixed by 40c9143)
- A Windows rename test would have passed without the write-through flag it was added for. A
  reviewer found it. (fixed in c8f179c, `src/tests/test_private_store.py`)
- A security finding on PR 108 sat unanswered from 2026-12-22 to 2026-12-24 while a batch of
  replies covered other findings. A bot summary comment, edited in place, still said it was open.
  (review comment 5010029744, summary comment 7931994279, fixed by 8167f4a)
- The first fix for a review finding on a retry path was rejected: it could retry when a key had
  changed, not only when the snapshot was stale. It was narrowed. (db5a45d rejected, 4c92318)

## Tests that can lie

- A test mode that injects data must hand it to the public entry point and let production decide
  when to read it. Patching the step under test changes what is being tested. (f7a6df6)
- The new header-mode order test was run on the old harness first and failed there: one validator
  call before the transport refusal where zero was expected. (`test_ic29.py`)
- Prove an ordering rule with an input that fails the test if anything reads it, and count calls on
  the validator that the mode really uses. (`test_envelope.py`, `test_ic29.py`, f7a6df6)
- `monkeypatch` and `conftest.py` hooks do not reach a fresh interpreter. Put the hook in an
  importable module, apply it in every worker, and have each worker assert it took effect. Add a
  negative test where a worker skips the attach and must fail. (a6d7672, `harness.py`)
- `monkeypatch.setattr(..., raising=False)` on a constant hides its rename or removal. Keep the
  default unless a missing attribute is a real, wanted case. (01a28ae)
- Read a test name as a claim. One "databases are created in the work dir" test stops at the first
  stubbed constructor; a second test was added for a whole real cell.
  (`test_revocation_benchmark_harness.py`, ec161ad)
- A test that counts calls to a patched stdlib function depends on the Python version. CPython 3.12
  on Windows calls `os.lstat` inside `isjunction`; tests passed elsewhere and failed there.
  (cd54c24, test-only)
- Green on one OS is not green on another. A restore test passed locally and failed only on Linux
  jobs because it did not set mode 0600. (7a6dd76)
- An assertion inside a worker thread cannot fail the test. Collect results and compare them in the
  main thread, then prove it once with a deliberately wrong worker. (oramasys `79815e7`)

## CI lanes and skips

- A lane with a skip allowance counts every skip, whatever the reason. A new `skipif` in a shared
  suite spends the budget of every lane that collects it. (run 51585131966; see also
  lesson_48fe0b72eceb and lesson_5bfa7d518bcc)
- Keep OS-only tests in a directory that only that OS job collects (`tests/windows`). The allowance
  stayed unchanged and the oracle workflow passed afterwards. (40c9143, run 51585812352 on bed74e7)
- When a lane cannot run a test at all, deselect it by node id in the workflow with a comment that
  names the workflow that does run it. Do not raise the budget. (15a3316)
- When a skipped test only checks your harness, give it a stand-in dependency so it runs
  everywhere. (c602f84)
- A required-mode variable turns "dependency missing" into a failure in the one job that must run
  the test (`C3C_REQUIRE_IC29=1`, `.github/workflows/c3c-header-candidate.yml`).
- A workflow that selects with `-k` omits a new test whose name does not match, with no warning.
  One test was renamed to match the `windows_sidecar` selector. (47720c7,
  `.github/workflows/windows-private-store.yml`)
- A drift guard that compares `main` with a frozen artifact refused every PR that touched a
  trigger path. The fix skips only the pull-request rehearsal, only on a confirmed refusal, and
  warns that this is not a pass and not evidence. Evidence mode is unchanged. (b3589a8)
- "Confirmed" means exit code and printed verdict agree. Exit 1 alone can be a crash. (b3589a8)
- Read the failing step before changing code. One oracle job failed on an HTTP 403 while cloning a
  dependency; attempt 2 of the same run passed. (PR 108, run 51565266751, job 159370186686)

## Stacked drafts

- After the bottom PR merged into `main` with a merge commit, the next PR showed a conflict. Its
  head and `main` had two merge bases (3cfe018 and 302ccd8). Merging `main` into it changed no
  file (diff a91fcf7..561bdfe is empty). It was then carried up each branch. (561bdfe, b1f8a6a)
- A fix already merged to `main` (the lint settings) reached a draft by merging `main` in, not by
  fixing it twice. (70a3a99, PR 114)
- Upper PR bases here were the lower branches, and CI still ran: check the workflow's branch filter
  before choosing bases (lesson_551f8328531f).
- At 12:50 UTC the stack was rewritten on the host: PR 108 shows a `head_ref_force_pushed` event,
  the new commits are web-flow commits with `verified=true`, and merge commits are gone. The top
  tree was identical (tree 34beb67). Cited SHAs left the branches: 8167f4a now has the twin 51fdc5a,
  and f7a6df6 has 2c01914. Judge content by tree or diff, not SHA (lesson_a6ff453b31a8).
- Already covered elsewhere and not repeated here: carry lower fixes upward (lesson_1b7659a17ce7),
  retarget before deleting a base (lesson_53c9cef30ee8), expected-head push
  (lesson_129c8d545b61), one push per round (lesson_35670284d614).

## Review loop

- Give the second-model reviewer: read-only rules, the diff range, the intended rule, a list of
  failure shapes to hunt, a finding format with a concrete sequence, and a closed verdict set. Ask
  what it could not check. Do not give your conclusion. (prompt for f7a6df6's review, PR 108)
- "Tests that would pass without the fix" is a productive thing to ask for. (same prompt)
- The reviewers did not run tests. Their verdict is reading evidence; run the tests yourself
  (lesson_0243b49fd5d0).
- A review names a commit. One rejection was partly about a fix that was not an ancestor of the
  reviewed commit (db5a45d vs c14f36f). Check ancestry before reading a finding as open.
- Recheck a fix narrowly (lesson_5537a6a2cbeb). When the last commit was not re-reviewed, say so.
  On PR 108, 48b9b13 was recorded as not re-reviewed after two rejections.
- Summary and security comments from bots are edited in place. Their creation date is old while
  their content is current. Search their bodies for "still open" or "stays open", and list findings
  that have no reply from us, after each push (extends lesson_93b6a943f3f5).

## Lint adoption

- Start with a short explicit rule list: `E4`, `E7`, `E9`, `F`, `B`, with `B` off in tests, no
  formatter and no CI gate. Fix findings in their own PR. (e7c8d0b, c11a22c, 629eef9, PR 114)
- A file that is byte-pinned and shared across repos gets a per-file ignore, not an autofix.
  (`pyproject.toml`, `src/tests/interop/c2_slice2_probe.py`)
- Some "lint" fixes change behavior (exception causes, `zip(strict=True)`), so compare test results
  with and without. PR 114 reports the same Windows results, including the same failures as `main`.

## Worked examples

Attach at the entry point and let the service order the checks (trimmed from `harness.py`):

```python
def submit(self, body, *, transport, header=None, header_validator=None):
    header, header_validator = fresh(body, header, header_validator)
    submitting.active = True  # tells the parser patch to stay out of the way
    try:
        return original_submit(self, body, transport=transport, header=header,
                               header_validator=header_validator)
    finally:
        submitting.active = False
```

An input that proves "not read before authentication" (from `test_envelope.py`):

```python
class _UntouchableHeader(Mapping[str, object]):
    def __getitem__(self, key: str) -> object:
        raise AssertionError("header read")

    def __iter__(self) -> Iterator[str]:
        raise AssertionError("header read")

    def __len__(self) -> int:
        raise AssertionError("header read")
```

Skip only on an agreed refusal (shape of b3589a8, `final-producers-effect.yml`):

```bash
case "$drift_status:$permitted" in
  0:true)  mode=rehearsal ;;
  1:false) echo '::warning::Rehearsal skipped. Not a pass, not evidence.' ;;
  *)       echo '::error::Inconsistent drift verdict'; exit 1 ;;
esac
```

## Commit twins after the rewrite

The four documents dated 2026-12-24 cite the original commits. These left the branches when the
stack was rewritten. Twins were matched by commit subject.

| Original | Rewritten | Subject |
| --- | --- | --- |
| 01a28ae | fc21cfb | test(revocation-cache): fail when the patched lock wait constant is missing |
| 049f715 | b5a8081 | test(private-store): refuse every unsafe sidecar that comes back |
| 0d43216 | ef17970 | fix(private-store): retry a briefly denied sidecar lstat and name a missing identity |
| 15a3316 | 8e47e09 | ci(p0): deselect the IC-29 runner in the compatibility oracle cells |
| 20e5858 | 2a859cb | test(c3c): give Windows workers SYSTEMROOT so header mode can load Core |
| 30a3808 | fbdb440 | fix(controller): store a detached immutable snapshot of the validated header (IC-29) |
| 3662f98 | af7cb1c | fix(controller): import larger records saved by earlier spool code |
| 3c721ad | 64b186d | fix(controller): verify transport before resolving round projections |
| 3e71e22 | 0c73d60 | docs(c3d): say how an operator restores room in a full spool |
| 40c9143 | cf9e373 | test(private-store): keep the native rename tests with the Windows suite |
| 47720c7 | 53d2f61 | test(private-store): select the unreadable sidecar status test in Windows CI |
| 48b9b13 | 7a63d0a | docs(c3c): record the drain failure tests and receipts |
| 4c92318 | 67951af | fix(revocation): retry a replaced snapshot only when the old one was stale |
| 5070b14 | 291fead | fix(controller): contain resolver failures and malformed spool records (IC-25, IC-28) |
| 539dfeb | 8dd752a | docs(closure): record operator approval of the cache queue design |
| 561bdfe | none | merge: main with #109 into #112 |
| 5809d01 | 0fee262 | fix(controller): refuse a refusal spool folder that is not private |
| 5cb4dfc | 0cbfd8b | perf(revocation): queue same-process cache access instead of polling SQLite |
| 70a3a99 | none | merge: bring main into #111 for the Ruff fixes from #114 |
| 75384ba | bb3652f | fix(private-store): do not refuse a sidecar that a closing peer deleted |
| 755c8b1 | d39f920 | fix(controller): bound the refusal spool drain and set bad files aside |
| 759d59d | 9551ef3 | docs(c6): describe the revocation cache queue for design review |
| 7a6dd76 | de59c66 | test(c3c): make the restored store private as the procedure requires |
| 8167f4a | 51fdc5a | fix(controller): validate the header after the transport |
| 86c8043 | fe65aaa | fix(controller): spool only importable records and list outside the write lock |
| 8a13836 | d538122 | docs(closure): add benchmarks measured with the COMMIT change |
| 8a74423 | c55d84e | fix(scripts): report repository paths with slashes on every OS |
| 8fad85d | 283475a | test(private-store): make the pending-deletion double work on Python 3.13 |
| 93899e6 | 35a3950 | fix(reporting): make the PR summary helpers correct on Windows |
| 9ab08ae | 3a2bf99 | docs(c3c): empty the refusal spool before backup and record the IC-28 decision |
| a4ac758 | 10f8a0d | fix(controller): keep importing long operation names and test drain failures |
| a582413 | 92ab93c | fix(private-store): confirm passing sidecar checks and refuse hard links |
| a5ffb57 | 250e596 | test(revocation): check callers queue together without a time ceiling |
| a6d7672 | e321436 | test(c3c): headers in subprocess workers, bounded children, tighter topology scan |
| a91fcf7 | 612be66 | docs(c3d): stop when the read-only open itself fails under REFUSE |
| ac0847d | 5df4d1c | fix(controller): report a record without a round id as a failed resolution |
| b1f8a6a | 86aaff9 | test(private-store): drop an unused import |
| b3589a8 | c32f38c | ci(effect): skip the PR rehearsal when the frozen consumer has drifted |
| b3edd94 | 48e2011 | fix(controller): bind spooled refusal records to their store id (IC-25) |
| b487988 | 30bc47e | fix(controller): give a spooled refusal its name durably on Windows |
| b7a0c11 | 9706e74 | test: run the process-kill recovery tests on Windows |
| ba0c53e | a5aff39 | test: state what Windows cannot do instead of failing |
| bed74e7 | 43c37d1 | docs(c3c): record the operator decision on the spool limit |
| c14f36f | 85dd10d | fix(revocation-cache): ask SQLite only for the remaining wait before BEGIN and the read |
| c602f84 | 01ea07e | test(c3c): run the header-mode harness tests without a real Core validator |
| c8f179c | 227ddcd | test(private-store): prove the write-through flag and state its limits |
| c96db61 | b0ea333 | docs(c3c): state exactly what the round refusal codes reveal |
| cd38888 | f9cf45e | test(controller): prove archiving rejected files restores spool room |
| cd54c24 | ed03772 | test(private-store): keep Python 3.12's junction probe out of the lstat count |
| db5a45d | 1f345be | fix(revocation): retry when a snapshot that failed preparation was replaced |
| e20c7e1 | a261d84 | docs(c3d): check the spool folders before the drain command opens the store |
| eab9f77 | d6eb80d | fix(controller): refuse an operator drain when the rejected folder is unsafe |
| f1e7107 | 660a210 | test(windows): delete a sidecar during the real security lookups |
| f1f3ab1 | b3427f7 | fix(controller): cap the refusal spool at 10,000 entries |
| f67e924 | 6f681f0 | test: run the shell-script tests with Git's bash on Windows |
| f7a6df6 | 2c01914 | test(controller): run header mode through the real check order |
| ff60fab | 76e0e72 | fix(revocation): never verify a snapshot under the cache lock |

## Checklist

- Does the test mode enter where production enters? Which step did the harness take over?
- Do child processes get the same hook, and do they assert it?
- Would the new test fail with the fix removed? Run it on the old code and keep the output.
- Does the new test skip in any lane with a skip allowance? Does any `-k` selector omit it?
- Is a red job a code failure? Read the failing step first.
- After a lower PR merges: how many merge bases does each upper head have?
- Before replying "fixed": which findings have no reply, including edited bot summaries?
- After a host-side rebase: same top tree? Which cited SHAs need twins?

## Not proven / open

- The rewrite ran under the operator's account on the host. The exact button is not established.
  The rewritten commits show `verified=true`;
  lesson_6e1ac33939f5 says a server-side stack rebase makes unsigned commits. Not tested here.
- CI on the rewritten heads of PRs 108 and 111 passed (28 passed each, the rest skipped).
- PRs 112, 110, 108 and 111 are drafts. Neither host is qualified.
- Not tested: whether squash merging the bottom PR would behave differently. It was not used.

## Added 2026-12-27: native stacks, paired repositories and tool checks

Sources: Perpetua-Tools 546 and 548, orama-system 551 and 553, AlphaClaw 37, 43, 44 and 45.

### Landing a stack

- A native GitHub stack merges everything below the chosen pull request into its trunk
  (`lesson_dd063b7b88d0`). GitHub refuses a base change until the stack is dissolved
  (`lesson_ad77b2d655fd`).
- Local merges in order, one push of the target branch, and GitHub marks each pull request merged
  (`lesson_4229480ebff6`).
- A conflict stops the checks without a red mark (`lesson_ac2efc39bcb3`).

### CI on stacked pull requests

- No secret for steps that run stacked code, and new checks when the base becomes `main`
  (`lesson_13fa4e5f3995`).
- The job that writes comments runs no pull request code (`lesson_eead27c71721`).
- A file shared by two repositories is compared with the partner branch (`lesson_c3b921e5f143`).

### Tools that check or change files

- Two tracked names, one file: `lesson_0f62c603214c`. Proof that a scan ran:
  `lesson_6e0abecc0c09`. Emulated volumes in tests: `lesson_57fca9b19959`.
- Final slash of a version folder: `lesson_4d3bd2562c23`.
- Unconfirmed cleanup of a child process: `lesson_c13a3d75c2dd`. Command lines in error text:
  `lesson_7362d41f2d11`.
- Verdict on the exact sync target: `lesson_64fbff6b7138`.

### Dropped designs

| Design | Why it was dropped | Look again if |
| --- | --- | --- |
| Merge the AlphaClaw stack on GitHub | Its trunk was `main`, not the integration branch | The stack's lowest pull request targets the right branch |
| Fail the stranded-work check on any extra scanner output | The scanner always prints header lines | The scanner gets a machine-readable mode |
| Test name collisions with a bare exclusive `open` | It never runs the project's code | Never |
| Put the full error text in the launch error | It can show the command line and a prompt | Never in a logged message |

### Open

- No caller of `win_exec` retries an unconfirmed cleanup; each one only shows the message.
- 546, 548 and 553 have no macOS job, so macOS is untested for them.
- AlphaClaw 43 was merged before its live run and before Perpetua-Tools 547, its replacement.
- 546, 548 and 553 were still drafts when this was written.
