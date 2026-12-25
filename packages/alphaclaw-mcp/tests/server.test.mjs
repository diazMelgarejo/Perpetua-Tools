/** The MCP server through a real MCP client, with AlphaClaw's folders in a temporary place. */
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { after, afterEach, before, beforeEach, describe, it } from "node:test";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { InMemoryTransport } from "@modelcontextprotocol/sdk/inMemory.js";
import adapter from "../../alphaclaw-adapter/src/index.ts";
import { PASSWORD, startFakeAlphaClaw } from "../../alphaclaw-adapter/tests/fake-alphaclaw.mjs";
import { createServer, providersIn } from "../src/index.ts";
import { runScript } from "../src/scripts.ts";

const NAMES = [
  "ALPHACLAW_ROOT",
  "ALPHACLAW_ROOT_DIR",
  "ALPHACLAW_INSTALL_DIR",
  "ALPHACLAW_MCP_PROFILE",
  "ALPHACLAW_MCP_ENABLE_PROCESS_TOOLS",
  "ALPHACLAW_MCP_ENABLE_MUTATING_TOOLS",
  "SETUP_PASSWORD",
];
const saved = NAMES.map((name) => [name, process.env[name]]);

let dir;
let checkout;
let dataDir;
let client;

beforeEach(async () => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), "ac-mcp-"));
  checkout = path.join(dir, "AlphaClaw");
  dataDir = path.join(dir, "data");
  for (const root of [checkout, dataDir]) fs.mkdirSync(path.join(root, ".openclaw"), { recursive: true });
  for (const name of NAMES) delete process.env[name];
  Object.assign(process.env, {
    ALPHACLAW_ROOT: checkout,
    ALPHACLAW_ROOT_DIR: dataDir,
    ALPHACLAW_MCP_PROFILE: "elevated",
  });
  const [clientSide, serverSide] = InMemoryTransport.createLinkedPair();
  await createServer().connect(serverSide);
  client = new Client({ name: "test", version: "1.0.0" });
  await client.connect(clientSide);
});
afterEach(async () => {
  await client.close();
  fs.rmSync(dir, { recursive: true, force: true });
});
after(() => {
  for (const [name, value] of saved) {
    if (value === undefined) delete process.env[name];
    else process.env[name] = value;
  }
});

const call = (name, args = {}) => client.callTool({ name, arguments: args });
const toolNames = async () => (await client.listTools()).tools.map((tool) => tool.name);

describe("tool list", () => {
  it("shows 14 tools when elevated and 10 when read-only", async () => {
    assert.equal((await toolNames()).length, 14);
    process.env.ALPHACLAW_MCP_PROFILE = "readonly";
    const names = await toolNames();
    assert.equal(names.length, 10);
    assert.ok(!names.includes("alphaclaw_login"));
  });

  it("refuses unknown and disabled tools", async () => {
    await assert.rejects(call("no_such_tool"));
    process.env.ALPHACLAW_MCP_PROFILE = "readonly";
    await assert.rejects(call("alphaclaw_run_tests", { suite: "full" }));
  });

  it("starts over stdio straight from the TypeScript file", async () => {
    const stdio = new Client({ name: "test", version: "1.0.0" });
    await stdio.connect(
      new StdioClientTransport({
        command: process.execPath,
        args: [path.join(import.meta.dirname, "../src/index.ts")],
        stderr: "ignore",
      })
    );
    try {
      assert.equal((await stdio.listTools()).tools.length, 10);
    } finally {
      await stdio.close();
    }
  });
});

describe("AlphaClaw's files", () => {
  const writeConfig = (root, config) =>
    fs.writeFileSync(path.join(root, ".openclaw", "openclaw.json"), JSON.stringify(config));

  it("come from the data folder, with the checkout as the fallback", async () => {
    writeConfig(checkout, { source: "checkout" });
    assert.equal((await call("alphaclaw_read_config")).structuredContent.config.source, "checkout");
    writeConfig(dataDir, { source: "data" });
    assert.equal((await call("alphaclaw_read_config")).structuredContent.config.source, "data");
  });

  it("providers are read from models.providers", async () => {
    const providers = { acme: { apiKey: "secret-one", models: [{ id: "acme-1", name: "Acme One" }] } };
    writeConfig(dataDir, { models: { providers } });
    const result = await call("alphaclaw_list_providers");
    assert.deepEqual(result.structuredContent.providers, [{ name: "acme", enabled: true, models: ["acme-1"] }]);
    assert.doesNotMatch(JSON.stringify(result), /secret-one/);
    assert.equal(providersIn({ gateway: { providers: { old: { enabled: false } } } })[0].enabled, false);
  });

  it("the sync log is redacted and the empty password is not reported as set", async () => {
    fs.writeFileSync(path.join(dataDir, ".openclaw", "hourly-sync.log"), "one\nOPENAI_API_KEY=secret-one\n");
    assert.equal((await call("alphaclaw_tail_logs")).structuredContent.log, "one\nOPENAI_API_KEY=[REDACTED]");
    fs.writeFileSync(path.join(dataDir, ".env"), "SETUP_PASSWORD=\nOTHER=1\n");
    assert.equal((await call("alphaclaw_check_env")).structuredContent.setup_password, false);
  });

  it("the data folder is not open to the tools that take a path", async () => {
    fs.writeFileSync(path.join(dataDir, "notes.md"), "private\n");
    const result = await call("local_agent_ask_about_code", {
      filePath: path.join(dataDir, "notes.md"),
      question: "What?",
    });
    assert.match(result.structuredContent.error, /outside approved/);
  });
});

describe("arguments", () => {
  it("a missing or unknown value is an error, not a guess", async () => {
    const cases = [
      ["local_agent_ask_about_code", { filePath: "a.js" }, /question is required/],
      ["local_agent_ask_about_code", { filePath: "a.js", question: "?", backend: "other" }, /backend must be one of/],
      ["alphaclaw_run_tests", { suite: "other" }, /suite must be one of/],
      ["alphaclaw_login", {}, /SETUP_PASSWORD is not configured/],
    ];
    for (const [name, args, message] of cases) {
      const result = await call(name, args);
      assert.equal(result.isError, true, name);
      assert.match(result.content[0].text, message);
    }
  });
});

describe("a running AlphaClaw", () => {
  let fake;
  before(async () => {
    fake = await startFakeAlphaClaw({
      "GET /api/status": { gateway: "running", gatewayToken: "secret-one" },
      "GET /api/watchdog/logs": "started\nGITHUB_TOKEN=secret-two\n",
    });
    adapter.configure({ port: fake.port });
  });
  after(() => fake.close());

  it("login finds the configured password, and results are redacted", async () => {
    fs.writeFileSync(path.join(dataDir, ".env"), `SETUP_PASSWORD=${PASSWORD}\n`);
    assert.equal((await call("alphaclaw_login")).structuredContent.authenticated, true);
    const status = (await call("alphaclaw_status")).structuredContent;
    assert.deepEqual(status.body, { gateway: "running", gatewayToken: "[REDACTED]" });
    const { logs } = (await call("alphaclaw_watchdog_logs", { lines: 5 })).structuredContent;
    assert.equal(logs, "started\nGITHUB_TOKEN=[REDACTED]");
  });
});

describe("AlphaClaw's scripts", () => {
  beforeEach(() =>
    fs.writeFileSync(
      path.join(checkout, "package.json"),
      JSON.stringify({
        scripts: {
          "build:ui": "node -e \"console.log('built')\"",
          test: "node -e \"console.log('Tests  3 passed (3)'); process.exit(1)\"",
          slow: 'node -e "setTimeout(() => {}, 60000)"',
        },
      })
    )
  );

  it("run without npm and report their exit code", async () => {
    const built = (await call("alphaclaw_build_ui")).structuredContent;
    assert.deepEqual([built.success, built.exit_code], [true, 0]);
    assert.match(built.stdout, /built/);
    const tested = (await call("alphaclaw_run_tests", { suite: "full" })).structuredContent;
    assert.deepEqual([tested.success, tested.exit_code, tested.summary], [false, 1, "Tests  3 passed (3)"]);
  });

  it("leave the server free to answer meanwhile", async () => {
    const finished = [];
    const slow = runScript("slow", 3000, checkout).then((result) => finished.push("script") && result);
    await toolNames();
    finished.push("list");
    const result = await slow;
    assert.deepEqual(finished, ["list", "script"]);
    assert.equal(result.success, false);
    assert.match(result.error, /timed out after 3s/);
  });

  it("report a checkout that does not exist", async () => {
    const result = await runScript("test", 5000, path.join(dir, "missing"));
    assert.equal(result.success, false);
    assert.match(result.error, /ENOENT/);
  });
});
