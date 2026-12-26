/**
 * AlphaClaw adapter: the one HTTP + CLI client Perpetua-Tools uses to drive AlphaClaw.
 *
 * It only talks to AlphaClaw's HTTP API and its CLI. It never imports AlphaClaw code.
 * Contract: docs/adapter-interface-contract.md
 *
 * Runs as TypeScript directly on Node (type stripping), so there is no build step.
 */
import childProcess from "node:child_process";
import { once } from "node:events";
import fs from "node:fs";
import http from "node:http";
import type { Socket } from "node:net";
import path from "node:path";
import {
  ALPHACLAW_ROOT,
  alphaclawDataDir,
  defaultPidFile,
  findSetupPassword,
  findSetupPasswordSource,
  type SetupPassword,
  readEnvValue,
  readPidRecord,
  writePidFile,
} from "./install.ts";
import { expectedInstance, isProofFor, newNonce } from "./instance.ts";
import { REDACTED, isSecretName, redact } from "./redact.ts";

export {
  ALPHACLAW_ROOT,
  REDACTED,
  alphaclawDataDir,
  defaultPidFile,
  findSetupPassword,
  readEnvValue,
  redact,
};

// ─── Types ────────────────────────────────────────────────────────────────────

/** Every call resolves to a result; network failures become `{ ok: false, error }`. */
export interface ApiResult {
  ok: boolean;
  status?: number;
  body?: unknown;
  error?: string;
}
export interface LoginResult extends ApiResult {
  authenticated: boolean;
}
export interface AuthStatusResult extends ApiResult {
  /** AlphaClaw has a SETUP_PASSWORD. It does not report whether *this* session is logged in. */
  authEnabled?: boolean;
}
export interface OnboardStatusResult extends ApiResult {
  onboarded?: boolean;
}
export interface VersionResult extends ApiResult {
  version?: unknown;
}
export interface ModelsResult extends ApiResult {
  models?: unknown;
}
export interface ModelsConfigResult extends ApiResult {
  config?: unknown;
}
export interface EnvResult extends ApiResult {
  /** Name to value; a secret that is set reads `[REDACTED]`, one that is not reads "". */
  env?: Record<string, string>;
}
export interface EnvVar {
  key: string;
  value: string;
}
export interface WatchdogEventsResult extends ApiResult {
  events?: unknown;
}
export interface WatchdogLogsResult extends ApiResult {
  logs?: unknown;
  tailBytes?: number;
}
export interface DiscoverPortResult {
  found: boolean;
  port?: number;
  host?: string;
}
export interface StartServerOptions {
  /** Port to start on; defaults to the active port. */
  port?: number;
  /** AlphaClaw project root; defaults to ALPHACLAW_ROOT. */
  alphaclawRoot?: string;
  /** Append the server's output here; without it the output is dropped. */
  logFile?: string;
  /** Defaults to `defaultPidFile(alphaclawRoot)`. */
  pidFile?: string | null;
}
export interface StartServerResult {
  ok: boolean;
  port: number;
  already?: boolean;
  pid?: number;
  pidFile?: string;
  error?: string;
}
export interface StopServerOptions {
  alphaclawRoot?: string;
  pidFile?: string;
  signal?: NodeJS.Signals | number;
  /** How long to wait before SIGKILL. */
  graceMs?: number;
}
export interface StopServerResult {
  ok: boolean;
  port: number;
  already?: boolean;
  stopped?: boolean;
  forced?: boolean;
  pid?: number;
  error?: string;
}
export interface WaitForReadyOptions {
  timeoutMs?: number;
  intervalMs?: number;
}
export interface WaitForReadyResult {
  ready: boolean;
  elapsed: number;
  error?: string;
}
export interface EnsureRunningResult extends StartServerResult {
  commandeered?: boolean;
  started?: boolean;
  elapsed?: number;
}

interface HttpResponse {
  status: number;
  body: any;
}
interface Target {
  host: string;
  port: number;
}
/** One server and our login there. It is replaced, never moved to another server. */
interface Session extends Target {
  cookie: string | null;
  /** Kept in memory only, to log in again when the session expires. */
  password: string | null;
  /** The password was found on this machine, so each login first checks who receives it. */
  stored?: SetupPassword;
  /** A login in progress. */
  login?: Promise<LoginResult>;
}
/** A child this adapter spawned. */
interface StartedServer {
  pid: number;
  /** The host the adapter pointed at when it started this server on this machine. */
  host: string;
  pidFile: string;
  /** Why it stopped, once it has. */
  exit: string | null;
}
interface RequestOptions {
  /** Defaults to the adapter's session at the time of the call. */
  session?: Session;
  body?: unknown;
  timeout?: number;
  withCookie?: boolean;
  /** Ask this server instead of the adapter's own. */
  target?: Target;
  connection?: Connection;
}
/** One kept-open connection, so that what was proved about the server still holds for the login. */
interface Connection {
  agent: http.Agent;
  /** Set by the first request; a later one is not sent over any other socket. */
  socket?: Socket;
}

// ─── Defaults ─────────────────────────────────────────────────────────────────

export const DEFAULT_PORT = Number.parseInt(process.env.ALPHACLAW_PORT || "3000", 10);
export const DEFAULT_HOST = process.env.ALPHACLAW_HOST || "localhost";
/** Tried in order by discoverPort(); same list as alphaclaw_bootstrap.py. */
export const CANDIDATE_PORTS = [3000, 3001, 18789, 11435, 8080, 4000, 9000];
/** AlphaClaw refuses this port: it belongs to the OpenClaw gateway. */
const GATEWAY_PORT = 18789;
/** For calls that AlphaClaw answers only after a restart, a repair or an openclaw command. */
const SLOW_CALL_MS = 60_000;

// ─── Helpers ──────────────────────────────────────────────────────────────────

const messageOf = (error: unknown): string =>
  error instanceof Error ? error.message : String(error);

const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

const newSession = ({ host, port }: Target): Session => ({ host, port, cookie: null, password: null });

const refused = (error: string): LoginResult => ({ ok: false, authenticated: false, error });
const SUPERSEDED = "Login superseded: the adapter was logged out, logged in again or pointed elsewhere";

/** A whole address is matched, because a name such as 127.example.org can point anywhere. */
const isLoopback = (host: string): boolean =>
  host === "localhost" || /^127(\.\d{1,3}){3}$/.test(host);

/** Whether the environment, which holds the password, also names `target` as its server. */
function isNamedByEnvironment({ host, port }: Target): boolean {
  const { ALPHACLAW_HOST: namedHost, ALPHACLAW_PORT: namedPort } = process.env;
  return host === namedHost && port === Number(namedPort || 3000);
}

function isRunning(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    return (error as NodeJS.ErrnoException).code !== "ESRCH";
  }
}

/**
 * AlphaClaw serves `/api/watchdog/logs?tail=<bytes>`, so turn a line count into bytes
 * (512 per line, 1 KiB to 64 KiB, at most 200 lines).
 */
export function watchdogLogTailBytes(lines = 50): number {
  return Math.min(Math.max(clampLogLines(lines) * 512, 1024), 65536);
}

/** A usable line count: whole, at most 200, and 50 when the input makes no sense. */
export function clampLogLines(lines: unknown = 50): number {
  const wanted = Number(lines);
  return Number.isFinite(wanted) && wanted >= 1 ? Math.min(Math.floor(wanted), 200) : 50;
}

/** The last `lines` lines of a log, without its trailing newline. */
export function lastLines(text: string, lines?: number): string {
  return text.trimEnd().split("\n").slice(-clampLogLines(lines)).join("\n");
}

/** AlphaClaw's /health reports its gateway. Other programs answer 200 on these ports too. */
const isAlphaClaw = ({ status, body }: { status?: number; body?: any }): boolean =>
  status === 200 && typeof body?.gateway === "string";

// ─── Adapter ──────────────────────────────────────────────────────────────────

/** Create an adapter with its own target, session and servers. */
export function createAdapter() {
  let session = newSession({ host: DEFAULT_HOST, port: DEFAULT_PORT });
  /** The servers this adapter started, by port. */
  const servers = new Map<number, StartedServer>();
  let lifecycle: Promise<unknown> = Promise.resolve();

  /** Point later calls at another host or port. A session never follows to another server. */
  function configure(target: Partial<Target> = {}): void {
    const { host = session.host, port = session.port } = target;
    if (host !== session.host || port !== session.port) session = newSession({ host, port });
  }

  function request(method: string, urlPath: string, options: RequestOptions = {}): Promise<HttpResponse> {
    const { body, timeout = 8000, withCookie = true, session: own = session, target = own, connection } = options;
    const payload = body === undefined ? null : JSON.stringify(body);
    const headers: http.OutgoingHttpHeaders = {
      "Content-Type": "application/json",
      Accept: "application/json",
      ...(withCookie && own.cookie ? { Cookie: own.cookie } : {}),
      ...(payload ? { "Content-Length": Buffer.byteLength(payload) } : {}),
    };

    return new Promise((resolve, reject) => {
      const address = {
        hostname: target.host,
        port: target.port,
        // AlphaClaw listens on IPv4 unless told otherwise. Another program can hold the same port on
        // the IPv6 loopback address, and "localhost" may mean either.
        ...(target.host === "localhost" ? { family: 4 } : {}),
      };
      const req = http.request({ ...address, path: urlPath, method, headers, agent: connection?.agent }, (res) => {
        res.on("close", () => reject(new Error(`HTTP error — the answer was cut short: ${method} ${urlPath}`)));
        const setCookie = res.headers["set-cookie"];
        // Only the session's own server may set its cookie, not one that is merely probed, and
        // not with a refusal: that is no new session.
        if (setCookie && target === own && (res.statusCode ?? 0) < 400) own.cookie = setCookie.map((entry) => entry.split(";")[0]).join("; ");

        const chunks: Buffer[] = [];
        res.on("data", (chunk: Buffer) => chunks.push(chunk));
        res.on("end", () => {
          const text = Buffer.concat(chunks).toString("utf8");
          let parsed: unknown = text;
          try {
            parsed = JSON.parse(text);
          } catch {
            /* not JSON: hand back the text */
          }
          resolve({ status: res.statusCode ?? 0, body: parsed });
        });
      });
      req.setTimeout(timeout, () => {
        req.destroy();
        reject(new Error(`HTTP timeout after ${timeout}ms: ${method} ${urlPath}`));
      });
      req.on("error", (error) => 
        reject(new Error(`HTTP error — ${error.message}: ${method} http://${target.host}:${target.port}${urlPath}`))
      );
      const finish = () => req.end(payload ?? undefined);
      if (!connection) return finish();
      // Nothing is written before the socket is known.
      req.on("socket", (socket) => {
        connection.socket ??= socket;
        if (socket === connection.socket) finish();
        else req.destroy(new Error("the connection was replaced"));
      });
    });
  }

  /** Send a request; if the session has expired, log in again and retry once. */
  async function send(method: string, urlPath: string, options: RequestOptions = {}): Promise<HttpResponse> {
    const { session: own = session, withCookie = true } = options;
    const attempt = () => request(method, urlPath, { ...options, session: own });
    if (withCookie && own.login) await own.login;
    const sent = own.cookie;
    const response = await attempt();
    // A caller that has moved on gets the 401 as it is: nothing is replayed for them.
    if (response.status !== 401 || !withCookie || own !== session) return response;
    // Unless another call has renewed the cookie meanwhile, one login serves everyone waiting.
    if (own.login || own.cookie === sent) {
      const renewal = own.login ?? (own.password === null ? undefined : authenticate(own, own.password));
      if (!(await renewal)?.ok || own !== session) return response;
    }
    return attempt();
  }

  /** Send a request and shape the answer; a failed request becomes `{ ok: false, error }`. */
  async function call<T extends object>(
    method: string,
    urlPath: string,
    shape: (response: HttpResponse, ok: boolean) => T,
    options?: RequestOptions
  ): Promise<T | { ok: false; error: string }> {
    try {
      const response = await send(method, urlPath, options);
      return shape(response, response.status < 400);
    } catch (error) {
      return { ok: false, error: messageOf(error) };
    }
  }

  const plain = ({ status, body }: HttpResponse, ok: boolean): ApiResult => ({ ok, status, body });
  const get = (urlPath: string, timeout?: number): Promise<ApiResult> => call("GET", urlPath, plain, { timeout });
  const post = (urlPath: string, timeout?: number): Promise<ApiResult> =>
    call("POST", urlPath, plain, { body: {}, timeout });
  const put = (urlPath: string, body: object, timeout?: number): Promise<ApiResult> =>
    call("PUT", urlPath, plain, { body, timeout });

  // ── No session needed ──────────────────────────────────────────────────────

  const health = (): Promise<ApiResult> =>
    call("GET", "/health", ({ status, body }) => ({ ok: status === 200, status, body }), {
      withCookie: false,
      timeout: 4000,
    });

  const authStatus = (): Promise<AuthStatusResult> =>
    call("GET", "/api/auth/status", ({ body }, ok) => ({ ok, ...body }), { withCookie: false });

  // ── Session: everything below needs a login ─────────────────────────────

  /** Mark a login as in progress, so that calls on the same session wait for it. */
  function track(own: Session, attempt: Promise<LoginResult>): Promise<LoginResult> {
    const tracked: Promise<LoginResult> = attempt.finally(() => {
      if (own.login === tracked) own.login = undefined;
    });
    return (own.login = tracked);
  }

  /** Why the server at the other end of `connection` may not have the stored password, or null. */
  async function whyNotSend(own: Session, envFile: string | undefined, connection: Connection): Promise<string | null> {
    const server = `${own.host}:${own.port}`;
    const elsewhere = `The stored password is not for ${server}; pass an explicit password`;
    const expected = expectedInstance();
    const isLocal = isLoopback(own.host) || ("instance" in expected && own.host === expected.instance.address);
    if (!isLocal) {
      // Another machine's record is out of reach. A password from a file never leaves this one.
      if (envFile || !isNamedByEnvironment(own)) return elsewhere;
      const answer = await probe(own).catch(() => null);
      return answer && isAlphaClaw(answer) ? null : `No AlphaClaw answers on ${server}`;
    }
    if ("refusal" in expected) return `The stored password is not for ${server}: ${expected.refusal}, or pass an explicit password`;
    const { instance } = expected;
    if (own.port !== instance.port) return elsewhere;
    const nonce = newNonce();
    const answer = await request("GET", `/instance-proof?nonce=${nonce}`, {
      session: own,
      withCookie: false,
      timeout: 4000,
      connection,
    }).catch(() => null);
    if (!answer) return `No AlphaClaw answers on ${server}`;
    const { remoteAddress: address, remotePort: port } = connection.socket!;
    if (answer.status === 200 && isProofFor(instance, nonce, answer.body?.proof, { address, port })) return null;
    return `The stored password is not for ${server}: another program or AlphaClaw install answers there; pass an explicit password`;
  }

  async function postPassword(own: Session, password: string, stored = own.stored): Promise<LoginResult> {
    if (!stored) return sendPassword(own, password);
    const connection: Connection = { agent: new http.Agent({ keepAlive: true, maxSockets: 1 }) };
    try {
      const reason = await whyNotSend(own, stored.envFile, connection);
      if (own !== session) return refused(SUPERSEDED);
      if (reason) return refused(reason);
      const result = await sendPassword(own, password, connection.socket && connection);
      if (result.ok) own.stored = stored;
      return result;
    } finally {
      connection.agent.destroy();
    }
  }

  async function sendPassword(own: Session, password: string, connection?: Connection): Promise<LoginResult> {
    const result: ApiResult = await call("POST", "/api/auth/login", plain, {
      body: { password },
      withCookie: false,
      session: own,
      connection,
    });
    if (own !== session) {
      own.cookie = own.password = null;
      return refused(SUPERSEDED);
    }
    if (result.status === 200) {
      own.password = password;
      return { ok: true, authenticated: true };
    }
    // Forget a password the server refuses, so that renewals cannot trip AlphaClaw's lockout.
    // A dropped connection or a server error says nothing about the password.
    if (result.status !== undefined && result.status < 500) own.password = null;
    return { ...result, ok: false, authenticated: false };
  }

  const authenticate = (own: Session, password: string) => track(own, postPassword(own, password));

  /** Log in with SETUP_PASSWORD. The session lasts for later calls and renews itself. */
  function login(password: string): Promise<LoginResult> {
    session = newSession(session);
    return authenticate(session, password);
  }

  /**
   * Log in with the password stored on this machine, but only to the install it belongs to.
   * The target is fixed here: if it changes during the check, no password is sent.
   */
  function loginInstalled(): Promise<LoginResult> {
    const stored = findSetupPasswordSource();
    if (!stored) return Promise.resolve(refused("SETUP_PASSWORD is not configured; password required"));
    // One at a time, so that an older attempt cannot undo a newer one.
    const own = session;
    const attempt = Promise.resolve(own.login).then(() => postPassword(own, stored.password, stored));
    return track(own, attempt);
  }

  /** Rejects when AlphaClaw cannot be reached, but always forgets the session. */
  async function logout(): Promise<{ ok: boolean }> {
    const own = session;
    session = newSession(own);
    const sent = request("POST", "/api/auth/logout", { session: own });
    own.cookie = own.password = null;
    await sent;
    return { ok: true };
  }

  const onboardStatus = (): Promise<OnboardStatusResult> =>
    call("GET", "/api/onboard/status", ({ body }, ok) => ({ ok, ...body }));

  const version = (): Promise<VersionResult> =>
    call("GET", "/api/alphaclaw/version", ({ status, body }, ok) => ({
      ok,
      status,
      version: body?.currentVersion,
      body,
    }));

  const getModels = (): Promise<ModelsResult> =>
    call("GET", "/api/models", ({ status, body }, ok) => ({ ok, status, models: body?.models || body }));

  /** Model routing, with the stored provider credentials redacted. */
  const getModelsConfig = (): Promise<ModelsConfigResult> =>
    call("GET", "/api/models/config", ({ status, body }, ok) => ({ ok, status, config: redact(body) }));

  /** AlphaClaw's environment variables. The values of secrets are redacted. */
  const getEnv = (): Promise<EnvResult> =>
    call("GET", "/api/env", ({ status, body }, ok) => {
      const vars: EnvVar[] = Array.isArray(body?.vars) ? body.vars : [];
      const env = vars.map(({ key, value }) => [key, value && isSecretName(key) ? REDACTED : value]);
      return { ok, status, env: Object.fromEntries(env) };
    });

  /**
   * Save the environment variables. AlphaClaw replaces its whole list, so pass every variable
   * that should remain. Redacted values are refused: saving them would destroy the secrets.
   */
  async function putEnv(input: EnvVar[] | { vars: EnvVar[] }): Promise<ApiResult> {
    const vars = Array.isArray(input) ? input : input?.vars;
    if (!Array.isArray(vars)) return { ok: false, error: "putEnv needs a list of { key, value }" };
    const redacted = vars.filter(({ value }) => value === REDACTED).map(({ key }) => key);
    if (redacted.length > 0) {
      return { ok: false, error: `Refusing to save redacted values for: ${redacted.join(", ")}` };
    }
    return put("/api/env", { vars });
  }

  const watchdogEvents = (): Promise<WatchdogEventsResult> =>
    call("GET", "/api/watchdog/events", ({ status, body }, ok) => ({ ok, status, events: body?.events || body }));

  /** The last `lines` lines of the watchdog log (at most 200). */
  function watchdogLogs(lines = 50): Promise<WatchdogLogsResult> {
    const tailBytes = watchdogLogTailBytes(lines);
    return call("GET", `/api/watchdog/logs?tail=${tailBytes}`, ({ status, body }, ok) => ({
      ok,
      status,
      logs: typeof body === "string" ? lastLines(body, lines) : body,
      tailBytes,
    }));
  }

  // ── Discovery and lifecycle ────────────────────────────────────────────────

  /** GET /health on a given server, leaving the session out of it. */
  const probe = (target: Target, timeout = 4000): Promise<HttpResponse> =>
    request("GET", "/health", { target, timeout, withCookie: false });

  /** Run starts and stops one after another, so that each sees what the last one did. */
  function inTurn<T>(job: () => Promise<T>): Promise<T> {
    const result = lifecycle.then(job);
    lifecycle = result.catch(() => {});
    return result;
  }

  /** Find a running AlphaClaw and point this adapter at it. Leaves the target alone if none answers. */
  async function discoverPort(
    probeHost: string = DEFAULT_HOST,
    ports: readonly number[] = CANDIDATE_PORTS,
    timeoutMs = 2000
  ): Promise<DiscoverPortResult> {
    for (const candidate of ports) {
      const target = { host: probeHost, port: candidate };
      const answer = await probe(target, timeoutMs).catch(() => null);
      if (answer && isAlphaClaw(answer)) {
        configure(target);
        return { found: true, ...target };
      }
    }
    return { found: false };
  }

  /** Start AlphaClaw in the background, or reuse the instance already on that port. */
  function startServer(options: StartServerOptions = {}): Promise<StartServerResult> {
    const port = options.port || session.port;
    if (port === GATEWAY_PORT) {
      return Promise.resolve({ ok: false, error: `Port ${port} is reserved for the OpenClaw gateway`, port });
    }
    // Point at the port the server will use, not the one this adapter used before.
    configure({ port });
    const target = { host: session.host, port };
    return inTurn(() => launch(target, options));
  }

  async function launch(target: Target, options: StartServerOptions): Promise<StartServerResult> {
    const { port } = target;
    const root = options.alphaclawRoot || ALPHACLAW_ROOT;

    const ours = servers.get(port);
    if (ours && !ours.exit) return { ok: true, already: true, pid: ours.pid, port };
    const running = await probe(target).catch(() => null);
    if (running && isAlphaClaw(running)) return { ok: true, already: true, port };
    if (running) return { ok: false, error: `Port ${port} is in use by another program`, port };

    const log = options.logFile ? fs.openSync(options.logFile, "a") : null;
    try {
      const child = childProcess.spawn("node", ["bin/alphaclaw.js", "start"], {
        cwd: root,
        env: { ...process.env, PORT: String(port) },
        detached: true,
        stdio: ["ignore", log ?? "ignore", log ?? "ignore"],
      });
      if (child.pid === undefined) {
        // Node reports a failed spawn later, as an event; unhandled, it would end this process.
        const [error] = await once(child, "error");
        return { ok: false, error: messageOf(error), port };
      }
      const pidFile = options.pidFile || defaultPidFile(root);
      const started: StartedServer = { pid: child.pid, host: target.host, pidFile: path.resolve(pidFile), exit: null };
      child.once?.("exit", (code, signal) => {
        started.exit = `AlphaClaw stopped (${signal ?? `exit code ${code}`}); is SETUP_PASSWORD set, and is no other AlphaClaw using its data folder?`;
      });
      child.unref();
      servers.set(port, started);
      writePidFile(pidFile, child.pid, port);
      return { ok: true, pid: child.pid, port, pidFile };
    } catch (error) {
      return { ok: false, error: messageOf(error), port };
    } finally {
      if (log !== null) fs.closeSync(log);
    }
  }

  /** Stop the server on the current port: `signal` first, SIGKILL after `graceMs`. */
  function stopServer(options: StopServerOptions = {}): Promise<StopServerResult> {
    const target = { host: session.host, port: session.port };
    return inTurn(() => halt(target, options));
  }

  async function halt(target: Target, options: StopServerOptions): Promise<StopServerResult> {
    const { alphaclawRoot, signal = "SIGTERM", graceMs = 5000 } = options;
    const named = options.pidFile || (alphaclawRoot ? defaultPidFile(alphaclawRoot) : undefined);

    // Our own running child needs no PID file, unless the caller names another server's.
    let ours = servers.get(target.port);
    if (ours && (ours.exit || (named && path.resolve(named) !== ours.pidFile))) ours = undefined;
    const pidFile = named ?? ours?.pidFile ?? defaultPidFile(ALPHACLAW_ROOT);

    let record = ours ? { pid: ours.pid, port: target.port } : readPidRecord(pidFile);
    // Unless the caller named the file, a record for another port is not this server.
    if (!named && record?.port !== undefined && record.port !== target.port) record = null;
    const port = record?.port ?? target.port;

    if (!record) {
      const answer = await probe(target).catch(() => null);
      if (!answer || !isAlphaClaw(answer)) return { ok: true, already: true, port };
      return { ok: false, error: "AlphaClaw is running but no PID file — commandeered instance", port };
    }
    const { pid } = record;

    const forget = () => {
      // Another server may have taken over the file since.
      if (readPidRecord(pidFile)?.pid === pid) fs.rmSync(pidFile, { force: true });
      if (servers.get(port)?.pid === pid) servers.delete(port);
    };

    // A PID from a file may have been reused, so AlphaClaw must still answer on its port.
    if (!ours && record.port !== undefined && isRunning(pid)) {
      // The PID is local, so the server must answer on this machine.
      const local = { host: isLoopback(target.host) ? target.host : "localhost", port };
      const answer = await probe(local).catch(() => null);
      if (!answer || !isAlphaClaw(answer)) {
        return { ok: false, error: `Not stopping PID ${pid}: no AlphaClaw answers on port ${port}`, port, pid };
      }
    }

    try {
      process.kill(pid, signal);
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "ESRCH") {
        return { ok: false, error: messageOf(error), port, pid };
      }
      forget();
      return { ok: true, already: true, port, pid };
    }

    const deadline = Date.now() + graceMs;
    while (Date.now() < deadline) {
      try {
        process.kill(pid, 0);
      } catch {
        forget();
        return { ok: true, stopped: true, port, pid };
      }
      await sleep(200);
    }

    try {
      process.kill(pid, "SIGKILL");
    } catch {
      /* it exited in the meantime */
    }
    // The kill takes a moment, and a start waiting its turn must not find the old server.
    for (let checks = 0; checks < 50 && isRunning(pid); checks++) await sleep(20);
    forget();
    return { ok: true, stopped: true, forced: true, port, pid };
  }

  /** The server this adapter started for that host and port. All loopback names mean this machine. */
  function startedAt({ host, port }: Target): StartedServer | undefined {
    const started = servers.get(port);
    if (!started) return undefined;
    return started.host === host || (isLoopback(started.host) && isLoopback(host)) ? started : undefined;
  }

  /** Poll /health until AlphaClaw answers, or the server this adapter started there has stopped. */
  function waitForReady(options: WaitForReadyOptions = {}): Promise<WaitForReadyResult> {
    const target = { host: session.host, port: session.port };
    return awaitReady(target, startedAt(target), options);
  }

  async function awaitReady(
    target: Target,
    child: StartedServer | undefined,
    { timeoutMs = 30_000, intervalMs = 500 }: WaitForReadyOptions = {}
  ): Promise<WaitForReadyResult> {
    const start = Date.now();
    while (Date.now() - start < timeoutMs) {
      const answer = await probe(target).catch(() => null);
      if (answer && isAlphaClaw(answer)) return { ready: true, elapsed: Date.now() - start };
      if (child?.exit) return { ready: false, elapsed: Date.now() - start, error: child.exit };
      await sleep(intervalMs);
    }
    return { ready: false, elapsed: Date.now() - start, error: "timeout" };
  }

  /** The usual entry point: reuse a running AlphaClaw, or start one and wait for it. */
  async function ensureRunning(options: StartServerOptions = {}): Promise<EnsureRunningResult> {
    const found = await discoverPort();
    if (found.found) return { ok: true, commandeered: true, port: found.port! };

    const starting = startServer(options);
    // startServer() has pointed the adapter at its server; keep that target through the wait.
    const target = { host: session.host, port: session.port };
    const started = await starting;
    if (!started.ok) return started;

    const { ready, elapsed, error } = await awaitReady(target, startedAt(target));
    return { ok: ready, started: true, port: started.port, pid: started.pid, elapsed, error };
  }

  return {
    configure,
    DEFAULT_PORT,
    DEFAULT_HOST,
    ALPHACLAW_ROOT,
    CANDIDATE_PORTS,

    login,
    loginInstalled,
    logout,
    authStatus,

    health,
    onboardStatus,
    version,

    status: () => get("/api/status"),
    gatewayStatus: () => get("/api/gateway-status", SLOW_CALL_MS),
    gatewayDashboard: () => get("/api/gateway/dashboard", SLOW_CALL_MS),
    restartGateway: () => post("/api/gateway/restart", SLOW_CALL_MS),
    restartStatus: () => get("/api/restart-status"),
    dismissRestartStatus: () => post("/api/restart-status/dismiss"),

    getModels,
    getModelsConfig,
    putModelsConfig: (config: object) => put("/api/models/config", config, SLOW_CALL_MS),
    getEnv,
    putEnv,

    watchdogStatus: () => get("/api/watchdog/status"),
    watchdogEvents,
    watchdogLogs,
    watchdogLogTailBytes,
    watchdogRepair: () => post("/api/watchdog/repair", SLOW_CALL_MS),
    tailLogs: watchdogLogs,

    discoverPort,
    startServer,
    stopServer,
    waitForReady,
    ensureRunning,
    defaultPidFile,
  };
}

export type AlphaClawAdapter = ReturnType<typeof createAdapter>;

/** The shared adapter most callers want. */
const adapter: AlphaClawAdapter = createAdapter();
export default adapter;
