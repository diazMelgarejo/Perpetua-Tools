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

/** Characters kept of each stream: the end, where the test summary and the failures are. */
const KEPT_CHARS = 256 * 1024;
/** How long a killed script gets to close its pipes. */
const CLOSE_GRACE_MS = 2000;

/** Trimmed only past twice the limit, so that not every chunk copies the whole tail. */
function append(held: string, chunk: string): string {
  const next = held + chunk;
  return next.length > 2 * KEPT_CHARS ? next.slice(-KEPT_CHARS) : next;
}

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
  cwd = getPathGateConfig().projectRoot,
  onOutput: (stream: "stdout" | "stderr", text: string) => void = () => {}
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
    let grace: NodeJS.Timeout | undefined;
    const finish = (code: number | null) => {
      clearTimeout(timer);
      clearTimeout(grace);
      resolve({
        exit_code: code,
        success: code === 0 && !error,
        stdout: stdout.slice(-KEPT_CHARS),
        stderr: stderr.slice(-KEPT_CHARS),
        ...(error ? { error } : {}),
      });
    };
    const timer = setTimeout(() => {
      error = `timed out after ${timeoutMs / 1000}s`;
      const exited = child.exitCode !== null || child.signalCode !== null;
      // Windows may reuse the PID of an exited script; elsewhere its process group can live on.
      if (child.pid && !(exited && process.platform === "win32")) killTree(child.pid);
      // A detached grandchild escapes the kill and would hold the pipes, and so this call, open.
      grace = setTimeout(() => {
        child.stdout.destroy();
        child.stderr.destroy();
        child.unref();
        finish(child.exitCode);
      }, CLOSE_GRACE_MS);
    }, timeoutMs);
    child.stdout.setEncoding("utf8").on("data", (text: string) => {
      stdout = append(stdout, text);
      onOutput("stdout", text);
    });
    child.stderr.setEncoding("utf8").on("data", (text: string) => {
      stderr = append(stderr, text);
      onOutput("stderr", text);
    });
    child.on("error", (reason) => {
      error = reason.message;
      finish(null);
    });
    child.on("close", finish);
  });
}

let busy = false;

/** One build or test job per server: they share the checkout. Others are refused, not queued. */
async function oneAtATime<T>(job: () => Promise<T>): Promise<T> {
  if (busy) throw new Error("Another build or test job is running; try again when it finishes");
  busy = true;
  try {
    return await job();
  } finally {
    busy = false;
  }
}

export function buildUi() {
  return oneAtATime(async () => {
    const result = await runScript("build:ui", 60_000);
    return { ...result, stdout: result.stdout.slice(-3000), stderr: result.stderr.slice(-2000) };
  });
}

/** Vitest's totals, such as `Tests  2 failed | 7 passed (9)`. AlphaClaw's three suites all run Vitest. */
const TOTALS = /^\s*(Tests\s+\d+ (?:failed|passed|skipped|todo)\b.*)$/;

/** Reads the totals as output arrives: a coverage table follows them and could push them out of the kept end. */
function totalsReader() {
  let line = "";
  let totals: string | undefined;
  const check = (text: string) => (totals = TOTALS.exec(text)?.[1]?.trim() ?? totals);
  return {
    read(text: string): void {
      const lines = (line + text).split("\n");
      line = lines.pop()!.slice(0, 1000); // the totals are short; a line without an end must not pile up
      lines.forEach(check);
    },
    result: (): string | undefined => check(line),
  };
}

export function runTests(suite: TestSuite) {
  return oneAtATime(async () => {
    const totals = { stdout: totalsReader(), stderr: totalsReader() };
    const { stdout, stderr, ...result } = await runScript(TEST_SUITES[suite], 600_000, undefined, (stream, text) =>
      totals[stream].read(text)
    );
    // The totals go to stdout; stderr is only the fallback.
    const summary = totals.stdout.result() ?? totals.stderr.result() ?? "see output";
    return { suite, ...result, summary, output: (stdout + stderr).slice(-4000) };
  });
}
