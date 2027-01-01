# AlphaClaw Adapter Interface Contract

**Status:** Living document — update after every AlphaClaw upstream merge
**Version:** 0.9.9.9 (aligned with Perpetua-Tools)
**Last verified:** 2026-12-25 against the AlphaClaw source on `clean/macos-26` (read, not run live)

**Cross-repo context:**

- Architecture authority:
  [`orama-system/docs/2026-05-14--UNIFIED-ABSORPTION-PLAN.md`](../../orama-system/docs/2026-05-14--UNIFIED-ABSORPTION-PLAN.md)
- Shared types (PT-owned): `orchestrator/contracts.py` (`OrchestrationSession`, `TaskEnvelope`,
  `WorkerAssignment`, `WorkerResult`, `VerificationResult`)
- AlphaClaw is L1 (infra) — referenced here but never imported as a module

This is the invariant that Perpetua-Tools tests against. When AlphaClaw's surface changes, update
this document first, then update PT adapter code.

---

## 1. Prerequisites

AlphaClaw requires:

- Node.js `>=24.22.1 <25 || >=26.12.1`
- `SETUP_PASSWORD` set, in the environment or in `.env` in the data folder (§4); without it
  AlphaClaw exits with 1
- `pnpm install` completed
- `pnpm run build:ui` completed (required for UI assets)

---

## 2. CLI Surface (PT spawns these)

```bash
# Start server on default port (reads PORT from .env, default 3000)
node bin/alphaclaw.js start

# Start on custom port
node bin/alphaclaw.js start --port 3001   # not 18789: AlphaClaw refuses the OpenClaw gateway's port

# Version string
node bin/alphaclaw.js --version

# Build UI assets (required before first run)
node --run build:ui

# Run full test suite
node --run test

# Run watchdog suite only (faster)
node --run test:watchdog

# Run with coverage
node --run test:coverage
```

**Environment variable overrides:**

| Variable | Default | Purpose |
|----------|---------|---------|
| `PORT` | `3000` | HTTP server port |
| `SETUP_PASSWORD` | (required) | Password for session login |
| `ALPHACLAW_ROOT_DIR` | `~/.alphaclaw` | Data folder (§4); `--root-dir` wins over it |

PT starts AlphaClaw with `startServer()` in `packages/alphaclaw-adapter/src/index.ts`, which sets
`PORT`.
`ALPHACLAW_ROOT` is PT's own variable: the AlphaClaw source checkout.

---

## 3. HTTP API Surface

**Base URL:** `http://127.0.0.1:{PORT}` (default port 3000)

### 3.1 Control Plane — PT adapter uses these

| Method | Path | Auth | Source file | Response shape |
|--------|------|------|-------------|----------------|
| `GET` | `/health` | none | `routes/pages.js:4` | `{status:"healthy"\|"starting", gateway:"running"\|"starting"}`, always 200 |
| `GET` | `/api/status` | session | `routes/system.js:637` | gateway, versions, channels |
| `GET` | `/api/gateway-status` | session | `routes/system.js:802` | gateway process health |
| `GET` | `/api/gateway/dashboard` | session | `routes/system.js:863` | dashboard link; its URL holds a token |
| `POST` | `/api/gateway/restart` | session | `routes/system.js:913` | `{ok:true}` or error |
| `GET` | `/api/restart-status` | session | `routes/system.js:883` | restart state |
| `POST` | `/api/restart-status/dismiss` | session | `routes/system.js:897` | dismisses banner |
| `GET` | `/api/onboard/status` | session | `routes/onboarding.js:185` | `{onboarded:bool,...}` |
| `GET` | `/api/alphaclaw/version` | session | `routes/system.js:749` | `{ok, currentVersion, latestVersion,...}` |
| `GET` | `/api/models` | session | `routes/models.js:182` | model list |
| `GET` | `/api/models/config` | session | `routes/models.js:277` | routing config; `authProfiles` holds raw credentials (PT must redact) |
| `PUT` | `/api/models/config` | session | `routes/models.js:300` | update routing config; takes other fields than `GET` returns and can remove API keys, see below |
| `GET` | `/api/env` | session | `routes/system.js:472` | `{vars:[{key,value,...}],...}` with raw values (PT must redact) |
| `PUT` | `/api/env` | session | `routes/system.js:519` | body `{vars:[{key,value}]}`; replaces the whole list |

**session** — needs the cookie from `/api/auth/login`. `routes/auth.js:153` guards all of `/api`
except
the three routes in §3.2. (`SETUP_API_PREFIXES` in `lib/server/constants.js` only decides what the
proxy
forwards; it does not open any route.)

**Saving the model routing** (AlphaClaw 0.9.39-9, checked by running its own route on test data):

- `GET` returns `authProfiles`; `PUT` reads `profiles` and ignores `authProfiles`. To change a
  credential, send `profiles: [{id, type, provider, ...}]`. Each one replaces the stored profile
  with that `id`, and an API key is also written to `.env`.
- Every `PUT`, also one that only changes `primary`, makes the `<provider>:default` API keys follow
  `.env`. For each provider AlphaClaw maps to a variable, it stores the key found there, or removes
  that profile when there is none. Profiles with another name and OAuth profiles stay. So keep
  default API keys in `.env`, or look for ones that are only in the profile store before saving.
- `configuredModels` replaces the whole list, so a setting that is left out is gone.
  `getModelsConfig()` also hides settings such as `maxTokens`, because of their names. Send the real
  values.
- OpenClaw 2026.10.6 keeps the profiles in `agents/<agentId>/agent/openclaw-agent.sqlite`. AlphaClaw
  writes there if that file exists, else to the older `auth-profiles.json`.

Other programs also answer `/health` with 200, so PT accepts an instance as AlphaClaw only when
the body has
a `gateway` field. Otherwise it could send the password to a stranger.

### 3.2 Auth Endpoints — PT needs these to obtain a session

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| `POST` | `/api/auth/login` | none | Body: `{password: SETUP_PASSWORD}` → 200 and a session cookie; 401; 429 when locked out |
| `GET` | `/api/auth/status` | none | `{authEnabled: bool}`: a password is configured, not "you are logged in" |
| `POST` | `/api/auth/logout` | none | Invalidates session |

**PT login flow:**

1. `POST /api/auth/login` with `SETUP_PASSWORD`.
2. Keep the session cookie, and the password in memory only, for renewals.
3. Send the cookie with every session request.
4. On 401, log in again, but only after the server proves it is the installation (below), also when
   the session began with `login(password)`. Without that proof, send no password and return the 401.
   If the login itself is refused, forget the password, so that a changed one cannot trigger the
   lockout.
5. After that login, retry a `GET` once. A change is not sent again: another server may have taken
   over the address since, so the result says that nothing was changed and the caller decides.

An old, remote or otherwise unproven AlphaClaw therefore needs a new `login(password)` when its
session ends.

**Where PT finds the password:** the `SETUP_PASSWORD` variable, then `.env` in the data folder. A
`.env` in the checkout is ignored, because AlphaClaw does not read it either. The password is never
printed.

**Sending a stored password:** `loginInstalled()` finds it and logs in on the target the adapter has
when it is called. On this machine it does so only after that server proved that it is the
installation the password belongs to. A port, a path or a version does not prove that: two installs
can share them. A server on another machine cannot give this proof, so it never gets a stored
password.

1. At each start AlphaClaw writes `alphaclaw-instance.json` to its data folder (§4), with a new
   random key.
2. PT reads it from the folder that also holds `.env`. The program folder must be `ALPHACLAW_ROOT`,
   the version must be the one in its `package.json`, and the port must be the target's.
3. PT sends `GET /instance-proof?nonce=<64 hex characters>`. The server answers `{proof}`: the
   HMAC-SHA256, with that key, of the JSON array `["alphaclaw-instance-v1", nonce, address, port]`.
   Address and port are those the request arrived on, so that a program in between cannot pass the
   question on.
4. If the proof is right, PT sends the password over the same connection. Otherwise it sends nothing
   and says why. Each automatic renewal of a session repeats these steps.

This keeps the password from the wrong install, not from a malicious program that runs as the same
user: that can read the key and `.env`.

- After an update, AlphaClaw must be restarted. A version without the proof needs an explicit
  password, again for each new session.
- Another machine cannot prove itself this way, and AlphaClaw's plain HTTP would show the password
  on the way. A stored one is never sent there, also not from `SETUP_PASSWORD` when `ALPHACLAW_HOST`
  names that machine. To accept that risk, pass it to `login(password)`, or reach the server through
  an encrypted tunnel.
- Every address of this machine counts as this machine, whatever the record says.
- PT reaches `localhost` over IPv4 only, where AlphaClaw listens by default. For an AlphaClaw that
  listens on another address of this machine, set `ALPHACLAW_HOST` to the `address` in its record.
- An AlphaClaw in a container sees another address and port than PT does, so its proof does not match.
  Pass the password explicitly.

For any other target, pass the password to `login(password)`. The MCP tool `alphaclaw_login` does
both.

**PID file:** `startServer()` writes `alphaclaw-server.pid` in the checkout (`ALPHACLAW_PID_FILE`
overrides the path) with two lines, the PID and the port. It is only a hint: the system may have
given
the number to another program since. A file with only a PID is still read. A file that the caller
names (`pidFile`, or `alphaclawRoot` for its checkout) leads to the port in it, unless the adapter
found its server by discovery: that server and the file then contradict each other, and nothing is
stopped until `configure()` says which one is meant.

**Stopping:** `stopServer()` signals a child of the same adapter through its process handle. Any
other
server must answer `/health` as AlphaClaw and be identified first:

1. It signs a nonce with the key in the data folder, as for a login. The signal then goes to the
   `pid`
   in its record, also when the PID file names an older process, as after an update. The version
   need
   not match the checkout, because an updated AlphaClaw has to be stopped to be restarted.
2. If it signs nothing, because it is too old, the operating system must show the PID from the file
   on that port. A wrong signature is another install, and is never stopped.

Otherwise it returns `ok: false` and sends nothing. Before SIGKILL it identifies the server again;
if
that fails, it returns `ok: false` and the process keeps running.

`identify()` returns the same finding without changing anything: `identity` (`proven`, `old` or
`unverified`), `pid` when it is certain, `stoppable` and `advice`. `ensureRunning()` adds
`identity`,
`stoppable` and `advice` when it reuses a server. How PT uses them:
[commandeering AlphaClaw](../references/alphaclaw-commandeering.md).

### 3.3 Watchdog — PT observability hooks

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| `GET` | `/api/watchdog/status` | session | Watchdog health state |
| `GET` | `/api/watchdog/events` | session | Recent watchdog events |
| `GET` | `/api/watchdog/logs` | session | Log tail as text; `?tail=` counts bytes |
| `POST` | `/api/watchdog/repair` | session | Trigger self-repair |

---

## 4. Config File Schema

AlphaClaw keeps its files in its **data folder**: `--root-dir`, else `ALPHACLAW_ROOT_DIR`, else
`~/.alphaclaw`.
That is usually not the source checkout. PT's own bootstrap names it `ALPHACLAW_INSTALL_DIR`.

### `.env` (data folder)

```text
SETUP_PASSWORD=<required>
PORT=3000
```

Everything after `=` is the value, so do not add comments to a line. PT reads this to know the
password for auth. Never log or expose `SETUP_PASSWORD`.

### `alphaclaw-instance.json` (data folder)

Written by AlphaClaw at each start, with the same protection as `.env` or better: `key`, `pid`,
`address`, `port`, `version` and `appDir` (the program folder). It holds a secret, so never log it.
§3.2 says how PT uses it.

### `alphaclaw.lock` (data folder)

A running AlphaClaw holds an operating system lock on this file, so one data folder has at most one
server on a host. A second start on the folder exits with 1 before it writes anything, and only the
owner writes `alphaclaw-instance.json`. The system frees the lock when the server ends, however it
ends. PT must not open, copy or delete the file.

### `.openclaw/openclaw.json` (data folder)

```json
{
  "models": {
    "providers": {
      "<provider-name>": {
        "models": [{ "id": "<model-id>", ... }],
        "apiKey": "<redact-in-PT>"
      }
    }
  },
  "channels": { ... },
  "version": "..."
}
```

PT reads this via `GET /api/models/config` (authenticated) or via the MCP tool
`alphaclaw_read_config` (which redacts secrets automatically).

**Redaction rule:** PT must strip any key matching `/token|secret|password|key|auth|credential/i`
before logging, storing, or passing to orama-system.

Older files kept providers under `gateway.providers`; the MCP server still reads those.

### `.openclaw/hourly-sync.log` (data folder)

The hourly sync log. On Linux it is `/var/log/openclaw-hourly-sync.log`.

### LaunchAgent (macOS only)

```text
~/Library/LaunchAgents/com.alphaclaw.hourly-sync.plist
```

PT does not manage LaunchAgents directly. AlphaClaw manages its own LaunchAgent on macOS.

---

## 5. Log Format (OTel target — Gate 3)

AlphaClaw currently logs unstructured stdout. PT's process wrapper will parse and forward as OTel
spans.

**Current stdout pattern (examples):**

```text
[alphaclaw] git auth shim installed
[alphaclaw] Setup complete -- starting server
[alphaclaw] gateway started on port 3001
[watchdog] gateway health: ok
```

**Target format after PT wrapping:**

```json
{"ts":"2026-04-20T00:00:00Z","level":"info","service":"alphaclaw","component":"gateway","msg":"gateway started","port":3001,"traceId":"...","spanId":"..."}
```

The OTel emitter lives in orama-system: `plugins/alphaclaw_otel_emitter.py`. It reads PT's
structured output via OTLP gRPC → otel-collector → Tempo + Prometheus.

---

## 6. How to Enumerate Routes After an Upstream Merge

Run this in the AlphaClaw repo root to re-enumerate all HTTP routes:

```bash
grep -rn "app\.\(get\|post\|put\|delete\|patch\)" lib/server/routes/ \
  | grep -v "node_modules" \
  | sort
```

Then diff against §3 above and update this document. Any change to the control-plane endpoints in
§3.1 requires a corresponding update to `packages/alphaclaw-adapter/src/index.ts`.

---

## 7. Versioning

This contract tracks AlphaClaw version. Breaking changes require a semver bump in PT.

| AlphaClaw version | Contract version | Breaking changes |
|-------------------|------------------|-----------------|
| `0.9.9` (upstream) | `0.9.9.9` | Initial enumeration; corrected against the source on 2026-12-25 |

---

## 8. Reference

- System design: `../../../AlphaClaw/docs/system-design-three-repo-architecture.md` §3
- AlphaClaw routes: `lib/server/routes/` (18 route files)
- Auth guard: `lib/server/routes/auth.js:153`
- MCP server: `packages/alphaclaw-mcp/src/index.ts`
