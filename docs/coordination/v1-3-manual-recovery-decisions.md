# V1-3 manual recovery — design-decision packet

Status: **draft freeze for review**. V1-3 stays **manual**. This packet does not
authorize automatic recovery, serving activation, caller cutover, or L-1b/V1-4
promotion. The live private-authority write path remains the strict
backward-clock refusal plus durable quarantine already on `main`.

Companion receipt: [`v1-3-manual-recovery-design.md`](v1-3-manual-recovery-design.md).
Proving module (dark, not routed): `src/perpetua/coordination/manual_recovery_contract.py`.
Live ledger/service: `src/perpetua/coordination/private_authority.py`,
`src/perpetua/coordination/authority_service.py`.

Operator selections already recorded (2026-12-14) and **not reopened** here:

- bounded clock tolerance **with** reconciliation (replacement contract only);
- idempotent recovery of a lost claim response by the **same authenticated
  caller** replaying the original request key.

Until replacement-contract testing **and** dark qualification complete, the
deployed write path keeps tolerance **zero**.

## Frozen values

| Decision | Frozen value | Rationale |
| --- | --- | --- |
| Live write-path clock tolerance | `0` seconds (`LIVE_WRITE_PATH_CLOCK_TOLERANCE_SECONDS`) | Matches `_advance_clock`: any `sampled < high_water` commits `quarantined=1` then raises `ClockRegression`. Preserves the last accepted high-water mark. |
| Proposed replacement bound | `2.0` seconds (`PROPOSED_CLOCK_TOLERANCE_SECONDS`) | **PENDING SETH.** Default for the replacement contract only. NTP-typical bound that still fail-closes on large steps. Not applied to `Authority._advance_clock`. |
| Clock source | Timezone-aware UTC Unix seconds: `datetime.now(timezone.utc).timestamp()`, sampled **inside** `BEGIN IMMEDIATE` | Same source as `_utc_now`. Identity is the sample taken under the write lock, not a caller-supplied `now` on the wire. |
| Effective time | Nondecreasing persisted `high_water`. Equal or forward samples become the new high-water and the transaction's effective time. An in-bound sample (**proposed** bound only) does **not** lower `high_water`; fencing, expiry and retry timestamps in that transaction use **`high_water`**, not the behind sample. | Keeps the floor monotonic. A behind reading cannot mint a fresher acquisition timestamp. |
| In-bound operations (proposed bound) | Fence-preserving mutations (complete, fail, release, recover) may proceed using effective=`high_water`. **New claim or renew of a usable acquisition is refused** until reconciliation. | **PENDING SETH** on the allowed set. Conservative default: do not issue or extend a handle from an untrusted clock. |
| Beyond-bound / already quarantined | Durable quarantine (`quarantined=1` committed before the exception). Mutations remain refused after restart even if the sample later looks forward. | Current live behavior; replacement contract must not weaken this until qualification. |
| Reconciliation authority | Authenticated **operator** principal that holds scope `authority:reconcile`, plus an evidence record (`previous_high_water`, `accepted_high_water`, `evidence_kind`). Workers, claim holders, and write-only callers cannot reconcile. | Matches “authenticated operator evidence.” Serving authorization stays separate. |
| Principal-bearing verifier | `authenticate(credential, scope) -> VerifiedPrincipal`. `principal_id` is derived by the verifier from authenticated identity and **must not** equal the credential string. Boolean `True` is **not** a principal. AuthZ is checked **before** lookup or replay. | Live `AuthorityService` still uses `(credential, scope) -> True`. That shim stays; replay/recovery must not use it. |
| Replay retention window | `604800` seconds (7 days) from the original commit (`REPLAY_RETENTION_SECONDS`) | **PENDING SETH.** Long enough to cover lost replies and process restart; short enough that handles do not linger as a secret. |
| Replay identity | `(principal_id, request_key)` bound to canonical operation name and canonical argument digest. Stored private response may be returned only to that principal, only while the live acquisition fence still matches, and only inside the retention window. | Argument mismatch does not mutate. Another principal cannot replay. |
| Request-key after expiry | Refuse with `invalid_request` (`request identity expired`). Do not mint a second mutation under the same key. | **PENDING SETH** vs allowing a new mutation after expiry. |
| Stale-holder error | Type `StaleHolder` (subclass of `Conflict`); envelope `{status: 409, error: {code: "stale_holder", message, retryable: false}}`. Raised **after** authentication when the live fence (task generation, version, reservation recipient/version, claim id, claimed_at) does not match the request, or when a replay handle was renewed or displaced. | Distinct from generic `conflict` so operators can tell fence failure from “task already exists.” |
| Existing handle routes | Keep `Conflict` / `code=conflict` / message `stale acquisition` on live `renew`/`complete`/`fail`/`release`. | Compatibility shim until a separately versioned recovery/replay route is wired. |
| Public receipt | `{task_id, action, generation, version, disposition, authoritative: false}`. Omits credentials, `claim_id`, incarnation, request keys, and usable handles. | Same redaction rule as the live outbox. |
| Four dispositions | `hold`, `requeue_same_reservation`, `transfer_reservation`, `abandon` as specified in the design receipt. Operator-initiated only. | No automatic disposition from heartbeat silence or worker death. |
| Cutover | Held behind L-1b / V1-4. Dark proving store is not the production schema-v2 ledger. | Explicit non-goal of this packet. |

## PENDING SETH — defaults and alternatives

| Item | Proposed default (this packet) | Alternatives |
| --- | --- | --- |
| Numeric clock bound for the **replacement** contract | `2.0` s | `0` (reconcile-only; any backward sample quarantines, same as live); `1.0` s; `5.0` s |
| Which operations are safe on an in-bound sample | Fence-preserving only; refuse new/renewed acquisitions | Allow all mutations using `high_water` as effective time; refuse **all** mutations until reconcile even when in-bound |
| Replay retention | 7 days | 24 hours; 30 days; until the task is terminal |
| Request-key reuse after retention expiry | Refuse (`invalid_request`) | Allow a new mutation with a new binding; treat as `stale_holder` |
| Reconcile principal source | Verifier-issued `principal_id` plus `authority:reconcile` | Restrict further to a named operator allow-list; bind to POSIX store owner uid |
| When to introduce `stale_holder` on existing handle routes | Recovery/replay routes only; live handle routes keep `conflict` | Replace `conflict` on all fence misses (breaks old clients) |

## Discrepancies (design vs `main` at `0c8049da`)

Recorded rather than guessed. Do not treat the proving module as if these were
already on the live ledger.

| Topic | Design / this packet | Code on `main` |
| --- | --- | --- |
| Clock tolerance | Operator selected a bounded replacement; live path stays 0 until qualification | `_advance_clock` has **no** tolerance field; any backward sample quarantines |
| Reconciliation | Authenticated operator evidence | No reconcile operation. `ClockRegression` is permanent for that store |
| Principal | Principal-bearing verifier | `Verifier = Callable[[Any, str], bool]`; exact `True` admits |
| Request identity / replay | Bind caller + key + canonical args in the write transaction | `claim` does not persist request identity; lost replies cannot recover the handle |
| Reservations | Recovery compares reservation recipient/version | Tasks have no reservation columns |
| Recovery dispositions | Four named operator dispositions | No recovery route on `Authority` or `AuthorityService` |
| `clock_regressed` | Specialized unavailable | `ClockRegression.code = "clock_regressed"` is **not** in `ERROR_MAP` / `ERROR_TYPES` (those maps list the six canonical codes only) |
| Abandoned / held states | `abandon` and `hold` dispositions | Live states: `queued`, `claimed`, `completed`, `failed`, `legacy_unverified` |
| Pair-map “still open” row | 2026-12-14 operator choice supersedes “tolerance vs reconcile” as an open fork | [`2026-11-29-pr-pair-map-and-merge-order.md`](2026-11-29-pr-pair-map-and-merge-order.md) still lists the fork as open |
| Core candidate doc | High-water exists | [`private-authority-core-2026-11-22.md`](private-authority-core-2026-11-22.md) still says time high-water is unimplemented |

## What this packet does **not** change

- Live `_advance_clock` and durable quarantine.
- Live boolean verifier and closed request body checks.
- Compatibility shims (`scripts/agent_coordination*.py` re-exporting
  `orchestrator.coordination.cli`).
- Production schema version (remains 2). The proving store is a separate file
  used only by isolated tests.
- Automatic recovery, heartbeat-driven release, or protected cutover.
