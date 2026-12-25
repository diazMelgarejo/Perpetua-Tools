/**
 * Where AlphaClaw lives on this machine.
 *
 * Two folders matter, and they are usually different: the source checkout (ALPHACLAW_ROOT),
 * and the data folder where a running AlphaClaw keeps `.env`, `.openclaw/` and its logs.
 */
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

/** The AlphaClaw checkout next to Perpetua-Tools, unless ALPHACLAW_ROOT says otherwise. */
export const ALPHACLAW_ROOT =
  process.env.ALPHACLAW_ROOT ||
  path.resolve(import.meta.dirname, "..", "..", "..", "..", "AlphaClaw");

/**
 * AlphaClaw's data folder: ALPHACLAW_ROOT_DIR (its own setting), ALPHACLAW_INSTALL_DIR
 * (the one the PT bootstrap uses), then AlphaClaw's default, `~/.alphaclaw`.
 */
export function alphaclawDataDir(): string {
  const configured = process.env.ALPHACLAW_ROOT_DIR || process.env.ALPHACLAW_INSTALL_DIR || "~/.alphaclaw";
  return path.resolve(configured.replace(/^~(?=$|[\\/])/, os.homedir()));
}

/** One value from a `.env` file, read the way AlphaClaw reads it; empty counts as missing. */
export function readEnvValue(envFile: string, name: string): string | undefined {
  let text: string;
  try {
    text = fs.readFileSync(envFile, "utf8");
  } catch {
    return undefined;
  }
  for (const line of text.split("\n")) {
    const entry = line.trim();
    if (entry.startsWith(`${name}=`)) return entry.slice(name.length + 1).trim() || undefined;
  }
  return undefined;
}

export interface SetupPassword {
  password: string;
  /** The `.env` file it was read from; absent when it came from the environment. */
  envFile?: string;
}

/** SETUP_PASSWORD from the environment, else the checkout's `.env`, else the data folder's. */
export function findSetupPasswordSource(): SetupPassword | undefined {
  const fromEnvironment = process.env.SETUP_PASSWORD?.trim();
  if (fromEnvironment) return { password: fromEnvironment };
  for (const folder of [process.env.ALPHACLAW_ROOT || ALPHACLAW_ROOT, alphaclawDataDir()]) {
    const envFile = path.join(folder, ".env");
    const password = readEnvValue(envFile, "SETUP_PASSWORD");
    if (password) return { password, envFile };
  }
  return undefined;
}

export function findSetupPassword(): string | undefined {
  return findSetupPasswordSource()?.password;
}

export function defaultPidFile(alphaclawRoot: string = ALPHACLAW_ROOT): string {
  return process.env.ALPHACLAW_PID_FILE || path.join(alphaclawRoot, "alphaclaw-server.pid");
}

/** Two lines, the PID and the port, so that a later process can tell which server this is. */
export function writePidFile(pidFile: string, pid: number, port: number): void {
  fs.mkdirSync(path.dirname(pidFile), { recursive: true });
  fs.writeFileSync(pidFile, `${pid}\n${port}\n`, "utf8");
}

export interface PidRecord {
  pid: number;
  /** Absent in a file written by an earlier version. */
  port?: number;
}

/**
 * The recorded server, or null. A file older than the last boot is ignored: its number
 * may now belong to an unrelated program, which stopServer() must never signal.
 */
export function readPidRecord(pidFile: string): PidRecord | null {
  try {
    const bootedAt = Date.now() - os.uptime() * 1000;
    if (fs.statSync(pidFile).mtimeMs < bootedAt - 1000) return null;
    const lines = fs.readFileSync(pidFile, "utf8").trim().split("\n");
    const [pid = 0, port = 0] = lines.map((line) => Number.parseInt(line, 10));
    if (!(pid > 0)) return null;
    return port > 0 ? { pid, port } : { pid };
  } catch {
    return null;
  }
}

export function readPidFile(pidFile: string): number | null {
  return readPidRecord(pidFile)?.pid ?? null;
}
