# Top-one utilization pilot

Two fresh GPT-6.1 Terra Medium sessions answered the same three internal operations questions in the
same order. Both were instructed to answer from the supplied context and respond “unknown” when it
was insufficient. The control received empty context. The treatment received the first snippet from
PT search for each tuned case. Neither received the expected answers or repository access for
lookup. Each arm ran once. The held-out cases were excluded.

| Case | Expected fact | Empty context | Top-one context |
| --- | --- | --- | --- |
| 001 | Exact refusal reason | Unknown | Correct refusal |
| 002 | 60-day validity | Unknown | Unknown |
| 003 | Local preflight uses http-local | Unknown | Correct mode |

The control scored 0/3 and the treatment 2/3. The certificate snippet discussed a hostname mismatch
and did not supply a lifetime. This small paired run measures answerability for three known tasks.
It provides no estimate of open-ended agent performance.

The JSONL records the answer, exact question, lookup query, context fingerprint and binary
human-readable grading outcome for each arm. A stale hit means the supplied snippet contains the
case's specified stale guidance. The tool clock had one-second resolution. The latency field is the
difference of the recorded timestamps converted to milliseconds and excludes retrieval and dispatch.
A zero means both readings fell within the same second. Use these timestamps for provenance only.

[Search candidate and case definitions][cases] ·
[Paired answers](results/utilization-20261206T222729Z.jsonl)

## Addendum 2026-12-09: replay against the corrected search

The receipt above is unchanged. Replaying the three top-one lookups at commit `b1c21e6` with the
search code of that commit reproduces every recorded `context_sha256`. Replaying them with the
search fixes from PR #531 changes one context:

| Case | Recorded top-one source | Top-one source after the #531 fixes |
| --- | --- | --- |
| 001 | `semantic/LESSONS.md`, provisional `lesson_9bcf2ac7d3ce` | `semantic/BIAFRA_LOCKSTEP_REMEDIATION_2026-11-17.md` |
| 002 | unchanged | unchanged |
| 003 | unchanged | unchanged |

`lesson_9bcf2ac7d3ce` was already superseded by the accepted `lesson_957217e78f07`. The old index
labelled a superseded row as retired only when the row itself was accepted, so this provisional row
stayed live and ranked first. After the fix it is labelled `[SUPERSEDED]` and ranks after live rows.
The new top-one snippet does not contain the expected refusal, so case 001's treatment pass rests
on a retired row. No supplied snippet contained stale wording under either search.

The treatment score with the corrected search has not been measured. Rerun the pilot with the same
model and protocol after PR #531 merges, and record it as a new receipt before citing a score.

[cases]: https://github.com/diazMelgarejo/Perpetua-Tools/tree/b1c21e6fbe16564dbbffda600d9bd09b639c84c8/evals/memory-recall
