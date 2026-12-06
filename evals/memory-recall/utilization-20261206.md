# Top-one utilization pilot

Two fresh GPT-6.1 Terra Medium sessions answered the same three internal operations questions in the same order. Both were instructed to answer from the supplied context and respond “unknown” when it was insufficient. The control received empty context. The treatment received the first snippet from PT search for each tuned case. Neither received the expected answers or repository access for lookup. Each arm ran once. The held-out cases were excluded.

| Case | Expected fact | Empty context | Top-one context |
| --- | --- | --- | --- |
| 001 | Exact refusal reason | Unknown | Correct refusal |
| 002 | 60-day validity | Unknown | Unknown |
| 003 | Local preflight uses http-local | Unknown | Correct mode |

The control scored 0/3 and the treatment 2/3. The certificate snippet discussed a hostname mismatch and did not supply a lifetime. This small paired run measures answerability for three known tasks. It provides no estimate of open-ended agent performance.

The JSONL records the answer, exact question, lookup query, context fingerprint and binary human-readable grading outcome for each arm. A stale hit means the supplied snippet contains the case's specified stale guidance. The tool clock had one-second resolution. The latency field is the difference of the recorded timestamps converted to milliseconds and excludes retrieval and dispatch. A zero means both readings fell within the same second. Use these timestamps for provenance only.

[Search candidate and case definitions](https://github.com/diazMelgarejo/Perpetua-Tools/tree/b1c21e6fbe16564dbbffda600d9bd09b639c84c8/evals/memory-recall) · [Paired answers](results/utilization-20261206T222729Z.jsonl)
