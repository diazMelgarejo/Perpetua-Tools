/** The tools that run one of AlphaClaw's own package scripts. */
import { spawn } from "node:child_process";
import { getPathGateConfig } from "./files.ts";

interface ScriptResult {
  exit_code: number | null;
  success: boolean;
  stdout: string;
  stderr: string;
  error?: string;
}

export const TEST_SUITES = { full: "test", watchdog: "test:watchdog", coverage: "test:coverage" } as const;
export type TestSuite = keyof typeof TEST_SUITES;

/** Stop a script and everything it started. */
function killTree(pid: number): void {
  if (process.platform === "win32") {
    spawn("taskkill", ["/pid", String(pid), "/T", "/F"], { stdio: "ignore" }).on("error", () => {});
    return;
  }
  try {
    process.kill(-pid, "SIGKILL");
  } catch {
    /* it has already stopped */
  }
}

/** `node --run <script>` in the AlphaClaw checkout: no npm and no shell of our own needed. */
export function runScript(
  script: string,
  timeoutMs: number,
  cwd = getPathGateConfig().projectRoot
): Promise<ScriptResult> {
  return new Promise((resolve) => {
    let stdout = "";
    let stderr = "";
    let error: string | undefined;
    const child = spawn(process.execPath, ["--run", script], {
      cwd,
      detached: process.platform !== "win32",
      stdio: ["ignore", "pipe", "pipe"],
      windowsHide: true,
    });
    const timer = setTimeout(() => {
      error = `timed out after ${timeoutMs / 1000}s`;
      if (child.pid) killTree(child.pid);
    }, timeoutMs);
    const finish = (code: number | null) => {
      clearTimeout(timer);
      resolve({ exit_code: code, success: code === 0 && !error, stdout, stderr, ...(error ? { error } : {}) });
    };
    child.stdout.setEncoding("utf8").on("data", (text: string) => (stdout += text));
    child.stderr.setEncoding("utf8").on("data", (text: string) => (stderr += text));
    child.on("error", (reason) => {
      error = reason.message;
      finish(null);
    });
    child.on("close", finish);
  });
}

export async function buildUi() {
  const result = await runScript("build:ui", 60_000);
  return { ...result, stdout: result.stdout.slice(-3000), stderr: result.stderr.slice(-2000) };
}

export async function runTests(suite: TestSuite) {
  const { stdout, stderr, ...result } = await runScript(TEST_SUITES[suite], 600_000);
  const output = stdout + stderr;
  const summary = output.match(/Tests?\s+\d+[^\n]*/i)?.[0].trim() ?? "see output";
  return { suite, ...result, summary, output: output.slice(-4000) };
}
