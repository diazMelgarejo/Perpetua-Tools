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
