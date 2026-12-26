# Windows private files and test portability - domain knowledge (2026-12-24)

Scope: private SQLite stores on Windows, sidecars, durable rename, and running a Python suite
natively. Source: oramasys PRs 107/109 (merged) and 108, 111, 112 (drafts). No host is qualified.

The draft stack was rewritten on the host after this work. Cited commits are the originals; see
"Commit twins after the rewrite" in `STACKED_PRS_CI_AND_REVIEW_LOOP_DOMAIN_KNOWLEDGE_2026-12-24.md`.

## SQLite sidecars vanish under you

- SQLite deletes `-wal` and `-shm` when the last connection closes. Windows owner and DACL
  lookups go by path, so a sidecar deleted after `lstat` read as "not owned by current user"
  and the store open was refused. PR 112: 75384ba.
- Rule: absence is safe, "unsafe" is not. Only a proven `FileNotFoundError` means gone. A
  different file that comes back gets its own full check: wrong owner, open ACL, directory,
  junction and unreadable status are all still refused. 75384ba, 049f715.
- A file being deleted may answer access denied or sharing violation (WinError 5, 32), even to
  `lstat`, or report no identity (`st_ino == 0`). Retry inside a fixed bound (10 tries, 10 ms
  apart). Raise a denial that lasts. 0d43216, `_validate_windows_sidecar`.
- Those pending-delete states are simulated in tests. The native tests delete or swap the file
  around the real lookups (f1e7107). A review could not confirm that real NTFS states match the
  doubles (PR 112 security review).
- A refusal is confirmed, not trusted: it stands at once if the same file is still there.
  A pass is confirmed too: each path lookup may have described a different file. Accept only if
  the same regular, singly linked, non-reparse file is at the path afterwards. a582413.
- A hard link to a private, caller-owned file passed owner and DACL checks. Test `st_nlink`.
  a582413, `test_native_windows_hard_linked_sidecar_is_refused`.
- Limits: this is not handle-relative. A swap after the check, or away and back between lookups,
  is undetected. Unrelated users must not be able to write the parent. Code docstrings.
- The link-count test covers Windows sidecars only. `_validate_file` (main store file, and all
  POSIX checks) does not look at `st_nlink`. Read from `private_store.py` in PR 112.

## A private file in a non-private folder is not private

- The store folder was checked; the refusal spool beside it and its `rejected` subfolder were
  not, on Windows. PR 108: 5809d01 (bot review comment 5045349283).
- Apply the same owner, access and link checks to every folder and subfolder, on the write path
  and on every read path: write, batch drain, set-aside, operator drain. 5809d01, eab9f77.
- A read path can bypass the write helper. The drain never called the "ensure folder" function,
  so hardening only that function would have missed it (PR 108 reply 5045736425).
- Choose the failure per path. A write refuses (`controller.busy`). Ordinary transactions read
  nothing from an unsafe spool and do not fail. The operator drain raises `PermissionError`.
  Tests `test_ic25_unsafe_spool_is_refused_for_a_write` and the two after it.
- Check before the first call with side effects. Opening the store already imports spooled
  records, so the documented drain command checks both folders before it opens. e20c7e1.

## Durable rename on Windows

- CPython 3.13 `os.replace` calls `MoveFileExW` with `MOVEFILE_REPLACE_EXISTING` only
  (`internal_rename` in `Modules/posixmodule.c`, 3.13 branch, read 2026-12-24).
- PR 111 adds `safe_replace(..., durable=True)`: flags `0x1 | 0x8` (write-through). POSIX keeps
  `os.replace` plus a directory fsync in the caller. b487988.
- Call it best effort. Microsoft says the call returns after the file is moved on disk, but
  only guarantees a flush for moves done as copy and delete. c8f179c, `replace_write_through`.
- Not tested: no power cut or crash of the OS. Tests show the flag value and that the durable
  path does not fall back to `os.replace`. Nothing shows durability.
- Fsync the temporary file before the rename. `store.py` `_spool_refusal`.

## Running the suite natively: what broke

- A child given a minimal environment without `SYSTEMROOT` cannot load Winsock, so
  `import asyncio` fails with WinError 10106. ba0c53e, 20e5858. Reproduced on CPython 3.11.15,
  3.13.14 and 3.14.7: empty env fails, `SYSTEMROOT` only succeeds (import only).
- Mode bits are not access control on Windows. Assert the DACL there, or skip that one line.
  ba0c53e (`test_dispatch_attempts`, `test_auth_providers`).
- The reverse trap: a restore test passed on Windows and failed only on Linux because the
  copied store was not mode 0600. 7a6dd76.
- Report repository paths with `as_posix()`. Native separators made a checker refuse a valid
  coverage packet. A sibling checker had the same bug with no failing test. 8a74423.
- A bare `bash` can be the WSL launcher. Use only a `bash.exe` inside a Git installation, pass
  it POSIX paths, write fake scripts with LF, and ask that shell for `pwd -P`. f67e924.
- Windows cannot start a shebang script: use a `.cmd` shim. `cmd.exe` cuts an argument at a
  newline. 93899e6, `src/tests/bash_support.py`.
- Product bugs the tests found: an open `mkstemp` descriptor blocks unlink (the tool exited 1
  after the PR body was written); text writes made CRLF; `gh` output was decoded with the locale
  code page. Close the descriptor, set `newline="\n"` and `encoding="utf-8"`. 93899e6.
- No `SIGKILL`, `signal.pause`, or `select()` on pipes. `os.kill(pid, 9)` calls
  `TerminateProcess` and 9 becomes the exit code (POSIX reports -9). Children sleep in a loop;
  a reader thread bounds the wait. b7a0c11.
- Skip only what the platform truly cannot do, and say why: symlink creation only on WinError
  1314, forbidden file names, a component that needs `os.geteuid`. ba0c53e, 8a74423.

## Test doubles and CI selection

- A scripted `os.lstat` that counts calls also counts library probes. On Windows, CPython 3.12
  implements `os.path.isjunction` with `lstat`; 3.11 has no `isjunction`; 3.13.14 and 3.14.7 use
  a builtin. Hosted 3.12 failed alone until the probes were stubbed. cd54c24.
- Python 3.13 rejected a rebuilt `os.stat_result` that repeated tuple fields by name. Use a
  `SimpleNamespace` for a fake stat. 8fad85d.
- The hosted Windows job runs `tests/windows` plus a `-k` selection. New tests outside the
  selector silently did not run there, twice. 8fad85d (workflow edit), 47720c7 (rename).
- Windows-only tests skipped on Linux can break a bounded skip allowance. Put them where only
  the Windows job collects them. 40c9143.

## Operating a service-account run

- `icacls` rejects the `.\<account>` form ("No mapping between account names and security IDs
  was done") and grants nothing. Use the SID or `<computer>\<account>`; check the exit code.
  PR 109, `docs/closure/c6-windows-service-account-card.md`.
- Python's temp directory can fall back elsewhere without an error. Name the directory, probe it
  with a real `mkdir`, record it in the receipt, compare `tempfile.gettempdir()`. 44c47fe,
  d52940a.
- Package files installed by `uv` can be hard links with protected ACLs: a folder grant misses
  them and changing them hits every sharer. Give the account a byte copy. 25b9066.

## What we got wrong first

- Treated a failed security lookup as a verdict on the file. It was a deleted file. A closing
  peer exposed it (75384ba).
- First retry design confirmed only refusals. Review showed a pass could mix results from two
  files, and that a hard link passed (PR 112 review 1; fixed a582413).
- The retry did not cover `lstat` itself being denied; a new test name missed the CI selector
  (review 2; fixed 0d43216, 47720c7).
- Retry-bound tests accepted almost any count. Pin the constant, attempts and waits (a582413).
- Assumed a green Windows run was enough (7a6dd76), then that one Python version stood for all
  (cd54c24).
- The completed 2026-12 service-account run did not pin or record its temp folder. It is stated
  in PR 109; the card and `--work-dir` came after.
- `commit-clean.sh` and `check_markdown_lint.sh` treated `C:/...` as a relative path in a linked
  worktree. The first refused every commit. The second saw no index and passed without linting.
  Fixing the path exposed a second fault: the verifier compared `C:/` with `C:\` names. Run the
  real tool on a good and a bad file, because the stub had reported paths unlike the real linter.
  (orama-system PR 548 `bd251803`, Perpetua-Tools PR 546 `be4a2488`)

## Worked examples

Durable rename (PR 111, `src/orama/graph/windows_private.py`):

```python
move = ctypes.WinDLL("kernel32", use_last_error=True).MoveFileExW
move.restype, move.argtypes = wintypes.BOOL, [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
if not move(str(src), str(dst), 0x1 | 0x8):  # REPLACE_EXISTING | WRITE_THROUGH
    raise ctypes.WinError(ctypes.get_last_error())
```

Minimal child environment that still imports (PR 108, controller test harness):

```python
env = {HARNESS_ENV: str(Path(__file__).resolve())}
if "SYSTEMROOT" in os.environ:
    env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
```

Keep link probes out of an `lstat` count (PR 112, `src/tests/test_private_store.py`):

```python
monkeypatch.setattr(os.path, "islink", lambda path: False)
monkeypatch.setattr(os.path, "isjunction", lambda path: False, raising=False)
```

## Checklist

- [ ] Can a peer delete or replace this file between my checks? Gone is fine; confirm the rest.
- [ ] Is every retry bounded, and do tests pin the exact bound?
- [ ] Link count, file type and reparse point checked, not only owner and ACL?
- [ ] Every folder and subfolder checked on write and read, before any side effect?
- [ ] Rename that must survive a crash: write-through on Windows, directory fsync on POSIX?
- [ ] Stripped child environment keeps `SYSTEMROOT`?
- [ ] Ran on Linux and Windows, and on every supported Python?
- [ ] Are the new tests actually selected by the CI job?

## When this does not apply

- A file with one owner process and no peer deletion needs no retry; a failed check is final.
- A cache that can be rebuilt does not need write-through.
- A child that inherits the whole environment already has `SYSTEMROOT`.

## Not proven / open

- No power-cut test of the write-through rename.
- Real NTFS delete-pending behavior versus the doubles; filesystems that report `st_ino == 0`
  for healthy files are refused.
- Handle-relative traversal and hostile writable ancestors are out of scope.
- PRs 108, 111, 112 are drafts. Mac and service-account runs of the PR 111 change were not done.
- Rules tied to other documents: DACL and OWNER RIGHTS are in
  `FAIL_SECURE_QUALIFICATION_AND_WINDOWS_DACL_DOMAIN_KNOWLEDGE_2026-11-15.md`.
