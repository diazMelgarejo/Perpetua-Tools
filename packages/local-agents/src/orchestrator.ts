/**
 * Hands code tasks to the local models: Claude plans and reviews, they read and draft.
 *
 * Every file goes through the path boundary and is redacted first. Patches are only
 * proposed, never applied. alphaclaw-mcp and mcp-stdio.ts expose these as MCP tools.
 */
import fs from "node:fs";
import path from "node:path";
import {
  LocalAgentClient,
  MAX_FILE_CHARS,
  askLocalAgentAboutCode,
  proposeCodeEdit,
  type Backend,
} from "./client.ts";
import { getApprovedRoots, redactLogText, resolveAllowedPath } from "./path-boundary.ts";

export { getApprovedRoots, redactLogText, resolveAllowedPath };

export interface ReadFileOptions {
  roots?: string[];
  extraRoots?: string[];
  baseForRelative?: string;
}
export type SafeFile =
  | { ok: true; abs: string; content: string; truncated: boolean; originalSize?: number }
  | { ok: false; error: string; abs: string };

const REVIEW_NOTE =
  "⚠ Claude must review this patch before applying. Use `git apply --check` to validate.";
const REVIEWED_EXTENSIONS = new Set([".js", ".ts", ".json"]);

/** `.env` files hold credentials under any name; their templates do not. */
const isSecretsFile = (file: string): boolean =>
  /^\.env(\..+)?$/i.test(path.basename(file)) && !/\.(example|sample|template)$/i.test(file);

let sharedClient: LocalAgentClient | undefined;

/** The one client shared by all tool calls. */
export function getClient(): LocalAgentClient {
  return (sharedClient ??= new LocalAgentClient());
}

/** Read a file inside the approved roots: redacted, and cut off at `maxBytes`. */
export function readFileSafe(filePath: string, maxBytes = 64 * 1024, options: ReadFileOptions = {}): SafeFile {
  const roots = options.roots || getApprovedRoots(options.extraRoots);
  const baseForRelative = options.baseForRelative || process.env.ALPHACLAW_ROOT || roots[0];
  const allowed = resolveAllowedPath(filePath, { roots, baseForRelative });
  if (!allowed.ok) return { ok: false, error: allowed.error, abs: allowed.candidate || filePath };

  const { abs } = allowed;
  if (isSecretsFile(abs)) return { ok: false, error: "refusing to read a secrets file", abs };
  const { size } = fs.statSync(abs);
  const text = fs.readFileSync(abs, "utf8");
  if (size <= maxBytes) return { ok: true, abs, content: redactLogText(text), truncated: false };
  return { ok: true, abs, content: redactLogText(text.slice(0, maxBytes)), truncated: true, originalSize: size };
}

/** The model sees at most MAX_FILE_CHARS, which can be less than readFileSafe() returned. */
const isPartial = (file: { truncated: boolean; content: string }): boolean =>
  file.truncated || file.content.length > MAX_FILE_CHARS;

export const checkAgentHealth = () => getClient().healthCheck();

export const listLocalModels = () => getClient().listAllModels();

/** Ask a local model a question about one file. */
export async function delegateCodeQuestion(task: { filePath: string; question: string; backend?: Backend }) {
  const file = readFileSafe(task.filePath);
  if (!file.ok) return file;

  const { question, backend } = task;
  const result = await askLocalAgentAboutCode(getClient(), {
    filePath: file.abs,
    fileContent: file.content,
    question,
    backend,
  });
  return {
    ok: result.ok,
    filePath: file.abs,
    truncated: isPartial(file),
    question,
    answer: result.text,
    model: result.model,
    backend: result.backend,
    error: result.ok ? undefined : result.error,
  };
}

/** Ask a local model to draft a patch for one file. */
export async function delegateCodeEdit(task: { filePath: string; instruction: string; backend?: Backend }) {
  const file = readFileSafe(task.filePath);
  if (!file.ok) return file;

  const { instruction, backend } = task;
  const result = await proposeCodeEdit(getClient(), {
    filePath: file.abs,
    fileContent: file.content,
    instruction,
    backend,
  });
  return {
    ok: result.ok,
    filePath: file.abs,
    truncated: isPartial(file),
    instruction,
    proposedPatch: result.proposedPatch,
    explanation: result.explanation,
    model: result.model,
    backend: result.backend,
    error: result.error,
    reviewNote: result.proposedPatch ? REVIEW_NOTE : null,
  };
}

/** The first `limit` JS, TS and JSON files under `dir`, without node_modules, hidden folders or links. */
function listSourceFiles(dir: string, limit: number): string[] {
  const files: string[] = [];
  const pending = [dir];
  while (pending.length > 0 && files.length < limit) {
    const current = pending.shift()!;
    for (const entry of fs.readdirSync(current, { withFileTypes: true })) {
      const full = path.join(current, entry.name);
      if (entry.isDirectory()) {
        if (entry.name !== "node_modules" && !entry.name.startsWith(".")) pending.push(full);
      } else if (entry.isFile() && REVIEWED_EXTENSIONS.has(path.extname(entry.name))) {
        files.push(full);
      }
    }
  }
  return files.slice(0, limit);
}

/** Ask a local model about a folder, from the first lines of its source files. */
export async function delegateCodeReview(task: { dirPath: string; objective: string; maxFiles?: number }) {
  const { dirPath, objective, maxFiles = 20 } = task;
  const roots = getApprovedRoots();
  const allowed = resolveAllowedPath(dirPath, {
    roots,
    baseForRelative: process.env.ALPHACLAW_ROOT || roots[0],
  });
  if (!allowed.ok) return { ok: false, error: allowed.error };
  const { abs } = allowed;
  if (!fs.statSync(abs).isDirectory()) return { ok: false, error: `Not a directory: ${abs}` };

  let files: string[];
  try {
    files = listSourceFiles(abs, maxFiles);
  } catch (error) {
    return { ok: false, error: `Could not list files: ${error instanceof Error ? error.message : error}` };
  }
  if (files.length === 0) return { ok: false, error: "No JS/TS/JSON files found in directory" };

  const snippets = files.map((file) => {
    const name = path.relative(abs, file);
    try {
      const head = redactLogText(fs.readFileSync(file, "utf8")).split("\n").slice(0, 8).join("\n");
      return `=== ${name} ===\n${head}`;
    } catch {
      return `=== ${name} === [unreadable]`;
    }
  });
  const result = await getClient().complete({
    systemPrompt:
      "You are a code architecture assistant. Analyze the provided file snippets and answer the question about the codebase structure. Be concise.",
    prompt: `Directory: ${abs}\nObjective: ${objective}\n\nFile snippets:\n\n${snippets.join("\n\n")}`,
    maxTokens: 1500,
    temperature: 0.2,
  });
  return {
    ok: result.ok,
    dirPath: abs,
    fileCount: files.length,
    objective,
    analysis: result.text,
    model: result.model,
    backend: result.backend,
    error: result.ok ? undefined : result.error,
  };
}
