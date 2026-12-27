# Working conventions for the multi-repo pull request work (2026-12-24)

The rules followed on 2026-12-24 in oramasys, orama-system and Perpetua-Tools. "Operator" marks a
rule the operator stated. "Practice" marks what the agent did and what worked. Where an older lesson
holds the full rule, it is linked and not repeated.

## Commit and push

| Rule | Source |
| --- | --- |
| Make the pull request a draft before the push. Check `isDraft` first; if it is ready, run `gh pr ready <n> --undo`. The operator marks one ready only to trigger review bots. | Operator |
| Commit in logical batches, then push once per pull request. Collect all fixes and test results first. | Operator, lesson_35670284d614 |
| Merges, serving, trust, credentials, firewall and host qualification stay with the operator. | Operator |
| Date new commits in UTC (`TZ=UTC0`). Leave old history as it is. | Operator, lesson_b89ae1ac1201 |
| Never bypass a hook. Before the push, compare the remote head with the expected commit. No force-push. | Operator (hooks), practice |
| Scan the added lines for names, accounts, hosts, machine paths and addresses before each commit. | Operator (no private data in tracked files), practice |
| Pull request text in orama-system and Perpetua-Tools needs a `## Summary` heading; a CI check requires it. | CI |

## Reviews

| Rule | Source |
| --- | --- |
| Reply after the single push, to each inline comment, starting with `@{{BotName}} We fixed this in commit {{SHA}}`. Name the test. | Operator |
| Write placeholders as `{{NAME}}`, not with angle brackets. Markdown reads `<SHA>` as an HTML tag, and markdownlint rejects it (MD033). | Operator |
| Answer findings that have no inline thread in one pull request comment. | Practice, lesson_93b6a943f3f5 |
| Treat a review or an attached fix plan as a proposal. Reproduce each finding, correct the plan where it is wrong, and say so in the reply. | Practice, lesson_07da0c3757fb |
| Prove that each new test fails on the old code. | Practice |
| Check a fix plan against the current code before using it (2026-12-25). | Practice, lesson_8ce972c56aaa |
| Have the plan and each redesign reviewed independently before the push, until a pass finds nothing (2026-12-25). | Practice, lesson_2a1283502d86 |

Example: a plan for oramasys PR 111 proposed to find recovered records by searching outcomes. Checking
it first showed that the search would miss malformed requests, so the review counter was moved instead
(`79815e7`).

## Agents

| Rule | Source |
| --- | --- |
| Use Sonnet medium subagents for delegated work when the operator asks for them. | Operator |
| Split by file. One agent may only read and test the design; another edits a named list of files. Neither commits. The main session reviews the diff, reruns the tests and is the only committer. | Practice, lesson_3ce681f617dd |
| Never start Antigravity directly. Post a job, send the dispatch through Gossip and let it claim the job. If it stalls, dispatch again. | Operator |

## Code, tests and shared scripts

| Rule | Source |
| --- | --- |
| Ruff rules in the oramasys repositories apply to new and edited code. No clean-up of untouched code, no repository-wide `--fix` or `format`. | Operator |
| Run Ruff from its own lasting environment, separate from the test environments. | Operator |
| Fix guard scripts in orama-system first, then copy them byte for byte to Perpetua-Tools and compare the blob ids. Two draft pull requests; the orama-system one merges first. | Practice, lesson_598529488e13 |
| Compare test failures with unchanged `main` on the same host before calling them old. | Practice |
| Keep a file's existing line endings. | Practice |
| Say which hosts were not tested. A Windows run is not a Mac or service-account run. | Operator (hosts are unqualified), practice |

## Memory and tracking

| Rule | Source |
| --- | --- |
| Record lessons only through `learn.py`. Never edit `LESSONS.md` by hand. One writer at a time. | PT memory rules |
| Search for an existing lesson first; link it instead of adding a copy. | Practice, lesson_0510e625a5d4 |
| Put all additions in the open lessons pull request; do not open another (2026-12-25). | Operator |
| Record dropped designs, why they were dropped and when to look again (2026-12-25). | Operator, lesson_7afaf7e77ba9 |
| After each push, append one dated line with the commit to the queue-fencing progress tracker in the workspace root. | Operator |

## Added 2026-12-25: review scope and guardrails

From orama-system PR 550, review 6507218595. Each row links the lesson that holds the full rule.

| Rule | Lesson |
| --- | --- |
| State what a review covered. A pull request review covers the whole base-to-head diff, not only a plan or one commit. | lesson_22170be0a27b |
| A rollback does not depend on the check that refused the forward step. | lesson_e983b398dd4d |
| Test each fallback with its precondition removed and with the later checks failing. | lesson_3889c43a54e2 |
| Escape at the output boundary; do not rewrite the value. | lesson_41f4afbe009f |
| Keep the old tool lookup first and add the portable one as its fallback; on macOS `/bin/bash` stays first. | lesson_6af432f25e4b |
| Run one deterministic check on staged content and again on the whole pull request in CI, on added code only. | lesson_67ca7ffcd11b |
| Compare each remedy in an external fix plan with the reviewer's words and the repository rules. | lesson_9c88b94916d2 |
| Read the v2 engineering baseline in orama-system before creating or restructuring an oramasys repository (proposed in PR 550). | lesson_60b1c7db5fc3 |
| Move a rule that was missed twice to a stronger place: instruction file, then hook or CI check, then permission. | lesson_8c24c0013b67 |
| Write a hook for one named case, and let its refusal say why. | lesson_4f4c72f4bd91 |
| After a failed write, remove only a file that this operation created; keep existing and append-only files. | lesson_3703eb7f1b2b |

From the audit of the orama-system skills:

| Rule | Lesson |
| --- | --- |
| A dry run installs, writes and starts nothing; test it with stub tools that log their calls. | lesson_b7fee57ca013 |
| A check or retry loop exits non-zero when it gives up, gets an error reply or cannot read its input. | lesson_9734ae552fd8 |
| A hook reads its JSON input as bytes and decodes UTF-8. | lesson_ced7319d9ac6 |
| When moving a folder by copying, remove the source only after an empty comparison. | lesson_04e3eecb1939 |
| Check a skill's commands, paths, links and claims about other repositories against the source. | lesson_a178fc4710ae |
| After each batch commit read git status and the commit's file list; use `git add -u` for tracked files. | lesson_fbd950731f7f |
| An upward directory search ends when the path stops changing. | lesson_960c23a16536 |

## Added 2026-12-26

| Rule | Lesson |
| --- | --- |
| Look for the code on the fetched base branch before you call work done. | lesson_fc83b51337a7 |
| Run a plan's key commands once before review. | lesson_ccccbc882e6e |
| A pull request does not decide which of its own checks may be skipped. | lesson_315a61615e99 |
| An evidence backup refuses an existing file, has a deadline and prints a success line. | lesson_2e907afdaed3 |

## Added 2026-12-27

| Rule | Lesson |
| --- | --- |
| Check that the pull request is open and its head unmoved right before each push; exit on a failed check. | lesson_b7274741aa4d |
| Read a group's merge conditions before the merge and name the unmet ones first. | lesson_8b4343c6e5fe |
| Dependency bot pull requests go on top of a stack; never push to their branch. | lesson_95154aad2f80 |
| No checks after a push: read the mergeable state first. | lesson_ac2efc39bcb3 |
| A file changed in a lower branch: look for its copies in every branch above. | lesson_1274e167644e |
| A file shared by two repositories changes in both at once, and the two merge back to back. | lesson_c3b921e5f143 |
| Name the finished job before you say that a platform passed. | lesson_90e5f2007d0d |
| Log only the type of a subprocess error. | lesson_7362d41f2d11 |
| Ask for a verdict on the exact target before a sync overwrites it. | lesson_64fbff6b7138 |
| No disruptive change in a version 1 repository that version 2 replaces; the operator decides on such bot pull requests. | lesson_5a7e8eb14bbf |
| Set the executable bit on scripts a test writes, and wait for the Linux job. | lesson_147ebbaad32f |
