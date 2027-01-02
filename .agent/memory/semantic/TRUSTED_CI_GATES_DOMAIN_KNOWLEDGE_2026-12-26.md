# Trusted CI gates for pull requests - domain knowledge (2026-12-26)

From the trusted drift gate in oramasys PR 111 (`756b4b6`, a draft when this was written). The
rules are lessons and are only linked here. GitHub changes: check a fact again before you rely on it.

## The problem

A `pull_request` workflow, its scripts and the modules they import all come from the pull request.
Whatever such a workflow says about its own checks is the pull request's claim
(`lesson_315a61615e99`).

## GitHub facts

Read in GitHub's documentation, changelog or API on 2026-12-26, except where noted.

| Fact | Consequence |
| --- | --- |
| `pull_request_target` takes the workflow and the default checkout from the default branch, whatever the base (since 2025-12-08) | A pull request cannot edit the copy that judges it |
| Public repositories block that event by default since 2026-12-02 | An operator must allow it with an Actions event policy, for one workflow file |
| `workflow_run` jobs do not count for required checks | They cannot be the gate by themselves |
| Success, skipped and neutral pass a required check; a check that never reports blocks | `lesson_768bcd1ab528` |
| Required checks do not look at the workflow or event behind a job name | A pull request may add a job with the same name. **Not tested whether it unblocks the merge** |
| A job that names a missing environment creates it, without protection | `lesson_ed802a2297f9` |
| `/actions/runs/<id>/approvals` lists who approved or rejected which environment | Evidence for one run only |
| Administrators can bypass environment protection unless that is turned off | Turn it off |
| The `edited` activity also fires for a changed description | It would cancel a waiting approval, so leave it out; a retargeted pull request must be closed and reopened |

## Reading a pull request without running it

- Check out the base commit. Fetch `refs/pull/<n>/head` as objects and compare it with the event.
- `git merge-tree --write-tree` gives a tree. Wrap it with `git commit-tree` if a tool needs a commit.
- Compare twice: base with merge, and merge base with head (`lesson_4021fade8960`).
- Use `--no-renames`, or a file moved out of a protected folder is missed. Use
  `--no-replace-objects`, `--no-ext-diff` and `--no-textconv`.
- `.gitattributes` in any folder is protected too: it can change how a checkout writes a file.
- Run Python with `-I` (`lesson_8eb15770e817`) and escape every name (`lesson_cf071ba73896`).

## Dropped designs

| Design | Why it was dropped | Look again if |
| --- | --- | --- |
| A stronger warning or check inside the pull request's own workflow | It can be edited the same way | Never as the only guard |
| `workflow_run` consumer | Does not count as a required check | An App reports its result |
| Look for a required reviewer before the approval job | Settings can change in between | Never alone; the review history decides |
| Strict up-to-date checks against stale results | Reruns for every change on the base; the second comparison is enough | The gate must judge more than protected files |
| Protect only the checker and its workflow | A later import could leave the list | Approvals for unrelated scripts become a burden |
| A private GitHub App with its own check identity | Hosting and upkeep | The same-name trial fails. Actions can get App tokens without a stored key since 2026-12-18 (preview) |

## Not verified

- Everything on GitHub's side: event policy, environment, approval, required check. The plan's
  section 5 lists the trials to run before the check is required.
- The operator and the agents share one account, so an approval does not prove that a person gave it.
