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
| Servers are kept by port and matched by host and port; starts and stops take turns | `lesson_08fbcefa2f3a`, `lesson_fa9d522dbbcb` |
| The PID file keeps its name and holds two lines, the PID and the port | `lesson_8e933f68f895` |
| A PID file named by the caller beats the adapter's own child, unless that child uses it | `lesson_8e933f68f895` |
| `waitForReady()` fixes its target and child when it is called | `lesson_08fbcefa2f3a` |

Where a stored password may go (until `6075028d`; see "Added 2026-12-26: proof of the install"):

- The port must be `ALPHACLAW_PORT`, else `PORT` in the file that holds the password, else 3000.
- The host must be this machine. Only a password from the environment may also go to
  `ALPHACLAW_HOST`.
- Every other target needs `login(password)`, which works for any server.

### MCP server (`packages/alphaclaw-mcp`)

| Decision | Lesson |
| --- | --- |
| Build and test tools keep the last 256 KiB of each stream; the totals are read as output arrives | `lesson_e8d8de75c827` |
| One build or test job at a time; a second one is refused, not queued | `lesson_e8d8de75c827` |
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
| Keep the first bytes of output | Drops the failures, which come late | Never for test output; perhaps for a log whose start matters |
| Queue a second job | Could outlast the client's own timeout | Clients can wait for a job by id |
| Path, line, column and reason for bad JSON | The reason is where Node quotes the content | A parser gives positions without content |
| JavaScript entry files | The MCP package imports sibling folders by relative path, so it still could not be installed | Someone publishes the packages; then add a build |
| Remove and add a stale registration again | Can rewrite the tracked `.mcp.json` and drop `env` settings | The `claude` program can update an entry in place |
| Restore numeric loopback defaults | Looked at again on 2026-12-27, see the last section | Settled |

The full epoch design also lost against the first prototype, which was then replaced itself: it let
a login in flight undo a logout, and it could stop its own server when told to stop another.

## Known limits

The first three were true until `6075028d` and are fixed by the proof of the install, described below.

- `ALPHACLAW_PORT` won over the `PORT` beside a password in a file. That password could then go to
  another AlphaClaw on the same machine (`lesson_17a45cbd7c8a`, `lesson_55c0ed788971`).
- A program on this machine that imitated AlphaClaw's `/health` on the expected port was trusted.
- An AlphaClaw started with `--port` needed its password typed, or `ALPHACLAW_PORT` set.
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

## Added 2026-12-26: more domain knowledge from PR 547 (`6075028d`)

### AlphaClaw's API

From the pull request's contract document, which was written from AlphaClaw's source. Not run live.

- `/health` needs no session and always answers 200. Other programs do too, so the `gateway` field
  is the identity test.
- Login answers 200 with a cookie, 401, or 429 when locked out. `authEnabled` in the login status
  means that a password is configured, not that the caller is logged in.
- Saving the environment replaces the whole list (`lesson_d81dc1ff9310`). Reading it, or the models
  configuration, returns raw credentials.
- `tail` in the watchdog log call counts bytes, not lines. The dashboard link holds a token.
- Without `SETUP_PASSWORD` it exits with code 1. It refuses the gateway's port 18789.
- In its `.env` everything after `=` is the value, so a comment on the same line breaks it.
- Its data folder usually differs from the checkout: `--root-dir`, then `ALPHACLAW_ROOT_DIR`, then a
  default in the home folder.
- Providers live under `models.providers`; older files use `gateway.providers`.

### Limits read in the code

- Calls time out after 8 s, health after 4 s, restart, repair and dashboard after 60 s. Waiting for
  readiness takes at most 30 s. A stop waits 5 s and then kills.
- Logs return at most 200 lines. A build may run 60 s, a test job 600 s.
- Structured redaction goes by property name. It hides whole branches such as `authProfiles` and
  misses a secret under an innocent name. The dashboard call returns its body unredacted, and no MCP
  tool offers it.
- A file is cut before it is redacted, so a secret that is split by the cut could escape the
  patterns. The model's 12,000-character limit is no protection: redaction can shorten the text
  before that limit, and the fragment then moves into the prompt.
- On Windows an exited process is not killed by number, because the number may be reused. Elsewhere
  its process group can live on.

### More rules from this pull request

| Rule | Lesson |
| --- | --- |
| A named backend is the only one used | `lesson_3964252768ca` |
| Automatic model choice leaves out embedding models and forgets a failed choice | `lesson_05a668d02f4a` |
| Input is reported as truncated when any layer cut it | `lesson_f6d06bd73f8e` |
| File tools use no shell and refuse `.env` files | `lesson_99cf08fe588f` |
| Tools that run project scripts are not read-only | `lesson_ab41e09b44f1` |
| A failed start is awaited and returned | `lesson_038a68256725` |
| A PID file from before the last boot is ignored | `lesson_78dab8a503d7` |
| Installers and CI check the exact Node range | `lesson_6478dc39c6fb` |
| A registered entry point starts from a fresh clone | `lesson_65502f9ecf47` |

### More dropped designs

| Design | Why it was dropped | Look again if |
| --- | --- | --- |
| Find the totals in the kept end of the output | A coverage table follows them | The runner writes a structured report |
| Match a started server by port only | Wrong after a change of host | The adapter can never change host |
| A committed JavaScript build with a hygiene exemption | It failed from a fresh clone | The packages are published; then build in CI |

Not recorded as a lesson: "the old tests still judge the ported code". One old test file was largely
rewritten, so the pull request supports it only in part.

## Added 2026-12-26: proof of the install (Perpetua-Tools 547, AlphaClaw 44)

Both are drafts. The adapter needs the AlphaClaw side before a stored password works again.

- AlphaClaw writes `alphaclaw-instance.json` to its data folder at each start: a random key, address,
  port, version and program folder. `GET /instance-proof` signs a nonce with the key and with the
  address and port the request arrived on (`lesson_55c0ed788971`).
- For a server on this machine, the adapter checks the program folder and version, then the proof,
  and sends the password over the same connection. Without the proof it sends nothing.
- For another machine there is no proof. The password must come from `SETUP_PASSWORD`, and the
  environment must name that host and port. The adapter then checks only `/health` and sends the
  password over a new connection.
- AlphaClaw reads only the `.env` in its data folder, so the adapter ignores one in the checkout.
- AlphaClaw refuses to start while another server uses the data folder: it holds an exclusive SQLite
  lock on `alphaclaw.lock` for its whole life (`lesson_b30106fa8dcc`). An update starts the new
  process just before the old one exits, so it waits up to 5 seconds.
- On macOS and Linux a process drops its own lock when it opens and closes that file again (POSIX
  `fcntl`). Nothing else in AlphaClaw may open it.

| Dropped design | Why it was dropped | Look again if |
| --- | --- | --- |
| The port in the `.env` file decides | A second install can hold the same port on another loopback address | Never on its own |
| Fall back to the settings for an AlphaClaw without the proof | That is the gap the proof closes | Never; type the password |
| Read the folder from the process list | A relative command line does not show it on Windows | The system reports a process's working folder |
| Report path and version in `/health` | Any program can claim them, and everyone could read them | Never as proof |
| A lock file that only exists, or holds a PID | Stale after a crash, and a PID can be reused | Never; the lock used now is one the system frees |
| Ask the recorded server over HTTP whether it lives (`0217e64`, replaced in `097b9c2`) | A slow owner lost its folder, and the refused start had already written | Owners on several hosts or in containers must be kept apart; then use a service with leases |
| Stop when the record cannot be written | Breaks deployments that work today; clients already refuse without it | The record becomes needed for more than logins |

Limits: a malicious program of the same user can read the key and `.env`. A server in a container
sees another address than its client, so the proof does not match. The lock covers one host, and a
server from before it is not noticed. macOS, Linux and Docker were not tested.

## Closed after review 6519665437 (2026-12-27)

- Fixed in PR 547: `stopServer` signalled a PID from a file when any AlphaClaw answered on the
  recorded port, and checked nothing when the file had no port. The number may belong to another
  process by then (`lesson_8e933f68f895`). Now the server proves its own PID, or, when it is too
  old for that, the operating system must show the PID on the port (`lesson_af8c01ecacf0`).
  How PT uses this: `references/alphaclaw-commandeering.md`.

## Changed after review 6520473182 (2026-12-27)

- **Found server and PID file.** A server found by discovery keeps its own port and identity. A PID
  file for another port is a contradiction: `stopServer()` stops neither until `configure()` names
  one. Without discovery, a named PID file still leads to its port (`lesson_52e0516fe98a`).
- **Listener on a port.** Exact address, then the wildcard of the same family, then for IPv4 the
  IPv6 wildcard. `lsof` is asked for the family (`lesson_a8e0e264f4f3`).
- **Local Agents defaults.** They were `localhost` for a while, which can lead to another program on
  the IPv6 loopback. Now they are the IPv4 loopback address that the system reports. This replaces
  "New lines say `localhost`" above for defaults that receive data (`lesson_300c67facf74`).

| Dropped design | Why it was dropped | Look again if |
| --- | --- | --- |
| Compare the host in the PID record | The record holds only a PID and a port | The record gets a host |
| IPv6 wildcard for IPv6 only | Node listens there by default and serves IPv4 on it too | Never |
| One marker for the last found server | Another host spelling or a later discovery lost it | Never; each call carries it |
| Force IPv4 for a URL the operator set | It would override a deliberate choice | Never |
| End test children by PID | The number can belong to another process | Never |

Not tested: `lsof` on a real Mac, and a full AlphaClaw start.
