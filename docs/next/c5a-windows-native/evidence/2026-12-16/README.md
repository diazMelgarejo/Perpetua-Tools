# Native Windows C5a rehearsal evidence, 2026-12-16

**Disposition: verified native C5a rehearsal (PASS).** This is C5a rehearsal
evidence only. It does not qualify C6, a live service context, dual-platform
deployment, promotion or serving.

## Source and runtime

| Item | Value |
| --- | --- |
| Repository and PR | Perpetua-Tools #541 |
| Commit run | `cf37408baf54841be92c442bb23d43e3c3b87824` (clean detached checkout) |
| Runner | `docs/next/c5a-windows-native/run_c5a_cleanup_reclaim_resume.py` |
| Runner SHA-256 | `ad914d54cc789772b8a0c73f332db053c1c5c59aedea7239feb9467ed8057689` |
| Host alias | Windows RTX 3080, Windows 11 Pro build 10.0.26300, AMD64, not WSL |
| Execution context | Interactive operator logon, not elevated, local NTFS private run root |
| Interpreter | CPython 3.13.18, Astral python-build-standalone 20261211 x86_64 MSVC install-only |
| Interpreter archive SHA-256 | `b2beeb6595d743546592a04c476f80b0f840073c04f281993b07499f7c80fa9e` (verified before extraction) |
| SQLite | 3.55.0, source ID `2026-12-07 14:18:39 c63252be05c68d554991a6c822b67595ea358916c16f2c27d1c611000e56a985` |
| Environment | Disposable venv inside the checkout from `uv sync --locked --no-dev` (uv 0.12.2) |

uv 0.12.2 did not index CPython 3.13.18, so the exact Astral archive above was
fetched and hash-checked before extraction, as the handoff allows.

## Attempt history

| Attempt | UTC start | UTC end | Exit | Receipt | Receipt SHA-256 |
| --- | --- | --- | --- | --- | --- |
| attempt-01 | 2026-12-15T22:55:08Z | 2026-12-15T22:55:12Z | 0 | `c5a-attempt-01-receipt.json` | `2a6f68df470d57ab945810f41f10850b8fc0826d03f552c2a55f1804324ae9e6` |

One attempt was run. There were no setup failures or interrupted attempts.

## Receipt check

The receipt in this folder is a byte-for-byte copy of the original (hashes
match). Every required field holds: `status` PASS, `os_name` nt, `suspend_api`
NtSuspendProcess, schedule `claim-suspend-dead-cleanup-reclaim-resume-complete`,
worker suspended and DEAD, cleanup released 0 and holds, same-name and
other-name reclaim both LOST_RACE, holder unchanged, worker exit 0,
external effect COMMITTED, task completed, product v2 not called. Python and
SQLite match the preflight. `worker_stderr_present` is false.

## Review

- Executor: Antigravity seat `agy-h-executor`, model gemini-4-hydrogen-medium.
- Independent review: Antigravity seat `agy-h-reviewer` (gemini-4-hydrogen-medium),
  disposition "verified native C5a rehearsal". Its review file hashes to
  `e9995b6c41f85826c053d2fe6ad937b8437ad45325de79d84df475e9e5423c49`.
- Second check: Claude Code (Windows) re-hashed the receipt and re-checked all
  sixteen fixed fields against the handoff table. No mismatch.

The SQLite database, raw logs, marker files and the private manifest stay on
the host. Still open, and not covered by this evidence: a run under a separate
service identity, C6 qualification, independent formal review and promotion.
