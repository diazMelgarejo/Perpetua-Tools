import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

/** The path with links resolved, as Node does for the module it starts. */
function realPath(target: string): string {
  try {
    return fs.realpathSync(target);
  } catch {
    return path.resolve(target);
  }
}

/**
 * True when `importMetaUrl` is the program Node was started with (`entryArgv`).
 * Relative paths start at the working directory; a linked `bin` command counts too.
 */
export function isDirectExecution(importMetaUrl: string, entryArgv?: string): boolean {
  if (!entryArgv) return false;
  return realPath(fileURLToPath(importMetaUrl)) === realPath(path.resolve(entryArgv));
}
