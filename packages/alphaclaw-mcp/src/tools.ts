/** The 14 AlphaClaw tools: what each one is called, what it accepts and what it runs. */
import { ErrorCode, McpError } from "@modelcontextprotocol/sdk/types.js";
import adapter, { redact } from "../../alphaclaw-adapter/src/index.ts";
import {
  checkAgentHealth,
  delegateCodeEdit,
  delegateCodeQuestion,
  listLocalModels,
  redactLogText,
} from "../../local-agents/src/orchestrator.ts";
import { checkEnv, listProviders, readConfig, tailSyncLog } from "./files.ts";
import type { ToolName } from "./mcp-profiles.ts";
import { TEST_SUITES, buildUi, runTests, type TestSuite } from "./scripts.ts";

type Args = Record<string, unknown>;

/** loginInstalled() refusals that only an explicit password can resolve. */
const PASSWORD_NEEDED = /SETUP_PASSWORD is not configured|stored password is not for/;

interface Tool {
  name: ToolName;
  description: string;
  inputSchema: { type: "object"; properties: Record<string, object>; required: string[] };
  annotations: { readOnlyHint: boolean; destructiveHint: boolean; idempotentHint?: boolean };
  run: (args: Args) => object | Promise<object>;
}

// ─── Arguments ────────────────────────────────────────────────────────────────

const BACKENDS = ["ollama", "lmstudio"] as const;
const SUITES = Object.keys(TEST_SUITES) as TestSuite[];

function requiredText(args: Args, name: string): string {
  const value = args[name];
  if (typeof value === "string" && value.trim()) return value;
  throw new McpError(ErrorCode.InvalidParams, `${name} is required`);
}

function oneOf<T extends string>(args: Args, name: string, allowed: readonly T[]): T | undefined {
  const value = args[name];
  if (value === undefined || value === null || value === "") return undefined;
  if (allowed.includes(value as T)) return value as T;
  throw new McpError(ErrorCode.InvalidParams, `${name} must be one of: ${allowed.join(", ")}`);
}

const lineCount = (args: Args): number | undefined =>
  args.lines === undefined || args.lines === null ? undefined : Number(args.lines);

// ─── Schemas ──────────────────────────────────────────────────────────────────

const input = (properties: Record<string, object> = {}, required: string[] = []): Tool["inputSchema"] => ({
  type: "object",
  properties,
  required,
});
const text = (description: string) => ({ type: "string", description });
const choice = (allowed: readonly string[], description: string) => ({ type: "string", enum: allowed, description });
const lines = { type: "number", description: "Number of log lines to return (default 50, max 200)" };
const filePath = text(
  "File under ALPHACLAW_ROOT or PERPETUA_TOOLS_ROOT. Relative paths start at the AlphaClaw checkout; " +
    "paths outside the approved roots and .env files are rejected"
);
const backend = choice(BACKENDS, "Use only this backend (optional — otherwise each is tried in turn)");

const READ_ONLY = { readOnlyHint: true, destructiveHint: false };

// ─── Tools ────────────────────────────────────────────────────────────────────

export const TOOLS: readonly Tool[] = [
  // Over HTTP: AlphaClaw must be running.
  {
    name: "alphaclaw_health",
    description: "Ping the AlphaClaw health endpoint to check liveness. Does not require authentication.",
    inputSchema: input(),
    annotations: READ_ONLY,
    run: () => adapter.health(),
  },
  {
    name: "alphaclaw_login",
    description:
      "Log in to AlphaClaw, which the authenticated tools need first. Leave the password out: it is then read " +
      "from SETUP_PASSWORD or the .env file in AlphaClaw's data folder, stays out of the conversation and is sent " +
      "only to the AlphaClaw it belongs to, which has to prove its install when it runs on this machine.",
    inputSchema: input({
      password: text("SETUP_PASSWORD, only if none is stored here or the stored one is not for this server"),
    }),
    annotations: { readOnlyHint: false, destructiveHint: false },
    run: async (args) => {
      const password = String(args.password ?? "");
      if (password) return adapter.login(password);
      const result = await adapter.loginInstalled();
      if (result.error && PASSWORD_NEEDED.test(result.error)) {
        throw new McpError(ErrorCode.InvalidParams, result.error);
      }
      return result;
    },
  },
  {
    name: "alphaclaw_status",
    description:
      "Fetch the status of the running AlphaClaw: gateway state, versions, channels. " +
      "Requires authentication (call alphaclaw_login first).",
    inputSchema: input(),
    annotations: READ_ONLY,
    run: async () => redact(await adapter.status()) as object,
  },
  {
    name: "alphaclaw_watchdog_logs",
    description: "Read recent watchdog logs from AlphaClaw. Requires authentication (call alphaclaw_login first).",
    inputSchema: input({ lines }),
    annotations: READ_ONLY,
    run: async (args) => {
      const result = await adapter.watchdogLogs(lineCount(args));
      return typeof result.logs === "string" ? { ...result, logs: redactLogText(result.logs) } : result;
    },
  },

  // From files: AlphaClaw may be stopped.
  {
    name: "alphaclaw_read_config",
    description:
      "Read the current openclaw.json from disk: providers, channels and gateway settings. " +
      "Secrets (tokens, passwords, keys) are redacted.",
    inputSchema: input(),
    annotations: READ_ONLY,
    run: readConfig,
  },
  {
    name: "alphaclaw_list_providers",
    description:
      "List the AI model providers configured in openclaw.json with their models and enabled state. " +
      "Works while AlphaClaw is stopped.",
    inputSchema: input(),
    annotations: READ_ONLY,
    run: listProviders,
  },
  {
    name: "alphaclaw_tail_logs",
    description: "Return the last lines of AlphaClaw's hourly-sync log. Works while AlphaClaw is stopped.",
    inputSchema: input({ lines }),
    annotations: READ_ONLY,
    run: (args) => tailSyncLog(lineCount(args)),
  },
  {
    name: "alphaclaw_check_env",
    description: "Check that AlphaClaw's .env file exists and sets SETUP_PASSWORD. Never returns the password.",
    inputSchema: input(),
    annotations: READ_ONLY,
    run: checkEnv,
  },

  // Run in the AlphaClaw checkout.
  {
    name: "alphaclaw_build_ui",
    description: "Run AlphaClaw's `build:ui` script and return its output. Also shows whether esbuild works here.",
    inputSchema: input(),
    annotations: { readOnlyHint: false, destructiveHint: false, idempotentHint: true },
    run: buildUi,
  },
  {
    name: "alphaclaw_run_tests",
    description: "Run AlphaClaw's tests and return a pass/fail summary: 'full', 'watchdog' only, or with 'coverage'.",
    inputSchema: input({ suite: choice(SUITES, "Which test suite to run") }, ["suite"]),
    annotations: { readOnlyHint: false, destructiveHint: false, idempotentHint: true },
    run: (args) => runTests(oneOf(args, "suite", SUITES) ?? "full"),
  },

  // Local models.
  {
    name: "local_agent_health",
    description: "Check whether Ollama and LM Studio can be reached. Call this before delegating a task.",
    inputSchema: input(),
    annotations: READ_ONLY,
    run: checkAgentHealth,
  },
  {
    name: "local_agent_list_models",
    description:
      "List the models on Ollama and LM Studio: names per backend, plus details for choosing an exact model ID.",
    inputSchema: input(),
    annotations: READ_ONLY,
    run: listLocalModels,
  },
  {
    name: "local_agent_ask_about_code",
    description:
      "Ask a local model a question about one file. Claude plans and reviews; the local model does the reading. " +
      "Good for understanding a file, locating a bug or summarizing logic.",
    inputSchema: input(
      { filePath, question: text("What to ask, e.g. 'Where is the SETUP_PASSWORD check?'"), backend },
      ["filePath", "question"]
    ),
    annotations: READ_ONLY,
    run: (args) =>
      delegateCodeQuestion({
        filePath: requiredText(args, "filePath"),
        question: requiredText(args, "question"),
        backend: oneOf(args, "backend", BACKENDS),
      }),
  },
  {
    name: "local_agent_propose_edit",
    description:
      "Ask a local model to draft a code edit as a unified diff. The patch is returned for Claude to review and is " +
      "NOT applied. Good for targeted fixes, renames or added error handling.",
    inputSchema: input(
      { filePath, instruction: text("What to change, e.g. 'Add a null check before reading config'"), backend },
      ["filePath", "instruction"]
    ),
    annotations: { readOnlyHint: false, destructiveHint: false, idempotentHint: false },
    run: (args) =>
      delegateCodeEdit({
        filePath: requiredText(args, "filePath"),
        instruction: requiredText(args, "instruction"),
        backend: oneOf(args, "backend", BACKENDS),
      }),
  },
];
