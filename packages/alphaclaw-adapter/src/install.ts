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

/** SETUP_PASSWORD from the environment, else the checkout's `.env`, else the data folder's. */
export function findSetupPassword(): string | undefined {
  return (
    process.env.SETUP_PASSWORD?.trim() ||
    readEnvValue(path.join(process.env.ALPHACLAW_ROOT || ALPHACLAW_ROOT, ".env"), "SETUP_PASSWORD") ||
    readEnvValue(path.join(alphaclawDataDir(), ".env"), "SETUP_PASSWORD")
  );
}

export function defaultPidFile(alphaclawRoot: string = ALPHACLAW_ROOT): string {
  return process.env.ALPHACLAW_PID_FILE || path.join(alphaclawRoot, "alphaclaw-server.pid");
}

export function writePidFile(pidFile: string, pid: number): void {
  fs.mkdirSync(path.dirname(pidFile), { recursive: true });
  fs.writeFileSync(pidFile, String(pid), "utf8");
}

/**
 * The recorded server PID, or null. A file older than the last boot is ignored: its number
 * may now belong to an unrelated program, which stopServer() must never signal.
 */
export function readPidFile(pidFile: string): number | null {
  try {
    const bootedAt = Date.now() - os.uptime() * 1000;
    if (fs.statSync(pidFile).mtimeMs < bootedAt - 1000) return null;
    const pid = Number.parseInt(fs.readFileSync(pidFile, "utf8").trim(), 10);
    return Number.isFinite(pid) && pid > 0 ? pid : null;
  } catch {
    return null;
  }
}
