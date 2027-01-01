# SQLite Contention, Deadlines and Latency Evidence - Domain Knowledge (2026-12-24)

Scope: lock waits, shared time budgets, cache design and trustworthy latency evidence, from
oramasys PRs 109 (merged), 110 and 111 (drafts on 2026-12-24). No host is qualified.

The draft stack was rewritten on the host after this work. Cited commits are the originals; see
"Commit twins after the rewrite" in `STACKED_PRS_CI_AND_REVIEW_LOOP_DOMAIN_KNOWLEDGE_2026-12-24.md`.

## Why waits were long

- SQLite's busy handler sleeps and polls. At the default Windows timer resolution a short sleep
  lasts far longer than asked, so the lock sits free while waiters sleep (oramasys
  `docs/closure/c6-windows-baseline-replay.md` section 9, merged in PR 109).
- One-hypothesis-per-variant probes, 8 senders, 256 events, no refresh, one run each, scheduled
  p95 (same section):

| Variant | p95 |
| --- | --- |
| unchanged | 139.27 ms |
| 1 ms timer resolution only | 35.84 ms |
| WAL only | 64.67 ms |
| in-process queue, write transaction only | 88.83 ms |
| in-process queue, prewarm read and write | 30.35 ms |
| same queue plus 1 ms timer | 31.35 ms |

- The timer variant is what pins the cause: changing only the sleep granularity removed most of
  the delay. The durable commit took about 2 ms uncontended, so it was not the cause (same).
- A read can contend with writers. Queueing only the writes left p95 at 88.83 ms (same).
- These are diagnostics, not budget evidence (same section title and text).
- When this does not apply: waiters in different processes still go through SQLite and still
  poll. An in-process queue helps only same-process contention
  (`docs/closure/c6-cache-queue-design.md`, "Unchanged", PR 110).

## An in-process queue in front of SQLite (PR 110, draft)

- The queue is only an optimization. `BEGIN IMMEDIATE` still serializes processes
  (`scripts/revocation_feed_adapter.py` module docstring, 5cb4dfc, ff60fab).
- Key the queue by file identity `(st_dev, st_ino)`, with the resolved path as fallback. A path
  key gave hard links and extended-length Windows paths separate queues (first locking review of
  759d59d; test `test_every_name_of_one_cache_file_shares_its_queue`).
- Reset module-level queues in a forked child, or the child inherits a busy turn forever (found
  by inspection in review; `test_fork_reset_frees_inherited_turns_of_live_adapters`). The real
  fork test is skipped on Windows; no Mac run.
- Release only a turn this thread holds, even when interrupted (ff60fab;
  `test_interrupted_wait_neither_takes_nor_frees_the_turn`).
- On timeout raise the same class, text and code as SQLite, so callers keep failing closed
  (`test_queue_timeout_is_the_sqlite_busy_error`).
- Do not queue reads that SQLite would allow anyway. Snapshot reads pass a refresh's turn
  (`test_prewarm_read_passes_a_refresh_holding_the_cache`).
- Cost: the queue runs simultaneous reads one at a time. Not measured (design note, limits).

## Deadlines

- One operation gets one lock-wait allowance. Before this, each step had its own timeout, so
  waits added up (ff60fab, 8303022).
- COMMIT can wait for readers. It kept the connection's original timeout, and a probe measured
  99 ms at BEGIN plus 167 ms more against a 100 ms limit (coordination tracker, 2026-12-24;
  fixed in 8303022).
- Connection setup can wait too: `PRAGMA synchronous=FULL` can wait on a foreign lock. Set
  `busy_timeout` to what is left immediately before the read and before BEGIN (c14f36f; PR 110
  review comment 5045081483 says the controlled-clock test fails without the fix).
- A spilling page cache takes stronger locks in the middle of a large write, outside the budget.
  Use `PRAGMA cache_spill=OFF` only for writes of bounded size when memory permits, never for
  unbounded ones: all changed pages then stay in memory, and the peak was not measured (second
  PR 110 review). Set it before the transaction; SQLite ignores it once one is open (8303022;
  `test_a_large_write_takes_no_exclusive_lock_before_commit`).
- The limit is not a hard ceiling. A busy-handler sleep step can run past it (design note,
  "The 100 ms limit").
- Charging elapsed time also charges non-waiting work (connect, row copy, disk write). A slow
  disk can then cause a refusal that separate timeouts would not. Open, disclosed in the design
  note; raised as P2 in the second review.

## Cache design

- Never do slow verification while holding the write lock. A refresh landing between unlocked
  preparation and the transaction made a lookup verify the whole new snapshot under the lock,
  about 0.35 s for 4,096 events (design note, "Problem").
- Under the lock only compare: the row must equal the exact bytes verified before. If it
  changed, prepare once more, unlocked; if it changes again, refuse as retryable (ff60fab;
  `test_snapshots_that_keep_changing_refuse_the_lookup`).
- A retry on "the data changed" must not forgive a trust failure. db5a45d (PR 111, draft)
  retried every non-trust preparation failure. Review rejected it: a consistently replaced key
  looks like a bad snapshot, and trust returning before the retry could allow the grant.
- 4c92318 retries only after `publication.stale` (which follows a good state signature), with
  every signing key present and unchanged, and once per lookup
  (`test_key_replaced_before_preparation_is_refused_even_when_trust_returns`).

## What we got wrong first

- Each cache access had its own wait, and the queue keyed by path (759d59d). Two reviews said
  accept with changes.
- A corrected version gave one shorter budget but still verified under the lock. Benchmarking
  the fix showed final send failures at 4,096 events: 0, 6 and 10 of 240 across three pairs.
  Unit tests had not shown it (design note, "Earlier corrected version, not committed").
- COMMIT was outside the budget until a reviewer traced it (second PR 110 locking review;
  8303022).
- Tests patched a constant with `raising=False`, which would hide a rename (01a28ae).
- Tests asserted wall-clock ceilings that a slow machine can miss (8303022, a5ffb57).
- A service-account run did not pin or record its temp folder, so it cannot show which volume
  held the databases (replay doc section 8, "Storage location was not recorded").

## Testing timing behavior

- Assert the allowance passed to each step, on a controlled clock, not elapsed time
  (`test_one_allowance_spans_every_step_of_a_lookup`, 8303022).
- To show callers wait together and not one after another, hold each at a barrier on its first
  queue entry. Serial waiters can never all arrive (a5ffb57).
- A patch of a private constant must fail when the name is missing. Never add `raising=False`
  for an attribute that always exists (01a28ae; Greptile review 5044752571).
- A negative control must fail on the behavior. On the base, six new tests failed only on
  missing symbols, which proves nothing. Adjusting one so it ran showed the real failure: six
  simultaneous connections instead of one (first PR 110 evidence review).
- A test named for a location or effect must observe it. A `--work-dir` test stopped before any
  database existed (PR 109 review; fixed in ec161ad).

## Producing latency evidence

- Run controls with the candidate: A (same load, no refresh) and B (one sender). B near 10 ms
  and A near 150 ms showed the cost came from contention, not from one send (replay doc 6-9).
- Pair base and candidate, serially, several times. List every completed run, including failed,
  interrupted and excluded ones, with the reason (design note, "Measurements"; evidence review).
- Record size, senders, interval, refresh, retries, runtime, identity, whether the host was idle,
  and the folder. Pin the folder; stop if it is unusable; never fall back (44c47fe `--work-dir`).
- Compare equal exposure. The harness stopped refreshing when senders finished, so the faster
  side met fewer refreshes (3 vs 2) and those percentiles do not isolate the change.
- Count refused-first and final failures and failed refreshes beside p95. A run with a failed
  refresh is not comparable on latency (evidence review; design note).
- Report a failed launch as its own attempt and keep it (replay doc section 6, attempt 1).
- An interactive-user rehearsal is not service-account evidence. The first real service-account
  attempt failed because that account could not read a crypto extension (sections 7, 8).
- A receipt describes the code it ran. PR 109 receipts do not cover PR 110 (design note).
- Keep four things apart: target (150 ms), ceiling (200 ms), design approval and host
  qualification. Accepting an over-target result is the operator's decision (sections 3, 8;
  539dfeb).

## Worked examples

Hand SQLite only what is left (adapted from `scripts/revocation_feed_adapter.py`, PR 110):

```python
def _allow_wait(db: sqlite3.Connection, seconds: float) -> None:
    """Set SQLite's busy timeout to ``seconds``, rounded down; zero means one attempt."""
    db.execute(f"PRAGMA busy_timeout={int(max(0.0, seconds) * 1000)}")
```

The timeout is an allowance, not a limit on elapsed time: a busy-handler sleep can run past it.

```python
db.execute("PRAGMA cache_spill=OFF")  # only for a bounded write that fits in memory
try:
    # Connection setup can itself wait, so ask for only what is still left.
    _allow_wait(db, limit - (time.monotonic() - started))
    db.execute("BEGIN IMMEDIATE")
finally:
    self._charge_wait(limit, started)
```

Assert the allowances, not the duration (same repo, `test_revocation_feed_adapter.py`):

```python
first = [("open", 1.0), ("read", 1.0), ("open", 0.875), ("begin", 0.875), ("commit", 0.75)]
```

Pin the database folder for a run meant as evidence (qualification runbook, POSIX form):

```bash
$PY scripts/benchmark_revocation_availability.py --events 256 --senders 8 --sends 300 \
  --send-interval 0.2 --refresh-interval 15 --refresher separate --retries 2 \
  --samples-jsonl "$EVIDENCE/run-1.jsonl" --work-dir "$WORK" --label "Mac APFS candidate run 1"
```

## Paired results, final PR 110 code (interactive user, diagnostic)

- Conditions: 8 senders, 0.2 s interval, separate refresh every 2 s, 2 retries, one run at a time.
- 256 events, three pairs: main p95 139.8-143.3 ms, PR 37.0-37.6 ms (8a13836).
- 4,096 events, three pairs: main 513.4-1010.3 ms, PR 370.7-376.9 ms, still over the limits;
  refreshes unequal; send p95 was worse than main in one pair (8a13836).

## Checklist

- [ ] Is the wait long because work is slow, or because waiters sleep? Vary one thing to tell.
- [ ] Does one budget cover setup, reads, queue, BEGIN, COMMIT and retries?
- [ ] Can anything slow (crypto, parsing, network) run while the write lock is held?
- [ ] Does any retry path turn a trust refusal into an allow?
- [ ] Was the benchmark rerun after each fix, at the large size too?
- [ ] Are all runs, conditions, folder and code revision recorded?

## Not proven / open

- That 4,096-event latency comes from waiting for snapshot verification is likely, not measured.
- Not measured: read-heavy load, one uncontended sender's queue cost at useful sample size,
  repeated snapshot changes, cross-process contention.
- No Mac run and no Windows service-account run covers PR 110 or PR 111 code.
- Operator approval covers the PR 110 design only (539dfeb). It qualifies no host.
