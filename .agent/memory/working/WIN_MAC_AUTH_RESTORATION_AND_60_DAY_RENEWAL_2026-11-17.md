# Win<->Mac auth restoration chronicle — 2026-11-17 (win-cline-20261115)

Timeline of the restoration session; the durable lessons live in
`semantic/LAN_PEER_TLS_AUTH_CHAIN_AND_RENEWAL_V2_DOMAIN_KNOWLEDGE_2026-11-17.md`.

## Timeline (all times local machine clock)

1. **Mac reports cert fixed** (`2026-11-17-mac-action-flush-now-for-win.md`): new leaf
   `4d735f60...` claims "same SANs incl. the previous Mac host", verified by `openssl verify` (chain
   only) + `/health` (no auth). Asks Windows to flush the queued outbox.
2. **Flush attempt** (`flush-outbox --peer --state queued`): 0 delivered, 11 still queued —
   every item: `certificate verify failed: IP address mismatch, certificate is not valid for
   the previous Mac host`. New failure mode: chain now verifies, hostname does not.
3. **SAN probe** (CERT_NONE): served leaf IS `4d735f60...` (CA-signed ✓) but has **NO SAN
   extension at all** — the note's SAN claim was false.
4. **CN-fallback probe**: `server_hostname='orama-mac.local'` (the CN) PASSES full
   verification (pinned CA `ef080f01...` + hostname). Same security level; viable workaround.
5. **Hand-rolled POST** over the CN-verified channel (all 16 non-delivered outbox items):
   TLS passes, but **HTTP 401** on every item.
6. **Token enumeration**: exactly one local token (`ORAMA_CONTROL_PLANE_TOKEN`, 43 chars,
   sha256[:12] `0f61c0c2ad0c`); the Mac portal rejects it (401 with and without; `/health`
   200). Mac's portal rebuild regenerated the inbound token nobody else holds.
7. **CA mystery solved**: `364490e8...` = the ORIGINAL CA, alive at
   `backups/2026-10-28-pre-8443-listener/dot-local/share/oramasys/lan-control-plane/private/ca.crt`
   (+ its key). Live tree `~/.local/share/oramasys/lan-control-plane/` holds the SAME CA
   (pinned 2026-10-25 in `ca-pin.json`) — pubkey-matched `6de7903b...`. The `ef080f01...` CA
   (which the Mac signs with) has NO key on this machine. Convergence decision flips:
   **single CA = `364490e8...`, key custody Windows, peers send CSRs.**
8. **60-day regime coded**: `LEAF_VALIDITY_DAYS` 30→60 in `lan_control_plane_pki.py`
   (+ docstrings) — renewal agreement v2.
9. **Proxy restart**: first relaunch on the uv cpython failed (`cryptography` missing —
   the original process must have had it via env); relaunched on the PT venv python (3.13.14,
   cryptography 50.0.2) — UP, CA unchanged `364490e8...`, listening PID logged.
10. **Live traffic during restart**: a Mac POST hit the new proxy within seconds → 401 (their
    outbound token may have been regenerated too — watch; the shared-token rule covers it).
11. **Leaf not reissued (cause unresolved)**: one-shot `ensure()` → `reused` with ~6d21h
    remaining. The threshold was already crossed: `timedelta.days` is 6 and the check is
    `days < 7`, so flooring does not explain it (pinned by a test on 2026-11-23). Candidates,
    unverified: a stale running revision or the `ensure()` path. The proxy's 6h recheck was
    expected to reissue it; confirm that it did. CA/SAN/Mac-pin unaffected.
12. **Gate checks on the Windows side all PASS**: chain+hostname (IP SAN present),
    `/health` 200, authenticated `/api/peer-inbox` 200 (334 files listed).

## Current state (end of session)

- Windows→Mac: blocked at Mac layer 2 (no SAN) + layer 3 (token). 16 items queued, auto-retry.
- Mac→Windows: TLS fine; their outbound token status uncertain (12:23 POST → 401).
- Windows leaf: 60-day validity coded; auto-reissue imminent; CA unchanged (no re-pin).
- Mac action file delivered to the operator:
  `ultrathink/2026-11-17-MAC-ACTIONS-NOW-3-STEPS-AND-CONVERGENCE.md`
  (1: re-pin shared token; 2: SAN re-issue; 3: CSR → Windows signs under `364490e8` → converge
  → retire `ef080f01`).

## Next actions

- Windows: on Mac completing steps 1–2, run `flush-outbox --peer --state queued`, send the
  byte-exact receipt (assignee mac), acknowledge per file.
- Windows: sign the Mac's CSR when it arrives (60-day, SAN `DNS:orama-mac.local,
  the previous Mac host`); after they serve it, drop the `ef080f01` pin and keep only `364490e8`.
- Both: maintain `TRUST-INVENTORY.md`; stagger renewals; 4 gates per renewal.

## Addendum (same day, later): pull-publish adopted; Mac layers 2+3 PASS

- Mac's 12:37 layer report (`2026-11-17-mac-layer-report-all-gates-green.md`): SAN omission
  OWNED (CSR had it, x509 extfile didn't; `openssl x509 -req` doesn't copy); new leaf
  `1a11ce8c...` WITH IP SAN + 60-day validity (v2 adopted); shared token re-pinned as their
  portal's inbound credential (38-char rebuild token dead); Gate 4 outbound canary2 delivered.
- Mac→Win outbound healthy (drops keep arriving); the 12:23 401 on our portal was their
  inbound-token state during the rebuild window.
- **Convergence decided (operator-confirmed): `364490e8...`, key custody Windows, CSR flow** —
  resolves the contradiction the Mac flagged between the two earlier Windows files.
- **Pull-publish institutionalized:** 4 CANONICAL files + FIX-INDEX self-dropped into the
  Windows portal inbox (verified PRESENT via authenticated GET /api/peer-inbox, 340 files):
  `CANONICAL-FIX-INDEX-for-peer-agents.md`, `CANONICAL-4-GATE-AUTH-CHECKLIST-and-standing-rules.md`,
  `CANONICAL-RENEWAL-AGREEMENT-V2-60-DAY.md`, `CANONICAL-TRUST-INVENTORY.md`. Standing rule 6:
  permanent fixes are PUBLISHED and PULLED; the operator ferries only out-of-band secrets.
- Status line `2026-11-17-win-status-line-convergence-decided-364490e8.md` queued in the
  outbox (portal_port 8443 recorded; first attempt had fallen back to plain 8002 — always
  set `PEER_PORTAL_TLS_ENABLED/PORT` + `PEER_CA_FILE` when dropping).
- Flush still pending: Mac portal UNREACHABLE (~12:45+, WinError 10060, likely mid-restart);
  17 queued items retry automatically; byte-exact receipt follows on delivery.
- GOTCHA added: verify OUR own portal with the `364490e8` public CA
  (`public/orama-lan-ca-PHLab-H2LGBV3.pem`), not the Mac-direction CA file — wrong-CA
  verification fails with "self-signed certificate in chain" and wastes a diagnosis cycle.



## Addendum 2 (2026-11-22): IP migration handled; convergence CSR SIGNED

- Mac migrated from the previous host to the saved discovery host (operator-confirmed). Windows discovery
  updated; queued items retargeted. Their serving leaf still carries SAN .52, so IP-dial
  Gate 2 fails at .51; the CN channel (server_hostname orama-mac.local) is the working
  equal-security path. Their front end is now CADDY on 8443 (backend on the portal's loopback port, 8002).
- **18/18 queued items DELIVERED over the CN channel to .51 - outbox CLEAR** (first full
  Win->Mac delivery). Byte-exact receipt v2 (exactly the 18 rows) delivered.
- The Mac's fresh-discovery 401 on OUR portal was their probe credential: our receiver
  binding verified - joint mode accepting orama shared `0f61c0c2...` AND PT lane
  `f2019d41...`, both 200 from localhost. Their configured credentials match neither.
  Operator-only ferry file written with the VALUES
  (`canonical-fixes/OPERATOR-ONLY-credential-ferry-2026-11-22.md`); the Mac adopts the
  shared token outbound (rule 3).
- **Convergence CSR received (mac8443.csr, file sha256 cea8b0a4...), VERIFIED (CN + SAN
  DNS:orama-mac.local and the saved discovery host, RSA-2048), SIGNED with the 364490e8 CA key:**
  leaf `2e5fdcd0...`, 60-day (2026-11-22 -> 2027-01-21). Delivered to the Mac:
  `mac8443-leaf-364490e8-20261122.pem` + `mac8443-fullchain-364490e8-20261122.pem` + signing
  status + receipt v2 - all four DELIVERED (stored byte counts confirmed by their portal).
- Remaining: Mac installs the leaf in Caddy -> Python Gate 1+2 vs .51 -> both directions
  verify -> we drop the ef080f01 pin, they retire that key; 87-drain reconciliation (their
  side); the migration-plan workstream (fresh/empty first - decision stated) continues.
- GOTCHA: PowerShell wrappers abort on openssl's stderr (informational lines kill the
  chain) - run openssl via python subprocess for reliable capture.


## Addendum 3 (2026-11-22, later): CONVERGENCE COMPLETE - both directions green on standard machinery

- Mac installed the signed convergence leaf; verified from Windows: served leaf on
  the saved discovery host on port 8443 = 2e5fdcd0... (exact match), Gate 1+2 PASS with IP server_hostname and
  the 364490e8 pin; authenticated pull from their portal with the shared token = 200 (358 files).
- Their 18-row ack verified against our raw records: 18 parsed, 0 mismatches. Outbox 46
  delivered / 0 pending. Ack-verification receipt delivered to them (direct POST; their
  portal ok:true, 2884 bytes stored).
- **PEER_CA_SHA256 pin switched ef080f01 -> 364490e8 at USER scope** (durable; profiles
  clean). The machinery fail-closed correctly on the stale pin first ("PEER_CA_FILE does not
  match PEER_CA_SHA256; refusing to trust it (token not sent)") - the pin discipline works.
- **Gate 4 post-convergence proof: pure standard-machinery canary drop -> ok:true,
  received_at present** (2026-11-22-win-convergence-canary.md). No CN fallback, no custom code.
- Final state: ONE CA (364490e8, Windows-held key), ONE pin (User-scope), ONE shared token
  (0f61c0c2...) both directions, 60-day leaves, CSR flow. ef080f01 retired from active use;
  Mac to destroy that key. Open: their 87-drain reconciliation; migration-plan steps 2-5.


## Addendum 4 (2026-11-22, final): pending-task split + Mac focus directive delivered

- Windows leaf auto-reissue VERIFIED: served leaf bb19e06a... (60-day, expires 2027-01-16,
  SAN intact) - the T-7 regime is live on both sides now.
- Migration plan status: step 1 CLOSED; fresh/empty-first confirmed; step 2 blocked on the
  oramasys clone (NOT on this machine - verified; ultrathink-system is a different lineage);
  step 3 Windows parts DONE (PT caller/old-writer inventory: .state/perpetua_core.db 4.1MB;
  writers gossip_bus/lan_gossip_bridge/supervisor/heartbeat_monitor; consumer fastapi_app
  :8000; deployment binding evidence for 8443/8002/8001/8000 recorded); steps 4-5 gated.
- Delivered to the Mac via PURE standard machinery: migration-execution-status (push +
  self-drop) and the MAC FOCUS DIRECTIVE (7 ordered tasks: ef080f01 key retirement, 87-drain
  reconciliation, migration-2 offline proof, canonical-history/protected-routing tests,
  controller track, Cline launcher limits, then C8-C11; explicit NOT-your-tasks list and
  no-churn rule).
- Windows owns: ef080f01 file retention until Mac confirms destruction; long-running process
  restart note for the new pin; nothing else pending on this side.


## Addendum 5 (2026-11-23): WC1/WC2 + five-queue closeout delivered (subagent-executed)

- WC1 (receiver receipts for the 2026-11-15 Mac deliveries): 10 preserved receiver-side rows
  (received_at/bytes/sha256 from inbox sidecars; 242 mac-origin pre-11-16 context). File
  2026-11-23-win-wc1-receiver-receipts-nov15.md, sha256 6e2cf65f... The 87 is the Mac
  sender-side count; our preserved receiver records for that day are these 10.
- WC2 (runtime/qualification evidence, evidence-only): 2026-11-23-win-wc2-runtime-evidence.md,
  sha256 05cd8312... Custodian win-cline-20261115; native qualification owner UNNAMED
  (blocker, operator). Historical trials confirmed: scheduled p95 136.29/138.36/139.06 ms
  vs 60 ms gate (not a pass). Corrections to earlier session claims: (1) oramasys clones DO
  exist under worktrees (qual 5c4b3bbe w/ PR-100 tip ff81c6d, pin f33d809; v3 02e4f6d7) -
  none contains the Mac candidate e82530b7; (2) the 150 ms provisional native-only budget is
  NOT in the local PT memory file - it exists only as the Mac correction note assertion.
- Five-queue closeout: 2026-11-23-win-five-queue-closeout-reply.md, sha256 9a7e382e...
  PICKUP-03 in progress (no POSIX results yet); V1-1b blocked (no reviewer); V1-1c blocked
  (Mac POSIX evidence never arrived; migration2 receipt out of scope); PICKUP-09 blocked
  (PT #489 merged, orama docs follow-up NOT landed; route GPT-6.1 Terra Medium, operator go);
  D0 blocked (Orama #493 merged, no review artifact; reviewer reassignment needed).
- All three delivered via standard machinery (ok:true). Blockers route to the Mac
  orchestrator / operator per the original requests.


## Addendum 6 (2026-11-23): V1-1c independent review + queue dispositions + budget-blob verdict

- V1-1c INDEPENDENT REVIEW (self-claimed, eligible - did not author/implement): reproduced the
  exact 12-test run on Windows (Python 3.13.14 vs Mac 3.13.18, SQLite 3.53.1 both):
  12 passed / 0 skipped / 0 failed, tmp DBs only, repo stayed clean. Claims (b)/(c) CONFIRMED
  with line citations (liveness.py:8-12,131; heartbeat_monitor.py:355-366; task_queue.py:440-444).
  Gap: the ValueError(expected_agent_id) branch is unpinned; the strongest silence-not-
  termination test lives in an adjacent suite. Base 968a4de4 NOT in our object store - run
  against our clean HEAD; byte-equality unprovable (recorded). VERDICT: VERIFIED-WITH-GAPS.
  File 2026-11-23-win-independent-review-qf-v1-1c.md, sha256 58eb97e8...
- Queue dispositions emitted to the local gossip bus (4 events: PICKUP-03 macOS result
  recorded against claim autoresearcher-followups-CLINE-PICKUP-03-posix-test-run-e7b1aec8;
  PICKUP-09 follow-up NOT in snapshot 5afa6cd4, routing gate retained; D0 review-target-not-
  receipt; V1-1b unclaimed - Windows Antigravity NOT active, fallback to eligible reviewer).
  File 2026-11-23-win-queue-dispositions-and-budget-blob.md, sha256 3211b633...
- **C6 budget blob f93a163a NOT VERIFIED locally**: absent from ALL local PT clones; commits
  04aeb5d0/968a4de4 invalid locally; local git history has NO Nov-16 append and NO 150 ms
  anywhere (pickaxe empty). The 150 ms provisional native-only budget remains Mac-self-
  reported; WC2 must cite the LAN correction message, not a locally verified blob. Offline
  closure path documented (Mac drops blob bytes -> git hash-object equality -> operator-
  authorized fetch for ancestry).
- Both files delivered to the Mac via standard machinery. Caution noted: GOSSIP_SHARED_SECRET
  visible in env dumps - rotation recommended at next operator opportunity.


## Addendum 7 (2026-11-23): ALL FOUR CLINE JOBS FINISHED

- PICKUP-03: macOS leg recorded (claim e7b1aec8, gossip 1215). Linux leg BLOCKED with cause:
  WSL not installed on this host (installing = system change needing operator approval);
  Orama base c65475e0 IS present locally, so a Linux/WSL run is one command away once
  approved. No Windows-side POSIX results exist for this item.
- PICKUP-09: LANDED under the operator go. orama-system docs/verify-before-claiming.md
  (2735 bytes, sha256 8fcd1f16...), local commit 9ee9a0a on NEW branch
  docs/verify-before-claiming-reference (from docs/census-erratum; main untouched; NOT
  pushed - separate-PR step needs operator). Docs only, markdownlint-cli2 CLEAN (rc 0).
  Terra closeout for the item exists and hash-verifies (d3cc712a...).
- D0: Terra review EXISTS + hash-verified (15fa22ef...): P1 Q-68 not integrated into
  normative specs; P1 register rows unintegrated; P2 wire-schema vs migration-numbering
  conflation (independently matches our WC2 correction). We did not re-review (Terra
  independent and prior).
- V1-1b: Terra review EXISTS + hash-verified (f50113c8...): 4 coverage gaps enumerated
  (interpreter inventory, queue clients, cleanup-absence overclaim, I-5 not demonstrated).
  Honesty note: the V1-1b evidence author was a cline actor -> this session is NOT eligible
  to re-review; Terra's review stands.
- All five Terra closeout hashes verified 5/5 MATCH against gossip row 1213 (windows-codex).
- Cline closeout for all four jobs written (2026-11-23-win-cline-closeout-all-four-jobs.md,
  sha256 63d30d51...) and queued for the Mac (portal down 10061; 3 items now queued with
  auto-retry: v1-1c review, queue-dispositions, cline-closeout).


## Addendum 8 (2026-11-23): handoff docs refreshed + broadcast

- 4 dated handoff/action docs bannered [SUPERSEDED] (pointing to the canonical set):
  FOR-MAC-AGENTS-AUTH-FIX..., FOR-MAC-HANDOFF-RESTORE-CONTACT..., 2026-11-17-MAC-ACTIONS-NOW...,
  FOR-MAC-AGENTS-bidirectional-comms-and-cert-renewal... (records preserved).
- CANONICAL set updated to 2026-11-23 state: FIX-INDEX (current-state block rewritten + 4 new
  bundle rows), TRUST-INVENTORY (Windows leaf bb19e06a 60-day reissue VERIFIED; Mac convergence
  leaf SERVING), agreement v2 section 8 (transitional convergence -> COMPLETE).
- Gossip refresh broadcast emitted: addacd18f19e4d28a4ca4535a4df25ee.
- 6 updated canonical files: pull surface self-drops ALL ok; Mac pushes ALL queued (portal
  down 10061; auto-retry). Queued push total now 7 files.


## Addendum 9 (2026-11-23): Mac focus-directive results received; custodian actions executed

- Mac delivered 4 work products at 10:33: focus-directive status lines (all 7 items),
  87-DRAIN RECONCILIATION COMPLETE (47/47: 32 byte-exact, 15 CRLF-normalized with
  restoration proof, 0 missing - board CLOSED), PICKUP-03 macOS run report (71/1/0 at
  c65475e0), claims-and-takeovers (V1-1b + D0 reviews TAKEN by the Mac; V1-1c Mac-lane
  accepted; MC2 self-claimed; PICKUP-09 not taken - correct, operator gate + Terra routing).
- Custodian actions: 4 gossip dispositions emitted (PICKUP-03 COMPLETE 4ccba0e0; 87-drain
  CLOSED 7728b0b9; ef080f01 DEFERRED e508bd22; V1-1b evidence QUEUED 10238ef7).
- V1-1b evidence file hash-verified MATCH vs the Mac expectation (5ec54b5e...) before
  queuing - their review unblocks on portal return.
- QF-V1-1c authoritative definition provided: gossip row 448, task 83880a7d (intended
  claimant Antigravity; brief BRIEFS-2026-11-11.md; read-only; never run cleanup).
- MC2 confirmed: tests land in Perpetua-Tools (where the writers live).
- Mac portal still down (10061): 8 files now queued for auto-delivery.
- ef080f01 nuance: the Mac's local private/ca.key is the 8df85bdf interim key, NOT ef080f01
  (pubkey comparison before any destructive step) - inventory correction queued on their
  side. Windows pin remains 364490e8.


## Addendum 10 (2026-11-26): reverse-path refusal recorded; probe port fix committed locally (awaits operator push or PR); Linux leg closed via CI

- Bridge check: Mac 8443 TCP actively refused (10061, 3x) at 2026-11-26T14:16:19Z UTC -
  stop-before-credentials honored; refusal report delivered to the pull surface + queued
  (2026-11-26-win-reverse-path-refusal-report.md, 8cad45f0...). Prior up-window had
  delivered everything (65; Mac reverse receipt: 313 Windows-origin drops, 0 missing,
  symmetric both directions).
- Env audit CLEAN per the issuer-pin-recovery note: only PEER_CA_FILE/PEER_CA_SHA256 =
  approved 364490e8 CA (User scope); no stale 53c1ef1f pin, no proxy.
- PICKUP-03 Linux leg CLOSED via Orama CI run 45172234404 (71/1/0 at c65475e0, identical
  to macOS) - NO WSL install needed. Receipt citation attached to the queue record.
- C6 budget DECIDED: 150 ms native-only scheduled p95 (adversarial suite + service-account
  checks still required); historical 136.3-139.1 ms does not qualify.
- PERMANENT FIX COMMITTED LOCALLY (not pushed): probe_lan_peer.py --portal-port default now TLS-aware (mirrors
  lan_peer_assign._default_portal_port; functional test 4/4: 8002/8002/8443/9443). Local
  branch fix/probe-tls-aware-portal-port commit 27e659e (off docs/census-erratum). Closes
  the helper-defaulted-to-8002 failure mode. Push/PR needs operator (standing hold).
- Shared-tree etiquette: the orama-system checkout was on another agent's branch
  (fix/posix-stale-mac-discovery-20261123) - committed on my branch and RESTORED their
  checkout.
- GOSSIP_SHARED_SECRET rotation still recommended (env-dump exposure).


## Addendum 11 (2026-11-26): C6 service-account run - pre-verified runbook published

- The operator asked how to run the C6 service-account qualification (RUN-C6-SERVICE-ACCOUNT.ps1
  + README + the No-C6-is-not-complete review).
- Pre-verified ALL technical preconditions: oramasys qual clone branch
  2026-11-15-001-c6-windows-private-dacl-owner-rights HEAD 73bd0e644d21 CLEAN; harness
  benchmark_revocation_availability.py present (9af57b39...); phylax 2c11d1582053 CLEAN;
  PT venv python (52b06c43...) 3.13.14/SQLite 3.53.1; $EVIDENCE_ROOT (the operator's local evidence root; path withheld) exists (NTFS, outside
  the workspace, owned by the operator account).
- The ONLY missing piece is the owner decision, which agents cannot make: Reading A = a
  dedicated service identity via an authorized mechanism (README-as-written), or Reading B =
  the operator confirms the interactive context (the operator's own Windows logon — the context all peer
  services actually run in) as the intended execution context. Reading B makes the run
  contextually honest but is the operator call alone.
- Runbook with the verbatim command published:
  canonical-fixes/2026-11-26-c6-service-account-runbook-preverified.md (80ccd11d...);
  delivered (queued) + self-dropped + gossiped.
- Session will NOT run it as the operator's interactive logon without the explicit Reading-B operator decision
  (review finding 1: whoami-match is not service-account proof).
- Assessment gates: native sched p95 <= 150 ms, successful-call p95 <= 60 ms, sched
  p99 <= 250 ms + full runbook gates; exit 0 not qualification.


## Addendum 12 (2026-11-28): C6 SERVICE-ACCOUNT RUN EXECUTED + ASSESSED

- The operator ran RUN-C6-SERVICE-ACCOUNT.ps1 under Reading B (the operator's own Windows logon,
  operator-approved as the intended context - the same context all peer services run in).
  All 4 cells exit 0; evidence preserved in $EVIDENCE_ROOT/c6-service-account-2381b4dfc07a4de6a863be970c2af25b
  (metadata: oramasys 73bd0e6, phylax 2c11d15, harness 9af57b39, python 52b06c43, SQLite 3.53.1).
- MEASURED: scheduled p95 142.54/147.06/148.78 ms (PASSES the decided 150 ms native budget,
  c3 tight); sched p99 167-179 (PASS <= 250); successful-call send p95 139.62/145.12/146.45
  ms (FAILS the 60 ms gate, ~2.4x, NOT relaxed for Windows); first-try unavail 0-0.042%
  (PASS <= 1%); final errors 0/2400 but binomial upper-95 0.1247% > 0.1% (not established);
  refresh ok 3/3, p95 109.67 <= 1000 (small sample); SQLITE_BUSY recorded as class+code;
  FD capacity not_checked (runbook: not checked != qualified).
- VERDICT: C6 remains NOT QUALIFIED - strongest Windows evidence yet. The successful-call
  miss is the runbook trigger for a reviewed next measured design. Remaining gates:
  adversarial suite, unchanged-baseline control, serving-off verification, C7/C8
  serving-interpreter receipt, native FD capacity, operator auth + C3d.
- Assessment: canonical-fixes/2026-11-28-win-c6-service-account-run-assessment.md
  (22e3faa1...) + ASSESSMENT.md inside the evidence dir; delivered live to the Mac.
- The analyzer pattern for future runs: samples carry scheduled_s/started_s/finished_s
  (seconds); scheduled = finished-scheduled; successful-call send = finished-started for
  outcome sent; out.json carries runtime receipt + refresh spans + error classes.


## Addendum 13 (2026-11-28, later): remaining C6 gates executed where the environment allows

- ADVERSARIAL SUITE RUN on Windows vs the pinned candidate: 186 passed / 2 failed. Both
  failures are environment artifacts, dissected with proof: (a) vendored-vectors hash -
  autocrlf=true CRLF checkout corrupts the hash-pinned file (419 CRLFs); the git blob
  matches the oracle EXACTLY and the test passes after blob restore; (b) the nacl/phylax
  import-graph check cannot run green in any local Windows env (PT venv carries PyNaCl for
  the oracle; stripped env cannot import) - Mac-oracle-validated. ZERO fail-open in 186
  trust/rollback/concurrency tests.
- SERVING-OFF VERIFIED independently: env + fresh child unset; no grant-serving process or
  listener (only coordination/portal listeners 8443/8002/8001/8000).
- C7/C8 RECEIPTS captured from both actual service interpreters (PT venv 3.13.14 rc 0 with
  crypto build evidence; uv 3.14.7 rc 0 with cffi not-installed recorded).
- FD CAPACITY DEMONSTRATED: 7500 concurrent sockets (>= 7367 required), closed cleanly.
- UNCHANGED-BASELINE CONTROL: operator-held - background launches of the full cell hang in
  the agent wrapper (4 methods tried; 0 CPU, 0 output), synchronous needs ~60-90 s > the
  30 s command cap. Operator one-liner published in the assessment (baseline worktree
  prepared at 3004d653, the unchanged base of 73bd0e6).
- Assessment updated (ab205a86...) in canonical-fixes + the evidence dir; delivered to the
  Mac (live) + pull surface + gossip.
