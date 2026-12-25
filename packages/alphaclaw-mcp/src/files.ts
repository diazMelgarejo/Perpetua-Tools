/** The tools that read AlphaClaw's files. They work while AlphaClaw is stopped. */
import fs from "node:fs";
import path from "node:path";
import {
  ALPHACLAW_ROOT,
  alphaclawDataDir,
  clampLogLines,
  lastLines,
  readEnvValue,
  redact,
} from "../../alphaclaw-adapter/src/index.ts";
import { getApprovedRoots, redactLogText, resolveAllowedPath } from "../../local-agents/src/path-boundary.ts";

const PERPETUA_TOOLS_ROOT = path.resolve(import.meta.dirname, "..", "..", "..");

// The path boundary reads its roots from the environment.
process.env.ALPHACLAW_ROOT ||= ALPHACLAW_ROOT;
process.env.PERPETUA_TOOLS_ROOT ||= PERPETUA_TOOLS_ROOT;

const messageOf = (error: unknown): string => (error instanceof Error ? error.message : String(error));

// ─── Path gate ────────────────────────────────────────────────────────────────

export function getPathGateConfig(): { projectRoot: string; perpetuaRoot: string; approvedRoots: string[] } {
  const projectRoot = process.env.ALPHACLAW_ROOT || ALPHACLAW_ROOT;
  return {
    projectRoot,
    perpetuaRoot: PERPETUA_TOOLS_ROOT,
    approvedRoots: getApprovedRoots([projectRoot, PERPETUA_TOOLS_ROOT]),
  };
}

export function evaluatePathGate(
  targetPath: string,
  roots: string[]
): { ok: true; abs: string } | { ok: false; error: string } {
  const allowed = resolveAllowedPath(targetPath, { roots, mustExist: false });
  return allowed.ok ? { ok: true, abs: allowed.abs } : { ok: false, error: allowed.error };
}

// ─── Readers ──────────────────────────────────────────────────────────────────

export interface ConfigResult {
  configured: boolean;
  config?: unknown;
  message?: string;
  error?: string;
}

/** openclaw.json with every secret redacted. */
export function readConfigFile(configPath: string, roots: string[]): ConfigResult {
  const gate = evaluatePathGate(configPath, roots);
  if (!gate.ok) return { configured: false, error: gate.error };
  if (!fs.existsSync(gate.abs)) {
    return { configured: false, message: "openclaw.json not found — run setup first." };
  }
  let text: string;
  try {
    text = fs.readFileSync(gate.abs, "utf8");
  } catch (error) {
    return { configured: false, error: messageOf(error) };
  }
  try {
    return { configured: true, config: redact(JSON.parse(text)) };
  } catch {
    // Node's parse errors quote the file, secrets included.
    return { configured: false, error: "openclaw.json is not valid JSON" };
  }
}

/** The configured providers. OpenClaw keeps them under `models`; older files used `gateway`. */
export function providersIn(config: any): { name: string; enabled: boolean; models: unknown[] }[] {
  const providers = config?.models?.providers ?? config?.gateway?.providers ?? config?.providers ?? {};
  return Object.entries<any>(providers).map(([name, info]) => ({
    name,
    enabled: info?.enabled !== false,
    models: Array.isArray(info?.models) ? info.models.map((model: any) => model?.id ?? model) : [],
  }));
}

/** The last lines of a log file, redacted. */
export function readLogTail(
  logPath: string,
  roots: string[],
  lines = 50
): { found: boolean; lines?: number; log?: string; message?: string; error?: string } {
  const gate = evaluatePathGate(logPath, roots);
  if (!gate.ok) return { found: false, error: gate.error };
  if (!fs.existsSync(gate.abs)) {
    return { found: false, message: "Log not found under approved AlphaClaw root" };
  }
  try {
    const log = redactLogText(lastLines(fs.readFileSync(gate.abs, "utf8"), lines));
    return { found: true, lines: clampLogLines(lines), log };
  } catch (error) {
    return { found: false, error: messageOf(error) };
  }
}

/** Is there a `.env` with a SETUP_PASSWORD? Never returns the value. */
export function readEnvVars(
  envPath: string,
  roots: string[]
): { env_file: boolean; setup_password?: boolean; message?: string; error?: string } {
  const gate = evaluatePathGate(envPath, roots);
  if (!gate.ok) return { env_file: false, error: gate.error };
  if (!fs.existsSync(gate.abs)) {
    return {
      env_file: false,
      setup_password: false,
      message: ".env not found — create it with SETUP_PASSWORD=yourpassword",
    };
  }
  const isSet = readEnvValue(gate.abs, "SETUP_PASSWORD") !== undefined;
  return {
    env_file: true,
    setup_password: isSet,
    message: isSet
      ? ".env exists and SETUP_PASSWORD is set ✓"
      : ".env exists but SETUP_PASSWORD is missing or empty",
  };
}

// ─── Tools ────────────────────────────────────────────────────────────────────

/**
 * A running AlphaClaw keeps these files in its data folder; a checkout used as its own data
 * folder has them too. Only these fixed files are read there: the folder is not an approved
 * root for the tools that take a path.
 */
function locate(...relative: string[]): { file: string; roots: string[] } {
  const { projectRoot, approvedRoots } = getPathGateConfig();
  const dataDir = alphaclawDataDir();
  const candidates = [dataDir, projectRoot].map((root) => path.join(root, ...relative));
  const file = candidates.find((candidate) => fs.existsSync(candidate)) ?? candidates[0]!;
  return { file, roots: [...approvedRoots, dataDir] };
}

export function readConfig(): ConfigResult {
  const { file, roots } = locate(".openclaw", "openclaw.json");
  return readConfigFile(file, roots);
}

export function listProviders() {
  const result = readConfig();
  return result.configured ? { providers: providersIn(result.config) } : result;
}

/** On Linux, AlphaClaw's cron job logs to /var/log instead of the data folder. */
const LINUX_SYNC_LOG = "/var/log/openclaw-hourly-sync.log";

export function tailSyncLog(lines?: number) {
  const { file, roots } = locate(".openclaw", "hourly-sync.log");
  if (process.platform === "linux" && !fs.existsSync(file)) {
    return readLogTail(LINUX_SYNC_LOG, [path.dirname(LINUX_SYNC_LOG)], lines);
  }
  return readLogTail(file, roots, lines);
}

export function checkEnv() {
  const { file, roots } = locate(".env");
  return readEnvVars(file, roots);
}
