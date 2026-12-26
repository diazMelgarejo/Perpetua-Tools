# Fail-Closed Admission Pipelines and Durable Audit Spools - Domain Knowledge (2026-12-24)

Scope: a request pipeline with injected ports, and a file spool for audit rows. Source: the oramasys
C3c controller in PR 108 and PR 111 (both drafts on 2026-12-24; no host is qualified by this).

Builds on `lesson_390c8c89445a` (park a refused audit row durably, bound to the store id). That
rule is not repeated here.

The design described as current is the one of 2026-12-25; see "Round of 2026-12-25" and
"Dropped designs we may want again". Earlier sections keep the history of how it changed.

The draft stack was rewritten on the host after this work. Cited commits are the originals; see
"Commit twins after the rewrite" in `STACKED_PRS_CI_AND_REVIEW_LOOP_DOMAIN_KNOWLEDGE_2026-12-24.md`.

## The order of checks is a security property

- Order used: parse body, verify transport, injected header validator, injected round resolver,
  capability port, store. (`service.py:ControllerService.submit`, `8167f4a`)
- Any injected callback that runs before the caller is verified is an oracle (its refusal differs
  from the transport refusal) and a free cost for an anonymous caller. (`8167f4a`, review thread
  5010029744 on PR 108)
- Pure body parsing may run first. It looks nothing up and calls no injected code.
  (`envelope.py:ClaimRequest._parse_checked`,
  `test_malformed_body_is_reported_before_a_missing_header_validator`)
- Fixing one step is not fixing the rule. List every step before the gate and prove each one is
  inert for an unverified caller. (`3c721ad` then `8167f4a`)
- A convenience parser that also validates keeps the old order for whoever calls it directly.
  Split "parse" from "attach" so the pipeline can put the gate between them.
  (`ClaimRequest.with_header`, `8167f4a`)
- Does not apply: a callback that is pure, constant-cost and returns one indistinguishable refusal
  adds no oracle. An injected one rarely promises that.

## An injected port must not choose the refusal code

- Everything read from a port sits in one boundary per stage: the call, iteration of the result and
  attribute reads. Any error becomes that stage's code, with the cause chained.
  (`service.py:_check_round_projection`, `5070b14`)
- That includes the pipeline's own exception type. A resolver raising `ClaimRefused` with another
  stage's code had it returned and audited, blaming a check that never ran. (`5070b14`, PR 108
  review 6451145936)
- `getattr(record, "round_id", None)` hid an `AttributeError` and reported a projection mismatch
  instead of a resolver failure. A default in `getattr` is a swallow. (`ac0847d`)
- Bound what you read from a port: two records already prove "not unique", so read at most two.
  (`_first_two_records`, `test_ic28_unbounded_result_reads_only_what_proves_non_uniqueness`)
- Keep your own verdicts outside the boundary, or your codes get rewritten too. (`5070b14`)
- A port may pick among a closed set of codes for its own stage. The controller whitelists the
  capability port's `denial_code` and maps anything else to `capability.invalid`.
  (`service.py:_check_capability`)
- Related: `lesson_2098f68bb79c` (assert port postconditions; a collaborator bug is not a protocol
  refusal). This section covers which code an outside caller sees when the port itself fails.

## Distinct refusal codes are a recorded decision

- A verified caller without a capability can tell four round codes apart. They learn whether a
  named round id resolves to exactly one record, and whether a resolver is installed and working.
  No record content and no authority. (contract doc, `c96db61`; matrix IC-28 row)
- The operator accepted this on 2026-12-24. Because the lookup must precede the capability check
  (doc 68 IC-28), one uniform code would still not hide existence. (`9ab08ae`, `c96db61`)
- Rule: the reviewer can find the leak; only the owner accepts it. Write down exactly what leaks
  and to whom. "Distinct codes are fine" is not a record.

## Evidence attached to a request must be a detached snapshot

- Rejecting `dict` did not make evidence immutable: a `UserDict` passed, and a `MappingProxyType`
  is only a view over data the caller can still change. (`30a3808`, review thread 5010079547)
- Copy recursively: mappings to proxies over fresh dicts, lists to tuples, scalars by exact type.
  Refuse other types, non-string keys, cycles, depth over 32 or over 10,000 nodes.
  (`envelope.py:_freeze_header`)
- Track cycles by the current path, not by every id seen, or shared substructure is refused.
  (`test_header_shared_substructure_is_not_mistaken_for_a_cycle`)

## Spool lifecycle: write, read, drain, set aside

- Writer and reader share one predicate, and the writer runs it before saving. Otherwise a record
  is accepted now and rejected later. (`_spooled_row`, `86c8043`,
  `test_ic25_every_spooled_record_is_one_the_drain_accepts`)
- Tighten the writer, not the reader. Files already on disk were written by older code. A new
  64-character name limit and a 4 KiB size limit on the reader would each have set valid records
  aside. The writer keeps 4 KiB, the reader accepts 64 KiB. (`a4ac758`, `3662f98`,
  `test_ic25_long_action_spooled_by_earlier_code_is_still_imported`)
- Bound the work: one write transaction takes at most 32 files, chosen before `BEGIN IMMEDIATE`,
  so no directory is listed under the write lock. (`755c8b1`, `86c8043`, `_tx`)
- A bad file must neither block nor vanish. Malformed or foreign files move to `rejected/` under
  the name plus a random suffix (POSIX rename overwrites). Since `90a201c` the drain first
  renames the file to a unique name and then judges what it took. Unreadable ones stay and are retried
  after untried ones, so they cannot starve good records. (`755c8b1`, `_set_aside`,
  `test_ic25_bad_spool_files_do_not_starve_good_records`)
- Catch `RecursionError` with `ValueError` on decode, and bound integers to the column type. A
  timestamp over signed 64-bit raised `OverflowError` and blocked every write and reopen.
  (`5070b14`, review thread 5010493021)

## One record for callers nobody verified

- "Never drop a refusal's audit record" plus "refuse before verification" gives an anonymous caller
  unlimited writes. A probe with 50 unverified requests wrote 50 rows, and 1 after the fix.
- Operator decision 2026-12-24: one shared record per store until an operator reviews it. Malformed
  bodies count too, because parsing comes before the transport check. (`3835b1f`, PR 111)
- All such refusals share one event id until a review: a store prefix and a 16-digit number, read
  from `audit`. The unique index drops identical copies. A different record that was saved under
  the same id gets the next number and its own review.
- Look in the spool before `audit`. An import commits and then deletes the file, so the opposite
  order can miss a record that is on its way.
- Repeats must not queue behind writers. In WAL mode a separate read connection does not wait.
- Only a valid record in a private folder counts. A damaged file must not silence later refusals.
- The operator sees and reviews only the committed `audit` row, by its event id and the digest of
  the record. A spool file can still change, and a restored store can use an id again.
- Cost: the record names the first caller's unproven identity only. Repeats are counted in memory.

### How the design changed

| Version | What decided | Why it failed or held |
| --- | --- | --- |
| Rejected 1 | A lookup, then a save | Concurrent callers each saved; a damaged file counted |
| Rejected 2 | One lock per store | Repeats waited for writers; two instances did not share the lock |
| Rejected 3 | No-replace publish of the file | Another process could import and delete the file first |
| Accepted | Unique event id in `audit` | Extra copies are dropped, and the operator sees a fixed row |

- This table is the history of the first version. Publishing without overwriting came back later
  for another purpose: to lose no record, not to make the save exclusive.
- The rejected versions were local and never pushed. Only the accepted one is in PR 111. (`3835b1f`)
- Accepted cost: processes that decide at the same moment can each write the file once. That is
  bounded by the number of processes, not by the number of requests.
- `unverified_refusals` imports a waiting file before showing it, or refuses `controller.busy`.

## Capacity: cap, refuse, never drop, and say how to recover

- At 10,000 entries a refusal that needs the spool gets `controller.busy` (503). No audit record is
  deleted to make room. The operator confirmed both. (`f1f3ab1`, `bed74e7`, PR 111)
- The cap counts entries, temporary and rejected files included. It does not cap bytes or free
  disk space, and concurrent processes can each exceed it by one. (`_spool_is_full`, matrix doc)
- Rejected files count and never drain. A cap without a documented way to restore room is a
  permanent outage: review them, copy to an archive outside the spool, compare hashes, remove.
  (`cd38888`, `3e71e22`)
- Check that `rejected` is private and not a link before counting it. If it is not, refuse and do
  not list it. (`5838636`)
- Before writers restart, `remaining + rejected + other` must be below 10,000. A lower `rejected`
  alone proves nothing, because temporary files count too. (`d0baeac`)
- The limit is approximate: writers that check at the same moment can each exceed it by one.

## Backup, move and restore treat the spool as part of the store

- A database backup does not hold spooled rows. Empty the spool first; "empty" means
  `remaining=0`, `rejected=0` and `other=0`. Opening the store imports only one batch.
  (`9ab08ae`, C3d packet section 5.0)
- If it cannot be emptied, keep a hashed copy beside the backup and say the backup alone is not
  complete evidence. (C3d packet,
  `test_ic25_records_outside_a_backup_are_imported_once_after_restore`)
- A fresh store at the old path does not import the old records; it moves them to its own
  `rejected/`, where they count toward the cap. So move the spool with the store. (`b3edd94`,
  `test_ic25_spool_from_another_store_is_never_imported`)

## Folder safety and the operator path

- The spool needs the same owner, access and link checks as the store folder, before any record is
  written, read or moved. (`5809d01`)
- Request path: an unsafe spool is skipped and normal writes succeed; a new refusal that needs it
  gets `controller.busy`. Operator path: `drain_refusal_spool` raises `PermissionError` for an
  unsafe spool or `rejected/`, and `OSError` for an unlistable one. It never reports "empty" for
  what it could not read. (`5809d01`, `eab9f77`,
  `test_ic25_drain_method_never_reports_an_unlistable_spool_as_empty`)
- An operator command checks folders before it opens the store: opening already imports, so a
  later refusal follows a partial change. (`e20c7e1`, review thread 5045760367)
- Rule: find what your constructors write. "Check, then act" is wrong if opening is acting.

## What we got wrong first

- Moved round lookup behind transport and missed the header validator, which sat inside the body
  parser. An automated review flagged the round lookup; a later review comment flagged the
  header step. (`3c721ad`, `8167f4a`, thread 5010029744)
- The fix's test passed while the full header-mode suite still ran the old order: the harness
  patched the parser to attach headers during parsing. An independent model review found it.
  (`f7a6df6`, `test_header_mode_submits_through_the_real_check_order`)
- Dropped the audit row on lock contention, then built a spool that needed six more rounds: foreign
  store import, unbounded drain, unimportable writes, a reader narrower than older writers, folder
  checks, no cap. (`b3edd94`, `755c8b1`, `86c8043`, `3662f98`, `5809d01`, `f1f3ab1`)
- "Bounded drain" capped records read, not directory entries visited. Moving the listing before the
  lock fixed lock hold time; the listing still grows with unimportable files. (`86c8043`, matrix
  known limits)
- The operator drain reported empty while a temporary file remained. (`86c8043`,
  `test_ic25_drain_method_counts_a_leftover_temporary_file`)
- The folder check reached the writer before `rejected/` and the restore command. (`5809d01`,
  `eab9f77`, `e20c7e1`)
- A PR recorded "no total cap" and "Windows rename may be lost" as known limits, and the next PR
  fixed both. The documents then had to change and the reviewer had to be told, with the commits.
  (`f1f3ab1`, `b487988`, PR 108 comment of 2026-12-24 12:48 UTC)
- The one-record limit was rejected three times: concurrent saves, lock waits, a file an operator had
  read being replaced. Each patch opened another race. Reviewing only the committed row removed the
  class, and the added no-replace publisher could be deleted. (`3835b1f`)
- The room check listed `rejected` without checking that it was private and not a link. (`5838636`)
- Temporary files got random names so a leftover could not block the shared record. The recovery
  steps still built the record name from the temporary name, and the test's hand-made leftover hid
  it. Recover by the `event_id` saved in the file. (`c6ad248`, review thread 5046637735)
- With random names, every failed save left one more file. A handled failure now removes it.
  (`3b1ddb2`, `test_ic25_a_failed_save_leaves_no_temporary_file`)

### Review 6497302978 (`79815e7`, `b17fc0c`)

- A restore can bring back an older review counter than a record in a newer spool. That record was
  in `audit` but never shown for review. The drain and each review now move the counter to the first
  shared record at or after it, also when that record is still in the spool.
- A search of `audit` by outcome was proposed and rejected. Malformed requests have other outcomes,
  one code is raised both before and after the transport check, and a review row does not name
  the record it reviewed.
- The repeat count was one number per store instance. A review in another instance left it stale, and
  a late reset could clear a newer count. It is now kept with its event id, so no reset is needed.
- A repeat accepted a file whose directory flush had failed. It now flushes first.
- `close()` held the process-wide gate while it waited for a transaction. The two locks are now
  never held together. The gate is one per store id since `90a201c`.
- Replaced: the counter recovery above and its 1000-step limit lasted one review round. See the next
  section for the current design.

### Comment 8036564724 and the reviews before the push (`813e129`, `24f6b61`)

- The 1000-step limit came from the id: a hash hides its counter, so recovery had to guess. The id is
  now a store prefix and a 16-digit number, found by one index query at any distance.
- The first redesign kept the counter and moved it back when an older record arrived. Two Codex
  reviews showed that this presents reviewed records again and suppresses new refusals. The counter
  is gone. A record waits until `audit` holds a review row whose id has the same number, and a new
  refusal takes the highest number plus one.
- The lookup took 4 ms with 10,000 reviewed records and 0.2 ms with one waiting. Only an operator
  review adds to that history, so no caller can make it grow.
- A full disk lost refusals. SQLite had already rolled back, so the store's own `ROLLBACK` failed and
  hid the first error. `PRAGMA max_page_count` reproduces it.
- A different record that reused an audited id moved to `rejected`; before that it was deleted.
  Changed again in `90a201c`: a shared record now gets the next number and waits for review.
  Other records still move to `rejected`. A shared one with no free number stays in the spool, so
  the lookup answers `controller.busy`.
- Folder flushes: the parent is flushed on every save, a verified refusal whose folder cannot be
  flushed leaves no file, and the drain flushes moved files before it reports.
- Runbook faults were found by running each script as written: a wrong store path created a new
  store, rollback steps left out the spool folder, and a quoted one-liner failed in PowerShell.
- Rejected after a check: a read transaction around the lookup (the race can still happen just after
  it), a migration for the hashed ids (they were never merged), and a no-replace save for processes
  that save at the same moment (one record is the operator's decision). The last one was reversed in
  `90a201c`: a save that overwrites loses a different record after a restore or a collision.
- Limits that remain: a power loss on Windows can lose a renamed file, and records from an older
  backup are shown again when that backup lacks their review.

### Round of 2026-12-25 (`5157723`, `90a201c`, `6283d2f`)

Builds on `5134af4`: both answers about the shared id come from one SQL statement. Two statements
let an import land between them, and a second record entered `audit` without a review. Tests named
below are in `test_ports.py` unless another file is given.

- `5157723`: `safe_replace(..., overwrite=False)` raises `FileExistsError` and changes
  neither file. POSIX uses a hard link and then unlink, Windows `MoveFileExW` without the replace
  flag (with write-through when `durable`). A POSIX filesystem without hard links raises `OSError`,
  so the caller gets `controller.busy`.
  (`test_private_store.py::test_safe_replace_without_overwrite_keeps_an_existing_file`, and the
  flags in `tests/windows/test_private_store_native.py`)
- A saved record is never overwritten. The later writer uses `event-<id>.<random>.json`, which the
  drain reads. (`test_ic25_a_late_process_neither_replaces_nor_loses_a_record`)
- A shared file is renamed to a unique name before it is deleted or set aside, then read again.
  Another record found there stays for the drain.
  (`test_ic25_cleanup_never_deletes_another_writers_record`,
  `test_ic25_a_valid_record_is_never_set_aside_for_a_damaged_one`)
- A different shared record with a used id is audited under the next number. Its `lineage` keeps
  the saved id as `spooled_as`.
  (`test_ic25_a_different_record_with_a_used_event_id_gets_its_own_number`,
  `test_ic25_a_conflict_without_a_free_number_stays_in_the_spool`)
- A move or a delete that depends on `audit` happens only after the commit. A rollback undoes the
  row but not the file. (`test_ic25_a_rollback_leaves_a_conflicting_record_in_the_spool`)
- A copy is recognised by all fields plus the original id: a row's own id counts only when it was
  not renumbered. (`test_ic25_two_records_that_differ_only_in_their_number_are_both_kept`,
  `test_ic25_a_look_alike_of_a_renumbered_record_is_kept`)
- A review names the event id and a SHA-256 over the store id and every field of the row, `lineage`
  included, compared inside the write transaction. The repeat count is not part of it.
  (`test_ic25_a_review_counts_only_for_the_record_that_was_shown`,
  `test_ic25_the_digest_covers_every_field_of_the_record`,
  `test_ic25_a_review_of_a_renumbered_record_does_not_cover_its_look_alike`,
  `test_ic25_a_newer_spool_is_reviewed_once_after_a_real_restore`)
- Before the lookup answers "none", it imports every shared record in the spool and needs two empty
  listings in a row. After a bounded number of rounds, or if a file cannot be imported, it answers
  `controller.busy`. (`test_ic25_nothing_waits_only_when_the_spool_holds_no_shared_record`,
  `test_ic25_a_lookup_sees_a_record_that_another_process_moves`,
  `test_ic25_a_lookup_is_busy_while_a_shared_file_cannot_be_read`)
- The gate is one lock per store id, held weakly, so a slow spool stalls only its own store.
  (`test_ic25_a_slow_spool_does_not_hold_up_another_store`)
- `6283d2f`: the harness drift check compares the two commit trees, not their ancestry. It
  resolves each revision to a full commit id and runs git with `--no-replace-objects`. A missing
  commit is an error. (`test_harness_consumer_drift.py`:
  `test_cli_judges_a_rewritten_history_by_its_files`,
  `test_cli_refuses_runtime_code_that_only_the_consumer_has`,
  `test_a_local_replace_ref_cannot_hide_a_runtime_change`,
  `test_cli_needs_both_commits_but_not_their_history`)
- A writer that crashes during a save still leaves a `.tmp` file, which needs the operator steps.

## Dropped designs we may want again

"Unknown" means the file, the diff and the commit messages give no reason.

| Design | Why dropped | When to reconsider |
| --- | --- | --- |
| One process-wide gate | A slow spool in one store held up other stores; `close()` once held it while waiting for a transaction (`79815e7`, `90a201c`) | If one process can only ever hold one store |
| One lock per store instance | Repeats waited for writers, and two instances did not share the lock (`3835b1f`) | If a process is limited to one instance per store and repeats take no writer lock |
| Review counter moved forward after a restore, later also back | Forward needed the 1000-step search; also moving it back presented reviewed records again and suppressed new refusals (`79815e7`, `813e129`) | Not without a proof that no import order can undo a review |
| Hashed event ids with a 1000-step search | A hash hides its counter, so recovery had to guess and had a distance limit (`813e129`) | If ids must not show a count, keep the number in its own indexed column |
| Read transaction around the lookup | The race can still happen just after it (`813e129`) | If one answer needs several statements that must agree |
| One-file save that overwrites | It loses the other writer's record; a restore can give two records one id (`90a201c`) | If the filesystem has no hard links and losing one of two records is accepted |
| Claim each record (rename it) before reading it | While it is claimed, the record is in neither the spool nor `audit`, so another process can let a second one in. Today a file is renamed only before delete or set-aside | If the claimed name counts as waiting for every process |
| Retry loop on a name collision | The loser would wait for a drain that may not come. One random 64-bit spare name needs no loop, and it is short enough for the Windows path limit | If spare names ever become short or predictable |
| Leave the taken file as `.tmp` | The drain does not read `.tmp`, so a crash would leave a record for the operator | If the import learns to read and check `.tmp` files |
| Put the taken file back | Not recorded. The drain reads the unique name, so nothing has to move back, and the old name may be in use again (inference) | If some reader accepts only the base name |
| Move conflicting shared records to `rejected` | Kept there, they are never shown for review (`90a201c`) | Still used for records that are not shared |
| Cross-process file lock for the whole spool | Not built: callers nobody verified would wait for whoever holds it, and unique names plus two empty listings were enough | If correctness can no longer come from unique names and the unique index |
| Ancestry check in the drift script | It refused rewritten histories with the same files (`6283d2f`) | If the check must prove where commits came from, not only what they hold |
| Migration for the hashed ids | They were never merged (`813e129`) | If any store that keeps data ran a build with hashed ids |

## Worked examples

Gate between parse and injected validator (`service.py`, `8167f4a`):

```python
request = ClaimRequest.from_mapping(body)
self._check_transport(transport)
if header is not None:
    request = request.with_header(header, header_validator)
self._check_round_projection(request)
admission = self._check_capability(request)
```

One boundary around an untrusted port (`service.py`):

```python
try:
    records = self._round_resolver.resolve(request.correlation_round_ref)
    candidates = _first_two_records(records)
    found = candidates[0].round_id if len(candidates) == 1 else None
except Exception as error:  # noqa: BLE001 - the resolver and its result are untrusted
    raise ClaimRefused("round.resolution_failed") from error
```

Prove "not even looked at": pass an input whose every access raises (the repo's
`_UntouchableHeader` raises on reads, traversal and size) and assert the validator recorded no
call (`test_envelope.py`).

```python
with pytest.raises(ClaimRefused) as caught:
    service.submit(raw(), transport=None, header=_UntouchableHeader(),
                   header_validator=validator if with_validator else None)
assert (caught.value.code, caught.value.status) == ("transport.unverified", 401)
assert calls == []
```

## Checklist

- [ ] Every step before the identity gate is listed, and none calls injected code or reads state.
- [ ] Test harnesses and adapters keep the production order; one test runs the real entry point.
- [ ] Each port has one boundary covering call, iteration and attributes; codes are ours.
- [ ] Reads from a port are bounded. No `getattr` default inside the boundary.
- [ ] Every distinct code an under-privileged caller can get is listed with what it reveals.
- [ ] Stored evidence is a recursive copy with size, depth, type and cycle limits.
- [ ] Spool writer and reader share a predicate; the reader still accepts older files.
- [ ] Per-call work is bounded; nothing is listed under the database write lock.
- [ ] Cap chosen, refusal chosen, nothing deleted, recovery steps written and tested.
- [ ] No unverified caller can cause one durable write per request.
- [ ] Approvals name a committed record and a digest of it, not a file or an id alone.
- [ ] A file that others can replace is renamed to a unique name before it is judged.
- [ ] Backup, move and restore steps name the spool. Folder checks run before anything opens.

## Not proven / open

- A POSIX filesystem without hard links: no new record can be saved. Not tested on a real one.
- Two separate processes draining at once: not tested. Two store instances in one process were.
  (PR 108 comments of 2026-12-24, `a4ac758`)
- Power loss: not tested with a real cut. Write-through on a same-folder rename is best effort.
  (`b487988`, matrix known limits)
- The cap does not protect disk space shared with admitted claims and lease recovery. (PR 108
  review of 2026-12-24, matrix known limits)
- Callers with a verified transport are audited every time and have no rate limit in this package.
  Unverified callers are limited, see "One record for callers nobody verified". (`3835b1f`)
- A full spool delays listing for that store instance. No timing was measured.
- Whether any real spool holds records over 64 KiB is unknown; they would go to `rejected/`.
