# Native Windows C5a rehearsal (cleanup / reclaim / resume)

Operator-run only. This is not CI, not dark qualification, and not serving
activation. Perpetua-Tools v1 runs this rehearsal against the v1 queue; it
does not call product v2.

An RTX 3080 Windows 11 host is the intended runner. The cloud agent cannot
execute that host.

## What it proves

Same C5a schedule as the POSIX SIGSTOP test in
`tests/test_l1r_cleanup_runtime_race.py`:

1. Worker claims a queued task.
2. Drain pending embeddings so a frozen process does not hold the SQLite lock.
3. Suspend the worker (`NtSuspendProcess` on Windows, `SIGSTOP` on POSIX).
4. Shift the parent clock past `DEAD`.
5. Manual cleanup **HOLDS** (no release).
6. Same-name and different-name reclaim both **LOST_RACE**.
7. Resume (`NtResumeProcess` / `SIGCONT`).
8. Worker completes and writes an external-effect marker.

The hold is still not an execution fence (L-1r pre-generation).

## Run

From the repository root, using the serving Python that will be qualified:

```text
python docs/next/c5a-windows-native/run_c5a_cleanup_reclaim_resume.py --out <receipt-dir>
```

`--out` must be a new directory. The script refuses to reuse one.

## Receipt

The script writes `receipt.json` with PASS/FAIL fields and no workstation
account names, hostnames, or absolute home paths. Keep unsanitized logs off
the git tree. This receipt is rehearsal evidence, not pin promotion.

A POSIX smoke pass proves the fixture schedule on POSIX. A native Windows
run must produce its own successful receipt before C5a can be credited there.
The 2026-12-16 native Windows receipt and its review are in
[evidence/2026-12-16](evidence/2026-12-16/README.md).
C5a does not qualify C6. The retained Windows C6 service-context run passed
the 150 ms scheduled p95 gate and missed the 60 ms successful-send p95 gate.
Reuse that baseline for the next measured C6 design. For future runs, use
the operator-approved 150 ms target and 200 ms ceiling for native Windows
scheduled p95 and successful-send p95, assessed separately.
[Scheduled p95 decision](../../../.agent/memory/semantic/DECISIONS.md#2026-12-15--c6-native-windows-scheduled-p95-budget-amendment)
[Successful-send p95 decision](../../../.agent/memory/semantic/DECISIONS.md#2026-12-15--c6-native-windows-successful-send-p95-budget-amendment)
[Retained assessment](../../../.agent/memory/working/WIN_MAC_AUTH_RESTORATION_AND_60_DAY_RENEWAL_2026-11-17.md#addendum-12-2026-11-28-c6-service-account-run-executed--assessed)

The same-host C6 replay has its own v2 workload, manifest and operator
final operator decision. Run it separately from this v1 C5a rehearsal.
[Native Windows C6 baseline replay](https://github.com/oramasys/oramasys/blob/972ae8d3fc063e47de68f13c7145a93fd9780b1e/docs/closure/c6-windows-baseline-replay.md)
