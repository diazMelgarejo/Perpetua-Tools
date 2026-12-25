# AlphaClaw TypeScript packages: decisions and dropped designs (2026-12-25)

What was decided for the three TypeScript packages in Perpetua-Tools PR 547, and for the
commit-clean tests in orama-system PR 549. Both were open drafts when this was written, so check
their state before you rely on it. The rules themselves are lessons and are only linked here.

## Decisions

### Adapter (`packages/alphaclaw-adapter`)

| Decision | Lesson |
| --- | --- |
| Login, logout and a new target each replace the session object | `lesson_af5590916afd` |
| Parallel 401s share one renewal, and each call is retried once | `lesson_f907e29fe16a` |
| Only a refusal by the server (4xx) forgets the password | `lesson_f907e29fe16a` |
| Calls that need a session wait for a login in progress | `lesson_af5590916afd` |
| `loginInstalled()` finds the password, checks `/health` and logs in on one fixed session | `lesson_55c0ed788971` |
| Servers are kept by port; starts and stops take turns | `lesson_08fbcefa2f3a` |
| The PID file keeps its name and holds two lines, the PID and the port | `lesson_9b4dc57db6ab` |
| A PID file named by the caller beats the adapter's own child, unless that child uses it | `lesson_9b4dc57db6ab` |
| `waitForReady()` fixes its target and child when it is called | `lesson_08fbcefa2f3a` |

Where a stored password may go:

- The port must be `ALPHACLAW_PORT`, else `PORT` in the file that holds the password, else 3000.
- The host must be this machine. Only a password from the environment may also go to
  `ALPHACLAW_HOST`.
- Every other target needs `login(password)`, which works for any server.

### MCP server (`packages/alphaclaw-mcp`)

| Decision | Lesson |
| --- | --- |
| Build and test tools keep the last 256 KiB of each stream; the last summary line wins | `lesson_f83a6e33d05f` |
| One build or test job at a time; a second one is refused, not queued | `lesson_f83a6e33d05f` |
| A timeout always settles, also when a grandchild holds the pipes | `lesson_4e5760f3764a` |
| Fixed message for invalid JSON; read errors stay distinct | `lesson_88760ca37c22` |

### Packages, setup and documents

- The packages run from the repository without a build step and are `private` (`lesson_92f43f8b470b`).
- `scripts/fix-xcode-claude.sh` prints repair commands for a stale entry and changes no
  registration (`lesson_ce2051dea6d0`).
- Production defaults are loopback. New lines say `localhost`; existing numeric defaults stay
  (`lesson_b2b867772b1e`).
- AlphaClaw documents name `clean/macos-26`. That branch has `lib/mcp` and `lib/agents` but no
  `.mcp.json` (`lesson_8c505c47000a`).

### commit-clean tests (orama-system 549, copied to Perpetua-Tools 546)

- Both paths are converted with `cygpath -m` before they are compared. Git for Windows prints
  `C:/...`, Cygwin's Git a POSIX path.
- The expected failures follow the `-x` answer, and an executable 0644 file outside Windows is a
  failure (`lesson_b60a07dafb8c`).

## Dropped designs

| Design | Why it was dropped | Look again if |
| --- | --- | --- |
| Epoch counter for late answers | Needs a check after every `await`; one missed check brings the bug back | One session must survive a change of server |
| Stop only with a token held in memory | A later process could not stop an earlier one's server | Every stop comes from the process that started the server |
| One PID file per port | Renames a file that other tools may read; recording the port was enough | Several servers must be stoppable from a later process |
| Keep the first bytes of output | Drops the failures and the summary, which come last | Never for test output; perhaps for a log whose start matters |
| Queue a second job | Could outlast the client's own timeout | Clients can wait for a job by id |
| Path, line, column and reason for bad JSON | The reason is where Node quotes the content | A parser gives positions without content |
| JavaScript entry files | The MCP package imports sibling folders by relative path, so it still could not be installed | Someone publishes the packages; then add a build |
| Remove and add a stale registration again | Can rewrite the tracked `.mcp.json` and drop `env` settings | The `claude` program can update an entry in place |
| Restore numeric loopback defaults | The hygiene gate refuses them, and `localhost` works from Node | A supported server cannot be reached by name |

The full epoch design also lost against the first prototype, which was then replaced itself: it let
a login in flight undo a logout, and it could stop its own server when told to stop another.

## Known limits

- A program on this machine that imitates AlphaClaw's `/health` on the expected port is trusted.
- An AlphaClaw started with `--port` needs its password typed, or `ALPHACLAW_PORT` set.
- With one shared PID file, a later process can only stop the server that wrote it last.
- `logout()` during a login does not end the session that AlphaClaw makes for that login. The
  adapter only drops the cookie.
- A Python client can take about two seconds longer through `localhost` on Windows when the server
  listens on IPv4 only (reviewer's measurement).

## How the work was done

- The supplied plan was checked against the code before use. It covered every finding, but its file
  split overlapped and four instructions would have broken something (`lesson_8ce972c56aaa`,
  `lesson_53c0a4bbb893`).
- Two independent reviews, from different model families, then found faults in the corrected plan
  and its prototype as well (`lesson_2a1283502d86`).

## Not verified

- A live run against a real, authenticated AlphaClaw.
- macOS, and Cygwin itself. The Cygwin cases were run with stand-ins.
- A supported Node version on the Windows host: it has 25.5, and the packages ask for 24.22.1 or
  26.12.1 and newer. CI is that check.
