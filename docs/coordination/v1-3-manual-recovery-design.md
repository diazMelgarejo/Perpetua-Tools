# Lane 3 design receipt for manual recovery

Frozen numeric and error values live in the sibling
[design-decision packet](v1-3-manual-recovery-decisions.md). That packet does
not change this receipt's operator selections or authorize cutover.

PT owns V1-3 under master rows C2/C5. This draft describes the next private-authority change
for review. Lane 1's service and ledger are present on PT main at `86144db1`. The Lane 1
stack merged through #528 into #527. The next implementation starts with the merged
schema-v2 store, including the private clock high-water mark, the import digest and the
existing generation/version checks. [Lane 1 service](../../src/perpetua/coordination/authority_service.py)
and [ledger](../../src/perpetua/coordination/private_authority.py).

The governing disposition and gates are in the
[pinned Orama plan, sections 4–6](https://github.com/diazMelgarejo/orama-system/blob/61171057e57183ee0e1ca323bd0e8870a5527504/docs/v2/queue-fencing-and-recovery/plan.md#41-v1-perpetua-tools-owns-orama-adapts)
and the [PT pair map](2026-11-29-pr-pair-map-and-merge-order.md).

## Proposed contract and proving tests

| Layer | Current contract and proposed change | Test before implementation |
| --- | --- | --- |
| Persistence | Extend the private ledger under its existing DELETE-mode transaction. Persist holds, reservation recipient and reservation version, retry state, request identity and immutable public receipt alongside audit and outbox. Preserve existing task generations, schema-v2 imports and the clock floor. | Open fresh and migrated stores, interrupt migration and reopen, submit concurrent duplicates, kill a child before and after commit. Check that state, receipt, audit and outbox agree. |
| Contract | Extend the existing mutation owners. A manual recovery request identifies the task, expected acquisition and versions, operation identity and disposition. Compare each fence under the write lock. Scope the request identity to an authorized caller and bind it to the canonical operation and arguments. | Reject stale generation, version, reservation or scope. Replay an identical request after a lost reply and after restart. Return the stored public receipt exactly once per logical mutation. Refuse different arguments with the same identity. |
| Callers | Inventory add, claim, renew, complete, fail and release alongside recovery. The existing local import has its own digest-based replay rule. Document compatibility for old handle-returning clients before changing result shapes. | Drive every mutating entry point and verify its replay/response contract. Prove imports preserve legacy holds and replay the same snapshot safely. Exercise old clients against a migrated store. |
| Transport | Keep the explicitly started authority service as the sole request owner. Extend its closed request validation and authenticate each attempt before lookup or replay. Public receipts omit credentials and private acquisition material. Define how an authorized client recovers its usable handle after a lost claim response before freezing the wire contract. | Reject malformed requests, absent credentials, insufficient scope and replay by another principal. Stop the authority and observe refusal without a second writer. Verify public projection contents separately from private responses. |
| Lifecycle | Preserve retry counters. Invalidate the old acquisition on recovery and advance the affected versions in one transaction. Return the public receipt only after commit. | Resume a paused holder after recovery and reject its mutation. Race renewal against recovery and two operators against the same expected reservation. Require exactly one committed transition. |
| Operations | PT recovery is operator initiated. Keep existing shims through caller migration. Protected cutover depends on L-1b and V1-4. | Rehearse loss of the authority, backup/restore and rollback on POSIX and native Windows before promotion. Retain evidence of each refusal and the tested versions. |

## Recovery decisions

| Disposition | Proposed invariant |
| --- | --- |
| `hold` | Preserve uncertainty and block further dispatch. Unknown external effects and legacy-unverified claims stay held pending reconciliation. |
| `requeue_same_reservation` | Requeue only after evidence permits retry, budget remains, and the expected reservation still names the same recipient. A later claim must independently pass admission. |
| `transfer_reservation` | Require an authorized manual transfer with the exact current reservation version and target recipient. Invalidate the old acquisition. Record the recipient change atomically. |
| `abandon` | Record the authorized terminal decision and preserve the audit. A later duplicate returns the same receipt. An unresolved effect still requires a hold. |

The existing write-boundary clock check refuses backward movement. The operator still owns
the choice between a bounded tolerance and explicit clock reconciliation. Until that decision
is recorded, test the current strict refusal and preservation of the last accepted high-water
mark. Keep the authority dark throughout design and isolated tests. Host qualification,
protected caller migration, and activation are subsequent gates.

## Operator decisions (2026-12-14)

The operator selected **bounded clock tolerance with reconciliation** and
**idempotent recovery of a lost claim response by the same authenticated
caller replaying the original request key**. These choices supersede the
open alternatives above. Keep the current strict backward-clock refusal
and durable quarantine active until both replacement-contract testing and
dark qualification are complete. Serving authorization remains separate.

### Clock reconciliation

- Require an explicit bound in the deployed authority policy. Keep the
  persisted high-water mark nondecreasing and make timestamps used for
  fencing, expiry and retry consistent within each transaction.
- Treat movement beyond the configured bound as a durable quarantine.
  Reconciliation requires authenticated operator evidence. When considering
  an in-bound reading, prove which operations remain safe and whether they
  can issue or renew a usable acquisition before the clock is reconciled.
- Freeze the numeric bound, time source, effective time during tolerance,
  authorized reconciliation operation and audit record before changing the
  write path. Test exact-bound behavior, repeated drift, restarts, stale
  holders, and reconciliation with an untrusted clock.

### Lost claim response

- Preserve the legacy claim route and handle shape. Use a separately
  versioned closed request for same-caller replay. Derive a stable
  principal from authenticated verification, independently of the credential
  string. Authentication and authorization precede any lookup or replay.
- In the existing write transaction, bind caller and key to canonical claim
  arguments and the original private response. An argument mismatch cannot
  mutate state. Before replaying the usable handle, recheck the entire live
  acquisition fence and reject a stale, renewed or displaced handle.
- Keep the usable handle and replay keys out of public receipts, audit
  messages and operator logs. Freeze replay retention and the stable error
  mapping before schema work. Test duplicates across processes and restart,
  after lost replies, with mismatched arguments, and across principals.
  Verify the old client against the migrated store.

The boolean verifier does not yet provide a principal and the current claim
transaction does not persist request identity. Implement those interfaces and
the management policy under the dark authority only after the wire and
storage contracts are complete. Deployment rehearsal and activation still
follow L-1b and V1-4.
