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
import {
  ALPHACLAW_ROOT,
  alphaclawDataDir,
  defaultPidFile,
  findSetupPassword,
  readEnvValue,
  readPidFile,
  writePidFile,
} from "./install.ts";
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
interface RequestOptions {
  body?: unknown;
  timeout?: number;
  withCookie?: boolean;
  /** Ask this server instead of the adapter's own. */
  target?: Target;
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

/** Create an adapter with its own host, port, session cookie and server PID. */
export function createAdapter() {
  let host = DEFAULT_HOST;
  let port = DEFAULT_PORT;
  let cookie: string | null = null;
  /** Kept in memory only, to log in again when a session expires. */
  let sessionPassword: string | null = null;
  let serverPid: number | null = null;
  /** Why the server this adapter started has stopped, once it has. */
  let serverExit: string | null = null;

  /** Point later calls at another host or port. A session never follows to another server. */
  function configure(target: Partial<Target> = {}): void {
    const next = { host: target.host ?? host, port: target.port ?? port };
    if (next.host !== host || next.port !== port) cookie = sessionPassword = null;
    ({ host, port } = next);
  }

  function request(method: string, urlPath: string, options: RequestOptions = {}): Promise<HttpResponse> {
    const { body, timeout = 8000, withCookie = true, target = { host, port } } = options;
    const payload = body === undefined ? null : JSON.stringify(body);
    const headers: http.OutgoingHttpHeaders = {
      "Content-Type": "application/json",
      Accept: "application/json",
      ...(withCookie && cookie ? { Cookie: cookie } : {}),
      ...(payload ? { "Content-Length": Buffer.byteLength(payload) } : {}),
    };

    return new Promise((resolve, reject) => {
      const req = http.request({ hostname: target.host, port: target.port, path: urlPath, method, headers }, (res) => {
        const setCookie = res.headers["set-cookie"];
        if (setCookie) cookie = setCookie.map((entry) => entry.split(";")[0]).join("; ");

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
      if (payload) req.write(payload);
      req.end();
    });
  }

  /** Send a request; if the session has expired, log in again and retry once. */
  async function send(method: string, urlPath: string, options: RequestOptions = {}): Promise<HttpResponse> {
    const response = await request(method, urlPath, options);
    const { withCookie = true } = options;
    if (response.status !== 401 || !withCookie || sessionPassword === null) return response;
    // A refused login clears the password, so a changed one cannot trip AlphaClaw's lockout.
    return (await login(sessionPassword)).ok ? request(method, urlPath, options) : response;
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

  /** Log in with SETUP_PASSWORD. The session lasts for later calls and renews itself. */
  async function login(password: string): Promise<LoginResult> {
    cookie = null;
    sessionPassword = null;
    const result: ApiResult = await call("POST", "/api/auth/login", plain, {
      body: { password },
      withCookie: false,
    });
    if (result.status === 200) {
      sessionPassword = password;
      return { ok: true, authenticated: true };
    }
    return { ...result, ok: false, authenticated: false };
  }

  /** Rejects when AlphaClaw cannot be reached, but always forgets the session. */
  async function logout(): Promise<{ ok: boolean }> {
    sessionPassword = null;
    try {
      await request("POST", "/api/auth/logout");
    } finally {
      cookie = null;
    }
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

  /** Find a running AlphaClaw and point this adapter at it. Leaves the target alone if none answers. */
  async function discoverPort(
    probeHost: string = DEFAULT_HOST,
    ports: readonly number[] = CANDIDATE_PORTS,
    timeoutMs = 2000
  ): Promise<DiscoverPortResult> {
    for (const candidate of ports) {
      const target = { host: probeHost, port: candidate };
      const probe = { withCookie: false, timeout: timeoutMs, target };
      const answer = await request("GET", "/health", probe).catch(() => null);
      if (answer && isAlphaClaw(answer)) {
        configure(target);
        return { found: true, ...target };
      }
    }
    return { found: false };
  }

  /** Start AlphaClaw in the background, or reuse the instance already on that port. */
  async function startServer(options: StartServerOptions = {}): Promise<StartServerResult> {
    const target = options.port || port;
    const root = options.alphaclawRoot || ALPHACLAW_ROOT;

    if (target === GATEWAY_PORT) {
      return { ok: false, error: `Port ${target} is reserved for the OpenClaw gateway`, port: target };
    }

    // Probe the port the server will use, not the one this adapter used before.
    configure({ port: target });
    const running = await health();
    if (isAlphaClaw(running)) return { ok: true, already: true, port: target };
    if (running.status !== undefined) {
      return { ok: false, error: `Port ${target} is in use by another program`, port: target };
    }

    const log = options.logFile ? fs.openSync(options.logFile, "a") : null;
    try {
      const child = childProcess.spawn("node", ["bin/alphaclaw.js", "start"], {
        cwd: root,
        env: { ...process.env, PORT: String(target) },
        detached: true,
        stdio: ["ignore", log ?? "ignore", log ?? "ignore"],
      });
      if (child.pid === undefined) {
        // Node reports a failed spawn later, as an event; unhandled, it would end this process.
        const [error] = await once(child, "error");
        return { ok: false, error: messageOf(error), port: target };
      }
      serverExit = null;
      child.once?.("exit", (code, signal) => {
        serverExit = `AlphaClaw stopped (${signal ?? `exit code ${code}`}); is SETUP_PASSWORD set?`;
      });
      child.unref();
      serverPid = child.pid;
      const pidFile = options.pidFile || defaultPidFile(root);
      writePidFile(pidFile, child.pid);
      return { ok: true, pid: child.pid, port: target, pidFile };
    } catch (error) {
      return { ok: false, error: messageOf(error), port: target };
    } finally {
      if (log !== null) fs.closeSync(log);
    }
  }

  /** Stop the server startServer() started: `signal` first, SIGKILL after `graceMs`. */
  async function stopServer(options: StopServerOptions = {}): Promise<StopServerResult> {
    const { alphaclawRoot, signal = "SIGTERM", graceMs = 5000 } = options;
    const pidFile = options.pidFile || defaultPidFile(alphaclawRoot || ALPHACLAW_ROOT);
    const pid = readPidFile(pidFile) || serverPid;

    if (!pid) {
      if (!isAlphaClaw(await health())) return { ok: true, already: true, port };
      return { ok: false, error: "AlphaClaw is running but no PID file — commandeered instance", port };
    }

    const forget = () => {
      fs.rmSync(pidFile, { force: true });
      serverPid = null;
    };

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
    forget();
    return { ok: true, stopped: true, forced: true, port, pid };
  }

  /** Poll /health until AlphaClaw answers, or the server this adapter started has stopped. */
  async function waitForReady(options: WaitForReadyOptions = {}): Promise<WaitForReadyResult> {
    const { timeoutMs = 30_000, intervalMs = 500 } = options;
    const start = Date.now();
    while (Date.now() - start < timeoutMs) {
      if (isAlphaClaw(await health())) return { ready: true, elapsed: Date.now() - start };
      if (serverExit) return { ready: false, elapsed: Date.now() - start, error: serverExit };
      await sleep(intervalMs);
    }
    return { ready: false, elapsed: Date.now() - start, error: "timeout" };
  }

  /** The usual entry point: reuse a running AlphaClaw, or start one and wait for it. */
  async function ensureRunning(options: StartServerOptions = {}): Promise<EnsureRunningResult> {
    const found = await discoverPort();
    if (found.found) return { ok: true, commandeered: true, port: found.port! };

    const started = await startServer(options);
    if (!started.ok) return started;

    const { ready, elapsed, error } = await waitForReady();
    return { ok: ready, started: true, port: started.port, pid: started.pid, elapsed, error };
  }

  return {
    configure,
    DEFAULT_PORT,
    DEFAULT_HOST,
    ALPHACLAW_ROOT,
    CANDIDATE_PORTS,

    login,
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
