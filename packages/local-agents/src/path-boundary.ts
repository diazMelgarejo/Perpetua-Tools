/**
 * Path boundary for the MCP tools: only files under approved roots may be read.
 *
 * Paths outside the roots are rejected, and so are symlinks that lead out of them.
 * Text is redacted with the patterns of orchestrator/redaction.py, plus `.env` assignments.
 */
import fs from "node:fs";
import path from "node:path";

export interface ResolvePathOptions {
  roots?: string[];
  /** Require the target to exist (default true). */
  mustExist?: boolean;
  /** Folder that relative paths start from; defaults to the first root. */
  baseForRelative?: string;
}
export type ResolvedPath =
  | { ok: true; abs: string; root: string }
  | {
      ok: false;
      error: string;
      candidate?: string;
      abs?: string;
      root?: string;
      roots?: string[];
      rejectedOutsideRoots?: true;
    };

const REDACTED = "[REDACTED]";
const REDACTIONS: [pattern: RegExp, replacement: string][] = [
  [/\bAIza[0-9A-Za-z_-]{20,}\b/g, REDACTED],
  [/\b\d{8,10}:[A-Za-z0-9_-]{30,}\b/g, REDACTED],
  [/\bghp_[0-9A-Za-z]{20,}\b/g, REDACTED],
  [/\bgithub_pat_[0-9A-Za-z_]{20,}\b/g, REDACTED],
  [/\bsk-[A-Za-z0-9_-]{20,}\b/g, REDACTED],
  [/\bBearer\s+[A-Za-z0-9._-]{20,}\b/gi, REDACTED],
  [/\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b/g, REDACTED],
  // Secret assignments as written in .env files: keep the name, drop the value.
  [/^(\s*(?:SETUP_PASSWORD|API_KEY|TOKEN|SECRET|PASSWORD)\s*=\s*).+$/gim, `$1${REDACTED}`],
  [/^(\s*(?:export\s+)?[A-Z][A-Z0-9_]*(?:PASSWORD|API_KEY|TOKEN|SECRET)[ \t]*=[ \t]*).+$/gm, `$1${REDACTED}`],
];

/** Each may hold several roots, separated like PATH. */
const ROOT_ENV_KEYS = [
  "MCP_APPROVED_ROOTS",
  "ALPHACLAW_ROOT",
  "PERPETUA_TOOLS_ROOT",
  "ORAMA_SYSTEM_ROOT",
  "OPENCLAW_ROOT",
];

const PERPETUA_TOOLS_ROOT = path.resolve(import.meta.dirname, "..", "..", "..");

/** Approved roots from the environment plus `extraRoots`; this repository if there are none. */
export function getApprovedRoots(extraRoots: (string | null | undefined)[] = []): string[] {
  const configured = ROOT_ENV_KEYS.flatMap((key) => (process.env[key] ?? "").split(path.delimiter));
  const roots = [...configured.map((root) => root.trim()), ...extraRoots]
    .filter((root): root is string => Boolean(root))
    .map((root) => path.resolve(root));
  return roots.length > 0 ? [...new Set(roots)] : [PERPETUA_TOOLS_ROOT];
}

function realPath(target: string): string {
  try {
    return fs.realpathSync(target);
  } catch {
    return path.resolve(target);
  }
}

function isUnderRoot(target: string, root: string): boolean {
  const relative = path.relative(realPath(root), realPath(target));
  return relative === "" || (!relative.startsWith("..") && !path.isAbsolute(relative));
}

/** Resolve `inputPath` and check that it stays inside an approved root. */
export function resolveAllowedPath(inputPath: string, options: ResolvePathOptions = {}): ResolvedPath {
  if (!inputPath || typeof inputPath !== "string") return { ok: false, error: "path required" };
  if (inputPath.includes("\0")) return { ok: false, error: "invalid path" };

  const { mustExist = true } = options;
  const roots = options.roots?.length ? options.roots.map((root) => path.resolve(root)) : getApprovedRoots();
  const candidate = path.resolve(options.baseForRelative || roots[0] || process.cwd(), inputPath);

  const root = roots.find((approved) => isUnderRoot(candidate, approved));
  if (!root) {
    return {
      ok: false,
      error: `path outside approved MCP roots: ${candidate}`,
      candidate,
      roots,
      rejectedOutsideRoots: true,
    };
  }
  if (!mustExist) return { ok: true, abs: candidate, root };
  if (!fs.existsSync(candidate)) return { ok: false, error: `path not found: ${candidate}`, candidate, root };

  let abs: string;
  try {
    abs = fs.realpathSync(candidate);
  } catch (error) {
    return { ok: false, error: error instanceof Error ? error.message : String(error), candidate, root };
  }
  if (!isUnderRoot(abs, root)) {
    return { ok: false, error: "path escapes approved root via symlink", candidate, abs, root };
  }
  return { ok: true, abs, root };
}

/** Remove secrets and email addresses from text before it leaves the machine. */
export function redactLogText(text: string): string {
  if (!text || typeof text !== "string") return text;
  return REDACTIONS.reduce((result, [pattern, replacement]) => result.replace(pattern, replacement), text);
}
