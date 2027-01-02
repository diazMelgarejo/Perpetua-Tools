#!/usr/bin/env node
/**
 * AlphaClaw MCP server: the one MCP entry point for AlphaClaw in Perpetua-Tools.
 *
 * It drives AlphaClaw through its HTTP API, its files and its package scripts, and never
 * imports AlphaClaw code. The tools are in tools.ts. Node runs this file directly:
 *
 *   claude mcp add --transport stdio alphaclaw -- node packages/alphaclaw-mcp/src/index.ts
 *
 * Environment:
 *   ALPHACLAW_ROOT                       AlphaClaw checkout (default: next to Perpetua-Tools)
 *   ALPHACLAW_ROOT_DIR                   AlphaClaw data folder (default: ~/.alphaclaw)
 *   ALPHACLAW_HOST, ALPHACLAW_PORT       where AlphaClaw listens (default: localhost:3000)
 *   ALPHACLAW_MCP_PROFILE                readonly (default) or elevated
 *   ALPHACLAW_MCP_ENABLE_PROCESS_TOOLS   allow build_ui and run_tests in readonly
 *   ALPHACLAW_MCP_ENABLE_MUTATING_TOOLS  allow login and propose_edit in readonly
 *
 * Contract: docs/adapter-interface-contract.md
 */
import { Server } from "@modelcontextprotocol/sdk/server/index.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import {
  CallToolRequestSchema,
  ErrorCode,
  ListToolsRequestSchema,
  McpError,
} from "@modelcontextprotocol/sdk/types.js";
import { isDirectExecution as checkDirectExecution } from "./is-direct-execution.ts";
import { isToolAllowed, profileStartupSummary, toolDisabledMessage } from "./mcp-profiles.ts";
import { TOOLS } from "./tools.ts";

export {
  evaluatePathGate,
  getPathGateConfig,
  providersIn,
  readConfigFile,
  readEnvVars,
  readLogTail,
} from "./files.ts";
export { redactLogText } from "../../local-agents/src/path-boundary.ts";

const VERSION = "0.9.16.9";

export function createServer(): Server {
  const server = new Server({ name: "alphaclaw-mcp", version: VERSION }, { capabilities: { tools: {} } });

  server.setRequestHandler(ListToolsRequestSchema, async () => ({
    tools: TOOLS.filter((tool) => isToolAllowed(tool.name)).map(({ run, ...definition }) => definition),
  }));

  server.setRequestHandler(CallToolRequestSchema, async ({ params }) => {
    if (!isToolAllowed(params.name)) {
      throw new McpError(ErrorCode.InvalidRequest, toolDisabledMessage(params.name));
    }
    try {
      const tool = TOOLS.find(({ name }) => name === params.name)!;
      const result = await tool.run(params.arguments ?? {});
      return {
        content: [{ type: "text", text: JSON.stringify(result, null, 2) }],
        structuredContent: { ...result },
      };
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      return { content: [{ type: "text", text: `Error: ${message}` }], isError: true };
    }
  });

  return server;
}

/** Serve over stdio. Runs by itself when this file is the program being started. */
export async function startServer(): Promise<void> {
  await createServer().connect(new StdioServerTransport());
  const visible = TOOLS.filter((tool) => isToolAllowed(tool.name)).length;
  console.error(
    `AlphaClaw MCP Server v${VERSION} started on stdio (${visible}/${TOOLS.length} tools — ${profileStartupSummary()})`
  );
}

export function isDirectExecution(entryArgv = process.argv[1]): boolean {
  return checkDirectExecution(import.meta.url, entryArgv);
}

if (isDirectExecution()) {
  startServer().catch((error) => {
    console.error("Fatal error:", error);
    process.exit(1);
  });
}
