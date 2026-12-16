# V1-3 manual recovery — design-decision packet

Status: **Manual design decisions and proving parameters**. V1-3 stays **manual**.
Perpetua-Tools v1 is
sovereign: it does not import, call, or cut over to oramasys/product v2. This
packet does not authorize automatic recovery or serving activation. The live
private-authority write path remains the strict backward-clock refusal plus
durable quarantine already on `main`.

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

## Recorded decisions and proving parameters

| Decision | Frozen value | Rationale |
| --- | --- | --- |
| Live write-path clock tolerance | `0` seconds (`LIVE_WRITE_PATH_CLOCK_TOLERANCE_SECONDS`) | Matches `_advance_clock`. Last accepted high-water is preserved. |
| Replacement bound | `5.0` seconds (`REPLACEMENT_CLOCK_TOLERANCE_SECONDS`) | Seth, 2026-12-15: replacement contract is 5 seconds, not 2.0. Not applied to `Authority._advance_clock` until dark qualification. Live writes stay at zero. |
| Clock source | Timezone-aware UTC Unix seconds: `datetime.now(timezone.utc).timestamp()`, sampled **inside** `BEGIN IMMEDIATE` | Same source as `_utc_now`. |
| Effective time | Nondecreasing persisted `high_water`. An in-bound sample does **not** lower it; fencing timestamps use `high_water`. | A behind reading cannot mint a fresher acquisition timestamp. |
| In-bound operations | Only complete, fail, release, and recover may proceed using effective=`high_water`. A held ledger refuses add, claim, renew, and every other mutation outside that set. | Conservative set already defined in this packet (merged PT #539) and in the design receipt: prove which operations remain safe and whether they can issue or renew a usable acquisition before reconcile. Encoded as `fence_preserving_only` / `in_bound_mutation_allowed`. |
| Beyond-bound / quarantined | Durable quarantine; mutations remain refused after restart. | Live behavior; replacement must not weaken this until qualification. |
| Reconciliation authority | Principal with scope `authority:reconcile`, a reviewed incident ID, and matching evidence. | Authenticated operator evidence. |
| Principal-bearing verifier | `VerifiedPrincipal`; `principal_id` must not equal the credential string. Boolean `True` is not a principal. | Live service still uses the boolean shim. |
| Replay eligibility | **Live-fence bound** (no calendar cutoff in the proving store). Replay is valid only while the live acquisition fence still matches under the write lock. | Recorded in `.agent/memory/semantic/LESSONS.md` (`lesson_430b2aff1910`): bind principal, request key and canonical arguments, and recheck the live fence before returning a usable handle. No numeric days/hours found. The superseded `lesson_86e1647a2ac1` rationale still said retention was open; the superseding lesson replaces that with fence recheck. |
| Replay identity | `(principal_id, request_key)` bound to operation + argument digest. | Argument mismatch does not mutate. Another principal cannot replay. |
| Stale-holder error | `StaleHolder` / `stale_holder` / 409 / not retryable. **Not wired on live handle routes.** | See table below. |
| Public receipt | Redacted; omits credentials, handles, request keys. | Same redaction as the live outbox. |
| Four dispositions | `hold`, `requeue_same_reservation`, `transfer_reservation`, `abandon`. Operator-initiated only. | No automatic disposition from heartbeat silence. |
| Product-v2 mixing | Forbidden. Ledger “schema family 2” is a SQLite user_version, not oramasys v2. | Standing rule 2026-12-15: v1 never calls v2. |

## In-bound citation

Quoted from [`v1-3-manual-recovery-design.md`](v1-3-manual-recovery-design.md)
(operator 2026-12-14 clock-reconciliation section):

> Treat movement beyond the configured bound as a durable quarantine.
> Reconciliation requires authenticated operator evidence. When considering
> an in-bound reading, prove which operations remain safe and whether they
> can issue or renew a usable acquisition before the clock is reconciled.

The conservative answer already recorded in the #539 packet (now on `main`):
only complete, fail, release, and recover are eligible while the hold persists.
The proving store keeps the hold across restart and wall-clock catch-up until
a reconcile-scoped principal records evidence for the current incident.
The operator reads that incident with `inspect_clock_incident` and passes its
ID to `reconcile_clock`. A repeat of the same principal and evidence for an
already committed incident returns that receipt. A later hold receives a new
ID even at the same high-water mark. Escalation to quarantine also replaces
the ID.
The proving store commits a new clock hold before starting business writes.
After reacquiring the DELETE-mode write lock, it rechecks replay identity,
the clock state and the business preconditions. A full SQLite rollback of
the business transaction preserves the committed hold.

## Proving-ledger upgrade and rollback

Drain existing proving writers before opening their ledger with the upgraded
build. The upgrade renames the proving clock and recovery tables in one
transaction and retains existing state and replay records. A pending marker
from the old format gets an incident ID. The old writer's startup check and
write queries require the original table names.

For a rollback rehearsal, keep the upgraded ledger and its evidence sealed
and use a separate disposable ledger with the older build. Reopen the original
ledger with a compatible build to continue the current incident. A code
rollback never authorizes copying a pre-upgrade ledger over the current one
or restoring table aliases. Keep the receipt and record which build and
ledger were used.

## Replay retention search

Searched PT `.agent/memory` semantic (`LESSONS.md`, `lessons.jsonl`,
`DECISIONS.md`), working (`2026-12-13-14-durable-lessons-and-evidence.md`,
`WORKSPACE.md`, `REVIEW_QUEUE.md`), episodic `AGENT_LEARNINGS.jsonl`, and
candidates/graduated `86e1647a2ac1.json`, `f8d79e697a0c.json`,
`430b2aff1910.json`. **No calendar window (24h / 7d / 30d) is recorded.**

Quote from `.agent/memory/semantic/LESSONS.md` (`lesson_430b2aff1910`):

> Bind replay to the stable principal, original request key and canonical
> arguments, and recheck the live acquisition fence under the write lock
> before returning a usable handle.

That rule bounds replay eligibility. The proving store has no calendar cutoff.
The production retention and purge policy for inactive request records remains
open. The 7-day proving default from #539 is withdrawn.

## `stale_holder` mapping (explanation only; live routes unchanged)

Live handle routes keep `Conflict` / `code=conflict` / message
`stale acquisition`. The proving recovery/replay path already uses
`stale_holder`. This table is what would switch, and why, **without**
changing live code.

| Route / event | Today | Would return `stale_holder` when | Why |
| --- | --- | --- | --- |
| `POST /authority/claim` (first mutation) | `conflict` if not claimable (`task is not claimable`) | Not a fence miss of an existing holder; stay `conflict` | Absence of a queued task is not a stale holder. |
| Same-caller claim replay (proving path) | proving: stored handle or `stale_holder` | Live fence (claim_id, generation, version, incarnation, claimed_at, state) no longer matches the stored handle | Lost-reply recovery must not return a displaced handle. |
| Cross-principal replay of the same key | proving: `forbidden` | Stay `forbidden`, not `stale_holder` | Different caller, not a fence miss. |
| Argument mismatch on the same key | proving: `conflict` (`request identity is bound to different arguments`) | Stay `conflict` | Binding collision, not a stale holder. |
| `POST /authority/renew` | `conflict` / `stale acquisition` | Expected handle fields no longer match the live claimed row | Fence miss of the current holder. **Not switched live.** |
| `POST /authority/complete` | `conflict` / `stale acquisition` | Same fence miss | **Not switched live.** |
| `POST /authority/fail` | `conflict` / `stale acquisition` | Same fence miss | **Not switched live.** |
| `POST /authority/release` | `conflict` / `stale acquisition` | Same fence miss | **Not switched live.** |
| Manual `recover` (proving path) | `stale_holder` | Expected generation, version, reservation recipient/version do not match | Operator recovery compared the wrong fence. |
| Add / duplicate task | `conflict` (`task already exists`) | Stay `conflict` | Not a holder fence. |

## Pending decisions and gates

| Item | Status |
| --- | --- |
| Reconcile principal source beyond verifier + `authority:reconcile` | Open |
| Switching live handle routes from `conflict` to `stale_holder` | Deferred; table above only |
| Testing and dark qualification of the 5s replacement bound | Held. Live tolerance remains zero until both are complete. |
| Storage retention and purge for inactive request identities | Open. Replay *eligibility* is fence-bound; a calendar purge policy was not found in memory. |

## Discrepancies (design vs live ledger)

| Topic | This packet | Live `Authority` |
| --- | --- | --- |
| Clock tolerance | Replacement bound 5s after qualification | `_advance_clock` has no tolerance; any backward sample quarantines |
| Reconciliation | Operator evidence | No reconcile operation |
| Principal | Principal-bearing verifier | Boolean `True` |
| Request identity | Fence-bound replay | `claim` does not persist request identity |
| Reservations / recover | Four dispositions | No recovery route |
| `clock_regressed` | Specialized unavailable | Not in `ERROR_MAP` / `ERROR_TYPES` |

## What this packet does **not** change

- Live `_advance_clock` and durable quarantine.
- Live boolean verifier and closed request body checks.
- Compatibility shims.
- Production SQLite user_version (ledger family 2).
- Automatic recovery or product-v2 cutover.
