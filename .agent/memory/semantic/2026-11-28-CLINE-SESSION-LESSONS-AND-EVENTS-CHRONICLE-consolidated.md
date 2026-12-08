# CLINE SESSION LESSONS AND EVENTS CHRONICLE - consolidated (2026-11-28)

Author: win-cline-20261115. Consolidated on the Qoder memory base (8fd6f2e9, PT origin/main
plus PR #525) with the Cline restoration chronicle cherry-picked on top. Companion files:
`.agent/memory/working/WIN_MAC_AUTH_RESTORATION_AND_60_DAY_RENEWAL_2026-11-17.md` (full event timeline),
`.agent/memory/semantic/LAN_PEER_TLS_AUTH_CHAIN_AND_RENEWAL_V2_DOMAIN_KNOWLEDGE_2026-11-17.md` (durable
domain knowledge), Qoder's `WINDOWS_QODER_COORDINATION_LESSONS_2026-11-28.md` (current tracked
copy: `.agent/memory/semantic/WINDOWS_QODER_COORDINATION_LESSONS_2026-11-28.md`; on
2026-11-28 it was reported missing from the shared tree after being saved outside git, and it
is now tracked in git).

## Transport and trust lessons (earned 2026-11-15 -> 11-23)

1. Every peer call passes a 3-layer chain: TLS chain -> TLS hostname (SAN, not CN, for IPs)
   -> HTTP bearer. A fix at one layer says nothing about the others; report per-layer
   PASS/FAIL and never say "fixed" before the real machinery succeeds end-to-end.
2. The 4-gate checklist is the only proof of a transport fix: chain, hostname-vs-SAN,
   authenticated bearer round-trip, real machinery run. `openssl verify` (chain only) and
   `/health` (no auth) are component checks that proved nothing twice.
3. SAN in every leaf (DNS + IP). A CN-only leaf can never match an IP connection. Assert
   the SAN in the generator AND the x509 extfile; re-run Gate 2 after every re-issue.
4. One CA, one pin, one shared token - both directions. Convergence on the Windows-held CA
   (364490e8) via CSR flow; CA private keys never travel. Never create two certs with the
   same subject. Token rotations go out-of-band via the operator, both sides atomically.
5. Stop before credentials: on any transport refusal, report destination/time/error and
   send NOTHING. Fail-closed at every layer (RFC 6750 5.3).
6. Inventory before claims: search backups and handoff zips before declaring a pin "matches
   nothing" (the 364490e8 lesson - it lived in our own backup all along). Keep
   TRUST-INVENTORY.md current on both sides.
7. Publish, do not ferry: permanent fixes live in the CA operator's portal inbox as dated
   CANONICAL files; agents pull them. The operator ferries only out-of-band secrets.
8. Delivery records symmetric both directions: sender manifest + receiver receipts + fresh
   receiver-side digests. The 87-drain closed at 47/47 (32 byte-exact, 15 CRLF-normalized
   proven by restoration) - line-ending normalization is not a content difference.

## Environment and tooling lessons (earned 2026-11-17 -> 11-28)

1. (L9) CRLF checkout corrupts hash-pinned files: autocrlf=true rewrites vendored evidence on
   disk (419 CRLFs); the git blob matched the oracle exactly. Verify BLOB hashes before
   believing content failures, and restore blob bytes to re-run hash-pinned tests.
2. (L10) `python -I` implies -P: it drops the script's own directory from sys.path AND ignores
   PYTHONPATH. The RUN-C6 script never used -I; mirroring helpers must not either. A
   same-directory import (c6_runtime) fails under -I with a confusing ModuleNotFoundError.
3. (L11) Argparse defaults evaluate at import time: a helper raising SystemExit in a default
   fires even when the flag is passed explicitly. Embedded real newlines/apostrophes in
   generated python strings break parsing - write scripts to files, exec with utf-8-sig
   (write them with `Set-Content -Encoding UTF8`, which adds a BOM in Windows PowerShell 5.1;
   without `-Encoding` that shell writes ANSI, which then fails a utf-8-sig read).
4. (L12) The agent command wrapper: 30-second cap; synchronous runs under the cap work, but
   background Popen children HANG (0 CPU, 0 output) or get job-killed when the launcher
   exits. Long runs: PowerShell Start-Process -NoNewWindow (the proven survivor) or the
   OPERATOR's own console. stdin=DEVNULL + detached flags did not prevent the hang.
5. (L13) PowerShell aborts a chain when a native tool writes stderr (openssl's informational
   lines kill the pipeline). Run openssl via python subprocess for reliable capture.
6. (L14) timedelta.days floors: a T-7 reissue boundary can report "reused" for hours near the
   threshold. Not a bug - do not re-diagnose it.
7. (L15) durability (operator-ordered, both boards): commit immediately after verification,
   logical batches, PUSH is the durability event, never hold verified work in /tmp,
   hash-and-copy anything uncommittable, check both GossipBus stores every sweep.
8. (L16) Publish-don't-ferry + inventory-before-claims are standing rules; TRUST-INVENTORY.md
   maintenance is shared.

## Events chronicle (condensed; full timeline in the working chronicle)

- 11-15: Win->Mac blocked (Mac self-signed leaf). 11-17: Mac fixed chain; SAN + token walls
  found; CA topology solved (364490e8 original, ef080f01 interim); convergence decided.
- 11-22: the Mac host moved to a different LAN address; 18/18 delivered (CN-fallback channel); CSR signed
  (2e5fdcd0, 60-day); Mac installed it; convergence COMPLETE; pin switched to 364490e8 at
  User scope; Gate 4 proven via pure machinery.
- 11-23: Mac focus-directive results (all 7); 87-drain CLOSED (47/47); WC1/WC2 evidence
  delivered; five-queue dispositions; V1-1c independently reviewed (VERIFIED-WITH-GAPS);
  Terra closeouts hash-verified 5/5; budget decided 150 ms native-only; probe port fix
  committed locally (27e659e; awaits operator push or PR); PICKUP-09
  committed locally (9ee9a0a, lint clean; not pushed).
- 11-26/28: reverse-path refusal recorded (portal down, stop-before-credentials); C6
  service-account run EXECUTED under Reading B (4 cells exit 0; scheduled p95 142-149 PASSES
  the 150 ms budget; successful-call p95 139-146 FAILS the 60 ms gate); adversarial suite
  186/2-env-artifacts; serving-off verified; receipts captured; FD demonstrated; baseline
  control operator-held; handoff docs refreshed + SUPERSEDED banners; canonical set current.
- Standing: serving OFF; lanes UNQUALIFIED until operator gates close; C8-C11 sequenced.
