# Cross-repository lesson index

Start here when resuming a Perpetua-Tools or legacy Orama task. PT semantic memory
stores searchable rules. Historical records and operational detail remain in
their owning repositories. Check the live revision before relying on any receipt.

| Topic | Open first | How to use it |
| --- | --- | --- |
| PT historical decisions and fixes | [PT lessons](../LESSONS.md), [raw lesson archive](../archive/2026-07-03-agent-lessons-raw.md), [PT semantic lessons](../../.agent/memory/semantic/LESSONS.md) | Prefer the accepted replacement when a rule was superseded. Follow evidence links and preserve original ledger bytes. |
| Orama history and operational context | [Orama lessons at the reviewed head](https://github.com/diazMelgarejo/orama-system/blob/05ac7963735f018e3907d0f97c9d09a96cfa4460/docs/LESSONS.md), [Orama semantic memory](https://github.com/diazMelgarejo/orama-system/blob/05ac7963735f018e3907d0f97c9d09a96cfa4460/.agent/memory/semantic/LESSONS.md) | Search both surfaces for earlier fixes, why they worked and where qualifications ended. Verify newer rules at the current head. |
| Contracts, migration and handoffs | [Contract migration](https://github.com/diazMelgarejo/orama-system/blob/05ac7963735f018e3907d0f97c9d09a96cfa4460/bin/orama-system/skills/oramasys-method/references/contract-migration.md), [PT handoff template](agent-handoff-template.md) | Trace storage, return shape, callers, transport, lifecycle and operations. Separate tests and receipts from operator decisions. |
| Private literals and Git guard ownership | [PT runbook](private-literal-gate.md), [canonical guard manifest](https://github.com/diazMelgarejo/orama-system/blob/05ac7963735f018e3907d0f97c9d09a96cfa4460/scripts/git/guard-sync-manifest.sh) | Reconcile changes in Orama first. Compare exact trees and preserve indexed policy, commit outcomes and operator provisioning boundaries. |
| Aguara | [Scanner reference](https://github.com/diazMelgarejo/orama-system/blob/05ac7963735f018e3907d0f97c9d09a96cfa4460/bin/orama-system/skills/security/references/aguara-scanner-reference-card.md) | Reproduce on the candidate commit with its baselines and the pinned binary. Compare the actual findings and CI result. |
| SQLite, filesystem and host evidence | [Private authority core](private-authority-core-2026-11-22.md), [Windows handoff](../next/windows-dryrun-20261108/HANDOFF.md) | Record the library Python actually loads. Distinguish a local test, real host qualification and operator activation. |
| PRs, replies and publication | [Prior weekly receipt](../../.agent/memory/working/WEEKLY_DURABLE_FIXES_2026-11-02_TO_2026-11-05.md) | Re-fetch the PR state. Bind checks, parity and replies to the commits they actually cover. |

This index is a route into the retained sources. It does not claim that every
historical row has been individually reviewed or imported into structured recall.
When adding a missing lesson, cite its source and use the PT memory pipeline.
